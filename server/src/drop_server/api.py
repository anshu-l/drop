"""HTTP API (/api/v1) and static PWA hosting."""

from __future__ import annotations

import asyncio
import contextlib
import json
import logging
import os
import time
from pathlib import Path

from starlette.applications import Starlette
from starlette.requests import ClientDisconnect, Request
from starlette.responses import JSONResponse, Response
from starlette.routing import Mount, Route
from starlette.staticfiles import StaticFiles

from . import __version__ as _pkg_version  # noqa: F401
from . import auth, storage, tailscale
from .config import Config
from .db import Database
from .notify import Notifier
from .power import Awake
from .tailscale import RouteCache
from .transfers import TransferError, TransferService

log = logging.getLogger("drop.api")
API_VERSION = 1
MAX_JSON = 256 * 1024

CSP = (
    "default-src 'self'; script-src 'self' 'wasm-unsafe-eval'; style-src 'self'; img-src 'self' data: blob:; "
    "connect-src 'self'; manifest-src 'self'; worker-src 'self'; base-uri 'none'; form-action 'self'; "
    "frame-ancestors 'none'"
)


def err(e: TransferError) -> JSONResponse:
    return JSONResponse(e.to_dict(), status_code=e.status)


def client_ip(request: Request) -> str | None:
    # tailscale serve proxies from 127.0.0.1 and sets X-Forwarded-For to the phone's tailnet address.
    xff = request.headers.get("x-forwarded-for")
    if xff:
        return xff.split(",")[0].strip()
    return request.client.host if request.client else None


def content_length(request: Request) -> int | None:
    cl = request.headers.get("content-length")
    if cl is None:
        return None
    if not cl.isdigit():
        raise TransferError(400, "bad_request", "Bad Content-Length.", "")
    return int(cl)


async def read_json(request: Request) -> dict:
    cl = content_length(request)
    if cl and cl > MAX_JSON:
        raise TransferError(413, "too_large", "Request too large.", "")
    body = b""
    async for piece in request.stream():
        body += piece
        if len(body) > MAX_JSON:
            raise TransferError(413, "too_large", "Request too large.", "")
    try:
        data = json.loads(body or b"{}")
    except (json.JSONDecodeError, UnicodeDecodeError):
        raise TransferError(400, "bad_json", "Malformed request.", "Update the Drop app.")
    if not isinstance(data, dict):
        raise TransferError(400, "bad_json", "Malformed request.", "Update the Drop app.")
    return data


