"""PC web console shell — auth, registry, health; module routes via ui/web.py."""

from __future__ import annotations

from contextlib import asynccontextmanager
from pathlib import Path
from typing import Any

from fastapi import FastAPI, Form, HTTPException, Request
from fastapi.middleware.cors import CORSMiddleware
from fastapi.responses import FileResponse, HTMLResponse, JSONResponse, RedirectResponse
from pydantic import BaseModel, Field
from starlette.middleware.sessions import SessionMiddleware

from modoor.platform.bootstrap import bootstrap
from modoor.core.db import init_db, session_scope
from modoor.core.errors import AppError
from modoor.engine.api import router as engine_router
from modoor.web.mob import router as mob_router
from modoor.platform.loader import register_module_web
from modoor.platform import services as service_registry
from modoor.platform.tickets import issue_ticket, verify_ticket
from modoor.core.notify import notify_channel, send_code
from modoor.core.settings import get_settings
from modoor.web.access_log import log_filter
from modoor.web.frontend import register_frontends
from modoor.web.acting import acting_role, clear_acting_role_cookie
from modoor.web.kit import get_kit
from modoor.web.login_auth import (
    LOGIN_ASSETS,
    LOGIN_NAME_COOKIE,
    LOGIN_REMEMBER_FLAG,
    SessionCookieUnquoteMiddleware,
    SessionPersistMiddleware,
    apply_login_cookies,
    captcha_destination,
    captcha_echo_enabled,
    issue_captcha,
    issue_remember_token,
    verify_captcha,
)
from modoor.web.agent_routes import register_agent_routes
from modoor.web.nav import (
    clear_ui_cache,
    get_module_meta,
    registry_catalog,
    resolve_home,
)
from inbuilt.base import domain as base_domain


@asynccontextmanager
async def lifespan(_app: FastAPI):
    get_settings.cache_clear()
    clear_ui_cache()
    init_db()
    bootstrap()
    from modoor.runtime.mcp_http import mcp_http_lifespan
    from modoor.runtime.worker import start_inprocess, stop_inprocess

    start_inprocess()
    try:
        async with mcp_http_lifespan():
            yield
    finally:
        stop_inprocess()


log_filter()

app = FastAPI(title="Modoor Console", version="0.1.0", lifespan=lifespan)
app.add_middleware(
    SessionMiddleware,
    secret_key=get_settings().modoor_session_secret,
    session_cookie="modoor_session",
    same_site="lax",
    https_only=False,
)


def _cors_origins() -> list[str]:
    """Vite module ports from MODOOR_MODULE_URLS (+ localhost aliases)."""
    settings = get_settings()
    origins: set[str] = set()
    raw = getattr(settings, "modoor_webui_module_urls", None) or settings.modoor_module_urls
    for part in (raw or "").split(","):
        part = part.strip()
        if not part or "=" not in part:
            continue
        _, url = part.split("=", 1)
        url = url.strip().rstrip("/")
        if url.isdigit():
            url = f"http://127.0.0.1:{url}"
        elif "://" not in url:
            continue
        origins.add(url)
        if "127.0.0.1" in url:
            origins.add(url.replace("127.0.0.1", "localhost"))
        elif "localhost" in url:
            origins.add(url.replace("localhost", "127.0.0.1"))
    return sorted(origins)


app.add_middleware(
    CORSMiddleware,
    allow_origins=_cors_origins(),
    allow_credentials=True,
    allow_methods=["*"],
    allow_headers=["*"],
)
app.add_middleware(SessionCookieUnquoteMiddleware)
app.add_middleware(SessionPersistMiddleware)
app.include_router(engine_router)
app.include_router(mob_router)

from modoor.runtime.mcp_http import mount_http_mcp

mount_http_mcp(app)
register_agent_routes(app)

# 网页图标和 32/40px 展示用。根目录 logo.png 是 1254px 原图，不走这个地址。
_LOGO_PNG = Path(__file__).resolve().parent / "static" / "logo.png"

kit = get_kit()
register_module_web(app, kit)
register_frontends(app)


# ---- Auth / home / health ----

_LOGIN_ERRORS = {
    "Invalid username or password": "用户名或密码错误",
}


class CaptchaBody(BaseModel):
    username: str = ""


def _login_message(exc: AppError) -> str:
    return _LOGIN_ERRORS.get(exc.message, exc.message)


