"""Relational schema. All tables use utf8mb4 so Tamil text is stored correctly."""
from datetime import date, datetime

from sqlalchemy import (
    BigInteger, Boolean, CheckConstraint, Date, DateTime, ForeignKey, Index, Integer, String, Text, func,
)
from sqlalchemy.dialects.mysql import MEDIUMTEXT
from sqlalchemy.orm import Mapped, mapped_column, relationship

from .db import Base, utcnow

MYSQL_ARGS = {"mysql_charset": "utf8mb4", "mysql_collate": "utf8mb4_unicode_ci", "mysql_engine": "InnoDB"}
LongText = Text().with_variant(MEDIUMTEXT(), "mysql")

# Publication status codes (rows live in publication_statuses)
DRAFT, PUBLISHED, UNPUBLISHED, ARCHIVED = "draft", "published", "unpublished", "archived"
CORRECT, DEFECTIVE = "correct", "defective"
SINGLE, MULTIPLE = "single", "multiple"          # complaint types
IMAGE, VIDEO = "image", "video"                      # media types


class TimestampMixin:
    created_at: Mapped[datetime] = mapped_column(DateTime, default=utcnow, server_default=func.now(), nullable=False)
    updated_at: Mapped[datetime] = mapped_column(
        DateTime, default=utcnow, onupdate=utcnow, server_default=func.now(), nullable=False
    )


class Administrator(TimestampMixin, Base):
    __tablename__ = "administrators"
    __table_args__ = (MYSQL_ARGS,)

    id: Mapped[int] = mapped_column(Integer, primary_key=True)
    username: Mapped[str] = mapped_column(String(64), unique=True, nullable=False)
    password_hash: Mapped[str] = mapped_column(String(255), nullable=False)
    must_change_password: Mapped[bool] = mapped_column(Boolean, default=True, nullable=False)
    token_version: Mapped[int] = mapped_column(Integer, default=1, nullable=False)
    is_active: Mapped[bool] = mapped_column(Boolean, default=True, nullable=False)
    last_login_at: Mapped[datetime | None] = mapped_column(DateTime)


class PublicationStatus(Base):
    __tablename__ = "publication_statuses"
    __table_args__ = (MYSQL_ARGS,)

    code: Mapped[str] = mapped_column(String(20), primary_key=True)
    label: Mapped[str] = mapped_column(String(40), nullable=False)
    shown_on_display: Mapped[bool] = mapped_column(Boolean, default=False, nullable=False)


class ComplaintSequence(Base):
    """Per-year counter used to generate CMP-YYYY-NNNN codes under a row lock."""
    __tablename__ = "complaint_sequences"
    __table_args__ = (MYSQL_ARGS,)

    year: Mapped[int] = mapped_column(Integer, primary_key=True, autoincrement=False)
    last_number: Mapped[int] = mapped_column(Integer, default=0, nullable=False)


