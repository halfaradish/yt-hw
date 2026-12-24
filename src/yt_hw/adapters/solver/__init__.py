"""Answer solver adapters: manual/agent sheets and OpenAI-compatible chat models."""

from yt_hw.adapters.solver.agent import (
    AGENT_SOLVER_KIND,
    AGENT_SOLVER_NAME,
    AgentAnswerSolver,
    AgentSheetError,
)
from yt_hw.adapters.solver.llm_openai import (
    DEFAULT_PROMPT_PATH,
    PROMPT_VERSION,
    LLMAnswerResponse,
    OpenAICompatibleSolver,
    SolverConfigError,
)
from yt_hw.adapters.solver.manual import ManualSheetError, ManualSolver

__all__ = [
    "AGENT_SOLVER_KIND",
    "AGENT_SOLVER_NAME",
    "DEFAULT_PROMPT_PATH",
    "PROMPT_VERSION",
    "AgentAnswerSolver",
    "AgentSheetError",
    "LLMAnswerResponse",
    "ManualSheetError",
    "ManualSolver",
    "OpenAICompatibleSolver",
    "SolverConfigError",
]
