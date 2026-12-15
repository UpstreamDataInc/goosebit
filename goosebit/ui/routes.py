import logging
from typing import Annotated

from fastapi import APIRouter, Depends, HTTPException, Response, Security
from fastapi.requests import HTTPConnection, Request
from fastapi.responses import RedirectResponse
from fastapi.security import SecurityScopes

from goosebit.auth import (
    can_view_settings,
    check_permissions,
    get_current_user,
    redirect_if_unauthenticated,
)
from goosebit.auth.permissions import GOOSEBIT_PERMISSIONS
from goosebit.settings import config
from goosebit.ui.nav import nav

from ..db.models import User
from . import bff
from .templates import templates

router = APIRouter(prefix="/ui", include_in_schema=False)
router.include_router(bff.router)  # type: ignore[attr-defined]

logger = logging.getLogger(__name__)


def _available_page(user: User) -> str | None:
    for item in nav.items:
        allowed = (
            can_view_settings(user.permissions)
            if item.function == settings_ui.__name__
            else check_permissions(item.permissions, user.permissions)
        )
        if allowed:
            return item.function
    return None


def redirect_to_available_page(connection: HTTPConnection, user: User) -> None:
    logger.warning("%s does not have sufficient permissions", user.username)
    raise HTTPException(
        status_code=302,
        headers={"location": str(connection.url_for(_available_page(user) or "ui_root"))},
    )


def validate_user_permissions_with_nav_redirect(
    connection: HTTPConnection,
    security: SecurityScopes,
    user: User | None = Depends(get_current_user),
) -> HTTPConnection:
    if user is None or not user.enabled:
        raise HTTPException(status_code=302, headers={"location": str(connection.url_for("login_get"))})
    if not check_permissions(security.scopes, user.permissions):
        redirect_to_available_page(connection, user)
    return connection


def validate_settings_permissions_with_nav_redirect(
    connection: HTTPConnection, user: User = Depends(redirect_if_unauthenticated)
) -> None:
    if not can_view_settings(user.permissions):
        redirect_to_available_page(connection, user)


@router.get("")
async def ui_root(request: Request, user: Annotated[User, Depends(redirect_if_unauthenticated)]) -> Response:
    if page := _available_page(user):
        return RedirectResponse(request.url_for(page))
    # Roles granted at the identity provider only apply after signing in again.
    role_mapping = user.sso_identity is not None and config.sso is not None and bool(config.sso.role_permissions)
    return templates.TemplateResponse(
        request,
        "access_pending.html.jinja",
        context={"username": user.username, "retry": "sso_login" if role_mapping else "ui_root"},
        status_code=403,
        headers={"Cache-Control": "no-store"},
    )


@router.get(
    "/devices",
    dependencies=[
        Depends(redirect_if_unauthenticated),
        Security(validate_user_permissions_with_nav_redirect, scopes=[GOOSEBIT_PERMISSIONS["device"]["read"]()]),
    ],
)
@nav.route("Devices", permissions=[GOOSEBIT_PERMISSIONS["device"]["read"]()])
async def devices_ui(request: Request) -> Response:
    return templates.TemplateResponse(request, "devices.html.jinja", context={"title": "Devices"})


@router.get(
    "/software",
    dependencies=[
        Depends(redirect_if_unauthenticated),
        Security(validate_user_permissions_with_nav_redirect, scopes=[GOOSEBIT_PERMISSIONS["software"]["read"]()]),
    ],
)
@nav.route("Software", permissions=[GOOSEBIT_PERMISSIONS["software"]["read"]()])
async def software_ui(request: Request) -> Response:
    return templates.TemplateResponse(
        request,
        "software.html.jinja",
        context={"title": "Software", "remote_software_enabled": config.remote_software.enabled},
    )


@router.get(
    "/rollouts",
    dependencies=[
        Depends(redirect_if_unauthenticated),
        Security(validate_user_permissions_with_nav_redirect, scopes=[GOOSEBIT_PERMISSIONS["rollout"]["read"]()]),
    ],
)
@nav.route("Rollouts", permissions=[GOOSEBIT_PERMISSIONS["rollout"]["read"]()])
async def rollouts_ui(request: Request) -> Response:
    return templates.TemplateResponse(request, "rollouts.html.jinja", context={"title": "Rollouts"})


@router.get(
    "/audit",
    dependencies=[
        Depends(redirect_if_unauthenticated),
        Security(validate_user_permissions_with_nav_redirect, scopes=[GOOSEBIT_PERMISSIONS["audit"]["read"]()]),
    ],
)
@nav.route("Audit", permissions=[GOOSEBIT_PERMISSIONS["audit"]["read"]()])
async def audit_ui(request: Request) -> Response:
    return templates.TemplateResponse(request, "audit.html.jinja", context={"title": "Audit"})


@router.get(
    "/logs/{dev_id}",
    dependencies=[
        Depends(redirect_if_unauthenticated),
        Security(validate_user_permissions_with_nav_redirect, scopes=[GOOSEBIT_PERMISSIONS["device"]["read"]()]),
    ],
)
async def logs_ui(request: Request, dev_id: str) -> Response:
    return templates.TemplateResponse(request, "logs.html.jinja", context={"title": "Log", "device": dev_id})


@router.get(
    "/settings",
    dependencies=[Security(validate_settings_permissions_with_nav_redirect)],
)
@nav.route("Settings", permissions=[GOOSEBIT_PERMISSIONS["settings"]()], show=False)
async def settings_ui(request: Request) -> Response:
    return templates.TemplateResponse(request, "settings.html.jinja", context={"title": "Settings"})