class App:
    def __init__(self, cfg: Config):
        self.cfg = cfg
        self.db = Database(cfg.db_path)
        self.notifier = Notifier(enabled=cfg.notify, batch_delay=cfg.notify_batch_delay)
        self.awake = Awake(enabled=cfg.caffeinate, idle=cfg.awake_idle)
        self.svc = TransferService(cfg, self.db, notifier=self.notifier, awake=self.awake)
        self.routes = RouteCache()
        self._key_warned: str | None = None  # the day the Tailscale key reminder was last sent
        self._tasks: list[asyncio.Task] = []
        self.started = time.time()
        self._token_cache: dict[str, tuple[str, float]] = {}

    # ----------------------------------------------------------------- auth
    async def device(self, request: Request) -> str:
        h = request.headers.get("authorization", "")
        token = h[7:].strip() if h.lower().startswith("bearer ") else ""
        if not token:
            raise TransferError(401, "not_paired", "This phone is not paired with the Mac.",
                                "On the Mac, open the Drop app, click Pair a Phone… and enter the code here.")
        cached = self._token_cache.get(token)
        if cached and time.monotonic() - cached[1] < 60:
            return cached[0]
        dev = await self.db.run(auth.device_for_token, token)
        if not dev:
            raise TransferError(401, "not_paired", "The Mac does not recognise this phone (pairing removed?).",
                                "On the Mac, open the Drop app, click Pair a Phone… and pair again.")
        self._token_cache[token] = (dev, time.monotonic())
        return dev

    # ----------------------------------------------------------------- handlers
    async def health(self, request: Request):
        return JSONResponse({"ok": True, "app": "drop", "api": API_VERSION, "version": _pkg_version,
                             "uptime": round(time.time() - self.started)})

    async def pair(self, request: Request):
        try:
            # JSON only: a web page elsewhere can't send a JSON POST to this origin without a CORS preflight,
            # so pages open in the Mac's browser can't guess codes against loopback.
            if not request.headers.get("content-type", "").startswith("application/json"):
                raise TransferError(415, "json_required", "Send JSON.", "")
            data = await read_json(request)
            try:
                dev, token = await self.db.run(auth.redeem_pair_code, str(data.get("code", "")),
                                               str(data.get("device_name", ""))[:100])
            except auth.PairError as e:
                await asyncio.sleep(1.0)  # slow down guessing
                raise TransferError(403, "pair_failed", str(e), "Check the code on the Mac, or click Pair a Phone… again.")
            log.info("paired", extra={"device": dev})
            if self.notifier:
                self.notifier.info("A phone was paired with Drop.")
            return JSONResponse({"device_id": dev, "token": token})
        except TransferError as e:
            return err(e)

    async def status(self, request: Request):
        try:
            await self.device(request)
        except TransferError as e:
            return err(e)
        dest_ok = self.svc.dest_available()
        root = Path(self.cfg.dest_root if dest_ok else self.cfg.fallback_root)
        route = await asyncio.to_thread(self.routes.route, client_ip(request))
        st = self.svc.stats
        return JSONResponse({
            "api": API_VERSION,
            "version": _pkg_version,
            "tuning": {"chunk_size": self.cfg.chunk_size, "parallel": self.cfg.parallel},
            "destination": {
                "available": dest_ok,
                "path": str(self.cfg.dest_root),
                "fallback": str(self.cfg.fallback_root),
                "missing_drive": self.cfg.missing_drive,
                "free_bytes": storage.free_bytes(root),
            },
            "route": route,
            "awake": self.awake.active,
            "stats": st.__dict__,
        })

    async def create(self, request: Request):
        try:
            dev = await self.device(request)
            data = await read_json(request)
            return JSONResponse(await self.svc.create(dev, data))
        except TransferError as e:
            return err(e)

    async def get_upload(self, request: Request):
        try:
            await self.device(request)
            return JSONResponse(await self.svc.get(request.path_params["tid"]))
        except TransferError as e:
            return err(e)

    async def query(self, request: Request):
        try:
            await self.device(request)
            data = await read_json(request)
            ids = data.get("transfer_ids") or []
            if not isinstance(ids, list):
                raise TransferError(400, "bad_json", "transfer_ids must be a list", "")
            return JSONResponse({"uploads": await self.svc.query(ids)})
        except TransferError as e:
            return err(e)

    async def put_chunk(self, request: Request):
        tid = request.path_params["tid"]
        try:
            await self.device(request)
            try:
                idx = int(request.path_params["idx"])
            except ValueError:
                raise TransferError(400, "bad_chunk_index", "Bad chunk index.", "")
            cl = content_length(request)
            if cl is not None and cl > self.cfg.max_chunk_size:
                raise TransferError(413, "too_large", "Chunk too large.", "")
            res = await self.svc.put_chunk(tid, idx, request.headers.get("x-chunk-sha256", ""), request.stream())
            return JSONResponse(res)
        except TransferError as e:
            return err(e)
        except ClientDisconnect:
            log.info("chunk_disconnect", extra={"tid": tid})
            return Response(status_code=499)

    async def complete(self, request: Request):
        try:
            await self.device(request)
            data = await read_json(request)
            return JSONResponse(await self.svc.complete(request.path_params["tid"], str(data.get("sha256", ""))))
        except TransferError as e:
            return err(e)

    async def cancel(self, request: Request):
        try:
            await self.device(request)
            return JSONResponse(await self.svc.cancel(request.path_params["tid"]))
        except TransferError as e:
            return err(e)

    async def sink(self, request: Request):
        """Baseline for the speed target: a plain upload that is read and discarded."""
        try:
            await self.device(request)
        except TransferError as e:
            return err(e)
        t0 = time.monotonic()
        n = 0
        try:
            async for piece in request.stream():
                n += len(piece)
        except ClientDisconnect:
            return Response(status_code=499)
        return JSONResponse({"bytes": n, "seconds": time.monotonic() - t0})

    async def route(self, request: Request):
        try:
            await self.device(request)
        except TransferError as e:
            return err(e)
        return JSONResponse(await asyncio.to_thread(self.routes.route, client_ip(request)))

    # ----------------------------------------------------------------- lifecycle
    async def _housekeeping(self):
        # Shortly after start (e.g. after login), then hourly: an expired key matters at once.
        await asyncio.sleep(min(60.0, self.cfg.sweep_interval))
        await self.check_keys()
        while True:
            await asyncio.sleep(self.cfg.sweep_interval)
            try:
                await self.svc.expire_sweep()
                await self.svc.publish_held()
            except Exception:
                log.exception("housekeeping_error")
            await self.check_keys()

    async def check_keys(self, now: float | None = None) -> str | None:
        """Once a day, from 14 days before a Tailscale key expires (and after), say so on the Mac: an expired
        key silently cuts the phone off from Drop. Returns the message sent, if any."""
        try:
            st = await asyncio.to_thread(tailscale.run_json, ["status", "--json"])
            soon = [k for k in tailscale.key_expiries(st, now)
                    if k["days"] <= tailscale.KEY_NOTIFY_DAYS or k["expired"]]
        except Exception:
            log.exception("key_check_error")
            return None
        if not soon:
            return None
        day = time.strftime("%Y-%m-%d", time.localtime(now))
        if self._key_warned == day:
            return None
        self._key_warned = day
        msg = tailscale.key_message(soon[0])
        log.warning("tailscale_key_expiring", extra={"device": soon[0]["device"], "days": soon[0]["days"]})
        self.notifier.info(msg)
        return msg

    async def _drive_watch(self):
        was = self.svc.dest_available()
        while True:
            await asyncio.sleep(5 if not self.cfg.test_hooks else 0.5)
            now = self.svc.dest_available()
            if now and not was:
                log.info("destination_returned")
            if now:
                # Level-triggered: publish whatever is held whenever the drive is present.
                try:
                    if await self.svc.held_count():
                        await self.svc.publish_held()
                except Exception:
                    log.exception("held_publish_error")
            if was and not now:
                log.warning("destination_missing", extra={"path": str(self.cfg.dest_root)})
                self.notifier.info(f"Destination drive is not connected. "
                                   f"{'Files go to ' + str(self.cfg.fallback_root) if self.cfg.missing_drive == 'fallback' else 'Files are held safely on the Mac.'}")
            was = now

    @contextlib.asynccontextmanager
    async def lifespan(self, app):
        report = await self.svc.recover()
        await self.svc.expire_sweep()
        log.info("server_started", extra={"port": self.cfg.port, "recovery": report})

        async def has_work():
            return bool(self.svc._verify_tasks)

        self._tasks = [
            asyncio.create_task(self._housekeeping()),
            asyncio.create_task(self._drive_watch()),
            asyncio.create_task(self.awake.run(has_work)),
        ]
        try:
            yield
        finally:
            for t in self._tasks:
                t.cancel()
            for t in list(self.svc._verify_tasks.values()):
                with contextlib.suppress(Exception):
                    await asyncio.wait_for(asyncio.shield(t), 30)
            self.awake.release()
            self.db.close()
            log.info("server_stopped")

    def build(self) -> Starlette:
        api = [
            Route("/health", self.health, methods=["GET"]),
            Route("/pair", self.pair, methods=["POST"]),
            Route("/status", self.status, methods=["GET"]),
            Route("/route", self.route, methods=["GET"]),
            Route("/uploads", self.create, methods=["POST"]),
            Route("/uploads/query", self.query, methods=["POST"]),
            Route("/uploads/{tid}", self.get_upload, methods=["GET"]),
            Route("/uploads/{tid}", self.cancel, methods=["DELETE"]),
            Route("/uploads/{tid}/chunks/{idx}", self.put_chunk, methods=["PUT"]),
            Route("/uploads/{tid}/complete", self.complete, methods=["POST"]),
            Route("/diag/sink", self.sink, methods=["POST"]),
        ]
        routes = [Mount("/api/v1", routes=api)]
        web = Path(self.cfg.web_dir)
        if web.is_dir():
            routes.append(Mount("/", app=StaticFiles(directory=web, html=True), name="web"))
        app = Starlette(routes=routes, lifespan=self.lifespan)
        return HeadersMiddleware(app)


class HeadersMiddleware:
    """Security headers on every response; no HTTP caching (the service worker owns caching)."""

    def __init__(self, app):
        self.app = app

    async def __call__(self, scope, receive, send):
        if scope["type"] != "http":
            return await self.app(scope, receive, send)
        path = scope.get("path", "")

        async def _send(message):
            if message["type"] == "http.response.start":
                headers = [(k, v) for k, v in message.get("headers", []) if k.lower() != b"cache-control"]
                headers += [
                    (b"cache-control", b"no-store" if path.startswith("/api/") else b"no-cache"),
                    (b"x-content-type-options", b"nosniff"),
                    (b"referrer-policy", b"no-referrer"),
                    (b"content-security-policy", CSP.encode()),
                ]
                if path.endswith(".webmanifest"):
                    headers = [(k, v) for k, v in headers if k.lower() != b"content-type"]
                    headers.append((b"content-type", b"application/manifest+json"))
                if path == "/sw.js":
                    headers.append((b"service-worker-allowed", b"/"))
                message["headers"] = headers
            await send(message)

        await self.app(scope, receive, _send)


def create_app(cfg: Config) -> tuple[App, object]:
    a = App(cfg)
    return a, a.build()