class Complaint(TimestampMixin, Base):
    __tablename__ = "complaints"
    __table_args__ = (
        CheckConstraint("quantity_supplied IS NULL OR quantity_supplied >= 0", name="ck_qty_supplied"),
        CheckConstraint("quantity_rejected IS NULL OR quantity_rejected >= 0", name="ck_qty_rejected"),
        Index("ix_complaints_status_updated", "status_code", "updated_at"),
        Index("ix_complaints_part_number", "part_number"),
        Index("ix_complaints_customer", "customer_name"),
        Index("ix_complaints_inspection_date", "inspection_date"),
        MYSQL_ARGS,
    )

    id: Mapped[int] = mapped_column(Integer, primary_key=True)
    complaint_code: Mapped[str] = mapped_column(String(20), unique=True, nullable=False)
    customer_name: Mapped[str | None] = mapped_column(String(200))  # no longer on the form; kept for older records
    complaint_type: Mapped[str] = mapped_column(String(16), default=SINGLE, server_default=SINGLE, nullable=False)
    plant: Mapped[str | None] = mapped_column(String(100))  # manufacturing plant name or code, e.g. "Plant A", "CHN-01"
    # Historical fields. New complaints use Plant and defective parts instead; older records keep their values.
    part_name: Mapped[str | None] = mapped_column(String(200))
    part_number: Mapped[str | None] = mapped_column(String(100))  # historical "Product ID"
    part_no: Mapped[str | None] = mapped_column(String(100))  # historical single Part Number (now on the defective part)
    drawing_number: Mapped[str | None] = mapped_column(String(100))
    machine_number: Mapped[str | None] = mapped_column(String(100))
    material: Mapped[str | None] = mapped_column(String(200))
    batch_number: Mapped[str | None] = mapped_column(String(100))
    quantity_supplied: Mapped[int | None] = mapped_column(Integer)
    quantity_rejected: Mapped[int | None] = mapped_column(Integer)
    inspection_date: Mapped[date | None] = mapped_column(Date)
    defect_category: Mapped[str | None] = mapped_column(String(120))
    original_complaint: Mapped[str | None] = mapped_column(LongText)  # historical; now the defective part's description
    customer_requirements: Mapped[str | None] = mapped_column(LongText)

    status_code: Mapped[str] = mapped_column(
        String(20), ForeignKey("publication_statuses.code"), nullable=False, default=DRAFT
    )
    published_at: Mapped[datetime | None] = mapped_column(DateTime)
    unpublished_at: Mapped[datetime | None] = mapped_column(DateTime)
    archived_at: Mapped[datetime | None] = mapped_column(DateTime)

    created_by_id: Mapped[int | None] = mapped_column(ForeignKey("administrators.id", ondelete="SET NULL"))
    updated_by_id: Mapped[int | None] = mapped_column(ForeignKey("administrators.id", ondelete="SET NULL"))

    status: Mapped[PublicationStatus] = relationship(lazy="joined")
    photos: Mapped[list["ComplaintPhoto"]] = relationship(
        back_populates="complaint", cascade="all, delete-orphan",
        order_by="(ComplaintPhoto.classification, ComplaintPhoto.sort_order, ComplaintPhoto.id)",
    )
    parts: Mapped[list["DefectivePart"]] = relationship(
        back_populates="complaint", cascade="all, delete-orphan", passive_deletes=True,
        order_by="(DefectivePart.sort_order, DefectivePart.id)",
    )
    media: Mapped[list["MediaAttachment"]] = relationship(
        back_populates="complaint", cascade="all, delete-orphan", passive_deletes=True,
        order_by="(MediaAttachment.sort_order, MediaAttachment.id)",
    )
    events: Mapped[list["PublicationEvent"]] = relationship(
        back_populates="complaint", cascade="all, delete-orphan", order_by="PublicationEvent.id",
    )

    def media_for(self, part_id: int | None) -> list["MediaAttachment"]:
        """Media of one defective part, or the complaint-level (general) media when part_id is None."""
        return [m for m in self.media if m.part_id == part_id]


class ComplaintPhoto(TimestampMixin, Base):
    __tablename__ = "complaint_photos"
    __table_args__ = (
        CheckConstraint("classification IN ('correct','defective')", name="ck_photo_classification"),
        CheckConstraint("storage_backend IN ('local','supabase')", name="ck_photo_storage"),
        Index("ix_photos_complaint_class", "complaint_id", "classification", "sort_order"),
        MYSQL_ARGS,
    )

    id: Mapped[int] = mapped_column(Integer, primary_key=True)
    complaint_id: Mapped[int] = mapped_column(ForeignKey("complaints.id", ondelete="CASCADE"), nullable=False)
    classification: Mapped[str] = mapped_column(String(16), nullable=False)
    stored_filename: Mapped[str] = mapped_column(String(255), unique=True, nullable=False)
    original_filename: Mapped[str] = mapped_column(String(255), nullable=False)
    mime_type: Mapped[str] = mapped_column(String(50), nullable=False)
    size_bytes: Mapped[int] = mapped_column(Integer, nullable=False)
    width: Mapped[int] = mapped_column(Integer, nullable=False)
    height: Mapped[int] = mapped_column(Integer, nullable=False)
    sha256: Mapped[str] = mapped_column(String(64), nullable=False)
    sort_order: Mapped[int] = mapped_column(Integer, default=0, nullable=False)
    uploaded_by_id: Mapped[int | None] = mapped_column(ForeignKey("administrators.id", ondelete="SET NULL"))
    # Which store holds the file: "local" (upload folder) or "supabase" (bucket). stored_filename is the object path
    # in both, e.g. "complaint_12/3f9c...e1.jpg".
    storage_backend: Mapped[str] = mapped_column(String(16), default="local", server_default="local", nullable=False)

    complaint: Mapped[Complaint] = relationship(back_populates="photos")


