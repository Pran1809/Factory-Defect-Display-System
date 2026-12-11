"""Which store holds each photo / video file: the local upload folder or the Supabase Storage bucket.

ADDITIVE and data-preserving:
  * new column storage_backend VARCHAR(16) NOT NULL DEFAULT 'local' on media_attachments and complaint_photos
  * every existing row becomes 'local' (where its file is today); no other column is changed, no row is deleted
  * CHECK constraints: storage_backend is 'local' or 'supabase'
  * stored_filename keeps its meaning: the file's path, which is also its object path in the bucket

Revision ID: 0008
Revises: 0007
"""
from alembic import op
import sqlalchemy as sa

revision = '0008'
down_revision = '0007'
branch_labels = None
depends_on = None

TABLES = (("media_attachments", "ck_media_storage"), ("complaint_photos", "ck_photo_storage"))


def upgrade():
    for table, check in TABLES:
        op.add_column(table, sa.Column("storage_backend", sa.String(16), nullable=False, server_default="local"))
        op.create_check_constraint(check, table, "storage_backend IN ('local','supabase')")


def downgrade():
    bind = op.get_bind()
    for table, check in TABLES:
        moved = bind.execute(sa.text(f"SELECT COUNT(*) FROM {table} WHERE storage_backend <> 'local'")).scalar()
        if moved:
            raise RuntimeError(f"{moved} row(s) in {table} point to Supabase. Downgrading would lose where those "
                               "files are. Nothing was changed.")
    for table, check in TABLES:
        op.drop_constraint(check, table, type_="check")
        op.drop_column(table, "storage_backend")
