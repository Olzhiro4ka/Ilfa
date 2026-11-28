FROM ghcr.io/astral-sh/uv:0.10.0 AS uv
FROM python:3.12-slim-bookworm AS backend
COPY --from=uv /uv /usr/local/bin/uv
WORKDIR /srv/ilfa/backend
COPY --from=backend_src pyproject.toml uv.lock ./
RUN uv sync --locked --no-dev --group analytics --group ml && \
    uv pip install --python .venv/bin/python prometheus-client==0.23.1
COPY --from=backend_src app/messaging/blocks.py app/messaging/templates.py ./app/messaging/
COPY --from=backend_src ml_pilots/invitations.py ./ml_pilots/invitations.py
ARG ILFA_BUILD_DEMO_RANKER=1
RUN if [ "$ILFA_BUILD_DEMO_RANKER" = 1 ]; then mkdir -p /srv/ilfa/.ml-pilots/invitations && \
    OPENBLAS_NUM_THREADS=1 OMP_NUM_THREADS=1 .venv/bin/python -m ml_pilots.invitations \
      /srv/ilfa/.ml-pilots/invitations/model.json; fi
COPY --from=backend_src app ./app
COPY --from=backend_src migrations ./migrations
COPY --from=backend_src alembic.ini ./
COPY --from=analytics_src dbt/dbt_project.yml dbt/profiles.yml /srv/ilfa/analytics/dbt/
COPY --from=analytics_src dbt/models /srv/ilfa/analytics/dbt/models
COPY --from=analytics_src dbt/tests /srv/ilfa/analytics/dbt/tests
COPY --from=monitoring_src telemetry.py ./
COPY backend-entrypoint.sh /usr/local/bin/ilfa
ENV PATH="/srv/ilfa/backend/.venv/bin:$PATH" PYTHONDONTWRITEBYTECODE=1 PYTHONUNBUFFERED=1
USER 10001:10001
ENTRYPOINT ["ilfa"]
CMD ["api"]

FROM node:24-bookworm-slim AS web-build
WORKDIR /web
COPY --from=frontend_src package.json package-lock.json ./
RUN npm ci
COPY --from=frontend_src index.html vite.config.ts tsconfig.json ./
COPY --from=frontend_src src ./src
COPY --from=frontend_src public ./public
RUN npm run build

FROM nginx:1.28-alpine AS frontend
COPY --from=web-build /web/dist /usr/share/nginx/html
COPY frontend.conf.template /etc/nginx/templates/default.conf.template
COPY 15-ilfa-auth.sh /docker-entrypoint.d/15-ilfa-auth.envsh
