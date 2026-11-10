"""HTTP: /api/record/* + /api/auth/* for Vue shell."""

from __future__ import annotations

from typing import Any

from fastapi import APIRouter, Body, HTTPException, Request
from fastapi.responses import JSONResponse, Response
from pydantic import BaseModel

from modoor.core.ctx import Ctx
from modoor.core.db import session_scope
from modoor.core.errors import AppError
from modoor.core.settings import get_settings
from modoor.engine.service import get_engine
from inbuilt.base import domain as base_domain
from inbuilt.base.domain import SystemUser
from modoor.web.acting import acting_role, clear_acting_role_cookie

router = APIRouter()


def _bootstrap_tenant_id() -> int:
    from inbuilt.base.domain import ensure_tenant

    with session_scope() as session:
        s = get_settings()
        return int(
            ensure_tenant(session, s.modoor_tenant, tenant_id=s.modoor_tenant_id)[
                "tenant"
            ]["id"]
        )


def _user_payload(
    user: SystemUser,
    *,
    tenants: list[dict[str, Any]] | None = None,
    switch_roles: list[dict[str, str]] | None = None,
) -> dict[str, Any]:
    payload: dict[str, Any] = {
        "id": user.id,
        "uukey": user.uukey,
        "username": user.username,
        "realname": user.realname,
        "name": user.name or user.realname,
        "phone": user.phone,
        "email": user.email,
        "remark": user.remark,
        "tenant": user.tenant,
        "current": user.current,
        "base_id": user.base_id,
    }
    if tenants is not None:
        payload["tenants"] = tenants
    if switch_roles is not None:
        payload["switch_roles"] = switch_roles
    return payload


def _user_from_session(request: Request) -> SystemUser | None:
    uid = request.session.get("user_id")
    if uid is None or uid == "":
        from modoor.web.login_auth import restore_remembered_session

        uid = restore_remembered_session(request)
    if uid is None or uid == "":
        return None
    try:
        user_id = int(uid)
    except (TypeError, ValueError):
        request.session.pop("user_id", None)
        return None
    with session_scope() as session:
        # By user id only — membership row carries tenant (supports switch).
        user = base_domain.load_user(session, user_id)
        if user is None or not user.active:
            request.session.pop("user_id", None)
            request.scope["clear_remember"] = True
            return None
        _ = (user.username, user.realname, user.current)
        if user.login is not None:
            session.expunge(user.login)
        session.expunge(user)
        return user


def _require_user(request: Request) -> SystemUser:
    user = _user_from_session(request)
    if user is None:
        raise HTTPException(status_code=401, detail="login required")
    return user


def _ctx(user: SystemUser) -> Ctx:
    return Ctx(tenant=user.tenant, user_id=user.id, team_id=user.team_id)


def _access_gate(session, user: SystemUser, request: Request) -> dict[str, Any]:
    return base_domain.access_gate(
        session, _ctx(user), user_id=user.id, active_role=acting_role(request)
    )


def _err(exc: Exception) -> HTTPException:
    from modoor.web.api_util import log_api_error

    log_api_error(exc)
    if isinstance(exc, AppError):
        code = 404 if exc.code == "not_found" else 400
        return HTTPException(status_code=code, detail={"code": exc.code, "message": str(exc)})
    if isinstance(exc, KeyError):
        return HTTPException(status_code=400, detail={"code": "not_found", "message": str(exc)})
    return HTTPException(status_code=500, detail={"code": "internal", "message": str(exc)})


class LoginBody(BaseModel):
    username: str
    password: str


class SwitchTenantBody(BaseModel):
    tenant_id: int


class PasswordBody(BaseModel):
    password: str
    captcha: str = ""


@router.post("/api/auth/login")
def api_login(request: Request, body: LoginBody) -> dict[str, Any]:
    try:
        from modoor.web.kit import get_kit

        shell = get_kit()
        with session_scope() as session:
            user = base_domain.authenticate_user(
                session,
                username=body.username,
                password=body.password,
                tenant=_bootstrap_tenant_id(),
                allow_fallback=True,
            )
            tenants = base_domain.list_login_tenants(session, base_id=user.base_id)
            request.session["user_id"] = user.id
            mid, href = shell.landing_for_user(
                session, user, active_role=acting_role(request)
            )
            if mid:
                request.session["active_module"] = mid
            else:
                request.session.pop("active_module", None)
            return {
                "ok": True,
                "user": _user_payload(user, tenants=tenants),
                "module": mid,
                "home": href,
            }
    except AppError as exc:
        raise HTTPException(status_code=401, detail=exc.message) from exc


