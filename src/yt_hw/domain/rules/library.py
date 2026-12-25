"""Pure read-only library policy: source classification and public-host allowlists."""

from __future__ import annotations

import hashlib
import json
from dataclasses import dataclass
from urllib.parse import urlsplit

from yt_hw.domain.model.library import (
    LibraryAcceptedBlank,
    LibraryAnswerKeyStatus,
    LibraryAssetKind,
    LibraryNodeKind,
    LibraryOfficialKey,
    LibraryOfficialKeyKind,
    LibraryProblemType,
)

LIBRARY_DOCUMENT_VERSION = "library-docs-v1"
LIBRARY_EXERCISE_VERSION = "library-exercises-v1"

PUBLIC_HOSTS: dict[LibraryAssetKind, frozenset[str]] = {
    LibraryAssetKind.ATTACHMENT_FILE: frozenset({"qn1-next.xuetangonline.com"}),
    LibraryAssetKind.PAGE_COVER: frozenset({"qn-scd1.yuketang.cn"}),
    LibraryAssetKind.IMAGE: frozenset({"rain-public-qn.yuketang.cn", "qn-scd1.yuketang.cn"}),
    LibraryAssetKind.MEDIA: frozenset({"ali-cdn.xuetangx.com"}),
}


def classify_node(leaf_type: int | None, *, has_children: bool) -> LibraryNodeKind:
    """Classify by structural evidence; unknown values remain explicit unknowns."""

    if has_children:
        return LibraryNodeKind.GROUP
    if leaf_type == 3:
        return LibraryNodeKind.ATTACHMENT
    if leaf_type == 7:
        return LibraryNodeKind.ONLINE_CARDS
    if leaf_type == 6:
        return LibraryNodeKind.EXERCISE
    if leaf_type == 5:
        return LibraryNodeKind.LEGACY_EXAM
    if leaf_type == 8:
        return LibraryNodeKind.CLASSROOM
    return LibraryNodeKind.UNKNOWN


def public_host(url: str) -> str | None:
    """Return a normalized host only for a plain HTTPS URL without credentials."""

    try:
        parsed = urlsplit(url)
        host = parsed.hostname
        port = parsed.port
    except ValueError:
        return None
    if (
        parsed.scheme != "https"
        or not host
        or host.endswith(".")
        or parsed.username is not None
        or parsed.password is not None
        or port not in (None, 443)
    ):
        return None
    return host.lower()


def host_allowed(kind: LibraryAssetKind, url: str) -> bool:
    host = public_host(url)
    return host is not None and host in PUBLIC_HOSTS[kind]


def source_fingerprint(url: str) -> str:
    """Bind a resource plan to its source without persisting the URL itself."""

    return hashlib.sha256(url.encode("utf-8")).hexdigest()


_MISSING = object()


def classify_problem_type(raw_type: object) -> LibraryProblemType:
    """Only map observed problem type spellings; never guess multi-select keys."""

    if not isinstance(raw_type, str):
        return LibraryProblemType.UNKNOWN
    value = raw_type.strip().lower().replace("-", "_").replace(" ", "_")
    if value in {"judgement", "judgment", "judge"}:
        return LibraryProblemType.JUDGEMENT
    if value in {"singlechoice", "single_choice", "single"}:
        return LibraryProblemType.SINGLE_CHOICE
    if value in {"fillblank", "fill_blank", "fill"}:
        return LibraryProblemType.FILL_BLANK
    if value in {"shortanswer", "short_answer", "subjective", "essay"}:
        return LibraryProblemType.SUBJECTIVE
    return LibraryProblemType.UNKNOWN


@dataclass(frozen=True, slots=True)
class OfficialKeyDecision:
    status: LibraryAnswerKeyStatus
    key: LibraryOfficialKey | None = None


def _strict_int(value: object) -> int | None:
    if isinstance(value, bool) or not isinstance(value, int):
        return None
    return value


def _selection_key(payload: object) -> tuple[bool, LibraryOfficialKey | None]:
    """Return (field_present, valid_key) for Judgement/SingleChoice."""

    if payload is _MISSING:
        return False, None
    if isinstance(payload, tuple):
        payload = list(payload)
    if not isinstance(payload, list) or not payload:
        return True, None
    if any(not isinstance(item, str) or not item.strip() for item in payload):
        return True, None
    return True, LibraryOfficialKey(
        kind=LibraryOfficialKeyKind.SELECTION_VALUES,
        values=tuple(payload),
    )


def _fill_key(payload: object, expected_blanks: int) -> tuple[bool, LibraryOfficialKey | None]:
    """Return (field_present, valid_key) for a complete FillBlank payload."""

    if payload is _MISSING:
        return False, None
    if not isinstance(payload, dict) or not payload:
        return True, None
    if expected_blanks < 1:
        return True, None
    parsed: dict[int, tuple[str, ...]] = {}
    for raw_key, raw_values in payload.items():
        if not isinstance(raw_key, str) or not raw_key.isdecimal():
            return True, None
        number = int(raw_key)
        if number < 1 or number in parsed or str(number) != raw_key:
            return True, None
        if not isinstance(raw_values, list) or not raw_values:
            return True, None
        if any(not isinstance(value, str) or not value.strip() for value in raw_values):
            return True, None
        parsed[number] = tuple(raw_values)
    if set(parsed) != set(range(1, expected_blanks + 1)):
        return True, None
    return True, LibraryOfficialKey(
        kind=LibraryOfficialKeyKind.FILL_BLANKS,
        blanks=tuple(
            LibraryAcceptedBlank(number=number, accepted=parsed[number])
            for number in range(1, expected_blanks + 1)
        ),
    )


