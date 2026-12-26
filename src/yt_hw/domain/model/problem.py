"""Normalized question and exercise snapshots."""

from __future__ import annotations

from datetime import datetime

from pydantic import Field

from yt_hw.domain.model.common import DomainModel
from yt_hw.domain.model.enums import QuestionType
from yt_hw.domain.model.snapshot import ProblemSnapshot


class ProblemRef(DomainModel):
    """Stable identifiers for one question inside an exercise."""

    leaf_id: str
    exercise_id: str
    problem_id: str
    index: int = Field(ge=1)


class Option(DomainModel):
    """One selectable option keyed by the platform's canonical key."""

    key: str
    text: str


class Blank(DomainModel):
    """One fill-in-the-blank slot."""

    number: int = Field(ge=1)
    score: float | None = None


class ImageRef(DomainModel):
    """An image that accompanies a question and its content-addressed blob."""

    sha256: str
    media_type: str
    url: str
    alt: str = ""


class QuestionLink(DomainModel):
    """A link embedded in a question stem, such as an assignment attachment."""

    url: str
    text: str
    title: str = ""


class Problem(DomainModel):
    """A normalized question, independent of any platform DTO."""

    ref: ProblemRef
    type: QuestionType
    type_text: str
    score: float
    stem: str
    options: tuple[Option, ...] = ()
    blanks: tuple[Blank, ...] = ()
    images: tuple[ImageRef, ...] = ()
    allow_results: tuple[str, ...] = ()
    links: tuple[QuestionLink, ...] = ()
    fingerprint: str
    decode_version: str

    @property
    def problem_id(self) -> str:
        return self.ref.problem_id

    @property
    def leaf_id(self) -> str:
        return self.ref.leaf_id

    @property
    def exercise_id(self) -> str:
        return self.ref.exercise_id


class LeafInfo(DomainModel):
    """Assignment metadata needed before and after fetching its questions."""

    leaf_id: str
    exercise_id: str
    sku_id: str
    title: str
    deadline: datetime | None = None
    locked: bool = False


class ExerciseBundle(DomainModel):
    """A decoded exercise and the immutable state observation that produced it."""

    leaf: LeafInfo
    problems: tuple[Problem, ...]
    snapshots: tuple[ProblemSnapshot, ...]
    raw_hash: str
    font_hash: str | None = None
    decode_version: str


class ExerciseStateBundle(DomainModel):
    """A lightweight read-only state refresh; question text is not re-downloaded."""

    leaf: LeafInfo
    snapshots: tuple[ProblemSnapshot, ...]
    raw_hash: str