@router.get("/api/auth/profile")
def api_profile(request: Request) -> dict[str, Any]:
    user = _require_user(request)
    with session_scope() as session:
        row = base_domain.load_user(session, int(user.id))
        if row is None or not row.active:
            raise HTTPException(status_code=401, detail="login required")
        tenants = base_domain.list_login_tenants(session, base_id=row.base_id)
        ctx = _ctx(row)
        held = base_domain.list_user_roles(session, ctx, user_id=row.id)["roles"]
        switch_roles = None
        if base_domain.holds_superuser(held):
            switch_roles = base_domain.list_switch_roles(session, ctx)
        return {"user": _user_payload(row, tenants=tenants, switch_roles=switch_roles)}


@router.post("/api/auth/password")
def api_set_password(request: Request, body: PasswordBody) -> dict[str, Any]:
    """Current user sets their own login password after captcha check."""
    from modoor.web.login_auth import verify_captcha

    user = _require_user(request)
    pwd = str(body.password or "").strip()
    if not pwd:
        raise HTTPException(status_code=400, detail="password cannot be empty")
    try:
        verify_captcha(request, user.username, body.captcha)
        with session_scope() as session:
            base_domain.update_user(
                session, _ctx(user), user_id=int(user.id), password=pwd
            )
        return {"ok": True}
    except Exception as exc:  # noqa: BLE001
        raise _err(exc) from exc


@router.get("/api/auth/oplogs")
def api_my_oplogs(request: Request, page: int = 1, size: int = 100) -> dict[str, Any]:
    """Current user's operation timeline (paginated)."""
    user = _require_user(request)
    with session_scope() as session:
        return base_domain.list_actor_oplogs(
            session, _ctx(user), actor_id=int(user.id), page=page, size=size
        )


@router.get("/api/auth/agent-connect")
def api_agent_connect(request: Request) -> dict[str, Any]:
    """HTTP MCP endpoint + agent token; also advertise OAuth (browser) connect."""
    user = _require_user(request)
    settings = get_settings()
    with session_scope() as session:
        row = base_domain.load_user(session, int(user.id))
        if row is None or not row.active:
            raise HTTPException(status_code=401, detail="login required")
        tok = base_domain.ensure_agent_token(session, row)
        base = str(settings.modoor_module_gate or "").rstrip("/")
        mcp_url = f"{base}/mcp"
        auth_url = f"{base}/auth"
        oauth_issuer = base
        key = str(tok.token)
        readonly = tok.is_readonly()
        return {
            "mcp_url": mcp_url,
            "auth_url": auth_url,
            "oauth_issuer": oauth_issuer,
            "agent_readme": f"{base}/agent/readme",
            "agent_brief": f"{base}/agent/brief",
            "agent_skills": f"{base}/agent/skills",
            "agent_key": key,
            "agent_readonly": readonly,
            "token_kind": tok.kind,
            "tenant": row.tenant,
            "user_id": row.id,
            "header": "Authorization: Bearer <agent_key>",
            "alt_header": "X-Agent-Key: <agent_key>",
            "hint": (
                "复制 /agent/brief 给 Codex/WorkBuddy；完整包见 /agent/readme（先 Skill 再 MCP）。"
            ),
            "snippet": {
                "mcpServers": {
                    "modoor": {
                        "url": mcp_url,
                    }
                }
            },
            "snippet_with_key": {
                "mcpServers": {
                    "modoor": {
                        "url": mcp_url,
                        "headers": {"Authorization": f"Bearer {key}"},
                    }
                }
            },
        }


class AgentReadonlyBody(BaseModel):
    readonly: bool = True