def _login_prefill(request: Request) -> tuple[str, bool]:
    username = (request.cookies.get(LOGIN_NAME_COOKIE) or "").strip()
    remember = request.cookies.get(LOGIN_REMEMBER_FLAG) == "1"
    return username, remember


def _login_page(
    request: Request,
    *,
    username: str,
    next_url: str,
    error: str | None,
    auth_type: str,
    remember: bool,
    status_code: int = 200,
):
    mode = "captcha" if auth_type == "captcha" else "password"
    return kit.render(
        request,
        "login.html",
        {
            "username": username,
            "next": next_url,
            "error": error,
            "auth_type": mode,
            "remember": remember,
        },
        status_code=status_code,
    )


def _complete_login(
    request: Request,
    session,
    user,
    *,
    username: str,
    remember: bool,
    next_url: str,
):
    request.session["user_id"] = user.id
    request.session["username"] = user.username
    mid, href = kit.landing_for_user(
        session, user, next_url=next_url, active_role=acting_role(request)
    )
    if mid:
        request.session["active_module"] = mid
    else:
        request.session.pop("active_module", None)
    request.scope["session_persist"] = bool(remember)
    token = issue_remember_token(user) if remember else None
    response = RedirectResponse(href, status_code=303)
    apply_login_cookies(
        response,
        username=user.username or username,
        remember=remember,
        token=token,
    )
    return response


@app.get("/login/assets/{name}", include_in_schema=False)
def login_asset(name: str):
    media = LOGIN_ASSETS.get(name)
    if media is None:
        raise HTTPException(status_code=404, detail="not found")
    path = media[0]
    if not path.is_file():
        raise HTTPException(status_code=404, detail="not found")
    return FileResponse(path, media_type=media[1])


@app.get("/login", response_class=HTMLResponse)
def login_page(request: Request):
    next_url = request.query_params.get("next") or ""
    user = kit.current_user(request)
    if user:
        with session_scope() as session:
            mid, href = kit.landing_for_user(
        session, user, next_url=next_url, active_role=acting_role(request)
    )
            if mid:
                request.session["active_module"] = mid
            else:
                request.session.pop("active_module", None)
        return RedirectResponse(href, status_code=303)
    username, remember = _login_prefill(request)
    return _login_page(
        request,
        username=username,
        next_url=next_url,
        error=None,
        auth_type="password",
        remember=remember,
    )


@app.post("/login/captcha")
def login_captcha(request: Request, body: CaptchaBody):
    username = body.username.strip()
    if not username:
        return JSONResponse({"ok": False, "error": "请输入登录名称"}, status_code=400)
    try:
        channel = notify_channel()
    except AppError as exc:
        return JSONResponse({"ok": False, "error": exc.message}, status_code=400)
    echo = captcha_echo_enabled()
    with session_scope() as session:
        if not base_domain.has_active_login(session, username):
            return JSONResponse({"ok": False, "error": "用户不存在"}, status_code=404)
        if not channel and not echo:
            return JSONResponse(
                {"ok": False, "error": "未配置短信或邮件，无法发送验证码"},
                status_code=400,
            )
        try:
            target = captcha_destination(session, username, channel)
        except AppError as exc:
            return JSONResponse({"ok": False, "error": exc.message}, status_code=400)
    try:
        code = issue_captcha(request, username)
    except AppError as exc:
        payload: dict[str, Any] = {"ok": False, "error": exc.message}
        retry = exc.details.get("retry_after")
        if retry:
            payload["retry_after"] = retry
        status = 429 if exc.code == "rate_limited" else 400
        return JSONResponse(payload, status_code=status)
    if channel:
        try:
            send_code(channel=channel, target=target, code=code)
        except AppError as exc:
            request.session.pop("login_captcha", None)
            request.session.pop("login_captcha_at", None)
            return JSONResponse({"ok": False, "error": exc.message}, status_code=400)
    payload = {"ok": True}
    if echo:
        payload["dev_code"] = code
    return payload


