"""Optional "Part Number" (part_no), separate from Product ID (part_number).

Adds one nullable column. Existing rows are untouched and keep part_no = NULL.

Revision ID: 0005
Revises: 0004
"""
from alembic import op
import sqlalchemy as sa

revision = '0005'
down_revision = '0004'
branch_labels = None
depends_on = None


def upgrade():
    op.add_column('complaints', sa.Column('part_no', sa.String(length=100), nullable=True))


def downgrade():
    op.drop_column('complaints', 'part_no')