@router.post("/api/auth/agent-readonly")
def api_agent_readonly(request: Request, body: AgentReadonlyBody) -> dict[str, Any]:
    """Set read-only on this user's agent token in base_token (default True)."""
    user = _require_user(request)
    with session_scope() as session:
        row = base_domain.load_user(session, int(user.id))
        if row is None or not row.active:
            raise HTTPException(status_code=401, detail="login required")
        flag = base_domain.set_agent_readonly(session, row, bool(body.readonly))
        return {"ok": True, "agent_readonly": flag}


@router.post("/api/auth/agent-key/rotate")
def api_agent_key_rotate(request: Request) -> dict[str, Any]:
    user = _require_user(request)
    with session_scope() as session:
        row = base_domain.load_user(session, int(user.id))
        if row is None or not row.active:
            raise HTTPException(status_code=401, detail="login required")
        key = base_domain.rotate_agent_key(session, row)
        tok = base_domain.get_agent_token(session, row)
        return {
            "ok": True,
            "agent_key": key,
            "agent_readonly": tok.is_readonly() if tok else True,
        }


@router.post("/api/auth/switch")
def api_switch(request: Request, body: SwitchTenantBody) -> dict[str, Any]:
    user = _require_user(request)
    try:
        from modoor.web.kit import get_kit

        shell = get_kit()
        with session_scope() as session:
            row = base_domain.load_user(session, int(user.id))
            if row is None or not row.active:
                raise HTTPException(status_code=401, detail="login required")
            switched = base_domain.switch_login_tenant(
                session, base_id=row.base_id, tenant_id=int(body.tenant_id)
            )
            tenants = base_domain.list_login_tenants(session, base_id=switched.base_id)
            request.session["user_id"] = switched.id
            acting_code, switch_roles, set_cookie = shell.resolve_acting(
                session, request, switched
            )
            mid, href = shell.landing_for_user(
                session, switched, active_role=acting_code or None
            )
            if mid:
                request.session["active_module"] = mid
            else:
                request.session.pop("active_module", None)
            payload = {
                "ok": True,
                "user": _user_payload(
                    switched, tenants=tenants, switch_roles=switch_roles or None
                ),
                "module": mid,
                "home": href,
                "acting_role": acting_code or "",
            }
            if set_cookie:
                from modoor.web.acting import ROLE_COOKIE

                response = JSONResponse(payload)
                response.set_cookie(
                    ROLE_COOKIE,
                    base_domain.SUPERUSER_CODE,
                    path="/",
                    samesite="lax",
                )
                return response
            return payload
    except AppError as exc:
        raise _err(exc) from exc


@router.post("/api/auth/logout")
def api_logout(request: Request) -> JSONResponse:
    request.session.clear()
    # 与 /logout 一致：清 remember，否则下次请求会被自动登回
    request.scope["clear_remember"] = True
    return clear_acting_role_cookie(JSONResponse({"ok": True}))

@router.post("/api/record/schema")
def api_schema(request: Request, body: dict[str, Any] = Body(default_factory=dict)) -> Any:
    user = _require_user(request)
    try:
        with session_scope() as session:
            payload = get_engine().table_schema(session, _ctx(user), body)
            payload["access"] = _access_gate(session, user, request)
            return payload
    except Exception as exc:  # noqa: BLE001
        raise _err(exc) from exc


@router.post("/api/record/input")
def api_input(request: Request, body: dict[str, Any] = Body(default_factory=dict)) -> Any:
    user = _require_user(request)
    try:
        with session_scope() as session:
            payload = get_engine().input_schema(session, _ctx(user), body)
            payload["access"] = _access_gate(session, user, request)
            return payload
    except Exception as exc:  # noqa: BLE001
        raise _err(exc) from exc


@router.post("/api/record/query")
def api_query(request: Request, body: dict[str, Any] = Body(default_factory=dict)) -> Any:
    user = _require_user(request)
    try:
        with session_scope() as session:
            payload = get_engine().query(session, _ctx(user), body)
            payload["access"] = _access_gate(session, user, request)
            return payload
    except Exception as exc:  # noqa: BLE001
        raise _err(exc) from exc


@router.post("/api/record/autofill")
def api_autofill(request: Request, body: dict[str, Any] = Body(default_factory=dict)) -> Any:
    user = _require_user(request)
    try:
        with session_scope() as session:
            return get_engine().autofill(session, _ctx(user), body)
    except Exception as exc:  # noqa: BLE001
        raise _err(exc) from exc


