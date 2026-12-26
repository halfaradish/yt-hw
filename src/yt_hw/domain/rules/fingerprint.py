"""Stable content fingerprint for normalized questions."""

from __future__ import annotations

import hashlib
import json
from collections.abc import Sequence

from yt_hw.domain.model.enums import QuestionType
from yt_hw.domain.model.problem import Blank, Option, QuestionLink


def problem_fingerprint(
    question_type: QuestionType,
    stem: str,
    options: Sequence[Option],
    blanks: Sequence[Blank],
    *,
    allow_results: Sequence[str] = (),
    links: Sequence[QuestionLink] = (),
) -> str:
    """Hash decoded content without platform IDs so related questions can be grouped."""

    payload: dict[str, object] = {
        "type": question_type.value,
        "stem": " ".join(stem.split()),
        "options": [[option.key, " ".join(option.text.split())] for option in options],
        "blanks": [blank.number for blank in blanks],
    }
    if question_type is QuestionType.SUBJECTIVE:
        # Subjective answers depend on the allowed modes and linked assignment files.
        # Objective fingerprints stay byte-for-byte unchanged.
        payload["allow_results"] = list(allow_results)
        payload["links"] = [[link.url, link.text, link.title] for link in links]
    canonical = json.dumps(payload, ensure_ascii=False, sort_keys=True, separators=(",", ":"))
    return hashlib.sha256(canonical.encode("utf-8")).hexdigest()
