"""Add persistent staff accounts and sessions."""

from alembic import op

revision = "a11_staff"
down_revision = "a10_invitations"
branch_labels = None
depends_on = None


def upgrade():
    op.execute("""
        CREATE TABLE clinical_active_model (
            singleton boolean PRIMARY KEY DEFAULT true CHECK (singleton),
            version uuid NOT NULL,
            activated_at timestamptz NOT NULL DEFAULT clock_timestamp()
        )
    """)
    for table in ('invitation_reviews', 'invitation_review_history'):
        op.execute(f"""
            ALTER TABLE {table} DROP CONSTRAINT {table}_status_check,
            ADD CHECK (status IN ('pending','queued','stopped','approved'))
        """)

    op.execute("""
        CREATE TABLE staff_accounts (
            id uuid PRIMARY KEY,
            login text NOT NULL UNIQUE,
            password_hash text NOT NULL,
            role text NOT NULL CHECK (role IN ('admin', 'operator', 'viewer')),
            blocked boolean NOT NULL DEFAULT false,
            temporary boolean NOT NULL DEFAULT true,
            temporary_used boolean NOT NULL DEFAULT false
        )
    """)
    op.execute("""
        CREATE TABLE staff_sessions (
            token_hash text PRIMARY KEY,
            employee_id uuid NOT NULL REFERENCES staff_accounts(id) ON DELETE CASCADE,
            expires_at timestamptz NOT NULL
        )
    """)
    op.execute("CREATE INDEX staff_sessions_employee ON staff_sessions (employee_id)")
    op.execute("""
        CREATE TABLE staff_login_attempts (
            login_hash text NOT NULL,
            attempted_at timestamptz NOT NULL DEFAULT clock_timestamp()
        )
    """)
    op.execute("""
        CREATE INDEX staff_login_attempts_login ON staff_login_attempts (login_hash, attempted_at)
    """)
    op.execute("CREATE INDEX staff_login_attempts_time ON staff_login_attempts (attempted_at)")
    op.execute("""
        ALTER TABLE staff_audit
            ADD COLUMN request_id uuid,
            ADD COLUMN result text NOT NULL DEFAULT 'success',
            ADD COLUMN details jsonb NOT NULL DEFAULT '{}'
    """)


def downgrade():
    op.drop_table("clinical_active_model")
    for table in ('invitation_reviews', 'invitation_review_history'):
        op.execute(f"UPDATE {table} SET status = 'stopped' WHERE status = 'approved'")
        op.execute(f"""
            ALTER TABLE {table} DROP CONSTRAINT {table}_status_check,
            ADD CHECK (status IN ('pending','queued','stopped'))
        """)

    op.execute("ALTER TABLE staff_audit DROP COLUMN request_id, DROP COLUMN result, DROP COLUMN details")
    op.drop_table("staff_login_attempts")
    op.drop_table("staff_sessions")
    op.drop_table("staff_accounts")
