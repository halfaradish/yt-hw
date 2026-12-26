"""Composition root: the only place that wires adapters to application services."""

from __future__ import annotations

import contextlib
import os
from pathlib import Path

from pydantic import ValidationError

from yt_hw.adapters.font import OutlineFontDecoder
from yt_hw.adapters.http import HttpxDownloader
from yt_hw.adapters.library_download import HttpLibraryDownloader
from yt_hw.adapters.library_extract import OfflineLibraryExtractor
from yt_hw.adapters.solver import AgentAnswerSolver, ManualSolver, OpenAICompatibleSolver
from yt_hw.adapters.storage import FileBlobStore, SqliteLibraryStore, SqliteStateStore
from yt_hw.adapters.system import SystemClock, SystemSleeper
from yt_hw.adapters.yuketang import BrowserSession, YuketangClient
from yt_hw.adapters.yuketang.library_gateway import (
    LazyLibraryGateway,
    YuketangLibraryGateway,
)
from yt_hw.application.ports.library import LibraryGateway
from yt_hw.application.ports.solver import AnswerSolver
from yt_hw.application.results import DoctorReport
from yt_hw.application.usecases.course import (
    SETTING_SELECTED_COURSE,
    CourseService,
)
from yt_hw.application.usecases.ingest import IngestService
from yt_hw.application.usecases.library import LibraryService
from yt_hw.application.usecases.planning import PlanService
from yt_hw.application.usecases.questions import QuestionsService
from yt_hw.application.usecases.reconcile import ReconcileService
from yt_hw.application.usecases.report import ReportService
from yt_hw.application.usecases.review import ReviewService
from yt_hw.application.usecases.run import RunService
from yt_hw.application.usecases.subjective import (
    SubjectivePreviewService,
    SubjectiveQuestionsService,
)
from yt_hw.application.usecases.subjective_workflow import (
    SubjectiveProposeService,
    SubjectiveReviewService,
    SubjectiveSubmitService,
)
from yt_hw.config import AppConfig, load_config
from yt_hw.domain.errors import (
    ConfigError,
    HumanInterventionRequired,
    LoginExpired,
    SessionUnavailable,
    YtHwError,
)
from yt_hw.domain.model.course import CourseSummary


def build_context(config: AppConfig | None = None) -> AppContext:
    """Create local state directories, migrate the DB and wire adapters."""

    resolved = config if config is not None else load_config()
    paths = resolved.paths
    paths.home.mkdir(parents=True, exist_ok=True)
    with contextlib.suppress(OSError):
        os.chmod(paths.home, 0o700)
    blobs = FileBlobStore(paths.blobs_dir)
    store = SqliteStateStore(paths.database_path)
    library_store = SqliteLibraryStore(paths.database_path)
    return AppContext(
        config=resolved,
        blob_store=blobs,
        store=store,
        library_store=library_store,
    )