def classify_official_key(
    problem_type: LibraryProblemType,
    *,
    count: object,
    my_count: object,
    is_right: object,
    is_show_answer: object,
    official_answer: object = _MISSING,
    official_fill_answers: object = _MISSING,
    expected_blanks: int = 0,
) -> OfficialKeyDecision:
    """Classify official-key availability from explicit status and official fields.

    This function never receives ``my_answer``/``my_answers`` or other personal
    fields, so personal attempts cannot be promoted to official evidence.
    Hidden answers flagged ``is_show_answer != True`` are ignored even if an
    answer-like field happens to exist in the response.
    """

    if problem_type is LibraryProblemType.SUBJECTIVE:
        return OfficialKeyDecision(LibraryAnswerKeyStatus.UNSUPPORTED_SUBJECTIVE)
    if not problem_type.is_supported_objective:
        return OfficialKeyDecision(LibraryAnswerKeyStatus.UNSUPPORTED_TYPE)
    reported_max_attempts = _strict_int(count)
    attempts = _strict_int(my_count)
    if (
        reported_max_attempts is None
        or attempts is None
        or reported_max_attempts < -1
        or reported_max_attempts == 0
        or attempts < 0
        or (reported_max_attempts > 0 and attempts > reported_max_attempts)
    ):
        return OfficialKeyDecision(LibraryAnswerKeyStatus.MISSING_STATUS_UNKNOWN)
    # The observed platform uses -1 for no finite maximum-attempt quota. It is
    # never treated as a positive exhausted quota.
    unlimited = reported_max_attempts == -1
    right = is_right if isinstance(is_right, bool) else None
    if right is True and attempts < 1:
        return OfficialKeyDecision(LibraryAnswerKeyStatus.MISSING_STATUS_UNKNOWN)
    if attempts == 0:
        return OfficialKeyDecision(LibraryAnswerKeyStatus.MISSING_UNATTEMPTED)
    if is_show_answer is not True:
        if right is False:
            if not unlimited and attempts >= reported_max_attempts:
                return OfficialKeyDecision(LibraryAnswerKeyStatus.MISSING_EXHAUSTED_UNREVEALED)
            return OfficialKeyDecision(LibraryAnswerKeyStatus.MISSING_WRONG_REMAINING)
        return OfficialKeyDecision(LibraryAnswerKeyStatus.MISSING_NOT_REVEALED)
    if right is True:
        status = LibraryAnswerKeyStatus.AVAILABLE_CORRECT
        no_key_status = LibraryAnswerKeyStatus.MISSING_RIGHT_NO_KEY
        eligible = True
    elif right is False and not unlimited and attempts >= reported_max_attempts:
        status = LibraryAnswerKeyStatus.AVAILABLE_REVEALED_EXHAUSTED
        no_key_status = LibraryAnswerKeyStatus.MISSING_REVEALED_NO_KEY
        eligible = True
    elif right is False:
        return OfficialKeyDecision(LibraryAnswerKeyStatus.MISSING_WRONG_REMAINING)
    else:
        return OfficialKeyDecision(LibraryAnswerKeyStatus.MISSING_STATUS_UNKNOWN)
    if not eligible:
        return OfficialKeyDecision(LibraryAnswerKeyStatus.MISSING_STATUS_UNKNOWN)
    if problem_type in {LibraryProblemType.JUDGEMENT, LibraryProblemType.SINGLE_CHOICE}:
        present, key = _selection_key(official_answer)
    else:
        present, key = _fill_key(official_fill_answers, expected_blanks)
    if key is not None:
        return OfficialKeyDecision(status, key)
    if present:
        return OfficialKeyDecision(LibraryAnswerKeyStatus.MALFORMED_OFFICIAL_KEY)
    return OfficialKeyDecision(no_key_status)


def official_evidence_id(
    *,
    exercise_key: str,
    problem_id: str,
    answer_status: LibraryAnswerKeyStatus,
    official_key: LibraryOfficialKey,
    extractor_version: str,
) -> str:
    """Content-bound identity for immutable official answer evidence."""

    payload = {
        "exercise_key": exercise_key,
        "problem_id": problem_id,
        "answer_status": answer_status.value,
        "official_key": official_key.model_dump(mode="json"),
        "extractor_version": extractor_version,
    }
    encoded = json.dumps(
        payload,
        ensure_ascii=False,
        sort_keys=True,
        separators=(",", ":"),
    ).encode("utf-8")
    return hashlib.sha256(encoded).hexdigest()
