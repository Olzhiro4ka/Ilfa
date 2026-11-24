"""Version campaign drafts and record staff actions."""

from alembic import op

revision = "a06_workspace"
down_revision = "a05_messaging"
branch_labels = None
depends_on = None


def upgrade():
    op.execute("""
        ALTER TABLE campaigns
            ADD COLUMN revision integer NOT NULL DEFAULT 1,
            ADD COLUMN updated_at timestamptz,
            ADD COLUMN updated_by text,
            ADD COLUMN created_by text,
            ADD COLUMN creation_key uuid UNIQUE
    """)
    op.execute("""
        ALTER TABLE imports ADD COLUMN creation_key uuid UNIQUE, ADD COLUMN created_by text
    """)
    op.execute("""
        CREATE TABLE staff_audit (
            id bigint GENERATED ALWAYS AS IDENTITY PRIMARY KEY,
            actor text NOT NULL,
            action text NOT NULL,
            entity_id uuid NOT NULL,
            occurred_at timestamptz NOT NULL DEFAULT clock_timestamp()
        )
    """)


def downgrade():
    op.drop_table("staff_audit")
    op.execute("ALTER TABLE imports DROP COLUMN creation_key, DROP COLUMN created_by")
    op.execute("""
        ALTER TABLE campaigns
            DROP COLUMN creation_key, DROP COLUMN created_by, DROP COLUMN updated_by,
            DROP COLUMN updated_at, DROP COLUMN revision
    """)
