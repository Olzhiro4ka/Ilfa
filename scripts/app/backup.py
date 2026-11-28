"""Create and verify offline Ilfa application backups."""

import argparse
import hashlib
import json
import sys
import tarfile
from pathlib import Path

FILES = ("postgres.dump", "s3.tar", "models.tar")


def sha256(path):
    with path.open("rb") as source:
        return hashlib.file_digest(source, "sha256").hexdigest()


def verify_archive(path):
    with tarfile.open(path) as archive:
        for entry in archive:
            name = Path(entry.name)
            if name.is_absolute() or ".." in name.parts or not (entry.isdir() or entry.isfile()):
                raise ValueError(f"Unsafe archive entry in {path.name}")


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("action", choices=("manifest", "verify"))
    parser.add_argument("directory", type=Path)
    args = parser.parse_args()
    checksums = {name: sha256(args.directory / name) for name in FILES}
    path = args.directory / "manifest.json"
    manifest = {"format": 1, "sha256": checksums}
    if args.action == "manifest":
        with path.open("x") as output:
            json.dump(manifest, output, indent=2)
    elif json.loads(path.read_text()) != manifest:
        sys.exit("Контрольные суммы копии не совпадают")
    for name in ("s3.tar", "models.tar"):
        verify_archive(args.directory / name)


if __name__ == "__main__":
    main()
