"""Complaint types, Plant, defective parts and media attachments.

ADDITIVE and data-preserving:
  * new tables defective_parts and media_attachments
  * new complaints.complaint_type (default 'single') and complaints.plant
  * part_name, part_number (Product ID) and original_complaint become nullable so NEW complaints do not need them;
    every existing value is kept exactly as it was
  * tamil_translations / hindi_translations get a nullable part_id
  * backfill: every existing complaint gets exactly one defective part that carries its Part Number (part_no),
    defect category, rejected quantity and complaint text; its translations are linked to that part and its
    photographs are registered as media of that part (same files, nothing is moved, copied or deleted)
  * complaint_photos is left untouched as a historical record

Approved translations stay valid: the translation hash is built from the same values in the same order.

Revision ID: 0006
Revises: 0005
"""
from alembic import op
import sqlalchemy as sa
from sqlalchemy.dialects import mysql

revision = '0006'
down_revision = '0005'
branch_labels = None
depends_on = None

LONGTEXT = sa.Text().with_variant(mysql.MEDIUMTEXT(), 'mysql')
TABLE_ARGS = dict(mysql_charset='utf8mb4', mysql_collate='utf8mb4_unicode_ci', mysql_engine='InnoDB')


def upgrade():
    op.create_table(
        'defective_parts',
        sa.Column('id', sa.Integer(), nullable=False),
        sa.Column('complaint_id', sa.Integer(), nullable=False),
        sa.Column('sort_order', sa.Integer(), nullable=False, server_default='0'),
        sa.Column('part_number', sa.String(length=100), nullable=True),
        sa.Column('defect_category', sa.String(length=120), nullable=True),
        sa.Column('description', LONGTEXT, nullable=False),
        sa.Column('quantity_rejected', sa.Integer(), nullable=True),
        sa.Column('created_at', sa.DateTime(), server_default=sa.text('now()'), nullable=False),
        sa.Column('updated_at', sa.DateTime(), server_default=sa.text('now()'), nullable=False),
        sa.CheckConstraint('quantity_rejected IS NULL OR quantity_rejected >= 0', name='ck_part_qty'),
        sa.ForeignKeyConstraint(['complaint_id'], ['complaints.id'], ondelete='CASCADE'),
        sa.PrimaryKeyConstraint('id'),
        **TABLE_ARGS,
    )
    op.create_index('ix_parts_complaint', 'defective_parts', ['complaint_id', 'sort_order'])

    op.create_table(
        'media_attachments',
        sa.Column('id', sa.Integer(), nullable=False),
        sa.Column('complaint_id', sa.Integer(), nullable=False),
        sa.Column('part_id', sa.Integer(), nullable=True),
        sa.Column('media_type', sa.String(length=8), nullable=False),
        sa.Column('stored_filename', sa.String(length=255), nullable=False),
        sa.Column('original_filename', sa.String(length=255), nullable=False),
        sa.Column('mime_type', sa.String(length=60), nullable=False),
        sa.Column('size_bytes', sa.BigInteger(), nullable=False),
        sa.Column('width', sa.Integer(), nullable=True),
        sa.Column('height', sa.Integer(), nullable=True),
        sa.Column('sha256', sa.String(length=64), nullable=False),
        sa.Column('label', sa.String(length=16), nullable=True),
        sa.Column('sort_order', sa.Integer(), nullable=False, server_default='0'),
        sa.Column('uploaded_by_id', sa.Integer(), nullable=True),
        sa.Column('created_at', sa.DateTime(), server_default=sa.text('now()'), nullable=False),
        sa.Column('updated_at', sa.DateTime(), server_default=sa.text('now()'), nullable=False),
        sa.CheckConstraint("media_type IN ('image','video')", name='ck_media_type'),
        sa.ForeignKeyConstraint(['complaint_id'], ['complaints.id'], ondelete='CASCADE'),
        sa.ForeignKeyConstraint(['part_id'], ['defective_parts.id'], ondelete='CASCADE'),
        sa.ForeignKeyConstraint(['uploaded_by_id'], ['administrators.id'], ondelete='SET NULL'),
        sa.PrimaryKeyConstraint('id'),
        sa.UniqueConstraint('stored_filename'),
        **TABLE_ARGS,
    )
    op.create_index('ix_media_complaint', 'media_attachments', ['complaint_id', 'part_id', 'sort_order'])

    op.add_column('complaints', sa.Column('complaint_type', sa.String(length=16), nullable=False, server_default='single'))
    op.add_column('complaints', sa.Column('plant', sa.String(length=100), nullable=True))
    op.alter_column('complaints', 'part_name', existing_type=sa.String(length=200), nullable=True)
    op.alter_column('complaints', 'part_number', existing_type=sa.String(length=100), nullable=True)
    op.alter_column('complaints', 'original_complaint', existing_type=LONGTEXT, nullable=True)

    for table in ('tamil_translations', 'hindi_translations'):
        op.add_column(table, sa.Column('part_id', sa.Integer(), nullable=True))
        op.create_foreign_key(f'fk_{table}_part', table, 'defective_parts', ['part_id'], ['id'], ondelete='CASCADE')
        op.create_index(f'ix_{table}_part', table, ['part_id', 'id'])

    # ---- backfill (only complaints that do not have a part yet) ----
    op.execute("""
        INSERT INTO defective_parts (complaint_id, sort_order, part_number, defect_category, description,
                                     quantity_rejected, created_at, updated_at)
        SELECT c.id, 0, NULLIF(TRIM(c.part_no), ''), c.defect_category, COALESCE(c.original_complaint, ''),
               c.quantity_rejected, c.created_at, c.updated_at
        FROM complaints c
        WHERE NOT EXISTS (SELECT 1 FROM defective_parts p WHERE p.complaint_id = c.id)
    """)
    postgres = op.get_bind().dialect.name == 'postgresql'
    for table in ('tamil_translations', 'hindi_translations'):
        if postgres:  # PostgreSQL has no UPDATE ... JOIN; UPDATE ... FROM does the same
            op.execute(f"""
                UPDATE {table} AS t
                SET part_id = p.id
                FROM defective_parts p
                WHERE p.complaint_id = t.complaint_id AND p.sort_order = 0 AND t.part_id IS NULL
            """)
        else:  # MySQL (unchanged)
            op.execute(f"""
                UPDATE {table} t
                JOIN defective_parts p ON p.complaint_id = t.complaint_id AND p.sort_order = 0
                SET t.part_id = p.id
                WHERE t.part_id IS NULL
            """)
    op.execute("""
        INSERT INTO media_attachments (complaint_id, part_id, media_type, stored_filename, original_filename,
                                       mime_type, size_bytes, width, height, sha256, label, sort_order,
                                       uploaded_by_id, created_at, updated_at)
        SELECT ph.complaint_id, p.id, 'image', ph.stored_filename, ph.original_filename, ph.mime_type,
               ph.size_bytes, ph.width, ph.height, ph.sha256, ph.classification,
               CASE ph.classification WHEN 'correct' THEN 0 ELSE 1000 END + ph.sort_order,
               ph.uploaded_by_id, ph.created_at, ph.updated_at
        FROM complaint_photos ph
        JOIN defective_parts p ON p.complaint_id = ph.complaint_id AND p.sort_order = 0
        WHERE NOT EXISTS (SELECT 1 FROM media_attachments m WHERE m.stored_filename = ph.stored_filename)
    """)


def downgrade():
    # Best effort. complaint_photos and the original columns were never modified, so the old app still works.
    for table in ('tamil_translations', 'hindi_translations'):
        op.drop_constraint(f'fk_{table}_part', table, type_='foreignkey')
        op.drop_index(f'ix_{table}_part', table_name=table)
        op.drop_column(table, 'part_id')
    op.drop_column('complaints', 'plant')
    op.drop_column('complaints', 'complaint_type')
    op.drop_table('media_attachments')
    op.drop_table('defective_parts')
    # part_name / part_number / original_complaint stay nullable: NOT NULL cannot be restored once new rows exist.