class AppContext:
    """Lazily opens the browser only for commands that actually need the network."""

    def __init__(
        self,
        *,
        config: AppConfig,
        blob_store: FileBlobStore,
        store: SqliteStateStore,
        library_store: SqliteLibraryStore,
    ) -> None:
        self.config = config
        self.blob_store = blob_store
        self.store = store
        self.library_store = library_store
        self.clock = SystemClock()
        self.sleeper = SystemSleeper()
        self._decoder = OutlineFontDecoder()
        self._session: BrowserSession | None = None
        self._gateway: YuketangClient | None = None
        self._library_gateway: YuketangLibraryGateway | None = None
        self._library_downloader: HttpLibraryDownloader | None = None
        self._solver: AnswerSolver | None = None

    def __enter__(self) -> AppContext:
        return self

    def __exit__(self, exc_type: object, exc: object, traceback: object) -> None:
        self.close()

    def close(self) -> None:
        if isinstance(self._solver, OpenAICompatibleSolver):
            with contextlib.suppress(Exception):
                self._solver.close()
        self._solver = None
        self._gateway = None
        self._library_gateway = None
        if self._library_downloader is not None:
            self._library_downloader.close()
            self._library_downloader = None
        if self._session is not None:
            self._session.close()
            self._session = None
        with contextlib.suppress(Exception):
            self.store.close()
        with contextlib.suppress(Exception):
            self.library_store.close()

    def _ensure_session(self) -> BrowserSession:
        if self._session is not None:
            return self._session
        session = BrowserSession(
            self.config.paths.browser_profile_dir,
            self.config.base_url,
            headless=self.config.headless,
            channel=self.config.browser_channel,
        )
        try:
            session.start()
        except BaseException:
            session.close()
            raise
        self._session = session
        return session

    def open_gateway(self, *, require_ready: bool = True) -> YuketangClient:
        """Start the persistent browser session on first use and check login state."""

        if self._gateway is not None:
            if require_ready:
                self._gateway.ensure_ready()
            return self._gateway
        try:
            session = self._ensure_session()
            gateway = YuketangClient(
                session=session,
                downloader=HttpxDownloader(),
                blob_store=self.blob_store,
                decoder=self._decoder,
                clock=self.clock,
            )
        except BaseException:
            self._gateway = None
            raise
        self._gateway = gateway
        if require_ready:
            gateway.ensure_ready()
        return gateway

    def login(self, *, timeout_s: int = 900) -> bool:
        """Open a visible profile for human QR login; never bypasses a challenge."""

        self.close_browser()
        return BrowserSession.interactive_login(
            self.config.paths.browser_profile_dir,
            self.config.base_url,
            timeout_s=timeout_s,
            channel=self.config.browser_channel,
        )

    def close_browser(self) -> None:
        self._gateway = None
        self._library_gateway = None
        if self._session is not None:
            self._session.close()
            self._session = None

    def course_service(self) -> CourseService:
        return CourseService(self.open_gateway(), self.store)

    def plan_service(self) -> PlanService:
        return PlanService(self.open_gateway(), self.clock)

    def ingest_service(self) -> IngestService:
        return IngestService(self.open_gateway(), self.store, self.clock)

    def questions_service(self) -> QuestionsService:
        return QuestionsService(
            self.open_gateway(),
            self.store,
            self.blob_store,
            self.clock,
        )

    def subjective_questions_service(self) -> SubjectiveQuestionsService:
        return SubjectiveQuestionsService(
            self.open_gateway(),
            self.store,
            self.blob_store,
            self.clock,
        )

    def subjective_preview_service(self) -> SubjectivePreviewService:
        return SubjectivePreviewService(
            self.store,
            self.blob_store,
            self.clock,
            self.config.paths.previews_dir,
        )

    def subjective_propose_service(self) -> SubjectiveProposeService:
        return SubjectiveProposeService(
            self.store,
            self.subjective_preview_service(),
            self.clock,
        )

    def subjective_review_service(self) -> SubjectiveReviewService:
        return SubjectiveReviewService(self.store, self.blob_store, self.clock)

    def subjective_submit_service(self) -> SubjectiveSubmitService:
        return SubjectiveSubmitService(
            self.open_gateway(),
            self.store,
            self.blob_store,
            self.clock,
            self.sleeper,
        )

    def review_service(self) -> ReviewService:
        return ReviewService(self.store, self.clock)

    def reconcile_service(self) -> ReconcileService:
        return ReconcileService(self.open_gateway(), self.store, self.clock)

    def report_service(self) -> ReportService:
        return ReportService(self.store, self.clock)

    def open_library_gateway(self) -> LibraryGateway:
        if self._library_gateway is None:
            self._library_gateway = YuketangLibraryGateway(self._ensure_session())
        return self._library_gateway

    def library_service(self) -> LibraryService:
        if self._library_downloader is None:
            self._library_downloader = HttpLibraryDownloader(
                self.blob_store,
                timeout_s=self.config.library_timeout_s,
            )
        return LibraryService(
            gateway=LazyLibraryGateway(self.open_library_gateway),
            store=self.library_store,
            blobs=self.blob_store,
            downloader=self._library_downloader,
            extractor=OfflineLibraryExtractor(),
            clock=self.clock,
            max_file_bytes=self.config.library_max_file_bytes,
            max_sync_bytes=self.config.library_max_sync_bytes,
            max_resources=self.config.library_max_resources,
        )

    def build_solver(
        self,
        choice: str = "auto",
        *,
        answers_path: Path | None = None,
    ) -> AnswerSolver:
        """Resolve ``auto|llm|manual|agent`` with explicit input errors."""

        selected = choice.strip().lower()
        if selected not in {"auto", "llm", "manual", "agent"}:
            raise ConfigError("--solver 只能是 auto、llm、manual 或 agent")
        if selected == "manual" and answers_path is None:
            raise ConfigError("--solver manual 需要同时提供 --answers <答案单.json>")
        if selected == "agent" and answers_path is None:
            raise ConfigError("--solver agent 需要同时提供 --answers <答案单.json>")
        if selected == "llm" and answers_path is not None:
            raise ConfigError("--answers 只能与 --solver manual、agent 或 auto 一起使用")

        solver: AnswerSolver
        if answers_path is not None and selected == "agent":
            solver = AgentAnswerSolver(answers_path)
        elif answers_path is not None and selected in {"auto", "manual"}:
            solver = ManualSolver(answers_path)
        elif selected in {"auto", "llm"}:
            api_key, base_url, model = self.config.require_llm()
            solver = OpenAICompatibleSolver(
                api_key,
                base_url,
                model,
                timeout_s=self.config.llm_timeout_s,
                blob_store=self.blob_store,
            )
        else:
            raise ConfigError("未选择可用的求解器")
        self._solver = solver
        return solver

    def run_service(self, solver: AnswerSolver) -> RunService:
        return RunService(
            self.open_gateway(),
            self.store,
            self.clock,
            self.sleeper,
            self.config.policy,
            solver,
        )

    def doctor_report(self) -> DoctorReport:
        """Collect local health, browser reachability and auth state without posting."""

        database_ok = True
        try:
            self.store.get_setting("doctor.probe")
        except Exception:
            database_ok = False

        browser_ok = False
        session_ok = False
        session_error: str | None = None
        try:
            gateway = self.open_gateway()
            browser_ok = True
            session_ok = gateway.check_session()
            if not session_ok:
                session_error = "登录态检查未通过；请运行 yt-hw login"
        except HumanInterventionRequired as exc:
            browser_ok = self._session is not None
            session_error = str(exc)
        except LoginExpired as exc:
            browser_ok = self._session is not None
            session_error = str(exc)
        except (SessionUnavailable, YtHwError) as exc:
            browser_ok = self._session is not None
            session_error = str(exc)

        selected: CourseSummary | None = None
        raw_course = self.store.get_setting(SETTING_SELECTED_COURSE)
        if raw_course is not None:
            try:
                selected = CourseSummary.model_validate(raw_course)
            except ValidationError:
                selected = None

        pending = 0
        for item in ReviewService(self.store, self.clock).list_items(
            self.config.policy, limit=1000
        ):
            if item.decision is not None and item.decision.requires_confirmation:
                pending += 1
        return DoctorReport(
            home=str(self.config.paths.home),
            database_ok=database_ok,
            browser_ok=browser_ok,
            session_ok=session_ok,
            session_error=session_error,
            selected_course=selected,
            pending_confirmations=pending,
            unresolved_attempts=len(self.store.list_unsettled_attempts()),
        )
