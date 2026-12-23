"""Answer solver boundary: solvers provide proposals and have no submit access."""

from __future__ import annotations

from typing import Protocol

from yt_hw.domain.model.proposal import ProposalDraft, SolveRequest, SolverInfo


class AnswerSolver(Protocol):
    """Semantic-only component that turns a normalized question into a draft."""

    @property
    def info(self) -> SolverInfo:
        """Identity recorded on proposals."""

        ...

    def propose(self, request: SolveRequest) -> ProposalDraft:
        """Return an answer draft; malformed or unknown output becomes failed/refused."""

        ...
