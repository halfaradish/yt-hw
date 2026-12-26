"""Typed errors shared by use cases, ports and adapters."""

from __future__ import annotations


class YtHwError(Exception):
    """Base class for expected, user-actionable yt-hw failures."""


class ConfigError(YtHwError):
    """Configuration is missing or invalid."""


class StorageError(YtHwError):
    """Local persistence failed."""


class LoginExpired(YtHwError):
    """The saved browser session is missing or no longer accepted."""


class SessionUnavailable(YtHwError):
    """The dedicated browser session could not be started or reached."""


class ProfileInUseError(SessionUnavailable):
    """The shared Chrome login profile is locked by another live browser session."""


class HumanInterventionRequired(YtHwError):
    """A human must act (scan a QR code, solve a challenge, or confirm)."""


class UnsupportedDeployment(YtHwError):
    """The configured Yuketang deployment has not been verified."""


class UnsupportedQuestionType(YtHwError):
    """The operation requires an objective question type that is not supported."""


class AnswerValidationError(YtHwError):
    """An answer does not satisfy the local question contract."""


class GatewayError(YtHwError):
    """The platform returned an unexpected or unusable response."""


class StateUnknown(YtHwError):
    """An earlier submission is not settled; reads must reconcile before writing."""


class RateLimited(YtHwError):
    """The platform explicitly refused a request due to rate limiting."""

    def __init__(
        self,
        retry_after_s: float,
        *,
        http_status: int = 429,
        response_hash: str | None = None,
        message: str | None = None,
    ) -> None:
        self.retry_after_s = retry_after_s
        self.http_status = http_status
        self.response_hash = response_hash
        super().__init__(message or f"platform rate limited; retry after {retry_after_s:.1f}s")


class SubmissionNotSent(YtHwError):
    """A submission failed before any request could be transmitted."""


class SubmissionUncertain(YtHwError):
    """A non-idempotent submission may have reached the server; never resend blindly."""

    def __init__(
        self,
        message: str,
        *,
        http_status: int | None = None,
        response_hash: str | None = None,
    ) -> None:
        self.http_status = http_status
        self.response_hash = response_hash
        super().__init__(message)


class FontDecodeError(YtHwError):
    """The dynamic font could not be decoded reliably."""


class FreeModeError(YtHwError):
    """A free-mode page operation failed.

    Free mode has no policy gate, attempt ledger or automatic reconciliation;
    failures here never claim anything about remote submission state.
    """


class LibraryError(YtHwError):
    """Read-only course-library work could not be completed locally."""


class LibraryResourceError(LibraryError):
    """A public course resource could not be fetched safely."""

    def __init__(self, code: str, message: str | None = None) -> None:
        self.code = code
        super().__init__(message or f"课程资源获取失败（{code}）")
