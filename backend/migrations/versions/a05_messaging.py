"""Freeze campaign assignments and track demo delivery."""

from alembic import op

revision = "a05_messaging"
down_revision = "a04_analytics"
branch_labels = None
depends_on = None


def upgrade():
    op.execute("""
        CREATE TABLE messaging_consents (
            patient_id uuid PRIMARY KEY REFERENCES patients(id),
            granted boolean NOT NULL,
            updated_at timestamptz NOT NULL DEFAULT now(),
            updated_by text NOT NULL
        )
    """)
    op.execute("""
        CREATE TABLE campaigns (
            id uuid PRIMARY KEY,
            status text NOT NULL DEFAULT 'draft'
                CHECK (status IN ('draft','approved','running','completed','cancelled')),
            control_percent integer NOT NULL CHECK (control_percent BETWEEN 0 AND 99),
            window_days integer NOT NULL CHECK (window_days BETWEEN 1 AND 365),
            created_at timestamptz NOT NULL DEFAULT now(),
            snapshot_version uuid REFERENCES analytics_snapshot_versions(version),
            as_of_date date,
            template jsonb,
            approved_at timestamptz,
            approved_by text,
            started_at timestamptz,
            window_start date
        )
    """)
    op.execute("""
        CREATE TABLE campaign_audience (
            campaign_id uuid NOT NULL REFERENCES campaigns(id),
            patient_id uuid NOT NULL REFERENCES patients(id),
            assignment text NOT NULL CHECK (assignment IN ('treatment','control','excluded')),
            reason_code text NOT NULL,
            PRIMARY KEY (campaign_id, patient_id)
        )
    """)
    op.execute("""
        CREATE TABLE messages (
            id uuid PRIMARY KEY,
            campaign_id uuid NOT NULL,
            patient_id uuid NOT NULL,
            job_id uuid NOT NULL UNIQUE REFERENCES jobs(id),
            status text NOT NULL DEFAULT 'queued'
                CHECK (status IN ('queued','skipped','accepted','delivered','failed','unknown')),
            skip_reason text,
            UNIQUE (campaign_id, patient_id),
            FOREIGN KEY (campaign_id, patient_id)
                REFERENCES campaign_audience(campaign_id, patient_id)
        )
    """)
    op.execute("""
        CREATE TABLE message_provider_events (
            provider_event_id uuid PRIMARY KEY,
            message_id uuid NOT NULL REFERENCES messages(id),
            status text NOT NULL CHECK (status IN ('accepted','delivered','failed','unknown')),
            occurred_at timestamptz NOT NULL,
            received_at timestamptz NOT NULL DEFAULT clock_timestamp()
        )
    """)
    op.execute(
        "CREATE INDEX message_events_order ON message_provider_events "
        "(message_id, occurred_at, provider_event_id)"
    )
    op.execute("""
        CREATE TABLE demo_submissions (
            message_id uuid PRIMARY KEY REFERENCES messages(id),
            submitted_at timestamptz NOT NULL
        )
    """)


def downgrade():
    for table in (
        "demo_submissions",
        "message_provider_events",
        "messages",
        "campaign_audience",
        "campaigns",
        "messaging_consents",
    ):
        op.drop_table(table)
