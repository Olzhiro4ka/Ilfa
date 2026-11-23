"""Add the import ledger and normalized visits."""

import sqlalchemy as sa
from alembic import op

revision = "a03_ingestion"
down_revision = "a02_jobs"
branch_labels = None
depends_on = None


def upgrade():
    statements = (
        """CREATE TABLE imports (
            id uuid PRIMARY KEY,
            origin text NOT NULL CHECK (origin IN ('api', 'cli')),
            source_system text NOT NULL,
            status text NOT NULL DEFAULT 'uploading' CHECK (status IN
                ('uploading','queued','processing','data_saved','completed',
                 'completed_with_errors','failed')),
            analytics_state text NOT NULL DEFAULT 'pending' CHECK (analytics_state IN
                ('pending','refreshing','ready','failed')),
            analytics_job_id uuid REFERENCES jobs(id),
            created_at timestamptz NOT NULL DEFAULT now()
        )""",
        """CREATE TABLE import_upload_reservations (
            object_key text PRIMARY KEY,
            expires_at timestamptz NOT NULL DEFAULT now() + interval '1 day'
        )""",
        """CREATE TABLE patients (
            id uuid PRIMARY KEY,
            source_system text NOT NULL,
            matching_name text NOT NULL,
            surname text NOT NULL,
            given_name text NOT NULL,
            sex_source text,
            phone text,
            UNIQUE (source_system, matching_name)
        )""",
        """CREATE TABLE visits (
            id uuid PRIMARY KEY,
            patient_id uuid NOT NULL REFERENCES patients(id),
            source_system text NOT NULL,
            visit_number_candidate text NOT NULL,
            external_visit_id text,
            visit_date date NOT NULL,
            warehouse text,
            counterparty text,
            author text,
            comment text,
            revenue numeric(24,2) NOT NULL CHECK (revenue >= 0),
            UNIQUE (source_system, visit_number_candidate),
            UNIQUE (source_system, external_visit_id)
        )""",
        "CREATE INDEX visits_patient_date_idx ON visits (patient_id, visit_date)",
        """CREATE TABLE import_source_files (
            id uuid PRIMARY KEY,
            source_system text NOT NULL,
            sha256 text NOT NULL,
            visit_id uuid REFERENCES visits(id),
            status text NOT NULL CHECK (status IN ('imported','rejected','needs_review')),
            reason_code text,
            UNIQUE (source_system, sha256)
        )""",
        """CREATE TABLE import_files (
            id uuid PRIMARY KEY,
            import_id uuid NOT NULL REFERENCES imports(id),
            job_id uuid UNIQUE REFERENCES jobs(id),
            source_file_id uuid REFERENCES import_source_files(id),
            object_key text UNIQUE,
            sha256 text,
            filename_number text,
            status text NOT NULL DEFAULT 'pending' CHECK (status IN
                ('pending','imported','duplicate','rejected','needs_review')),
            reason_code text,
            created_at timestamptz NOT NULL DEFAULT now()
        )""",
        "CREATE INDEX import_files_batch_idx ON import_files (import_id, created_at, id)",
        "CREATE INDEX import_files_source_idx ON import_files (source_file_id)",
        "CREATE INDEX imports_created_idx ON imports (created_at, id)",
        """ALTER TABLE visits ADD COLUMN current_source_file_id uuid
            REFERENCES import_source_files(id)""",
        """CREATE TABLE visit_services (
            visit_id uuid NOT NULL REFERENCES visits(id),
            line_number integer NOT NULL,
            name text NOT NULL,
            doctor text NOT NULL,
            quantity numeric NOT NULL CHECK (quantity > 0),
            unit_price numeric(16,2) NOT NULL CHECK (unit_price >= 0),
            amount numeric(16,2) NOT NULL CHECK (amount >= 0),
            PRIMARY KEY (visit_id, line_number)
        )""",
    )
    for statement in statements:
        op.execute(sa.text(statement))


def downgrade():
    op.drop_table("visit_services")
    op.drop_column("visits", "current_source_file_id")
    for table in (
        "import_files",
        "import_source_files",
        "visits",
        "patients",
        "import_upload_reservations",
        "imports",
    ):
        op.drop_table(table)
