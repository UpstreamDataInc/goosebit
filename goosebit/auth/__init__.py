from __future__ import annotations

import logging
import time
from typing import Annotated, Iterable

from argon2.exceptions import VerificationError
from fastapi import Depends, HTTPException
from fastapi.requests import HTTPConnection, Request
from fastapi.responses import Response
from fastapi.security import OAuth2PasswordBearer, SecurityScopes
from joserfc import jwt
from joserfc.errors import JoseError

from goosebit.auth.permissions import (
    GOOSEBIT_PERMISSIONS,
    SETTINGS_API_KEYS_PERMISSIONS,
    SETTINGS_USERS_PERMISSIONS,
)
from goosebit.db.models import APIKey, User
from goosebit.settings import PWD_CXT, config  # type: ignore[attr-defined]
from goosebit.users import UserManager

logger = logging.getLogger(__name__)


SESSION_COOKIE = "session_id"
TOKEN_ALGORITHM = "HS256"

# tokens without expiry (issued by older versions) are rejected
_claims_registry = jwt.JWTClaimsRegistry(exp={"essential": True}, iat={"essential": True})


oauth2_bearer = OAuth2PasswordBearer(tokenUrl="login", auto_error=False)


async def oauth2_auth(request: Request) -> str | None:
    return await oauth2_bearer(request)


async def session_auth(connection: HTTPConnection) -> str | None:
    return connection.cookies.get(SESSION_COOKIE)


def create_token(
    username: str,
    *,
    sso_identity: str | None = None,
    sso_provider: str | None = None,
    sso_workspace_domain: str | None = None,
) -> str:
    now = int(time.time())
    claims = {"username": username, "iat": now, "exp": now + config.session_lifetime}
    if sso_identity is not None and sso_provider is not None:
        claims.update(sso_identity=sso_identity, sso_provider=sso_provider)
        if sso_workspace_domain is not None:
            claims["sso_workspace_domain"] = sso_workspace_domain
    return jwt.encode(header={"alg": TOKEN_ALGORITHM}, claims=claims, key=config.secret_key)


async def get_user_from_token(token: str | None) -> User | None:
    if token is None:
        return None
    try:
        token_data = jwt.decode(token, config.secret_key, algorithms=[TOKEN_ALGORITHM])
        _claims_registry.validate(token_data.claims)
        username = token_data.claims["username"]
        identity = token_data.claims.get("sso_identity")
        if identity is None:
            return await UserManager.get_user(username) if config.standard_login_enabled else None
        if config.sso is None or token_data.claims.get("sso_provider") != config.sso.provider_id:
            return None
        if (workspace_domain := config.sso.google.workspace_domain) is not None:
            if token_data.claims.get("sso_workspace_domain") != workspace_domain:
                return None
        user: User | None = await User.get_or_none(username=username, sso_identity=identity)
        return user
    except (JoseError, LookupError, ValueError):
        return None


def set_session_cookie(request: Request, response: Response, token: str, *, secure: bool | None = None) -> None:
    # set by the server so the token is not readable by JavaScript (HttpOnly)
    if secure is None:
        secure = config.session_cookie_secure
    if secure is None:
        secure = request.url.scheme == "https"
    response.set_cookie(
        key=SESSION_COOKIE,
        value=token,
        max_age=config.session_lifetime,
        path="/",
        secure=secure,
        httponly=True,
        samesite="lax",
    )


_dummy_hash: str | None = None


def _verify_dummy_password(password: str) -> None:
    # spend the same time as for an existing user, so response times do not reveal valid usernames
    global _dummy_hash
    if _dummy_hash is None:
        _dummy_hash = PWD_CXT.hash("goosebit-dummy-password")
    try:
        PWD_CXT.verify(_dummy_hash, password)
    except VerificationError:
        pass


def _invalid_credentials() -> HTTPException:
    return HTTPException(
        status_code=401,
        detail="Invalid username or password",
        headers={"WWW-Authenticate": "Bearer"},
    )


async def login_user(username: str, password: str) -> str:
    if not config.standard_login_enabled:
        raise HTTPException(403, "Standard login is disabled")
    user = await UserManager.get_user(username)
    if user is None or not user.hashed_pwd:
        _verify_dummy_password(password)
        raise _invalid_credentials()
    try:
        PWD_CXT.verify(user.hashed_pwd, password)
    except VerificationError:
        raise _invalid_credentials()
    # only reveal the disabled state after the password was verified
    if not user.enabled:
        raise HTTPException(
            status_code=401,
            detail="User has been disabled, please contact your administrator",
            headers={"WWW-Authenticate": "Bearer"},
        )
    return create_token(user.username)


async def get_current_user(
    session_token: Annotated[str | None, Depends(session_auth)] = None,
    oauth2_token: Annotated[str | None, Depends(oauth2_auth)] = None,
) -> User | None:
    return await get_user_from_token(session_token) or await get_user_from_token(oauth2_token)


