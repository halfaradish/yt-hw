"""Versioned prompt templates shipped as package data."""

from __future__ import annotations

from importlib.resources import files

AGENT_HANDOFF_PROMPT_VERSION = "agent-handoff-v1"


def load_agent_handoff_prompt() -> str:
    """Read the bundled external-agent task prompt template."""

    return files("yt_hw.prompts").joinpath("agent_solve_v1.md").read_text(encoding="utf-8")
