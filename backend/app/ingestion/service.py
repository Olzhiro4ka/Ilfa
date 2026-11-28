import hashlib
import re
from collections import Counter
from dataclasses import dataclass
from uuid import UUID, uuid4

from sqlalchemy import text

from app.core.audit import record_action
from app.jobs import JobType, enqueue

from .storage import MAX_FILE_BYTES, MAX_FILES_PER_REQUEST
from .xls import OLE

SOURCE_SYSTEM = "ilfa_xls"
COUNT_FIELDS = ("pending", "imported", "duplicate", "rejected", "needs_review")
BATCH_SELECT = """
    SELECT b.id AS import_id, b.origin, b.status, b.analytics_state, b.created_at,
           c.total, c.pending, c.imported, c.duplicate, c.rejected, c.needs_review
    FROM imports b CROSS JOIN LATERAL (
        SELECT count(*) AS total,
               count(*) FILTER (WHERE status = 'pending') AS pending,
               count(*) FILTER (WHERE status = 'imported') AS imported,
               count(*) FILTER (WHERE status = 'duplicate') AS duplicate,
               count(*) FILTER (WHERE status = 'rejected') AS rejected,
               count(*) FILTER (WHERE status = 'needs_review') AS needs_review
        FROM import_files WHERE import_id = b.id
    ) c
"""


class ImportErrorResponse(Exception):
    def __init__(self, status: int, code: str, message: str):
        super().__init__(code)
        self.status = status
        self.message = message


@dataclass(frozen=True)
class Upload:
    filename: str
    content: bytes
    read_failed: bool = False

    def rejection(self):
        if self.read_failed:
            return "XLS_READ_FAILED"
        if len(self.content) > MAX_FILE_BYTES:
            return "XLS_FILE_TOO_LARGE"
        if not self.filename.lower().endswith(".xls") or not self.content.startswith(OLE):
            return "XLS_UNSUPPORTED_FORMAT"
        return None


async def lock_batch(connection, import_id):
    batch = (
        (
            await connection.execute(
                text("SELECT * FROM imports WHERE id = :id FOR UPDATE"),
                {"id": import_id},
            )
        )
        .mappings()
        .one_or_none()
    )
    if batch is None:
        raise ImportErrorResponse(404, "import_not_found", "Пачка не найдена")
    return batch


async def finish_batch(connection, import_id):
    pending = await connection.scalar(
        text("""
        SELECT EXISTS (SELECT 1 FROM import_files WHERE import_id = :id AND status = 'pending')
    """),
        {"id": import_id},
    )
    if pending:
        await connection.execute(
            text("""
            UPDATE imports SET status = 'processing' WHERE id = :id AND status = 'queued'
        """),
            {"id": import_id},
        )
        return
    # The caller holds the batch row lock and finishes exactly one transition.
    counts = (await connection.execute(text("""
        SELECT count(*) AS uploaded, count(*) FILTER (WHERE status = 'imported') AS accepted,
               count(*) FILTER (WHERE status = 'rejected') AS rejected
        FROM import_files WHERE import_id = :id
    """), {"id": import_id})).mappings().one()
    await record_action(connection, "system", "import.complete", import_id, details=dict(counts))
    job_id = await enqueue(connection, JobType.ANALYTICS_REFRESH, {"import_id": str(import_id)})
    await record_action(connection, "system", "analytics.enqueue", import_id)
    await connection.execute(
        text("""
        UPDATE imports SET status = 'data_saved', analytics_job_id = :job WHERE id = :id
    """),
        {"id": import_id, "job": job_id},
    )