@app.post("/login")
def login_submit(
    request: Request,
    username: str = Form(...),
    password: str = Form(""),
    captcha: str = Form(""),
    auth_type: str = Form("password"),
    remember: str = Form(""),
    next: str = Form(""),
):
    mode = "captcha" if auth_type == "captcha" else "password"
    checked = remember in {"on", "1", "true", "yes"}
    try:
        with session_scope() as session:
            if mode == "captcha":
                verify_captcha(request, username, captcha)
                user = base_domain.login_user_by_username(
                    session,
                    tenant=kit.tenant(),
                    username=username,
                    allow_fallback=True,
                )
            else:
                if not password:
                    raise AppError("validation_error", "请输入登录密码")
                user = base_domain.authenticate_user(
                    session,
                    tenant=kit.tenant(),
                    username=username,
                    password=password,
                    allow_fallback=True,
                )
            return _complete_login(
                request,
                session,
                user,
                username=username,
                remember=checked,
                next_url=next,
            )
    except AppError as exc:
        return _login_page(
            request,
            username=username,
            next_url=next,
            error=_login_message(exc),
            auth_type=mode,
            remember=checked,
            status_code=400,
        )


def _entry(request: Request):
    """Send a logged-in user to the company default module, or the workbench."""
    user = kit.current_user(request)
    if not user:
        return RedirectResponse("/login", status_code=303)
    with session_scope() as session:
        mid, href = kit.landing_for_user(
            session, user, active_role=acting_role(request)
        )
        if mid:
            request.session["active_module"] = mid
        else:
            request.session.pop("active_module", None)
    return RedirectResponse(href, status_code=303)


@app.get("/")
@app.get("/welcome")
def root(request: Request):
    return _entry(request)


@app.get("/home", response_class=HTMLResponse)
def home(request: Request):
    user = kit.current_user(request)
    if not user:
        return RedirectResponse("/login", status_code=303)
    request.session.pop("active_module", None)
    with session_scope() as session:
        # 与 kit.render 同一套默认：超管无 cookie 时按 SUPERUSER 算模块，避免托盘已显示却无卡片
        role, _roles, _set = kit.resolve_acting(session, request, user)
        apps = kit.workbench_apps(session, user, active_role=role or None)
        groups = kit.workbench_groups(session, user, active_role=role or None)
    return kit.render(request, "home.html", {"apps": apps, "groups": groups})


@app.get("/profile", response_class=HTMLResponse)
def home_profile(request: Request):
    user = kit.current_user(request)
    if not user:
        return RedirectResponse("/login", status_code=303)
    request.session.pop("active_module", None)
    team_name = ""
    with session_scope() as session:
        row = base_domain.load_user(session, int(user.id))
        if row is not None and row.team_id:
            team = session.get(base_domain.SystemTeam, int(row.team_id))
            if team is not None:
                team_name = team.name or ""
        profile = {
            "name": (row.display_name if row is not None else user.display_name) or "",
            "code": (row.uukey if row is not None else user.uukey) or "",
            "username": user.username,
            "phone": (row.phone if row is not None else None) or "",
            "email": (row.email if row is not None else None) or "",
            "remark": (row.remark if row is not None else None) or "",
            "utime": row.utime.isoformat() if row is not None and row.utime else "",
            "team": team_name,
        }
    return kit.render(request, "profile.html", {"profile": profile})


@app.get("/logout")
@app.post("/logout")
def logout(request: Request):
    request.session.clear()
    request.scope["clear_remember"] = True
    accept = request.headers.get("accept") or ""
    if "application/json" in accept:
        return clear_acting_role_cookie(JSONResponse({"ok": True}))
    return clear_acting_role_cookie(RedirectResponse("/login", status_code=303))


@app.get("/logo.png", include_in_schema=False)
@app.get("/favicon.ico", include_in_schema=False)
def logo_png():
    if not _LOGO_PNG.is_file():
        raise HTTPException(status_code=404, detail="logo not found")
    return FileResponse(_LOGO_PNG, media_type="image/png")


@app.get("/health")
def health():
    s = kit.settings()
    return {
        "status": "ok",
        "tenant": s.modoor_tenant,
        "database": s.database_url.split("@")[-1]
        if "@" in s.database_url
        else s.database_url,
        "registered_services": len(service_registry.list_services()),
    }


# ---- External apps (Modoor as hub) ----


class AppRegisterIn(BaseModel):
    """Register an external app. ``id`` is both registry key and module id by default."""

    id: str
    entry_url: str
    app_name: str = ""
    health_url: str | None = None
    module_id: str | None = None
    meta: dict[str, Any] = Field(default_factory=dict)
    manifest: dict[str, Any] = Field(default_factory=dict)
    artifacts: dict[str, Any] = Field(default_factory=dict)


class HeartbeatIn(BaseModel):
    entry_url: str | None = None
    manifest: dict[str, Any] | None = None
    artifacts: dict[str, Any] | None = None


