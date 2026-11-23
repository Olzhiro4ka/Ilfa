UV = cd backend && uv run --locked
.PHONY: check test smoke migrate serve openapi
check:
	$(UV) ruff check .
	$(UV) python -m app.core.openapi --check
	$(UV) python -c 'from app.db.database import migration_head; assert migration_head()'
test:
	$(UV) pytest -q
smoke:
	$(UV) python -c 'from fastapi.testclient import TestClient; from app.main import app; assert TestClient(app).get("/health/live").json() == {"status": "ok"}'
migrate:
	$(UV) alembic upgrade head
serve:
	$(UV) uvicorn app.main:app --host 127.0.0.1 --no-access-log
openapi:
	$(UV) python -m app.core.openapi