class TamilTranslation(TimestampMixin, Base):
    """Each generation or manual save is a new version; the latest row is current.

    Approval is valid only while source_hash matches the complaint's current English content.
    """
    __tablename__ = "tamil_translations"
    __table_args__ = (
        CheckConstraint("source IN ('ai','manual','ai_edited')", name="ck_translation_source"),
        Index("ix_translations_complaint", "complaint_id", "id"),
        Index("ix_translations_part", "part_id", "id"),
        MYSQL_ARGS,
    )

    id: Mapped[int] = mapped_column(Integer, primary_key=True)
    complaint_id: Mapped[int] = mapped_column(ForeignKey("complaints.id", ondelete="CASCADE"), nullable=False)
    part_id: Mapped[int | None] = mapped_column(ForeignKey("defective_parts.id", ondelete="CASCADE"))
    tamil_text: Mapped[str] = mapped_column(LongText, nullable=False)
    source: Mapped[str] = mapped_column(String(16), nullable=False)
    model_name: Mapped[str | None] = mapped_column(String(100))
    source_hash: Mapped[str] = mapped_column(String(64), nullable=False)
    is_approved: Mapped[bool] = mapped_column(Boolean, default=False, nullable=False)
    approved_by_id: Mapped[int | None] = mapped_column(ForeignKey("administrators.id", ondelete="SET NULL"))
    approved_at: Mapped[datetime | None] = mapped_column(DateTime)
    revoked_at: Mapped[datetime | None] = mapped_column(DateTime)
    revoked_reason: Mapped[str | None] = mapped_column(String(255))
    created_by_id: Mapped[int | None] = mapped_column(ForeignKey("administrators.id", ondelete="SET NULL"))

    part: Mapped["DefectivePart"] = relationship(back_populates="translations")


class HindiTranslation(TimestampMixin, Base):
    """Hindi explanation. Same rules as the Tamil one, stored in its own table."""
    __tablename__ = "hindi_translations"
    __table_args__ = (
        CheckConstraint("source IN ('ai','manual','ai_edited')", name="ck_hindi_source"),
        Index("ix_hindi_complaint", "complaint_id", "id"),
        MYSQL_ARGS,
    )

    id: Mapped[int] = mapped_column(Integer, primary_key=True)
    complaint_id: Mapped[int] = mapped_column(ForeignKey("complaints.id", ondelete="CASCADE"), nullable=False)
    part_id: Mapped[int | None] = mapped_column(ForeignKey("defective_parts.id", ondelete="CASCADE"))
    hindi_text: Mapped[str] = mapped_column(LongText, nullable=False)
    source: Mapped[str] = mapped_column(String(16), nullable=False)
    model_name: Mapped[str | None] = mapped_column(String(100))
    source_hash: Mapped[str] = mapped_column(String(64), nullable=False)
    is_approved: Mapped[bool] = mapped_column(Boolean, default=False, nullable=False)
    approved_by_id: Mapped[int | None] = mapped_column(ForeignKey("administrators.id", ondelete="SET NULL"))
    approved_at: Mapped[datetime | None] = mapped_column(DateTime)
    revoked_at: Mapped[datetime | None] = mapped_column(DateTime)
    revoked_reason: Mapped[str | None] = mapped_column(String(255))
    created_by_id: Mapped[int | None] = mapped_column(ForeignKey("administrators.id", ondelete="SET NULL"))

    part: Mapped["DefectivePart"] = relationship(back_populates="hindi_translations")


class DefectivePart(TimestampMixin, Base):
    """One defective part of a complaint. Single-Part complaints have exactly one, Multiple-Part at least one."""
    __tablename__ = "defective_parts"
    __table_args__ = (
        CheckConstraint("quantity_rejected IS NULL OR quantity_rejected >= 0", name="ck_part_qty"),
        Index("ix_parts_complaint", "complaint_id", "sort_order"),
        MYSQL_ARGS,
    )

    id: Mapped[int] = mapped_column(Integer, primary_key=True)
    complaint_id: Mapped[int] = mapped_column(ForeignKey("complaints.id", ondelete="CASCADE"), nullable=False)
    sort_order: Mapped[int] = mapped_column(Integer, default=0, nullable=False)
    part_number: Mapped[str | None] = mapped_column(String(100))
    defect_category: Mapped[str | None] = mapped_column(String(120))
    description: Mapped[str] = mapped_column(LongText, nullable=False)
    quantity_rejected: Mapped[int | None] = mapped_column(Integer)

    complaint: Mapped[Complaint] = relationship(back_populates="parts")
    translations: Mapped[list["TamilTranslation"]] = relationship(
        back_populates="part", cascade="all, delete-orphan", passive_deletes=True, order_by="TamilTranslation.id",
    )
    hindi_translations: Mapped[list["HindiTranslation"]] = relationship(
        back_populates="part", cascade="all, delete-orphan", passive_deletes=True, order_by="HindiTranslation.id",
    )


