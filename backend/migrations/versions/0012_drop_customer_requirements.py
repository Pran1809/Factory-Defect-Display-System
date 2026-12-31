"""Customer requirements: hidden from the app, KEPT in the database (owner's decision, 21/12/2026; made
non-destructive 21/12/2026).

This revision originally dropped complaints.customer_requirements and the text stored in it. It now changes
NOTHING: the column and every stored value stay. The app no longer shows or edits the field (models.py keeps it
only so translation fingerprints of old complaints stay valid). The revision id is kept so databases that are
already at 0012 and databases that are not follow the same chain; 0013 puts the column back (empty) on any
database where the earlier, destructive version of this revision already ran.

Revision ID: 0012
Revises: 0011
"""

revision = '0012'
down_revision = '0011'
branch_labels = None
depends_on = None


def upgrade():
    pass   # non-destructive: the column and its values are kept


def downgrade():
    pass
