"""Shared read-only projections for question images."""

from __future__ import annotations

from yt_hw.application.ports.blob_store import BlobStore
from yt_hw.application.results import QuestionImage
from yt_hw.domain.errors import StorageError
from yt_hw.domain.model.problem import Problem


def local_question_images(problem: Problem, blobs: BlobStore) -> tuple[QuestionImage, ...]:
    """Resolve every question image to its local content-addressed blob."""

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
    return tuple(images)
