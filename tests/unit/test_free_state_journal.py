from __future__ import annotations

import hashlib
import json
import os
import subprocess
import sys
from pathlib import Path

from yt_hw.adapters.free.journal import (
    FreeJournal,
    redact_url,
    redact_urls_in_text,
    sha256_text,
    summarize_args,
)
from yt_hw.adapters.free.state import (
    FreeSessionState,
    clear_session_state,
    discard_invalid_session_state,
    new_session_id,
    read_session_state,
    write_session_state,
)
from yt_hw.adapters.profile_lock import process_exists, profile_lock_path
from yt_hw.config import DataPaths


def _state(pid: int = 4242) -> FreeSessionState:
    return FreeSessionState(
        session_id="20261226T000000Z-abcd1234",
        pid=pid,
        port=51234,
        token="secret-token",
        started_at="2026-12-26T00:00:00.000Z",
        session_dir="C:/fake/free/sessions/s1",
        profile_dir="C:/fake/chrome-profile",
        base_url="https://www.yuketang.cn",
    )


def test_session_state_round_trip_and_owner_only_clear(tmp_path: Path) -> None:
    paths = DataPaths(home=tmp_path)
    state = _state()
    write_session_state(paths, state)

    assert read_session_state(paths) == state
    raw = paths.free_session_file.read_text(encoding="utf-8")
    assert "secret-token" in raw  # the private file is the client's credential source

    assert clear_session_state(paths, "another-session") is False
    assert read_session_state(paths) == state
    assert clear_session_state(paths, state.session_id) is True
    assert read_session_state(paths) is None
    assert clear_session_state(paths, state.session_id) is False


def test_invalid_session_state_is_discarded(tmp_path: Path) -> None:
    paths = DataPaths(home=tmp_path)
    paths.free_session_file.parent.mkdir(parents=True)
    paths.free_session_file.write_text("{not json", encoding="utf-8")

    assert read_session_state(paths) is None
    discard_invalid_session_state(paths)
    assert not paths.free_session_file.exists()


def test_session_id_is_filesystem_safe_and_unique() -> None:
    first = new_session_id()
    second = new_session_id()
    assert first != second
    assert first.count("-") == 1
    assert all(part.isalnum() for part in first.split("-"))


def test_process_exists_for_live_and_exited_local_process() -> None:
    assert process_exists(os.getpid()) is True
    child = subprocess.Popen([sys.executable, "-c", "pass"])
    child.wait(timeout=10)
    assert process_exists(child.pid) is False
    assert process_exists(0) is False


def test_data_paths_share_default_profile_but_keep_free_state_separate(
    tmp_path: Path,
) -> None:
    paths = DataPaths(home=tmp_path)
    assert paths.free_dir == tmp_path / "free"
    assert paths.browser_profile_dir == tmp_path / "chrome-profile"
    assert profile_lock_path(paths.browser_profile_dir) == tmp_path / "chrome-profile.lock"
    assert not hasattr(paths, "free_profile_dir")
    assert paths.free_sessions_dir == tmp_path / "free" / "sessions"
    assert paths.free_session_file == tmp_path / "free" / "session.json"
    assert paths.free_broker_log == tmp_path / "free" / "broker.log"
    assert paths.database_path != paths.free_session_file


def test_redact_url_drops_query_fragment_and_userinfo() -> None:
    assert (
        redact_url("https://www.yuketang.cn/v2/web/index?token=secret#frag")
        == "https://www.yuketang.cn/v2/web/index"
    )
    assert (
        redact_url("https://user:pass@example.invalid/path?x=1") == "https://example.invalid/path"
    )
    assert redact_url("about:blank") == "about:blank"
    assert redact_url(None) is None
    assert redact_url("") is None