@router.post("/api/record/search")
def api_search(request: Request, body: dict[str, Any] = Body(default_factory=dict)) -> Any:
    user = _require_user(request)
    try:
        with session_scope() as session:
            return get_engine().search(session, _ctx(user), body)
    except Exception as exc:  # noqa: BLE001
        raise _err(exc) from exc


@router.post("/api/record/facets")
def api_record_facets(
    request: Request, body: dict[str, Any] = Body(default_factory=dict)
) -> Any:
    """Filter dropdown values, loaded on demand instead of on every search."""
    user = _require_user(request)
    try:
        with session_scope() as session:
            return get_engine().facets(session, _ctx(user), body)
    except Exception as exc:  # noqa: BLE001
        raise _err(exc) from exc


class MapSettingsBody(BaseModel):
    provider: str
    # None = keep the stored token; "" = clear it.
    token1: str | None = None
    token2: str | None = None


def _map_settings_payload(session, user: SystemUser, request: Request) -> dict[str, Any]:
    from inbuilt.base.setting import get_map_settings, user_can_edit
    from modoor.core import maps

    ctx = _ctx(user)
    settings = get_map_settings(session, ctx)
    can_edit = user_can_edit(
        session, ctx, user_id=int(user.id), active_role=acting_role(request)
    )
    payload = maps.provider_config(settings)
    payload.update(
        {
            # Tokens are write-only: never send them back to the browser.
            "settings": {**settings, "token1": "", "token2": ""},
            "canEdit": can_edit,
            "token1Set": bool(settings["token1"]),
            "token2Set": bool(settings["token2"]),
        }
    )
    return payload


@router.get("/api/map/config")
def api_map_config(request: Request) -> Any:
    """Key-free map capability for SchemaForm LOCATION fields."""
    user = _require_user(request)
    try:
        from inbuilt.base.setting import get_map_settings
        from modoor.core import maps

        with session_scope() as session:
            return maps.provider_config(get_map_settings(session, _ctx(user)))
    except Exception as exc:
        raise _err(exc) from exc


@router.get("/api/map/settings")
def api_map_settings(request: Request) -> Any:
    """Map provider + tokens for the global-settings page (admin sees raw values)."""
    user = _require_user(request)
    try:
        with session_scope() as session:
            return _map_settings_payload(session, user, request)
    except Exception as exc:
        raise _err(exc) from exc


@router.put("/api/map/settings")
def api_map_settings_save(request: Request, body: MapSettingsBody) -> Any:
    """Save map provider + tokens. Administrator only."""
    user = _require_user(request)
    try:
        with session_scope() as session:
            ctx = _ctx(user)
            from inbuilt.base.setting import (
                get_map_settings,
                save_map_settings,
                user_can_edit,
            )
            from modoor.core import maps

            if not user_can_edit(
                session, ctx, user_id=int(user.id), active_role=acting_role(request)
            ):
                raise AppError("permission_denied", "全局设置需要管理员权限")
            provider = str(body.provider or "").strip().lower()
            if provider not in maps.PROVIDERS:
                raise AppError(
                    "validation_error",
                    f"未知地图供应商：{provider or '(空)'}",
                )
            current = get_map_settings(session, ctx)
            provider_changed = provider != current["provider"]
            # Tokens are provider-specific: switching provider must not reuse them.
            if provider_changed:
                token1 = "" if body.token1 is None else body.token1
                token2 = "" if body.token2 is None else body.token2
            else:
                token1 = current["token1"] if body.token1 is None else body.token1
                token2 = current["token2"] if body.token2 is None else body.token2
            save_map_settings(
                session,
                ctx,
                {"provider": provider, "token1": token1, "token2": token2},
            )
            return _map_settings_payload(session, user, request)
    except Exception as exc:
        raise _err(exc) from exc


