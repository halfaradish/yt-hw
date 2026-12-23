"""Answer solver adapters: manual answer sheets and OpenAI-compatible chat models."""

from yt_hw.adapters.solver.llm_openai import (
    DEFAULT_PROMPT_PATH,
    PROMPT_VERSION,
    LLMAnswerResponse,
    OpenAICompatibleSolver,
    SolverConfigError,
)
from yt_hw.adapters.solver.manual import ManualSheetError, ManualSolver

__all__ = [
    "DEFAULT_PROMPT_PATH",
    "PROMPT_VERSION",
    "LLMAnswerResponse",
    "ManualSheetError",
    "ManualSolver",
    "OpenAICompatibleSolver",
    "SolverConfigError",
]
