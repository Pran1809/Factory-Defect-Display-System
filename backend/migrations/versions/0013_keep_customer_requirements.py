"""Make sure complaints.customer_requirements exists (repair only, data-preserving).

Databases upgraded with the first, destructive version of 0012 lost the column. This puts it back, EMPTY (the
dropped text can only come back from a backup). On every other database the column is still there with its
values and this revision changes nothing.

Revision ID: 0013
Revises: 0012
"""
from alembic import context, op
import sqlalchemy as sa
from sqlalchemy.dialects import mysql

revision = '0013'
down_revision = '0012'
branch_labels = None
depends_on = None


def upgrade():
    if context.is_offline_mode():   # a SQL script for review: nothing to inspect, so an idempotent statement
        if op.get_context().dialect.name == "postgresql":
            op.execute("ALTER TABLE complaints ADD COLUMN IF NOT EXISTS customer_requirements TEXT")
        return
    cols = {c["name"] for c in sa.inspect(op.get_bind()).get_columns("complaints")}
    if "customer_requirements" not in cols:
        op.add_column('complaints', sa.Column('customer_requirements', sa.Text().with_variant(mysql.MEDIUMTEXT(), 'mysql'),
                                              nullable=True))


def downgrade():
    pass   # never drops the column: it may hold historical text
