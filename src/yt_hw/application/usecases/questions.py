"""Read-only question feed for an external agent window that drives yt-hw."""

from __future__ import annotations

from collections.abc import Sequence

from yt_hw.application.ports.blob_store import BlobStore
from yt_hw.application.ports.clock import Clock
from yt_hw.application.ports.gateway import YuketangGateway
from yt_hw.application.ports.store import StateStore
from yt_hw.application.results import (
    QuestionAssignment,
    QuestionImage,
    QuestionView,
)
from yt_hw.application.usecases.ingest import IngestService
from yt_hw.domain.errors import StorageError
from yt_hw.domain.model.course import CourseSummary
from yt_hw.domain.model.enums import ProblemStateStatus
from yt_hw.domain.model.problem import Problem
from yt_hw.domain.model.snapshot import ProblemSnapshot


class QuestionsService:
    """Fetch fresh open objective questions without proposing or submitting."""

    def __init__(
        self,
        gateway: YuketangGateway,
        store: StateStore,
        blob_store: BlobStore,
        clock: Clock,
    ) -> None:
        self._gateway = gateway
        self._store = store
        self._blobs = blob_store
        self._clock = clock

    def pending(
        self,
        course: CourseSummary,
        leaf_ids: Sequence[str] | None = None,
    ) -> list[QuestionAssignment]:
        """Refresh eligible assignments and return only OPEN objective questions."""

        ingest = IngestService(self._gateway, self._store, self._clock)
        results = ingest.ingest_pending(course, leaf_ids)
        assignments: list[QuestionAssignment] = []
        for result in results:
            bundle = self._store.get_latest_exercise(result.leaf_id)
            if bundle is None or bundle.leaf.locked:
                continue
            snapshots = {snapshot.problem_id: snapshot for snapshot in bundle.snapshots}
            questions: list[QuestionView] = []
            for problem in bundle.problems:
                snapshot = snapshots.get(problem.problem_id)
                if snapshot is None or not problem.type.is_objective:
                    continue
                view = _question_view(problem, snapshot, self._blobs)
                if view is not None:
                    questions.append(view)
            if questions:
                assignments.append(
                    QuestionAssignment(
                        leaf_id=bundle.leaf.leaf_id,
                        title=bundle.leaf.title,
                        deadline=bundle.leaf.deadline,
                        questions=tuple(questions),
                    )
                )
        return assignments


def _question_view(
    problem: Problem,
    snapshot: ProblemSnapshot,
    blobs: BlobStore,
) -> QuestionView | None:
    if snapshot.derive_status() is not ProblemStateStatus.OPEN:
        return None
    remaining = snapshot.remaining
    if remaining is None or remaining <= 0:
        return None
    images: list[QuestionImage] = []
    for image in problem.images:
        try:
            local_path = blobs.path(image.sha256).resolve()
        except KeyError as exc:
            raise StorageError(
                f"缺少题目图片 blob {image.sha256[:12]}…，请重新 ingest 该作业"
            ) from exc
        images.append(
            QuestionImage(
                sha256=image.sha256,
                media_type=image.media_type,
                alt=image.alt,
                local_path=str(local_path),
            )
        )
    return QuestionView(
        problem_id=problem.problem_id,
        index=problem.ref.index,
        type=problem.type,
        type_text=problem.type_text,
        score=problem.score,
        stem=problem.stem,
        options=problem.options,
        blanks=problem.blanks,
        images=tuple(images),
        fingerprint=problem.fingerprint,
        remaining=remaining,
    )