class MediaAttachment(TimestampMixin, Base):
    """A photo or video. The file lives in the upload folder; only its path and metadata are stored here.

    Every new file belongs to one defective part (part_id) and one category (label): 'correct' (CORRECT) or
    'defective' (INCORRECT), for photos and videos alike. Rows from earlier versions may have part_id NULL
    (complaint-level general media) or label NULL (unclassified); they are kept and still shown.
    """
    __tablename__ = "media_attachments"
    __mapper_args__ = {"confirm_deleted_rows": False}  # rows may already be gone through the database cascade
    __table_args__ = (
        CheckConstraint("media_type IN ('image','video')", name="ck_media_type"),
        CheckConstraint("label IS NULL OR label IN ('correct','defective')", name="ck_media_label"),
        CheckConstraint("storage_backend IN ('local','supabase')", name="ck_media_storage"),
        Index("ix_media_complaint", "complaint_id", "part_id", "sort_order"),
        MYSQL_ARGS,
    )

    id: Mapped[int] = mapped_column(Integer, primary_key=True)
    complaint_id: Mapped[int] = mapped_column(ForeignKey("complaints.id", ondelete="CASCADE"), nullable=False)
    part_id: Mapped[int | None] = mapped_column(ForeignKey("defective_parts.id", ondelete="CASCADE"))
    media_type: Mapped[str] = mapped_column(String(8), nullable=False)
    stored_filename: Mapped[str] = mapped_column(String(255), unique=True, nullable=False)
    original_filename: Mapped[str] = mapped_column(String(255), nullable=False)
    mime_type: Mapped[str] = mapped_column(String(60), nullable=False)
    size_bytes: Mapped[int] = mapped_column(BigInteger, nullable=False)
    width: Mapped[int | None] = mapped_column(Integer)
    height: Mapped[int | None] = mapped_column(Integer)
    sha256: Mapped[str] = mapped_column(String(64), nullable=False)
    label: Mapped[str | None] = mapped_column(String(16))
    sort_order: Mapped[int] = mapped_column(Integer, default=0, nullable=False)
    uploaded_by_id: Mapped[int | None] = mapped_column(ForeignKey("administrators.id", ondelete="SET NULL"))
    # Which store holds the file: "local" (upload folder) or "supabase" (bucket). stored_filename is the object path
    # in both, e.g. "complaint_12/3f9c...e1.jpg".
    storage_backend: Mapped[str] = mapped_column(String(16), default="local", server_default="local", nullable=False)

    complaint: Mapped[Complaint] = relationship(back_populates="media")


class PublicationEvent(Base):
    """Audit trail of everything that happened to a complaint (complaint history)."""
    __tablename__ = "publication_events"
    __table_args__ = (Index("ix_events_complaint", "complaint_id", "id"), MYSQL_ARGS)

    id: Mapped[int] = mapped_column(Integer, primary_key=True)
    complaint_id: Mapped[int] = mapped_column(ForeignKey("complaints.id", ondelete="CASCADE"), nullable=False)
    action: Mapped[str] = mapped_column(String(40), nullable=False)
    from_status: Mapped[str | None] = mapped_column(String(20))
    to_status: Mapped[str | None] = mapped_column(String(20))
    note: Mapped[str | None] = mapped_column(String(500))
    admin_id: Mapped[int | None] = mapped_column(ForeignKey("administrators.id", ondelete="SET NULL"))
    created_at: Mapped[datetime] = mapped_column(DateTime, default=utcnow, server_default=func.now(), nullable=False)

    complaint: Mapped[Complaint] = relationship(back_populates="events")
    admin: Mapped[Administrator | None] = relationship(lazy="joined")