class ManifestArtifactsIn(BaseModel):
    manifest: dict[str, Any] | None = None
    artifacts: dict[str, Any] | None = None


def _require_api_key(request: Request) -> None:
    auth = request.headers.get("Authorization") or ""
    key = request.headers.get("X-API-Key") or ""
    if auth.lower().startswith("bearer "):
        key = key or auth[7:].strip()
    if key != kit.settings().modoor_api_key:
        raise HTTPException(status_code=401, detail="invalid api key")


def _user_from_ticket(token: str | None):
    payload = verify_ticket(token or "")
    if not payload:
        return None
    with session_scope() as session:
        user = base_domain.load_user(session, payload["user_id"], tenant=payload["tenant"])
        if user is None or not user.active:
            return None
        if user.tenant != kit.tenant():
            return None
        return kit.detach_user(session, user)


def asdict_app(rec) -> dict[str, Any]:
    from dataclasses import asdict

    data = asdict(rec)
    data["id"] = rec.service_id
    return data


def _apps_catalog(request: Request, *, user):
    tenant = int(user.tenant) if user is not None else kit.tenant()
    with session_scope() as session:
        enabled = kit.enabled(session, tenant)
        allowed = None
        if user is not None:
            from modoor.platform.services import list_services

            extra = {
                str(svc.get("module_id") or svc.get("service_id") or "")
                for svc in list_services()
            }
            extra.discard("")
            allowed = base_domain.allowed_modules_for_user(
                session,
                kit.ctx(user),
                user_id=user.id,
                enabled=enabled,
                extra_module_ids=extra,
                active_role=acting_role(request),
            )
    return registry_catalog(
        enabled,
        user=user,
        allowed_modules=allowed,
        active_role=acting_role(request),
        public_base=str(request.base_url).rstrip("/"),
    )


@app.get("/api/apps/catalog")
def api_apps_catalog(request: Request):
    """Catalog for external apps (ticket) and optional session users."""
    ticket = request.headers.get("X-Modoor-Ticket") or request.query_params.get("ticket")
    user = kit.current_user(request) or _user_from_ticket(ticket)
    return _apps_catalog(request, user=user)


@app.get("/api/shell/modules")
def api_shell_modules(request: Request):
    """Shell switcher catalog (session). Same payload as ``/api/apps/catalog``."""
    user = kit.require_user(request)
    return _apps_catalog(request, user=user)


@app.post("/tenant/switch")
def switch_tenant_form(request: Request, tenant_id: int = Form(...)):
    """HTML 表单切租户。勿放 /auth/* —— MCP OAuth 已 mount 整棵 /auth。"""
    user = kit.require_user(request)
    with session_scope() as session:
        switched = base_domain.switch_login_tenant(
            session, base_id=user.base_id, tenant_id=int(tenant_id)
        )
        request.session["user_id"] = switched.id
        acting_code, _roles, set_cookie = kit.resolve_acting(
            session, request, switched
        )
        mid, href = kit.landing_for_user(
            session, switched, active_role=acting_code or None
        )
        if mid:
            request.session["active_module"] = mid
        else:
            request.session.pop("active_module", None)
    response = RedirectResponse(href, status_code=303)
    if set_cookie:
        from modoor.web.acting import ROLE_COOKIE

        response.set_cookie(
            ROLE_COOKIE,
            base_domain.SUPERUSER_CODE,
            path="/",
            samesite="lax",
        )
    return response


def _external_return_url(home: str, requested: str) -> str:
    """Stay on the registered app. Only /mob and /mod on that origin may replace the home."""
    from posixpath import normpath
    from urllib.parse import parse_qsl, urlencode, urlparse, urlunsplit

    asked = urlparse((requested or "").strip())
    base = urlparse(home)
    if asked.scheme not in ("http", "https"):
        return home
    if (asked.scheme, (asked.hostname or "").lower(), asked.port) != (
        base.scheme,
        (base.hostname or "").lower(),
        base.port,
    ):
        return home
    path = normpath(asked.path or "/")
    if path != "/mob" and not path.startswith("/mob/") and path != "/mod" and not path.startswith("/mod/"):
        return home
    query = [(k, v) for k, v in parse_qsl(asked.query, keep_blank_values=True) if k != "modoor_ticket"]
    return urlunsplit((asked.scheme, asked.netloc, path, urlencode(query), ""))


