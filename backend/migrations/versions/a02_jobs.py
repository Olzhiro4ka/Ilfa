"""Add the durable job queue and its transactional outbox."""

import sqlalchemy as sa
from alembic import op
from sqlalchemy.dialects.postgresql import JSONB

revision = "a02_jobs"
down_revision = "a00_baseline"
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.create_table(
        "jobs",
        sa.Column("id", sa.Uuid(), primary_key=True),
        sa.Column("type", sa.Text(), nullable=False),
        sa.Column("payload", JSONB(), nullable=False),
        sa.Column("status", sa.Text(), nullable=False, server_default="pending"),
        sa.Column("attempts", sa.Integer(), nullable=False, server_default="0"),
        sa.Column("max_attempts", sa.Integer(), nullable=False),
        sa.Column(
            "created_at", sa.DateTime(timezone=True), nullable=False, server_default=sa.func.now()
        ),
        sa.Column(
            "next_run_at", sa.DateTime(timezone=True), nullable=False, server_default=sa.func.now()
        ),
        sa.Column("lease_until", sa.DateTime(timezone=True)),
        sa.Column("lease_token", sa.Uuid()),
        sa.Column("last_error", sa.Text()),
        sa.Column("result", JSONB()),
        sa.Column("unhandled_errors", sa.Integer(), nullable=False, server_default="0"),
        sa.CheckConstraint("type IN ('import.file', 'analytics.refresh', 'message.send')"),
        sa.CheckConstraint("status IN ('pending', 'running', 'succeeded', 'failed')"),
        sa.CheckConstraint("attempts BETWEEN 0 AND max_attempts AND max_attempts > 0"),
        sa.CheckConstraint(
            "(status = 'running' AND lease_token IS NOT NULL AND lease_until IS NOT NULL)"
            " OR (status <> 'running' AND lease_token IS NULL AND lease_until IS NULL)"
        ),
    )
    op.create_index(
        "jobs_pending_idx",
        "jobs",
        ["next_run_at", "id"],
        postgresql_where=sa.text("status = 'pending'"),
    )
    op.create_index(
        "jobs_running_idx",
        "jobs",
        ["lease_until", "id"],
        postgresql_where=sa.text("status = 'running'"),
    )
    op.create_table(
        "job_outbox",
        sa.Column(
            "job_id", sa.Uuid(), sa.ForeignKey("jobs.id", ondelete="CASCADE"), primary_key=True
        ),
        sa.Column("type", sa.Text(), nullable=False),
        sa.Column("available_at", sa.DateTime(timezone=True), nullable=False),
        sa.Column("published_at", sa.DateTime(timezone=True)),
    )
    op.create_index(
        "job_outbox_ready_idx",
        "job_outbox",
        ["available_at", "job_id"],
        postgresql_where=sa.text("published_at IS NULL"),
    )


def downgrade() -> None:
    op.drop_table("job_outbox")
    op.drop_table("jobs")
