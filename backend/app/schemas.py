"""Request validation schemas (the backend never trusts frontend validation)."""
from datetime import date
from typing import Literal

from pydantic import BaseModel, Field, field_validator, model_validator


def _clean(v):
    if isinstance(v, str):
        v = v.strip()
        return v or None
    return v


class LoginIn(BaseModel):
    username: str = Field(min_length=1, max_length=64)
    password: str = Field(min_length=1, max_length=200)


class ChangePasswordIn(BaseModel):
    current_password: str = Field(min_length=1, max_length=200)
    new_password: str = Field(min_length=8, max_length=200)


class PartIn(BaseModel):
    """One defective part. Part Number is optional; the description is required."""
    part_number: str | None = Field(None, max_length=100)
    defect_category: str | None = Field(None, max_length=120)
    description: str | None = Field(None, max_length=20000, validate_default=True)
    quantity_rejected: int | None = Field(None, ge=0, le=100_000_000)

    @field_validator("*", mode="before")
    @classmethod
    def strip_all(cls, v):
        return _clean(v)

    @field_validator("description", mode="after")
    @classmethod
    def required(cls, v):
        if not v:
            raise ValueError("Defect description is required")
        return v


class PartUpdate(BaseModel):
    """Partial update of one part: only the fields that are sent are changed."""
    part_number: str | None = Field(None, max_length=100)
    defect_category: str | None = Field(None, max_length=120)
    description: str | None = Field(None, max_length=20000)
    quantity_rejected: int | None = Field(None, ge=0, le=100_000_000)

    @field_validator("*", mode="before")
    @classmethod
    def strip_all(cls, v):
        return _clean(v)

    @model_validator(mode="after")
    def description_not_blank(self):
        if "description" in self.model_fields_set and not self.description:
            raise ValueError("Defect description is required")
        return self


class ComplaintIn(BaseModel):
    """New complaint. Plant is required. A Single-Part complaint has exactly one part, a Multiple-Part one or more."""
    complaint_type: Literal["single", "multiple"] = "single"
    plant: str | None = Field(None, max_length=100, validate_default=True)
    material: str | None = Field(None, max_length=200)
    inspection_date: date | None = None
    quantity_supplied: int | None = Field(None, ge=0, le=100_000_000)
    customer_requirements: str | None = Field(None, max_length=20000)
    parts: list[PartIn] = Field(min_length=1, max_length=50)

    @field_validator("plant", "material", "customer_requirements", mode="before")
    @classmethod
    def strip_text(cls, v):
        return _clean(v)

    @field_validator("plant", mode="after")
    @classmethod
    def plant_required(cls, v):
        if not v:
            raise ValueError("Plant is required")
        return v

    @model_validator(mode="after")
    def part_count(self):
        if self.complaint_type == "single" and len(self.parts) != 1:
            raise ValueError("A Single-Part complaint has exactly one defective part")
        return self


class ComplaintUpdate(BaseModel):
    """Edit the common details. Only the fields that are sent are changed; parts have their own endpoints."""
    complaint_type: Literal["single", "multiple"] | None = None
    plant: str | None = Field(None, max_length=100)
    material: str | None = Field(None, max_length=200)
    inspection_date: date | None = None
    quantity_supplied: int | None = Field(None, ge=0, le=100_000_000)
    customer_requirements: str | None = Field(None, max_length=20000)

    @field_validator("plant", "material", "customer_requirements", mode="before")
    @classmethod
    def strip_text(cls, v):
        return _clean(v)


class MediaLabelIn(BaseModel):
    """The mark shown on a photo: correct, defective or none (null)."""
    label: Literal["correct", "defective"] | None


class TamilIn(BaseModel):
    tamil_text: str = Field(max_length=40000)


class ApproveIn(BaseModel):
    tamil_text: str | None = Field(None, max_length=40000)


class HindiIn(BaseModel):
    hindi_text: str = Field(max_length=40000)


class ApproveHindiIn(BaseModel):
    hindi_text: str | None = Field(None, max_length=40000)


class DirectUploadIn(BaseModel):
    """Ask for a one-time link to upload ONE file straight to storage (photo or video of one part, one category)."""
    part_id: int
    label: Literal["correct", "defective"]
    filename: str = Field(min_length=1, max_length=255)
    size: int = Field(gt=0)
    content_type: str = Field(min_length=1, max_length=60)


class DirectUploadDoneIn(BaseModel):
    """The ticket returned with the upload link, sent back once the browser finished uploading."""
    ticket: str = Field(min_length=10, max_length=4000)


class GenerateIn(BaseModel):
    """Generate one or both languages. confirm_replace: also replace a translation a person wrote or edited."""
    langs: list[Literal["hi", "ta"]] = Field(default_factory=lambda: ["hi", "ta"], min_length=1, max_length=2)
    confirm_replace: bool = False


class ApproveBothIn(BaseModel):
    hindi_text: str | None = Field(None, max_length=40000)
    tamil_text: str | None = Field(None, max_length=40000)


class TranslationModeIn(BaseModel):
    mode: Literal["auto_manual", "auto_approve", "manual"]
