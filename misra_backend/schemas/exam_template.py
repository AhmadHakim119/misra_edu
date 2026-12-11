"""Versioned blank-form geometry for template extraction."""

from typing import Annotated

from pydantic import BaseModel, ConfigDict, Field, StringConstraints, model_validator

from schemas.ocr_evidence import NormalizedBoundingBox


QuestionNumber = Annotated[str, StringConstraints(strip_whitespace=True, min_length=1, max_length=64)]
Digest = Annotated[str, StringConstraints(pattern=r'^[0-9a-f]{64}$')]


class TemplateRegion(BaseModel):
    model_config = ConfigDict(extra='forbid')

    question_number: QuestionNumber
    box: NormalizedBoundingBox
    required_ink_boxes: list[NormalizedBoundingBox] = Field(default_factory=list, max_length=50)
    choice_rows: list[tuple[int, tuple[NormalizedBoundingBox, NormalizedBoundingBox,
                                      NormalizedBoundingBox, NormalizedBoundingBox]]] = Field(
        default_factory=list, max_length=20, exclude_if=lambda value: not value)

    @model_validator(mode='after')
    def checks_stay_inside_answer(self):
        outer = self.box
        numbers = [number for number, _ in self.choice_rows]
        if numbers != sorted(set(numbers)) or any(number < 1 for number in numbers):
            raise ValueError('Choice rows need distinct positive numbers in reading order.')
        for _, options in self.choice_rows:
            if any(first.y + first.height > second.y + 1e-6 for first, second in zip(options, options[1:])):
                raise ValueError('Choice option boxes must be separate and ordered from A to D.')
        for box in self.required_ink_boxes:
            if (box.x < outer.x or box.y < outer.y or box.x + box.width > outer.x + outer.width + 1e-6
                    or box.y + box.height > outer.y + outer.height + 1e-6):
                raise ValueError('Required response cells must be inside their answer region.')
        return self


class TemplatePage(BaseModel):
    model_config = ConfigDict(extra='forbid')

    regions: list[TemplateRegion] = Field(default_factory=list, max_length=100)
    identity_regions: list[NormalizedBoundingBox] = Field(default_factory=list, max_length=10)

    @model_validator(mode='after')
    def distinct_regions(self):
        numbers = [region.question_number for region in self.regions]
        if len(numbers) != len(set(numbers)):
            raise ValueError('Use one region per question on each template page.')
        boxes = ([region.box for region in self.regions] + self.identity_regions
                 + [box for region in self.regions for _, options in region.choice_rows for box in options])
        for index, box in enumerate(boxes):
            if box.width <= 0 or box.height <= 0:
                raise ValueError('A template region must have positive area.')
            for other in boxes[:index]:
                overlap_x = min(box.x + box.width, other.x + other.width) - max(box.x, other.x)
                overlap_y = min(box.y + box.height, other.y + other.height) - max(box.y, other.y)
                if overlap_x > 1e-6 and overlap_y > 1e-6:
                    raise ValueError('Answer and identity regions must be disjoint.')
        return self


class AlignmentSettings(BaseModel):
    model_config = ConfigDict(extra='forbid')

    min_inliers: int = Field(default=20, ge=8, le=1800)
    min_inlier_fraction: float = Field(default=.35, gt=0, le=1)
    min_inlier_margin: int = Field(default=8, ge=1, le=1800)
    max_blank_fraction: float = Field(default=.001, ge=0, lt=1)
    max_overflow_fraction: float = Field(default=.03, ge=0, lt=1)


class TemplateOutline(BaseModel):
    model_config = ConfigDict(extra='forbid')

    expected_version: int = Field(ge=0, strict=True)
    pages: list[TemplatePage] = Field(min_length=1, max_length=50)
    settings: AlignmentSettings = Field(default_factory=AlignmentSettings)


class TemplateVersionRecord(BaseModel):
    id: str
    version_number: int
    blank_pdf_sha256: Digest
    pages: list[TemplatePage]
    settings: AlignmentSettings


class TemplateDraft(BaseModel):
    model_config = ConfigDict(extra='forbid')

    schema_version: Annotated[int, Field(strict=True, ge=1, le=1)]
    institution_id: str = Field(min_length=1, max_length=36)
    exam_id: str = Field(min_length=1, max_length=36)
    blank_pdf: str = Field(min_length=1, max_length=255)
    blank_pdf_sha256: Digest
    pages: list[TemplatePage] = Field(min_length=1, max_length=50)


class ConfirmedTemplate(TemplateDraft):
    confirmed_by: str = Field(min_length=1, max_length=36)
    confirmation_seconds: float | None = Field(default=None, ge=0, allow_inf_nan=False)
    settings: AlignmentSettings
    manifest_sha256: Digest
