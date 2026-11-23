"""Add the analytics publication pointer and confirmed service dictionary."""

from alembic import op

revision = "a04_analytics"
down_revision = "a03_ingestion"
branch_labels = None
depends_on = None


def upgrade():
    op.execute("CREATE TABLE analytics_snapshot_versions (version uuid PRIMARY KEY)")
    op.execute("""
        CREATE TABLE analytics_snapshot (
            singleton boolean PRIMARY KEY DEFAULT true CHECK (singleton),
            version uuid NOT NULL REFERENCES analytics_snapshot_versions(version),
            as_of_date date NOT NULL,
            source_captured_at timestamptz NOT NULL,
            published_at timestamptz NOT NULL
        )
    """)
    op.execute("""
        CREATE TABLE analytics_daily (
            as_of_date date PRIMARY KEY,
            job_id uuid NOT NULL REFERENCES jobs(id)
        )
    """)
    op.execute("""
        CREATE TABLE analytics_service_stages (
            start_service text NOT NULL,
            end_service text NOT NULL CHECK (start_service <> end_service),
            PRIMARY KEY (start_service, end_service)
        )
    """)


def downgrade():
    op.execute("""
        DO $$
        DECLARE version_schema text;
        BEGIN
            FOR version_schema IN
                SELECT 'ilfa_snapshot_' || replace(version::text, '-', '')
                FROM analytics_snapshot_versions
            LOOP
                EXECUTE format('DROP SCHEMA %I CASCADE', version_schema);
            END LOOP;
        END $$
    """)
    op.drop_table("analytics_service_stages")
    op.drop_table("analytics_daily")
    op.drop_table("analytics_snapshot")
    op.drop_table("analytics_snapshot_versions")
