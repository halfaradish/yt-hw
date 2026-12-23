"""Protocols implemented by adapters and injected by the composition root."""

from yt_hw.application.ports.blob_store import BlobStore
from yt_hw.application.ports.clock import Clock, Sleeper
from yt_hw.application.ports.gateway import SubmitReceipt, YuketangGateway
from yt_hw.application.ports.solver import AnswerSolver
from yt_hw.application.ports.store import StateStore

__all__ = [
    "AnswerSolver",
    "BlobStore",
    "Clock",
    "Sleeper",
    "StateStore",
    "SubmitReceipt",
    "YuketangGateway",
]
