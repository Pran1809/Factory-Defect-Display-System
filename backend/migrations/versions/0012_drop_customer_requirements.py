"""Remove "Customer requirements" from complaints (owner's decision, 21/12/2026).

DESTRUCTIVE: drops the column complaints.customer_requirements and the text stored in it. Take a backup first
on any database whose requirements text should be kept (see PRODUCTION-UPGRADE-0011-to-0012.sql).

Translations are not affected for complaints that had no requirements (their fingerprint keeps an empty value in
the requirements' place). A translation that also translated requirements text now shows "the English changed"
and is written again from the defect description alone.

Revision ID: 0012
Revises: 0011
"""
from alembic import op
import sqlalchemy as sa
from sqlalchemy.dialects import mysql

revision = '0012'
down_revision = '0011'
branch_labels = None
depends_on = None


def upgrade():
    op.drop_column('complaints', 'customer_requirements')


def downgrade():
    # The column comes back empty: the removed text cannot be restored from here (only from a backup).
    op.add_column('complaints', sa.Column('customer_requirements', sa.Text().with_variant(mysql.MEDIUMTEXT(), 'mysql'),
                                          nullable=True))
