import asyncio
import hashlib
import os
from uuid import UUID, uuid4

from sqlalchemy import text

from app.core.audit import record_action
from app.invitations.service import refresh_patient
from app.jobs import JobType, RetryJob

from .service import finish_batch, lock_batch
from .storage import MAX_FILE_BYTES, StorageUnavailable
from .xls import InvalidCard, parse_card


class ImportWorker:
    def __init__(self, service, *, confirmed_visit_key: bool = False):
        self.service = service
        self.confirmed_visit_key = confirmed_visit_key

    async def handle(self, connection, job):
        file_id = UUID(job.payload["file_id"])
        row = (
            (
                await connection.execute(
                    text("""
            SELECT f.*, b.source_system FROM import_files f
            JOIN imports b ON b.id = f.import_id WHERE f.id = :id AND f.job_id = :job
        """),
                    {"id": file_id, "job": job.id},
                )
            )
            .mappings()
            .one()
        )
        if row["status"] != "pending":
            return {"status": row["status"]}
        try:
            content = await self.service.storage.get(row["object_key"])
        except StorageUnavailable:
            raise RetryJob from None
        batch = row["import_id"]
        if len(content) > MAX_FILE_BYTES or hashlib.sha256(content).hexdigest() != row["sha256"]:
            await lock_batch(connection, batch)
            await self.mark(connection, file_id, "rejected", "XLS_OBJECT_INTEGRITY")
            await finish_batch(connection, batch)
            return {"status": "rejected"}

        card, failure = None, None
        try:
            card = await asyncio.to_thread(parse_card, content, row["filename_number"])
        except InvalidCard as error:
            failure = error

        # Separate imports can contain identical bytes or competing updates.
        # Serialize normalization per source, after network IO and parsing.
        await connection.execute(
            text("""
            SELECT pg_advisory_xact_lock(hashtextextended(:source, 0))
        """),
            {"source": row["source_system"]},
        )
        await lock_batch(connection, batch)
        prior = (
            await connection.execute(
                text("""
            SELECT id FROM import_source_files WHERE source_system = :source AND sha256 = :sha
                AND NOT (:reprocessable AND status = 'rejected'
                         AND reason_code = 'XLS_REQUIRED_FIELD_MISSING' AND visit_id IS NULL)
        """),
                {
                    "source": row["source_system"], "sha": row["sha256"],
                    "reprocessable": card is not None and not card.services,
                },
            )
        ).scalar_one_or_none()
        if prior is not None:
            status = "duplicate"
            await self.mark(connection, file_id, status, None, prior)
        elif failure is not None and failure.code == "XLS_VISIT_NUMBER_MISMATCH":
            # A mismatch belongs to the upload, not to the contents at this hash.
            status = failure.status
            await self.mark(connection, file_id, status, failure.code)
        else:
            status, reason, visit_id = await self.normalize(connection, row, card, failure)
            source_file_id = await connection.scalar(
                text("""
                INSERT INTO import_source_files (id, source_system, sha256, visit_id, status,
                                                 reason_code)
                VALUES (:id, :source, :sha, :visit, :status, :reason)
                ON CONFLICT (source_system, sha256) DO UPDATE SET
                    visit_id = excluded.visit_id, status = excluded.status,
                    reason_code = excluded.reason_code
                RETURNING id
            """),
                {
                    "id": uuid4(),
                    "source": row["source_system"],
                    "sha": row["sha256"],
                    "visit": visit_id,
                    "status": status,
                    "reason": reason,
                },
            )
            if visit_id is not None:
                await connection.execute(
                    text("""
                    UPDATE visits SET current_source_file_id = :file WHERE id = :visit
                """),
                    {"file": source_file_id, "visit": visit_id},
                )
            await self.mark(connection, file_id, status, reason, source_file_id)
        await finish_batch(connection, batch)
        return {"status": status}

    async def normalize(self, connection, row, card, failure):
        if failure is not None:
            return failure.status, failure.code, None

        source = row["source_system"]
        prior = (
            (
                await connection.execute(
                    text("""
            SELECT v.id, v.external_visit_id, p.matching_name
            FROM visits v JOIN patients p ON p.id = v.patient_id
            WHERE v.source_system = :source AND visit_number_candidate = :number
        """),
                    {"source": source, "number": card.number},
                )
            )
            .mappings()
            .one_or_none()
        )
        if prior is not None:
            if not self.confirmed_visit_key:
                return "needs_review", "XLS_UNCONFIRMED_VISIT_KEY", None
            if prior["matching_name"] != card.patient_key:
                return "needs_review", "XLS_PATIENT_KEY_CONFLICT", None

        patient = (
            (
                await connection.execute(
                    text("""
            SELECT id, sex_source FROM patients WHERE source_system = :source AND matching_name = :key
        """),
                    {"source": source, "key": card.patient_key},
                )
            )
            .mappings()
            .one_or_none()
        )
        if patient and patient["sex_source"] and card.sex:
            if patient["sex_source"].casefold() != card.sex.casefold():
                return "needs_review", "XLS_PATIENT_KEY_CONFLICT", None
        patient_id = await connection.scalar(
            text("""
            INSERT INTO patients
                (id, source_system, matching_name, surname, given_name, sex_source)
            VALUES (:id, :source, :key, :surname, :given_name, :sex)
            ON CONFLICT (source_system, matching_name) DO UPDATE
            SET sex_source = coalesce(patients.sex_source, excluded.sex_source)
            RETURNING id
        """),
            {
                "id": patient["id"] if patient else uuid4(),
                "source": source,
                "key": card.patient_key,
                "surname": card.surname,
                "given_name": card.given_name,
                "sex": card.sex,
            },
        )

        visit_id = prior["id"] if prior else uuid4()
        await connection.execute(
            text("""
            INSERT INTO visits
                (id, patient_id, source_system, visit_number_candidate, external_visit_id,
                 visit_date, warehouse, counterparty, author, comment, revenue)
            VALUES (:id, :patient, :source, :number, :external_id,
                    :date, :warehouse, :counterparty, :author, :comment, :revenue)
            ON CONFLICT (id) DO UPDATE
            SET external_visit_id = excluded.external_visit_id, visit_date = excluded.visit_date,
                warehouse = excluded.warehouse, counterparty = excluded.counterparty,
                author = excluded.author, comment = excluded.comment, revenue = excluded.revenue
        """),
            {
                "id": visit_id,
                "patient": patient_id,
                "source": source,
                "number": card.number,
                "external_id": card.number if self.confirmed_visit_key else None,
                "date": card.visit_date,
                "warehouse": card.warehouse,
                "counterparty": card.counterparty,
                "author": card.author,
                "comment": card.comment,
                "revenue": card.revenue,
            },
        )
        await connection.execute(
            text("DELETE FROM visit_services WHERE visit_id = :id"), {"id": visit_id}
        )
        if card.services:
            await self.save_services(connection, visit_id, card)
        await refresh_patient(connection, patient_id)
        return "imported", None, visit_id

    @staticmethod
    async def save_services(connection, visit_id, card):
        await connection.execute(
            text("""
            INSERT INTO visit_services
                (visit_id, line_number, name, doctor, quantity, unit_price, amount)
            VALUES (:visit, :line, :name, :doctor, :quantity, :unit_price, :amount)
        """),
            [
                {"visit": visit_id, "line": index, **vars(line)}
                for index, line in enumerate(card.services, 1)
            ],
        )

    @staticmethod
    async def mark(connection, file_id, status, reason, source_file_id=None):
        await connection.execute(
            text("""
            UPDATE import_files SET status = :status, reason_code = :reason, source_file_id = :source
            WHERE id = :id
        """),
            {"id": file_id, "status": status, "reason": reason, "source": source_file_id},
        )

    async def reconcile(self):
        """Observe A02 terminal failures and refresh outcomes."""
        async with self.service.engine.begin() as connection:
            batches = (
                (
                    await connection.execute(
                        text("""
                SELECT b.id FROM imports b WHERE b.status IN ('queued', 'processing')
                AND EXISTS (
                    SELECT 1 FROM import_files f JOIN jobs j ON j.id = f.job_id
                    WHERE f.import_id = b.id AND f.status = 'pending' AND j.status = 'failed'
                )
                ORDER BY b.created_at, b.id LIMIT 100 FOR UPDATE SKIP LOCKED
            """)
                    )
                )
                .scalars()
                .all()
            )
            for batch in batches:
                await connection.execute(
                    text("""
                    UPDATE import_files f SET status = 'rejected', reason_code = 'XLS_JOB_FAILED'
                    FROM jobs j WHERE f.job_id = j.id AND j.status = 'failed'
                    AND f.import_id = :id AND f.status = 'pending'
                """),
                    {"id": batch},
                )
                await finish_batch(connection, batch)
            transitions = await connection.execute(
                text("""
                UPDATE imports b SET
                    analytics_state = CASE j.status WHEN 'succeeded' THEN 'ready'
                        WHEN 'failed' THEN 'failed' WHEN 'running' THEN 'refreshing'
                        ELSE 'pending' END,
                    status = CASE j.status WHEN 'failed' THEN 'failed' WHEN 'succeeded' THEN
                        CASE WHEN EXISTS (
                            SELECT 1 FROM import_files f WHERE f.import_id = b.id
                            AND f.status IN ('rejected', 'needs_review')
                        ) THEN 'completed_with_errors' ELSE 'completed' END
                        ELSE b.status END
                FROM jobs j WHERE j.id = b.analytics_job_id AND b.status = 'data_saved'
                RETURNING b.id, b.analytics_state
            """)
            )
            for batch, state in transitions:
                if state in ("ready", "failed"):
                    await record_action(
                        connection, "system", "analytics.complete", batch,
                        result="success" if state == "ready" else "failed",
                    )


def import_handlers(service):
    worker = ImportWorker(service, confirmed_visit_key=os.getenv("ILFA_CONFIRMED_VISIT_KEY") == "1")
    return worker, {JobType.IMPORT_FILE: worker.handle}
