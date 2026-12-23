"""Stable content fingerprint for normalized questions."""

from __future__ import annotations

import hashlib
import json
from collections.abc import Sequence

from yt_hw.domain.model.enums import QuestionType
from yt_hw.domain.model.problem import Blank, Option


def problem_fingerprint(
    question_type: QuestionType,
    stem: str,
    options: Sequence[Option],
    blanks: Sequence[Blank],
) -> str:
    """Hash decoded content without platform IDs so related questions can be grouped."""

    payload = {
        "type": question_type.value,
        "stem": " ".join(stem.split()),
        "options": [[option.key, " ".join(option.text.split())] for option in options],
        "blanks": [blank.number for blank in blanks],
    }
    canonical = json.dumps(payload, ensure_ascii=False, sort_keys=True, separators=(",", ":"))
    return hashlib.sha256(canonical.encode("utf-8")).hexdigest()
