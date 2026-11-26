"""Review invitations independently from campaigns."""

from alembic import op

revision = "a10_invitations"
down_revision = "a06_workspace"
branch_labels = None
depends_on = None


def upgrade():
    op.execute("""
        CREATE TABLE invitation_demo_plans (
            patient_id uuid NOT NULL REFERENCES patients(id),
            kind text NOT NULL CHECK (kind IN ('control','maintenance','exam','hygiene')),
            due_date date NOT NULL,
            active boolean NOT NULL DEFAULT true,
            PRIMARY KEY (patient_id, kind)
        )
    """)
    op.execute("""
        CREATE TABLE invitation_demo_booking_coverage (
            patient_id uuid PRIMARY KEY REFERENCES patients(id)
        )
    """)
    op.execute("""
        CREATE TABLE invitation_demo_bookings (
            id uuid PRIMARY KEY,
            patient_id uuid NOT NULL REFERENCES patients(id),
            kind text NOT NULL CHECK (kind IN ('control','maintenance','exam','hygiene','general')),
            booking_date date NOT NULL,
            confirmed boolean NOT NULL DEFAULT true
        )
    """)
    op.execute("""
        CREATE INDEX invitation_demo_bookings_patient
        ON invitation_demo_bookings (patient_id, booking_date)
    """)
    op.execute("""
        CREATE TABLE invitation_calendar (
            singleton boolean PRIMARY KEY DEFAULT true CHECK (singleton),
            review_date date NOT NULL
        )
    """)
    op.execute("""
        CREATE TABLE invitation_reviews (
            id uuid PRIMARY KEY,
            patient_id uuid NOT NULL REFERENCES patients(id),
            status text NOT NULL CHECK (status IN ('pending','queued','stopped')),
            revision integer NOT NULL DEFAULT 1 CHECK (revision > 0),
            draft jsonb NOT NULL,
            fingerprint text NOT NULL,
            updated_at timestamptz NOT NULL DEFAULT clock_timestamp(),
            approved_by text,
            stop_reason text,
            UNIQUE (id, patient_id)
        )
    """)
    op.execute("""
        CREATE UNIQUE INDEX invitation_reviews_one_pending
        ON invitation_reviews (patient_id) WHERE status = 'pending'
    """)
    op.execute("CREATE INDEX invitation_reviews_patient ON invitation_reviews (patient_id)")
    op.execute("""
        CREATE TABLE invitation_review_history (
            id bigint GENERATED ALWAYS AS IDENTITY PRIMARY KEY,
            invitation_id uuid NOT NULL REFERENCES invitation_reviews(id),
            status text NOT NULL CHECK (status IN ('pending','queued','stopped')),
            reason text,
            occurred_at timestamptz NOT NULL DEFAULT clock_timestamp()
        )
    """)
    op.execute("CREATE INDEX invitation_history_invitation ON invitation_review_history (invitation_id)")
    op.execute("""
        ALTER TABLE messages ALTER COLUMN campaign_id DROP NOT NULL,
            ADD COLUMN invitation_id uuid UNIQUE,
            ADD CONSTRAINT messages_one_origin CHECK (num_nonnulls(campaign_id, invitation_id) = 1),
            ADD CONSTRAINT messages_invitation_patient FOREIGN KEY (invitation_id, patient_id)
                REFERENCES invitation_reviews (id, patient_id)
    """)
    op.execute("CREATE INDEX messages_patient ON messages (patient_id)")


def downgrade():
    op.execute("""
        DELETE FROM demo_submissions USING messages
        WHERE message_id = messages.id AND invitation_id IS NOT NULL
    """)
    op.execute("""
        DELETE FROM message_provider_events USING messages
        WHERE message_id = messages.id AND invitation_id IS NOT NULL
    """)
    op.execute("""
        WITH removed AS (DELETE FROM messages WHERE invitation_id IS NOT NULL RETURNING job_id)
        DELETE FROM jobs USING removed WHERE jobs.id = removed.job_id
    """)
    op.execute("DROP INDEX messages_patient")
    op.execute("""
        ALTER TABLE messages DROP CONSTRAINT messages_invitation_patient, DROP CONSTRAINT messages_one_origin,
            DROP COLUMN invitation_id, ALTER COLUMN campaign_id SET NOT NULL
    """)
    op.drop_table("invitation_review_history")
    op.drop_table("invitation_reviews")
    op.drop_table("invitation_calendar")
    op.drop_table("invitation_demo_bookings")
    op.drop_table("invitation_demo_booking_coverage")
    op.drop_table("invitation_demo_plans")