def _parse_place_location(raw: Any) -> tuple[str, str, float | None, float | None]:
    """Split a LOCATION value into (display, address, lat, lng)."""
    text = str(raw or "").strip()
    if not text:
        return "", "", None, None
    parts = [part.strip() for part in text.split("|")]
    display = parts[0] if parts else ""
    address = parts[2] if len(parts) >= 3 and parts[2] else display
    lat: float | None = None
    lng: float | None = None
    if len(parts) >= 2 and parts[1]:
        coords = parts[1].split(",")
        if len(coords) >= 2:
            try:
                next_lat = float(coords[0].strip())
                next_lng = float(coords[1].strip())
            except (TypeError, ValueError):
                pass
            else:
                if -90 <= next_lat <= 90 and -180 <= next_lng <= 180:
                    lat, lng = next_lat, next_lng
    return display or address, address or display, lat, lng


def _search_base_places(
    session: Any, ctx: Ctx, query: str, limit: int
) -> list[dict[str, Any]]:
    """Shared master places matching ``query``; shown before provider results."""
    q = str(query or "").strip()
    if not q:
        return []
    from sqlalchemy import or_, select

    from modoor.core.state import STATE_ON

    pat = f"%{q}%"
    rows = session.scalars(
        select(base_domain.BasePlace)
        .where(
            base_domain.BasePlace.tenant == ctx.tenant,
            base_domain.BasePlace.state == STATE_ON,
            or_(
                base_domain.BasePlace.name.ilike(pat),
                base_domain.BasePlace.alias.ilike(pat),
                base_domain.BasePlace.address.ilike(pat),
            ),
        )
        .order_by(base_domain.BasePlace.name)
        .limit(max(1, min(limit, 20)))
    ).all()
    lowered = q.lower()

    def rank(name: str) -> tuple[int, str]:
        n = name.lower()
        if n == lowered:
            return (0, n)
        if n.startswith(lowered):
            return (1, n)
        return (2, n)

    out: list[dict[str, Any]] = []
    for row in sorted(rows, key=lambda r: rank(str(r.name or ""))):
        display, address, lat, lng = _parse_place_location(row.address)
        name = str(row.name or "").strip()
        out.append(
            {
                "id": str(row.uukey or row.id or ""),
                "name": name or display,
                "address": address or display or name,
                "label": name or display,
                "lat": lat if lat is not None else 0,
                "lng": lng if lng is not None else 0,
                "provider": "place",
                "crs": "",
            }
        )
    return out


def _merge_place_results(
    local: list[dict[str, Any]],
    remote: list[dict[str, Any]],
    limit: int,
) -> list[dict[str, Any]]:
    merged: list[dict[str, Any]] = []
    seen: set[str] = set()
    for item in [*local, *remote]:
        key = str(item.get("name") or "").strip().lower()
        if not key:
            key = f"{item.get('lat')},{item.get('lng')}"
        if key in seen:
            continue
        seen.add(key)
        merged.append(item)
        if len(merged) >= limit:
            break
    return merged


@router.get("/api/map/search")
def api_map_search(request: Request) -> Any:
    """Address autocomplete through the configured provider (keys stay server-side)."""
    user = _require_user(request)
    params = request.query_params
    try:
        limit = int(params.get("limit") or 8)
    except (TypeError, ValueError):
        limit = 8
    limit = max(1, min(limit, 20))
    query = str(params.get("q") or "").strip()
    try:
        from inbuilt.base.setting import get_map_settings
        from modoor.core import maps

        with session_scope() as session:
            settings = get_map_settings(session, _ctx(user))
            local = _search_base_places(session, _ctx(user), query, limit)
        try:
            payload = maps.search_address(
                query,
                settings,
                provider=str(params.get("provider") or ""),
                region=str(params.get("region") or ""),
                limit=limit,
            )
        except AppError as exc:
            if local:
                # Shared places still work when the map provider is missing
                # or temporarily unavailable.
                return {
                    "query": query,
                    "provider": "place",
                    "label": "常用地点",
                    "crs": "",
                    "warning": exc.message,
                    "results": local,
                }
            raise
        payload["results"] = _merge_place_results(
            local, list(payload.get("results") or []), limit
        )
        return payload
    except Exception as exc:
        raise _err(exc) from exc


