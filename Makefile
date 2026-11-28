UV = cd backend && uv run --locked
.PHONY: check test smoke migrate serve openapi
check:
	$(UV) ruff check .
	$(UV) ruff check ../scripts/demo ../scripts/app ../infra/bootstrap/compose-smoke.py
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

.PHONY: demo demo-toggle demo-status demo-stop demo-check demo-reset
demo:
	python3 scripts/demo/local.py start
demo-toggle:
	python3 scripts/demo/local.py toggle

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

.PHONY: ml-pilots
ml-pilots:
	@cd backend && status=0; for pilot in visits replies; do \
		for action in generate train evaluate demo; do \
			uv run --locked --group ml python -m ml_pilots $$pilot $$action || { status=1; break; }; \
		done; \
	done; exit $$status

.PHONY: ml-pilots-test
ml-pilots-test:
	$(UV) --group ml python -m pytest -q ../tests/ml_pilots

.PHONY: demo-seed-invitations
demo-seed-invitations:
	python3 scripts/demo/local.py seed-invitations

.PHONY: app-start app-stop app-status app-toggle
app-start app-stop app-status app-toggle:
	sh scripts/app/local.sh $(@:app-%=%)

.PHONY: app-backup app-restore app-recover-admin
app-backup:
	sh scripts/app/local.sh backup "$(DEST)"
app-restore:
	sh scripts/app/local.sh restore "$(SOURCE)"
app-recover-admin:
	sh scripts/app/local.sh recover-admin

.PHONY: app-check
app-check:
	python3 scripts/app/smoke.py
