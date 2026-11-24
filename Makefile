UV = cd backend && uv run --locked
.PHONY: check test smoke migrate serve openapi
check:
	$(UV) ruff check .
	$(UV) ruff check ../scripts/demo ../infra/bootstrap/compose-smoke.py
	$(UV) python -m app.core.openapi --check
	$(UV) python -c 'from app.db.database import migration_head; assert migration_head()'
test:
	$(UV) pytest -q
smoke:
	python3 scripts/demo/local.py check
migrate:
	$(UV) alembic upgrade head
serve:
	$(UV) uvicorn app.main:app --host 127.0.0.1 --no-access-log
openapi:
	$(UV) python -m app.core.openapi

.PHONY: demo demo-status demo-stop demo-check demo-reset
demo:
	python3 scripts/demo/local.py start
demo-status:
	python3 scripts/demo/local.py status
demo-stop:
	python3 scripts/demo/local.py stop
demo-check: smoke
demo-reset:
	python3 scripts/demo/local.py reset

.PHONY: demo-seed
demo-seed:
	python3 scripts/demo/local.py seed
