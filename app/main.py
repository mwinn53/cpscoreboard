"""App factory. Run with: ``uvicorn --factory app.main:create_app``."""

from __future__ import annotations

import asyncio
import functools
import logging
import ssl
from contextlib import asynccontextmanager, suppress
from datetime import timedelta
from pathlib import Path

import httpx
from fastapi import FastAPI
from starlette.exceptions import HTTPException as StarletteHTTPException
from .static_files import CachedStaticFiles

from . import (admin_archive, admin_board, admin_config, admin_server, analysis_web, auth, branding, scoreboard_url,
               team_view, templating, web)
from .analysis_collector import AnalysisCollector
from .analysis_groups import sync_groups
from .analysis_store import AnalysisStore
from .archive import Archive
from .board_config import BoardConfig
from .outage import OutageMonitor
from .server_control import ServerControl
from .config import Settings
from .devices import DeviceStore
from .mail import Mailer, build_mailer
from .poller import Poller
from .sources import build_source
from .store import SnapshotStore
from .posting import Poster
from .secret_box import SecretBox
from .geo import Geo
from .team_detail import DetailPoller, DetailStore, OfficialDetailClient, build_detail_source

log = logging.getLogger(__name__)


@functools.cache
def tls_context() -> ssl.SSLContext:
    """The outbound HTTPS context, built once per process: loading the CA bundle takes ~0.4 s."""
    import certifi
    return ssl.create_default_context(cafile=certifi.where())


WARM_AFTER, WARM_ROUNDS = 90, 6   # seconds after startup; the newest data sets per division


async def _warm_reports(state, board) -> None:
    """Reports are cached in memory: after a restart, compute the newest ones so the first view is quick."""
    from .analysis import cached_report
    await asyncio.sleep(WARM_AFTER)
    store = state.analysis
    try:
        for division in await asyncio.to_thread(store.divisions):
            for info in (await asyncio.to_thread(store.rounds, division))[:WARM_ROUNDS]:
                await asyncio.to_thread(cached_report, store, info, board.default_state or "GA")
    except Exception:
        log.exception("Couldn't pre-compute the analysis reports")

