from __future__ import annotations

from pathlib import Path

import pytest
from tests.fakes import COURSE_A, COURSE_B, FakeGateway

from yt_hw.adapters.storage import SqliteStateStore
from yt_hw.application.usecases.course import (
    SETTING_SELECTED_COURSE,
    CourseService,
)
from yt_hw.domain.errors import ConfigError


def test_select_by_exact_id_when_name_fragment_ambiguous(tmp_path: Path) -> None:
    with SqliteStateStore(tmp_path / "state.db") as store:
        gateway = FakeGateway(store)
        twin = COURSE_B.model_copy(
            update={
                "classroom_id": "900002",
                "classroom_name": "测试课程-02班",
                "course_name": "测试课程",
                "sku_id": "200003",
            }
        )
        gateway.courses = [COURSE_A, twin]
        service = CourseService(gateway, store)
        with pytest.raises(ConfigError, match="匹配到多项"):
            service.select_course("测试课程")
        assert store.get_setting(SETTING_SELECTED_COURSE) is None
        chosen = service.select_course("900002")
        assert chosen.classroom_id == "900002"
        assert chosen.sku_id == "200003"
        assert service.get_selected_course().classroom_id == "900002"


def test_select_refreshes_detail_and_is_persisted(tmp_path: Path) -> None:
    with SqliteStateStore(tmp_path / "state.db") as store:
        gateway = FakeGateway(store)
        service = CourseService(gateway, store)
        assert service.try_get_selected_course() is None
        with pytest.raises(ConfigError, match="尚未选择课程"):
            service.get_selected_course()
        chosen = service.select_course("测试课程")
        assert chosen.classroom_id == "900001"
        assert chosen.sku_id == "200002"
        # Persist a detail-less raw row; the next read must refresh the SKU.
        raw = store.get_setting(SETTING_SELECTED_COURSE)
        assert raw is not None
        raw["sku_id"] = None
        store.set_setting(SETTING_SELECTED_COURSE, raw)
        refreshed = service.get_selected_course()
        assert refreshed.sku_id == "200002"
        persisted = store.get_setting(SETTING_SELECTED_COURSE)
        assert persisted is not None
        assert persisted["sku_id"] == "200002"


def test_select_rejects_unknown_query_and_blank(tmp_path: Path) -> None:
    with SqliteStateStore(tmp_path / "state.db") as store:
        gateway = FakeGateway(store)
        service = CourseService(gateway, store)
        with pytest.raises(ConfigError, match="没有匹配"):
            service.select_course("不存在的课程")
        with pytest.raises(ConfigError):
            service.select_course("   ")


def test_select_rejects_detail_without_sku(tmp_path: Path) -> None:
    with SqliteStateStore(tmp_path / "state.db") as store:
        gateway = FakeGateway(store)
        gateway.courses = [COURSE_B.model_copy(update={"sku_id": None})]
        service = CourseService(gateway, store)
        with pytest.raises(ConfigError, match="SKU"):
            service.select_course("另一门课")
        assert store.get_setting(SETTING_SELECTED_COURSE) is None