async def get_user_from_request(request: Request) -> User | None:
    return await get_current_user(await session_auth(request), await oauth2_auth(request))


def can_read_device_tokens(user: User | APIKey | None) -> bool:
    return user is not None and check_permissions([GOOSEBIT_PERMISSIONS["device"]["token"]()], user.permissions)


def can_view_settings(permissions: Iterable[str]) -> bool:
    return any(
        check_permissions([section["read"]()], permissions)
        for section in (SETTINGS_USERS_PERMISSIONS, SETTINGS_API_KEYS_PERMISSIONS)
    )


async def redirect_if_unauthenticated(
    connection: HTTPConnection, user: Annotated[User | None, Depends(get_current_user)]
) -> User:
    if user is None:
        raise HTTPException(
            status_code=302,
            headers={"location": str(connection.url_for("login_get"))},
            detail="Invalid username",
        )
    if not user.enabled:
        raise HTTPException(
            status_code=302,
            headers={"location": str(connection.url_for("login_get"))},
            detail="Disabled user",
        )
    return user


async def redirect_if_authenticated(
    connection: HTTPConnection, user: Annotated[User, Depends(get_current_user)]
) -> None:
    if user is not None:
        if not user.enabled:
            return
        raise HTTPException(
            status_code=302,
            headers={"location": str(connection.url_for("ui_root"))},
            detail="Already logged in",
        )
    if await User.all().count() == 0:
        raise HTTPException(
            status_code=302,
            headers={"location": str(connection.url_for("setup_get"))},
            detail="No users set up",
        )


async def redirect_if_users_exist(connection: HTTPConnection) -> None:
    if await User.all().count() > 0:
        raise HTTPException(
            status_code=302,
            headers={"location": str(connection.url_for("login_get"))},
            detail="An admin user already exists",
        )


async def validate_current_user(
    request: Request, user: Annotated[User | None, Depends(get_current_user)]
) -> User | APIKey:
    api_key = getattr(request.state, "api_key", None)
    if isinstance(api_key, APIKey):
        return api_key
    if user is None:
        raise HTTPException(
            status_code=401,
            detail="Not authenticated",
            headers={"WWW-Authenticate": "Bearer"},
        )
    if not user.enabled:
        raise HTTPException(
            status_code=401,
            detail="Disabled user",
            headers={"WWW-Authenticate": "Bearer"},
        )
    return user


def validate_user_permissions(
    connection: HTTPConnection,
    security: SecurityScopes,
    user: User | APIKey = Depends(validate_current_user),
) -> HTTPConnection:
    if not check_permissions(security.scopes, user.permissions):
        principal = f"API key {user.id}" if isinstance(user, APIKey) else user.username
        logger.warning("%s does not have sufficient permissions", principal)
        raise HTTPException(
            status_code=403,
            detail="Not enough permissions",
            headers={"WWW-Authenticate": "Bearer"},
        )
    return connection


def check_permissions(scopes: Iterable[str] | None, permissions: Iterable[str]) -> bool:
    deny_permissions = [p.lstrip("!") for p in permissions if p.startswith("!")]
    allow_permissions = [p for p in permissions if not p.startswith("!")]
    if scopes is None:
        return True
    for scope in scopes:
        if any([_check_permission(scope, permission) for permission in deny_permissions]):
            return False
        if not any([_check_permission(scope, permission) for permission in allow_permissions]):
            return False
    return True


def _check_permission(scope: str, permission: str) -> bool:
    split_scope = scope.split(".")
    for idx, permission in enumerate(permission.split(".")):
        if permission == "*":
            continue
        # a permission more specific than the scope does not grant it (e.g. "a.b.c" for scope "a.b")
        if idx >= len(split_scope) or not split_scope[idx] == permission:
            return False
    return True


def can_grant_permissions(granter_permissions: Iterable[str], permissions: Iterable[str]) -> bool:
    """A user may only grant permissions they hold themselves; denials ("!...") only restrict and are always allowed.

    A granted permission covering one of the granter's denials (e.g. "goosebit" for a granter with
    "!goosebit.settings") must be accompanied by the same denial.
    """
    granter_permissions = list(granter_permissions)
    permissions = list(permissions)
    granter_denials = [p.lstrip("!") for p in granter_permissions if p.startswith("!")]
    granted_denials = {p.lstrip("!") for p in permissions if p.startswith("!")}
    for permission in permissions:
        if permission.startswith("!"):
            continue
        if not check_permissions([permission], granter_permissions):
            return False
        for denial in granter_denials:
            if denial in granted_denials:
                continue
            # Rules use matching prefixes, so any shared prefix must honor the granter's denial.
            if all(
                allowed == denied or "*" in (allowed, denied)
                for allowed, denied in zip(permission.split("."), denial.split("."))
            ):
                return False
    return True
