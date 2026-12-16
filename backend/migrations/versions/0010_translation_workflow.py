"""Translation workflow: an admin-chosen translation mode and a record of failed AI translations.

ADDITIVE and data-preserving:
  * new table app_settings (key/value; holds 'translation_mode', default when absent: automatic generation with
    manual approval)
  * defective_parts.translation_errors (nullable JSON text: the last failed Hindi / Tamil attempt per language)
No existing row is changed.

Revision ID: 0010
Revises: 0009
"""
from alembic import op
import sqlalchemy as sa

revision = '0010'
down_revision = '0009'
branch_labels = None
depends_on = None

TABLE_ARGS = dict(mysql_charset='utf8mb4', mysql_collate='utf8mb4_unicode_ci', mysql_engine='InnoDB')


def upgrade():
    op.create_table(
        'app_settings',
        sa.Column('key', sa.String(64), primary_key=True),
        sa.Column('value', sa.Text(), nullable=True),
        sa.Column('updated_by_id', sa.Integer(), sa.ForeignKey('administrators.id', ondelete='SET NULL'), nullable=True),
        sa.Column('updated_at', sa.DateTime(), server_default=sa.text('now()'), nullable=False),
        **TABLE_ARGS)
    op.add_column('defective_parts', sa.Column('translation_errors', sa.Text(), nullable=True))


def downgrade():
    op.drop_column('defective_parts', 'translation_errors')
    op.drop_table('app_settings')