class ImportService:
    def __init__(self, engine, storage):
        self.engine = engine
        self.storage = storage

    async def create(self, origin: str, actor: str | None = None, creation_key: UUID | None = None) -> UUID:
        import_id = uuid4()
        async with self.engine.begin() as connection:
            created = await connection.scalar(
                text("""
                INSERT INTO imports (id, origin, source_system, created_by, creation_key)
                VALUES (:id, :origin, :source, :actor, :key)
                ON CONFLICT (creation_key) DO NOTHING
                RETURNING id
                """),
                {"id": import_id, "origin": origin, "source": SOURCE_SYSTEM, "actor": actor, "key": creation_key},
            )
            if created is None:
                prior = await connection.scalar(
                    text("SELECT id FROM imports WHERE creation_key = :key AND created_by IS NOT DISTINCT FROM :actor"),
                    {"key": creation_key, "actor": actor},
                )
                if prior is None:
                    raise ImportErrorResponse(409, "creation_key_conflict", "Ключ создания уже использован")
                return prior
            if actor:
                await record_action(connection, actor, "import.create", import_id)
        return import_id

    async def upload(self, import_id: UUID, uploads: list[Upload]):
        if not 1 <= len(uploads) <= MAX_FILES_PER_REQUEST:
            raise ImportErrorResponse(422, "invalid_file_count", "Недопустимое число файлов")
        records = []
        for upload in uploads:
            file_id = uuid4()
            reason = upload.rejection()
            stem = upload.filename[:-4]
            has_number = re.fullmatch(r"[0-9]{1,14}", stem)
            records.append(
                {
                    "id": file_id,
                    "batch": import_id,
                    "key": f"raw/imports/{file_id.hex}.xls" if reason is None else None,
                    "sha": hashlib.sha256(upload.content).hexdigest() if reason is None else None,
                    "number": stem.lstrip("0") or "0" if has_number and reason is None else None,
                    "status": "rejected" if reason else "pending",
                    "reason": reason,
                }
            )
        async with self.engine.begin() as connection:
            self.require_uploading(await lock_batch(connection, import_id))
            for record in records:
                if record["key"]:
                    await connection.execute(
                        text("""
                        INSERT INTO import_upload_reservations (object_key) VALUES (:key)
                    """),
                        record,
                    )
        # Keep the reservations locked until every attachment is committed. On rollback
        # the previously committed reservations survive and the sweeper can retry deletion.
        async with self.engine.begin() as connection:
            self.require_uploading(await lock_batch(connection, import_id))
            for record, upload in zip(records, uploads, strict=True):
                if record["key"]:
                    reservation = await connection.scalar(
                        text("""
                        SELECT object_key FROM import_upload_reservations
                        WHERE object_key = :key FOR UPDATE
                    """),
                        record,
                    )
                    if reservation is None:
                        raise ImportErrorResponse(409, "upload_expired", "Срок загрузки истёк")
                    await self.storage.put(record["key"], upload.content)
                    await connection.execute(
                        text("""
                        DELETE FROM import_upload_reservations WHERE object_key = :key
                    """),
                        record,
                    )
                await connection.execute(
                    text("""
                    INSERT INTO import_files
                        (id, import_id, object_key, sha256, filename_number, status, reason_code)
                    VALUES (:id, :batch, :key, :sha, :number, :status, :reason)
                """),
                    record,
                )
        return [
            {"file_id": row["id"], "status": row["status"], "reason_code": row["reason"]}
            for row in records
        ]

    @staticmethod
    def require_uploading(batch):
        if batch["status"] != "uploading":
            raise ImportErrorResponse(409, "import_closed", "Пачка уже закрыта")

    async def finalize(self, import_id: UUID, actor: str | None = None):
        async with self.engine.begin() as connection:
            batch = await lock_batch(connection, import_id)
            if batch["status"] != "uploading":
                return
            files = (
                await connection.execute(
                    text("""
                SELECT id, status FROM import_files WHERE import_id = :id ORDER BY created_at, id
            """),
                    {"id": import_id},
                )
            ).all()
            if not files:
                raise ImportErrorResponse(409, "empty_import", "Пачка пуста")
            for file in files:
                if file.status != "pending":
                    continue
                job_id = await enqueue(connection, JobType.IMPORT_FILE, {"file_id": str(file.id)})
                await connection.execute(
                    text("""
                    UPDATE import_files SET job_id = :job WHERE id = :id
                """),
                    {"id": file.id, "job": job_id},
                )
            if any(file.status == "pending" for file in files):
                await connection.execute(
                    text("""
                    UPDATE imports SET status = 'queued' WHERE id = :id
                """),
                    {"id": import_id},
                )
            else:
                await finish_batch(connection, import_id)
            if actor:
                await record_action(connection, actor, "import.finalize", import_id)

    async def get(self, import_id: UUID):
        async with self.engine.connect() as connection:
            result = (
                (
                    await connection.execute(
                        text(BATCH_SELECT + " WHERE b.id = :id"),
                        {"id": import_id},
                    )
                )
                .mappings()
                .one_or_none()
            )
        if result is None:
            raise ImportErrorResponse(404, "import_not_found", "Пачка не найдена")
        return dict(result)

    async def list(self, limit: int, offset: int, import_id: UUID | None = None):
        async with self.engine.connect() as connection:
            connection = await connection.execution_options(isolation_level="REPEATABLE READ")
            params = {"limit": limit, "offset": offset, "id": import_id}
            if import_id is None:
                total = await connection.scalar(text("SELECT count(*) FROM imports"))
                query = BATCH_SELECT + " ORDER BY b.created_at DESC, b.id DESC"
            else:
                await self.require_batch(connection, import_id)
                total = await connection.scalar(
                    text("""
                    SELECT count(*) FROM import_files WHERE import_id = :id
                """),
                    params,
                )
                query = """
                    SELECT id AS file_id, status, reason_code FROM import_files
                    WHERE import_id = :id ORDER BY created_at, id
                """
            rows = await connection.execute(text(query + " LIMIT :limit OFFSET :offset"), params)
            return {
                "items": [dict(row) for row in rows.mappings()],
                "total": total,
                "limit": limit,
                "offset": offset,
            }

    async def report(self, import_id: UUID):
        async with self.engine.connect() as connection:
            connection = await connection.execution_options(isolation_level="REPEATABLE READ")
            await self.require_batch(connection, import_id)
            rows = await connection.execute(
                text("""
                SELECT status, reason_code, count(*) AS count
                FROM import_files WHERE import_id = :id GROUP BY status, reason_code
            """),
                {"id": import_id},
            )
            counts = Counter(dict.fromkeys(COUNT_FIELDS, 0))
            reasons = Counter()
            for row in rows:
                counts[row.status] += row.count
                if row.reason_code:
                    reasons[row.reason_code] += row.count
            return {"counts": dict(counts), "reason_counts": dict(reasons)}

    @staticmethod
    async def require_batch(connection, import_id):
        if not await connection.scalar(
            text("SELECT id FROM imports WHERE id = :id"), {"id": import_id}
        ):
            raise ImportErrorResponse(404, "import_not_found", "Пачка не найдена")

    async def sweep(self, limit: int = 100):
        async with self.engine.begin() as connection:
            keys = (
                (
                    await connection.execute(
                        text("""
                SELECT object_key FROM import_upload_reservations
                WHERE expires_at <= clock_timestamp() ORDER BY expires_at, object_key
                LIMIT :limit FOR UPDATE SKIP LOCKED
            """),
                        {"limit": limit},
                    )
                )
                .scalars()
                .all()
            )
            for key in keys:
                await self.storage.delete(key)
                await connection.execute(
                    text("""
                    DELETE FROM import_upload_reservations WHERE object_key = :key
                """),
                    {"key": key},
                )
        return len(keys)
