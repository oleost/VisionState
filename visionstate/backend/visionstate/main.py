"""FastAPI application: REST API plus the static frontend, served through HA Ingress (or on its own port
outside Home Assistant)."""

from __future__ import annotations

import asyncio
import ipaddress
import logging
from contextlib import asynccontextmanager

from fastapi import FastAPI, Request
from fastapi.responses import FileResponse, JSONResponse
from fastapi.staticfiles import StaticFiles
from starlette.responses import Response
from starlette.types import Scope

from . import backup
from .api import advice as advice_api
from .api import backup as backup_api
from .api import benchmark as benchmark_api
from .api import cameras, faces, history, imports, review, samples, sensors, system, teach
from .api import esphome as esphome_api
from .api import plates as plates_api
from .api import sounds as sounds_api
from .api.common import API_PREFIX
from .db import Database
from .engine import Runtime
from .settings import BACKUP, INGRESS_PROXY_IP, LOCAL_HOST_NAMES, RUNTIME, VERSION, Settings, load_settings

log = logging.getLogger("visionstate")

WATCHDOG_PATH = f"{API_PREFIX}/alive"  # config.yaml "watchdog"


class HashedAssets(StaticFiles):
    """The built UI's scripts, styles and fonts: Vite puts a hash of the content in each name, so
    a browser keeps them instead of asking again every time the panel opens (index.html is never
    kept: it names the current ones)."""

    async def get_response(self, path: str, scope: Scope) -> Response:
        response = await super().get_response(path, scope)
        if response.status_code == 200:
            response.headers["Cache-Control"] = "public, max-age=31536000, immutable"
        return response


def client_allowed(host: str, networks: list[ipaddress.IPv4Network | ipaddress.IPv6Network]) -> bool:
    """Whether a request from ``host`` may come in: from the container itself (its healthcheck) always,
    else one in ``networks``. The machine Docker runs on comes as Docker's own address, not as loopback."""
    try:
        address = ipaddress.ip_address(host)
    except ValueError:
        return False  # no address (a Unix socket, a test client without one)
    if isinstance(address, ipaddress.IPv6Address) and address.ipv4_mapped:
        address = address.ipv4_mapped  # an IPv4 client on a dual-stack socket
    return address.is_loopback or any(address in network for network in networks)


def host_allowed(host_header: str, names: frozenset[str]) -> bool:
    """Whether a request was sent to a name of ours: an address, localhost, or one of ``names``.

    Against DNS rebinding: a web page whose own name is pointed at this machine reaches it from the
    visitor's browser, so from an allowed address, but its requests carry the page's name.
    """
    host = host_header.strip().lower()
    if host.startswith("["):  # [IPv6]:port
        host = host[1 : host.find("]")] if "]" in host else ""
    elif host.count(":") == 1:  # name:port or IPv4:port
        host = host.split(":")[0]
    host = host.rstrip(".")
    if not host:
        return False
    try:
        ipaddress.ip_address(host)
    except ValueError:
        return host in LOCAL_HOST_NAMES or host in names
    return True


def create_app(settings: Settings | None = None) -> FastAPI:
    settings = settings or load_settings()
    settings.ensure_dirs()

    @asynccontextmanager
    async def lifespan(app: FastAPI):
        backup.clean_leftovers(settings)  # a restore cut off by a stop
        db = Database(settings.db_path)
        db.init()
        app.state.runtime = Runtime(settings, db)
        await app.state.runtime.start()
        log.info("VisionState %s started", VERSION)
        yield
        # A restored backup runs on a runtime (and database) of its own: stop the one there is now.
        await app.state.runtime.stop()
        app.state.runtime.db.engine.dispose()  # close SQLite connections cleanly on shutdown

    app = FastAPI(title="VisionState", version=VERSION, lifespan=lifespan)

    app.state.ready = asyncio.Event()  # cleared while a restore swaps the data (api/backup.py)
    app.state.ready.set()

    @app.middleware("http")
    async def while_restoring(request: Request, call_next):
        # A restore swaps the data under a stopped runtime for a few seconds: requests wait for
        # the new runtime instead of failing. Not the watchdog's: it gives up after a few seconds.
        ready: asyncio.Event = request.app.state.ready
        path = request.url.path
        if not ready.is_set() and path.startswith("/api/") and path != WATCHDOG_PATH:
            try:
                await asyncio.wait_for(ready.wait(), BACKUP["hold_requests_s"])
            except TimeoutError:
                return JSONResponse({"detail": "Restoring a backup, try again in a moment"}, status_code=503)
        return await call_next(request)

    if settings.is_supervised:

        @app.middleware("http")
        async def ingress_only(request: Request, call_next):
            # Under Home Assistant only the Ingress proxy may talk to us.
            client = request.client.host if request.client else ""
            if client not in (INGRESS_PROXY_IP, "127.0.0.1"):
                return JSONResponse({"detail": "Forbidden"}, status_code=403)
            return await call_next(request)

    else:
        networks = settings.allowed_networks
        names = settings.allowed_host_names
        refused: set[tuple[str, str]] = set()  # logged once each, to show what to add when a visitor is shut out

        def refuse(what: str, value: str, variable: str) -> JSONResponse:
            if (what, value) not in refused and len(refused) < RUNTIME["refused_logged"]:
                refused.add((what, value))
                log.warning("Refused a request %s %s: not in %s", what, value or "(none)", variable)
            return JSONResponse({"detail": "Forbidden"}, status_code=403)

        @app.middleware("http")
        async def outside_home_assistant(request: Request, call_next):
            # No login outside Home Assistant: the request must be sent to a name of ours (DNS rebinding)
            # and, with VISIONSTATE_ALLOWED_CLIENTS, come from one of those.
            host = request.headers.get("host", "")
            if not host_allowed(host, names):
                return refuse("for", host, "VISIONSTATE_ALLOWED_HOSTS")
            client = request.client.host if request.client else ""
            if networks and not client_allowed(client, networks):
                return refuse("from", client, "VISIONSTATE_ALLOWED_CLIENTS")
            return await call_next(request)

        if not networks:
            log.warning(
                "VisionState has no login outside Home Assistant: anyone who can reach port %s can use it. "
                "Set VISIONSTATE_ALLOWED_CLIENTS or put it behind a reverse proxy with a login.",
                settings.port,
            )

    app.include_router(system.router)
    app.include_router(benchmark_api.router)
    app.include_router(cameras.router)
    app.include_router(review.router)
    app.include_router(advice_api.router)
    app.include_router(history.router)
    app.include_router(imports.router)
    app.include_router(backup_api.router)
    app.include_router(sensors.router)
    app.include_router(samples.router)
    app.include_router(teach.router)
    app.include_router(faces.router)
    app.include_router(faces.people_router)
    app.include_router(plates_api.router)
    app.include_router(sounds_api.router)
    app.include_router(esphome_api.router)

    frontend = settings.frontend_dir.resolve()
    index = frontend / "index.html"
    if index.exists():
        app.mount("/assets", HashedAssets(directory=frontend / "assets"), name="assets")

        @app.get("/{path:path}", include_in_schema=False)
        async def spa(path: str):
            candidate = (frontend / path).resolve()
            if path and frontend in candidate.parents and candidate.is_file():
                return FileResponse(candidate)
            return FileResponse(index, headers={"Cache-Control": "no-cache"})

    return app
