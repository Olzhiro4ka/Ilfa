import argparse
import json
from pathlib import Path

from app.main import app


def main():
    parser = argparse.ArgumentParser()
    parser.add_argument("--check", action="store_true")
    args = parser.parse_args()
    target = Path(__file__).resolve().parents[3] / "docs/contracts/openapi.json"
    schema = json.dumps(app.openapi(), ensure_ascii=False, indent=2, sort_keys=True) + "\n"
    if args.check:
        if target.read_text() != schema:
            raise SystemExit("Обновите контракт командой make openapi")
    else:
        target.write_text(schema)


if __name__ == "__main__":
    main()
