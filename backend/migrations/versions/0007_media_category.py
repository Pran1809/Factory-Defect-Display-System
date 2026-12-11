"""CORRECT / INCORRECT category for every photo and video of a defective part.

ADDITIVE and data-preserving:
  * media_attachments already stores complaint_id, part_id and label; no column is added, changed or removed
  * new CHECK constraint ck_media_label: label is NULL, 'correct' (CORRECT) or 'defective' (INCORRECT)
  * existing rows are never updated or deleted; if any row holds another label value the upgrade stops with a clear
    message instead of changing that data

Revision ID: 0007
Revises: 0006
"""
from alembic import op
import sqlalchemy as sa

revision = '0007'
down_revision = '0006'
branch_labels = None
depends_on = None


def upgrade():
    bad = op.get_bind().execute(sa.text(
        "SELECT COUNT(*) FROM media_attachments WHERE label IS NOT NULL AND label NOT IN ('correct','defective')"
    )).scalar()
    if bad:
        raise RuntimeError(f"{bad} media row(s) have a label other than 'correct' or 'defective'. "
                           "Fix them by hand, then start the application again. Nothing was changed.")
    op.create_check_constraint('ck_media_label', 'media_attachments', "label IS NULL OR label IN ('correct','defective')")


def downgrade():
    op.drop_constraint('ck_media_label', 'media_attachments', type_='check')