def create_app(settings: Settings | None = None, mailer: Mailer | None = None) -> FastAPI:
    settings = settings or Settings()
    templating.set_timezone(settings.display_timezone)
    logging.basicConfig(level=settings.log_level.upper(),
                        format="%(asctime)s %(levelname)s %(name)s: %(message)s")

    @asynccontextmanager
    async def lifespan(app: FastAPI):
        client = httpx.AsyncClient(timeout=30.0, follow_redirects=True, verify=tls_context(),
                                   headers={"User-Agent": settings.user_agent})
        source = build_source(settings, client)
        store = SnapshotStore(settings.effective_database_url)
        app.state.devices = DeviceStore(store, timedelta(days=settings.device_lifetime_days))
        board = BoardConfig(store)
        board.seed(settings.watch_team_list, settings.collect_locations, settings.collect_divisions,
                   settings.default_division, settings.default_state, settings.watch_label,
                   settings.watch_school)
        app.state.board = board
        app.state.branding = branding.Branding(store)
        archive = None
        if settings.archive_enabled and settings.scrape_mode.value != "replay":
            archive = Archive(settings.data_dir / "archive", settings.display_timezone)
        app.state.archive = archive
        archive_copy = copy_task = None
        if archive is not None and settings.archive_bucket:
            from .archive_s3 import ArchiveCopy
            archive_copy = ArchiveCopy(archive, settings.archive_bucket, settings.aws_region,
                                       interval=settings.archive_sync_minutes * 60)
            copy_task = asyncio.create_task(archive_copy.run(), name="archive-copy")
        app.state.archive_copy = archive_copy
        monitor = None
        if settings.scrape_mode.value != "replay":
            monitor = OutageMonitor(board, app.state.mailer, settings.admin_notify_email, settings.site_title,
                                    settings.public_url, grace=timedelta(hours=settings.outage_grace_hours),
                                    threshold=timedelta(hours=settings.outage_alert_hours))
        app.state.monitor = monitor
        app.state.server_control = ServerControl(settings.aws_region, settings.aws_instance_id,
                                                 settings.data_volume_id)
        from zoneinfo import ZoneInfo
        poster = Poster(store, board, SecretBox(settings.secrets_key), client, ZoneInfo(settings.display_timezone))
        app.state.poster = poster
        from .analysis_ai import AiNarratives
        app.state.ai = AiNarratives(store, board, SecretBox(settings.secrets_key))
        poller = Poller(source, settings.poll_interval, board.collection_filter(), store=store, archive=archive,
                        monitor=monitor, poster=poster)
        poller.restore()
        from .admin_config import apply_polling
        apply_polling(board, poller, settings.poll_interval)
        app.state.poller = poller
        app.state.store = store
        task = asyncio.create_task(poller.run(), name="poller")
        detail = detail_task = None
        detail_source = build_detail_source(settings, client, getattr(source, "directory", None))             if settings.detail_enabled else None
        if detail_source is not None:
            detail = DetailPoller(detail_source, DetailStore(store), settings.detail_interval,
                                  watched=lambda: board.watchlist,
                                  play_time=lambda n: t.play_time if (t := poller.state.by_number.get(n)) else None)
            detail.restore()
            detail_task = asyncio.create_task(detail.run(), name="detail")
        app.state.detail = detail
        geo = geo_task = None
        if settings.geoip_enabled and settings.scrape_mode.value != "replay":
            geo = Geo(settings.data_dir / "geoip")
            geo_task = asyncio.create_task(geo.run(client), name="geoip")
        app.state.geo = geo
        # Team pages read any team's per-image detail from the public scoreboard (not in replay).
        app.state.official = OfficialDetailClient(client, settings.scoreboard_url) \
            if settings.scrape_mode.value != "replay" else None
        app.state.http = client
        # An address saved on /admin/config overrides SCOREBOARD_URL (tasks haven't run yet).
        if (url := scoreboard_url.effective(board, settings.scoreboard_url)) != settings.scoreboard_url:
            scoreboard_url.apply(app.state, url)
        # Analysis: data sets (always readable); the collector needs the live board.
        app.state.analysis = AnalysisStore(store)
        await asyncio.to_thread(sync_groups, app.state.analysis, board)  # board changes since a team was collected
        collector = collector_task = None
        if settings.scrape_mode.value != "replay":
            collector = AnalysisCollector(app.state.analysis, board, client, lambda: poller.full_board,
                                          lambda: scoreboard_url.effective(board, settings.scoreboard_url))
            collector_task = asyncio.create_task(collector.run(), name="analysis-collector")
        app.state.collector = collector
        warm_task = asyncio.create_task(_warm_reports(app.state, board), name="warm-reports")
        log.info("Started in %s mode (%s); collecting %s; database %s; email via %s; access control %s",
                 settings.app_env, source.description, poller.collect.describe(),
                 store.engine.url.render_as_string(), app.state.mailer.description,
                 "ON" if settings.auth_enabled else "OFF")
        if settings.auth_enabled and not settings.admin_bootstrap_token:
            log.warning("ADMIN_BOOTSTRAP_TOKEN is not set, so nobody can claim admin at /admin/claim")
        try:
            yield
        finally:
            for t in (task, detail_task, geo_task, collector_task, warm_task, copy_task):
                if t is not None:
                    t.cancel()
                    with suppress(asyncio.CancelledError):
                        await t
            if collector is not None:
                await collector.drain()
            await poller.drain()
            await source.aclose()
            await client.aclose()
            store.close()

    dev = settings.app_env == "dev"
    app = FastAPI(title="CyberPatriot Scoreboard", lifespan=lifespan, redoc_url=None,
                  docs_url="/api/docs" if dev else None, openapi_url="/openapi.json" if dev else None)
    app.state.settings = settings
    app.state.mailer = mailer or build_mailer(settings)
    app.add_exception_handler(auth.NotAllowed, auth.not_allowed_handler)
    app.add_exception_handler(StarletteHTTPException, auth.http_error_handler)
    app.mount("/static", CachedStaticFiles(directory=Path(__file__).parent / "static"), name="static")
    app.include_router(web.public_router)
    app.include_router(branding.router)
    app.include_router(auth.router)
    app.include_router(admin_board.router)
    app.include_router(admin_config.router)
    app.include_router(analysis_web.router)
    app.include_router(admin_archive.router)
    app.include_router(admin_server.router)
    app.include_router(team_view.router)
    app.include_router(web.router)
    return app
