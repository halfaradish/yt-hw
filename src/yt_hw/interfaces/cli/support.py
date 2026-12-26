"""Shared CLI error handling and JSON rendering.

Both the default command group and the free-mode command group use the same
envelope: ``{"ok": false, "error": {...}}`` on failures and a JSON body on
success.  Free mode deliberately uses this module only for formatting; it has
no access to application services or the default attempt ledger.
"""

from __future__ import annotations

import json
import os
import traceback
from collections.abc import Callable, Sequence
from typing import Any

import typer
from pydantic import BaseModel

from yt_hw.domain.errors import (
    ConfigError,
    HumanInterventionRequired,
    LoginExpired,
    SessionUnavailable,
    YtHwError,
)


def exit_code_for_error(exc: BaseException) -> int:
    if isinstance(exc, (LoginExpired, SessionUnavailable, HumanInterventionRequired)):
        return 2
    return 1


def emit_error(json_mode: bool, exc: BaseException) -> None:
    if json_mode:
        typer.echo(
            json.dumps(
                {
                    "ok": False,
                    "error": {"type": type(exc).__name__, "message": str(exc)},
                },
                ensure_ascii=False,
                indent=2,
            )
        )
    else:
        typer.echo(f"错误：{exc}", err=True)


def execute(json_mode: bool, action: Callable[[], int | None]) -> None:
    """Run one command body and convert errors to CLI messages and exit codes."""

    try:
        code = action()
    except typer.Exit:
        raise
    except YtHwError as exc:
        emit_error(json_mode, exc)
        raise typer.Exit(exit_code_for_error(exc)) from None
    except KeyboardInterrupt:
        emit_error(json_mode, ConfigError("已中断"))
        raise typer.Exit(130) from None
    except Exception as exc:
        if os.environ.get("YT_HW_DEBUG"):
            traceback.print_exc()
        emit_error(json_mode, exc)
        raise typer.Exit(1) from None
    if code:
        raise typer.Exit(code)


def echo_json(payload: BaseModel | Sequence[BaseModel] | dict[str, Any]) -> None:
    if isinstance(payload, BaseModel):
        typer.echo(payload.model_dump_json(indent=2))
    elif isinstance(payload, dict):
        typer.echo(json.dumps(payload, ensure_ascii=False, indent=2))
    else:
        typer.echo(
            json.dumps(
                [item.model_dump(mode="json") for item in payload],
                ensure_ascii=False,
                indent=2,
            )
        )
