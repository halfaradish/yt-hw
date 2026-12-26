"""Detached process that owns one free-mode browser session and its page.

Started by ``yt-hw free open`` (``python -m yt_hw.adapters.free.broker``). It
keeps the Playwright context in the same thread as the single-threaded control
server, because Playwright's sync API is not thread-safe.
"""

from __future__ import annotations

import argparse
import contextlib
import os
import sys
import traceback
from collections.abc import Sequence
from pathlib import Path

from yt_hw.adapters.free.driver import FreeBrowserDriver
from yt_hw.adapters.free.journal import FreeJournal
from yt_hw.adapters.free.ops import FreeOperations
from yt_hw.adapters.free.server import FreeControlServer
from yt_hw.adapters.free.state import (
    FreeSessionState,
    clear_session_state,
    utc_now_iso,
    write_session_state,
)
from yt_hw.adapters.yuketang.browser_session import BrowserSession
from yt_hw.config import DEFAULT_BROWSER_CHANNEL, DataPaths


def run_broker(*, home: Path, session_id: str, base_url: str, channel: str) -> int:
    """Run until closed, the browser disappears, or an error ends the session."""

    paths = DataPaths(home=home)
    session_dir = paths.free_sessions_dir / session_id
    journal = FreeJournal(session_dir, session_id)
    journal.record_event("session_started", channel=channel, base_url=base_url)
    browser = BrowserSession(
        paths.browser_profile_dir,
        base_url,
        headless=False,
        channel=channel,
        lock_owner="free",
        lock_session_id=session_id,
    )
    server: FreeControlServer | None = None
    state_written = False
    exit_code = 0
    try:
        browser.start()
        driver = FreeBrowserDriver(browser.context, session_dir)
        operations = FreeOperations(driver, journal, session_id=session_id)
        server = FreeControlServer(operations, session_id=session_id)
        state = FreeSessionState(
            session_id=session_id,
            pid=os.getpid(),
            port=server.port,
            token=server.token,
            started_at=utc_now_iso(),
            session_dir=str(session_dir.resolve()),
            profile_dir=str(paths.browser_profile_dir.resolve()),
            base_url=base_url,
        )
        write_session_state(paths, state)
        state_written = True
        server.serve()
    except BaseException as exc:
        exit_code = 1
        traceback.print_exc()
        print(
            f"[yt-hw free] session {session_id} failed: {type(exc).__name__}: {exc}",
            file=sys.stderr,
        )
        sys.stderr.flush()
    finally:
        if server is not None:
            with contextlib.suppress(Exception):
                server.close()
        with contextlib.suppress(Exception):
            browser.close()
        if state_written:
            with contextlib.suppress(Exception):
                clear_session_state(paths, session_id)
        with contextlib.suppress(Exception):
            journal.record_event("session_closed", exit_code=exit_code)
    return exit_code


def main(argv: Sequence[str] | None = None) -> int:
    parser = argparse.ArgumentParser(prog="yt-hw-free-broker")
    parser.add_argument("--home", required=True)
    parser.add_argument("--session-id", required=True)
    parser.add_argument("--base-url", required=True)
    parser.add_argument("--channel", default=DEFAULT_BROWSER_CHANNEL)
    parsed = parser.parse_args(list(argv) if argv is not None else None)
    return run_broker(
        home=Path(parsed.home).expanduser().resolve(),
        session_id=parsed.session_id,
        base_url=parsed.base_url,
        channel=parsed.channel,
    )


if __name__ == "__main__":
    raise SystemExit(main())
