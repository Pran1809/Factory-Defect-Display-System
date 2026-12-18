"""Weekly TAFE sync: one multi-defect complaint per part number, repeats cumulated, TAFE complaints expire.

ADDITIVE and data-preserving (only new, nullable columns; no existing value is changed):
  * complaints.group_key      part number the sync groups this complaint under (NULL: manual / older TAFE complaint)
  * complaints.expires_at     when a published TAFE complaint leaves the TV (NULL: never / not published yet)
  * defective_parts.tafe_values   JSON: what TAFE said for this defect (one issue of a grouped complaint)
  * defective_parts.occurrences   how many TAFE notifications reported this issue
  * tafe_notifications.part_id    the defect (issue) a notification was counted in
Complaints made before this version keep working as before (one notification each) and are never regrouped.

Revision ID: 0011
Revises: 0010
"""
from alembic import op
import sqlalchemy as sa
from sqlalchemy.dialects import mysql

revision = '0011'
down_revision = '0010'
branch_labels = None
depends_on = None

LONGTEXT = sa.Text().with_variant(mysql.MEDIUMTEXT(), 'mysql')


def upgrade():
    op.add_column('complaints', sa.Column('group_key', sa.String(100), nullable=True))
    op.add_column('complaints', sa.Column('expires_at', sa.DateTime(), nullable=True))
    op.create_index('ix_complaints_group_key', 'complaints', ['group_key'])
    op.add_column('defective_parts', sa.Column('tafe_values', LONGTEXT, nullable=True))
    op.add_column('defective_parts', sa.Column('occurrences', sa.Integer(), nullable=True))
    op.add_column('tafe_notifications', sa.Column('part_id', sa.Integer(), nullable=True))
    op.create_foreign_key('fk_tafe_notif_part', 'tafe_notifications', 'defective_parts', ['part_id'], ['id'],
                          ondelete='SET NULL')
    op.create_index('ix_tafe_notif_complaint', 'tafe_notifications', ['complaint_id'])


def downgrade():
    op.drop_index('ix_tafe_notif_complaint', table_name='tafe_notifications')
    op.drop_constraint('fk_tafe_notif_part', 'tafe_notifications', type_='foreignkey')
    op.drop_column('tafe_notifications', 'part_id')
    op.drop_column('defective_parts', 'occurrences')
    op.drop_column('defective_parts', 'tafe_values')
    op.drop_index('ix_complaints_group_key', table_name='complaints')
    op.drop_column('complaints', 'expires_at')
    op.drop_column('complaints', 'group_key')
