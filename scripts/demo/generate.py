"""Generate synthetic campaign visits using A01's BIFF8 writer (no private XLS)."""

import runpy
import sys
from datetime import datetime, timedelta
from pathlib import Path
from zoneinfo import ZoneInfo

writer = runpy.run_path(str(Path(__file__).resolve().parents[2] / "tests/fixtures/synthetic/generate.py"))
writer["create"].__globals__["ROOT"] = Path(sys.argv[1])
output = Path(sys.argv[1])
output.mkdir(parents=True, exist_ok=True)
today = datetime.now(ZoneInfo("Europe/Moscow")).date()
for index in range(24):
    writer["create"](
        f"patient-{index}.xls",
        910000 + index,
        (today - timedelta(days=365)).strftime("%d.%m.%Y"),
        [("Осмотр", "Демо врач", 1, 1200, 1200)],
        surname=f"Тестовый{index}",
    )
writer["create"](
    "return.xls", 920000, today.strftime("%d.%m.%Y"), []
)
writer["create"](
    "contact.xls", 920001, (today - timedelta(days=181)).strftime("%d.%m.%Y"),
    [("Осмотр", "Демо врач", 1, 1200, 1200)], surname="Контактный",
)
print(f"Synthetic data: 24 old first visits, return visit {today}; snapshot uses current date.")