@app.get("/go/{module_id}")
def launch_module(request: Request, module_id: str):
    user = kit.current_user(request)
    if user is None:
        from urllib.parse import quote

        go = f"/go/{module_id}"
        nxt = (request.query_params.get("next") or "").strip()
        if nxt:
            go = f"{go}?next={quote(nxt, safe='')}"
        return RedirectResponse(f"/login?next={quote(go, safe='')}", status_code=303)
    meta = get_module_meta(module_id)
    if not meta:
        raise HTTPException(status_code=404, detail="module not found")

    with session_scope() as session:
        enabled = kit.enabled(session, user.tenant)
        if module_id not in enabled:
            raise HTTPException(status_code=404, detail="module disabled")
        from modoor.platform.services import list_services

        extra = {
            str(svc.get("module_id") or svc.get("service_id") or "")
            for svc in list_services()
        }
        extra.discard("")
        allowed = base_domain.allowed_modules_for_user(
            session,
            kit.ctx(user),
            user_id=user.id,
            enabled=enabled,
            extra_module_ids=extra,
            active_role=acting_role(request),
        )
        if allowed is not None and module_id not in allowed:
            raise HTTPException(status_code=403, detail="module not permitted")

    target = resolve_home(module_id, meta)
    if meta.get("kind") == "external" or meta.get("source") == "external":
        if not target or not str(target).startswith("http"):
            raise HTTPException(status_code=503, detail="external app offline")
        target = _external_return_url(target, request.query_params.get("next") or "")
        ticket = issue_ticket(user_id=user.id, tenant=user.tenant)
        sep = "&" if "?" in target else "?"
        target = f"{target}{sep}modoor_ticket={ticket}"
    request.session["active_module"] = module_id
    return RedirectResponse(target, status_code=303)


@app.get("/api/apps")
def api_apps_list(request: Request):
    _require_api_key(request)
    return {"items": service_registry.list_services()}


@app.get("/api/apps/exports")
def api_apps_exports():
    return service_registry.aggregated_exports()


@app.post("/api/apps")
def api_apps_register(request: Request, body: AppRegisterIn):
    _require_api_key(request)
    app_id = (body.id or "").strip()
    if not app_id:
        raise HTTPException(status_code=400, detail="id is required")
    module_id = (body.module_id or app_id).strip() or app_id
    try:
        rec = service_registry.register_service(
            service_id=app_id,
            module_id=module_id,
            app_name=body.app_name or module_id,
            entry_url=body.entry_url,
            health_url=body.health_url,
            meta=body.meta,
            manifest=body.manifest or None,
            artifacts=body.artifacts or None,
        )
    except ValueError as exc:
        raise HTTPException(status_code=400, detail=str(exc)) from exc
    return {"ok": True, "app": asdict_app(rec)}


@app.put("/api/apps/{app_id}/manifest")
def api_apps_set_manifest(request: Request, app_id: str, body: ManifestArtifactsIn):
    _require_api_key(request)
    rec = service_registry.set_manifest_artifacts(
        app_id,
        manifest=body.manifest,
        artifacts=body.artifacts,
    )
    if rec is None:
        raise HTTPException(status_code=404, detail="app not registered")
    return {"ok": True, "app": asdict_app(rec)}


@app.post("/api/apps/{app_id}/heartbeat")
def api_apps_heartbeat(request: Request, app_id: str, body: HeartbeatIn):
    _require_api_key(request)
    rec = service_registry.heartbeat(
        app_id,
        entry_url=body.entry_url,
        manifest=body.manifest,
        artifacts=body.artifacts,
    )
    if rec is None:
        raise HTTPException(status_code=404, detail="app not registered")
    return {"ok": True, "app": asdict_app(rec)}


@app.delete("/api/apps/{app_id}")
def api_apps_delete(request: Request, app_id: str):
    _require_api_key(request)
    ok = service_registry.unregister_service(app_id)
    if not ok:
        raise HTTPException(status_code=404, detail="app not registered")
    return {"ok": True}


def main() -> None:
    import uvicorn

    settings = get_settings()
    reload_dirs: list[str] | None = None
    if settings.modoor_auto_reload:
        roots = [Path.cwd(), settings.modoor_modules_root]
        reload_dirs = [str(p.resolve()) for p in dict.fromkeys(roots) if p.is_dir()]
    uvicorn.run(
        "modoor.web.app:app",
        host=settings.modoor_web_host,
        port=settings.modoor_web_port,
        reload=settings.modoor_auto_reload,
        reload_dirs=reload_dirs,
    )


if __name__ == "__main__":
    main()