@router.get("/api/map/static")
def api_map_static(request: Request) -> Response:
    """Marker map image for a coordinate (keys stay server-side)."""
    user = _require_user(request)
    params = request.query_params
    try:
        lat = float(params.get("lat") or "")
        lng = float(params.get("lng") or "")
    except (TypeError, ValueError):
        raise HTTPException(
            status_code=400,
            detail={"code": "validation_error", "message": "缺少有效坐标"},
        ) from None
    try:
        zoom = int(params.get("zoom") or 15)
    except (TypeError, ValueError):
        zoom = 15
    try:
        width = int(params.get("width") or 640)
    except (TypeError, ValueError):
        width = 640
    try:
        height = int(params.get("height") or 360)
    except (TypeError, ValueError):
        height = 360
    try:
        from inbuilt.base.setting import get_map_settings
        from modoor.core import maps

        with session_scope() as session:
            settings = get_map_settings(session, _ctx(user))
        content, media_type = maps.static_map(
            settings,
            lat=lat,
            lng=lng,
            zoom=zoom,
            width=width,
            height=height,
        )
    except Exception as exc:
        raise _err(exc) from exc
    return Response(
        content=content,
        media_type=media_type,
        headers={"Cache-Control": "private, max-age=600"},
    )


@router.get("/api/record/related")
def api_related(request: Request) -> Any:
    """关联字段下拉：返回 values + header（带 label）+ refers。"""
    user = _require_user(request)
    params = request.query_params
    model = str(params.get("model") or "").strip()
    keyword = str(params.get("query") or params.get("uukey") or "").strip()
    using = str(params.get("using") or "default").strip() or "default"
    try:
        size = int(params.get("size") or 30)
    except (TypeError, ValueError):
        size = 30
    try:
        with session_scope() as session:
            return get_engine().related(
                session,
                _ctx(user),
                model=model,
                keyword=keyword,
                using=using,
                size=size,
            )
    except Exception as exc:  # noqa: BLE001
        raise _err(exc) from exc


@router.post("/api/record/oplogs")
def api_record_oplogs(request: Request, body: dict[str, Any] = Body(default_factory=dict)) -> Any:
    """List modification history for one record (base.oplog by code)."""
    user = _require_user(request)
    model = str(body.get("model") or "").strip()
    code = str(body.get("uukey") or body.get("code") or "").strip()
    if not code:
        raise HTTPException(status_code=400, detail="uukey required")
    try:
        limit = int(body.get("limit") or 200)
    except (TypeError, ValueError):
        limit = 200
    try:
        with session_scope() as session:
            ctx = _ctx(user)
            items = base_domain.list_record_oplogs(
                session,
                ctx,
                code=code,
                model=model or None,
                limit=limit,
            )
            if not items:
                from modoor.engine.registry import load_sample_oplogs

                items = load_sample_oplogs(model, code, limit)
            return {
                "items": items,
                "count": len(items),
                "users": base_domain.list_oplog_users(session, ctx),
            }
    except Exception as exc:  # noqa: BLE001
        raise _err(exc) from exc


@router.post("/api/record/upsert")
def api_upsert(request: Request, body: dict[str, Any] = Body(default_factory=dict)) -> Any:
    user = _require_user(request)
    try:
        with session_scope() as session:
            return get_engine().upsert(session, _ctx(user), body)
    except Exception as exc:  # noqa: BLE001
        raise _err(exc) from exc


@router.post("/api/record/alloc")
def api_alloc(request: Request, body: dict[str, Any] = Body(default_factory=dict)) -> Any:
    user = _require_user(request)
    try:
        with session_scope() as session:
            return get_engine().alloc_serials(session, _ctx(user), body)
    except Exception as exc:  # noqa: BLE001
        raise _err(exc) from exc


@router.post("/api/record/delete")
def api_delete(request: Request, body: dict[str, Any] = Body(default_factory=dict)) -> Any:
    user = _require_user(request)
    model = str(body.get("model") or "").strip()
    keys = body.get("keys") or []
    if not model or not isinstance(keys, list):
        raise HTTPException(status_code=400, detail="model and keys required")
    try:
        with session_scope() as session:
            return get_engine().delete(session, _ctx(user), model=model, keys=[str(k) for k in keys])
    except Exception as exc:  # noqa: BLE001
        raise _err(exc) from exc