def test_summarize_args_hashes_content_and_redacts_urls() -> None:
    summary = summarize_args(
        "fill",
        {"ref": "e3", "text": "秘密答案", "button": "left", "full_page": True},
    )
    assert summary["ref"] == "e3"
    assert summary["button"] == "left"
    assert summary["full_page"] is True
    assert summary["text_chars"] == 4
    assert summary["text_sha256"] == sha256_text("秘密答案")
    assert "text" not in summary

    eval_summary = summarize_args("eval", {"script": "document.cookie"})
    assert "script" not in eval_summary
    assert eval_summary["script_sha256"] == sha256_text("document.cookie")
    assert "document.cookie" not in json.dumps(eval_summary)

    wait_summary = summarize_args("wait", {"selector": "#secret", "timeout_ms": 500})
    assert "selector" not in wait_summary
    assert wait_summary["selector_sha256"] == sha256_text("#secret")

    goto_summary = summarize_args("goto", {"url": "https://x.invalid/a?token=1"})
    assert goto_summary["url"] == "https://x.invalid/a"


def test_journal_records_redacted_calls_and_events(tmp_path: Path) -> None:
    session_dir = tmp_path / "sessions" / "sid-1"
    journal = FreeJournal(session_dir, "sid-1")
    journal.record_event("session_started", channel="chrome")
    journal.record_call(
        op="fill",
        args={"ref": "e1", "text": "秘密答案"},
        ok=True,
        url="https://www.yuketang.cn/lesson?token=secret#frag",
        duration_ms=12,
        summary={"filled": True},
    )
    journal.record_call(
        op="eval",
        args={"script": "document.cookie"},
        ok=False,
        url=None,
        duration_ms=3,
        error="E" * 800,
    )

    raw = journal.path.read_text(encoding="utf-8")
    assert "秘密答案" not in raw
    assert "document.cookie" not in raw
    assert "token=secret" not in raw
    records = [json.loads(line) for line in raw.splitlines()]
    assert records[0]["event"] == "session_started"
    assert records[0]["channel"] == "chrome"
    assert records[1]["op"] == "fill"
    assert records[1]["ok"] is True
    assert records[1]["url"] == "https://www.yuketang.cn/lesson"
    assert records[1]["args"]["text_chars"] == 4
    assert records[1]["summary"] == {"filled": True}
    assert records[2]["ok"] is False
    assert len(records[2]["error"]) == 600
    assert records[2]["args"]["script_chars"] == len("document.cookie")


def test_journal_error_messages_do_not_leak_url_queries(tmp_path: Path) -> None:
    journal = FreeJournal(tmp_path / "sid", "sid")
    journal.record_call(
        op="goto",
        args={"url": "https://example.invalid/lesson?token=secret"},
        ok=False,
        url=None,
        duration_ms=5,
        error=(
            "page.goto: net::ERR_CONNECTION_REFUSED at "
            "https://example.invalid/lesson?token=secret#frag (retry)"
        ),
    )
    record = json.loads(journal.path.read_text(encoding="utf-8").splitlines()[0])
    assert "token=secret" not in record["error"]
    assert "https://example.invalid/lesson" in record["error"]
    assert redact_urls_in_text("see https://x.invalid/a?b=1.") == "see https://x.invalid/a."


def test_screenshot_store_is_content_addressed_and_deduplicated(tmp_path: Path) -> None:
    journal = FreeJournal(tmp_path / "sid", "sid")
    data = b"\x89PNG\r\n\x1a\nfake-png-body"
    expected = hashlib.sha256(data).hexdigest()

    first_path, first_digest = journal.store_screenshot(data)
    second_path, second_digest = journal.store_screenshot(data)

    assert first_path == second_path == tmp_path / "sid" / "screenshots" / f"{expected}.png"
    assert first_digest == second_digest == expected
    assert first_path.read_bytes() == data
    assert sorted(path.name for path in first_path.parent.iterdir()) == [f"{expected}.png"]

    other_path, _ = journal.store_screenshot(b"another-png")
    assert other_path != first_path
    assert other_path.name == f"{hashlib.sha256(b'another-png').hexdigest()}.png"
