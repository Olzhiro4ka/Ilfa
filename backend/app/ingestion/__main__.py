import argparse
import asyncio
import json
import sys
from pathlib import Path

from sqlalchemy.exc import SQLAlchemyError

from app.db.database import engine

from .service import ImportErrorResponse, ImportService, Upload
from .storage import MAX_FILE_BYTES, MAX_FILES_PER_REQUEST, S3Storage, StorageUnavailable


async def upload_directory(service: ImportService, directory: Path, group_size: int):
    if not 1 <= group_size <= MAX_FILES_PER_REQUEST:
        raise ImportErrorResponse(422, "invalid_file_count", "Недопустимое число файлов")
    paths = sorted(
        path for path in directory.glob("*") if path.suffix.lower() == ".xls" and path.is_file()
    )
    if not paths:
        raise ImportErrorResponse(422, "empty_directory", "В каталоге нет XLS")
    import_id = await service.create("cli")
    for start in range(0, len(paths), group_size):
        uploads = []
        for path in paths[start : start + group_size]:
            try:
                with path.open("rb") as file:
                    uploads.append(Upload(path.name, file.read(MAX_FILE_BYTES + 1)))
            except OSError:
                uploads.append(Upload(path.name, b"", read_failed=True))
        await service.upload(import_id, uploads)
    await service.finalize(import_id)
    return import_id


async def run(args):
    database = engine()
    try:
        service = ImportService(database, S3Storage())
        if args.command == "upload":
            import_id = await upload_directory(service, args.directory, args.group_size)
            return {"import_id": str(import_id)}
        return {"deleted": await service.sweep()}
    finally:
        await database.dispose()


def main():
    parser = argparse.ArgumentParser()
    commands = parser.add_subparsers(dest="command", required=True)
    upload = commands.add_parser("upload")
    upload.add_argument("directory", type=Path)
    upload.add_argument("--group-size", type=int, default=4)
    commands.add_parser("sweep")
    try:
        result = asyncio.run(run(parser.parse_args()))
    except ImportErrorResponse as error:
        print(json.dumps({"code": str(error)}), file=sys.stderr)
        return 1
    except (StorageUnavailable, OSError, KeyError, SQLAlchemyError):
        print(json.dumps({"code": "IMPORT_UNAVAILABLE"}), file=sys.stderr)
        return 1
    print(json.dumps(result))
    return 0


if __name__ == "__main__":
    sys.exit(main())
