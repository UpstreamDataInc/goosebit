"""OpenID Connect sign-in with gooseBit-managed accounts and permissions."""

import logging
import re
import secrets
from hashlib import sha256
from typing import Any
from urllib.parse import quote_plus

import httpx2
from authlib.integrations.base_client import OAuthError
from authlib.integrations.httpx_client import AsyncOAuth2Client
from fastapi import APIRouter, HTTPException, Request
from fastapi.responses import RedirectResponse
from itsdangerous import BadData, URLSafeTimedSerializer
from joserfc import jwt
from joserfc.errors import JoseError
from joserfc.jwk import KeySet
from tortoise.exceptions import IntegrityError

from goosebit.api.telemetry.metrics import users_count
from goosebit.audit import sso_event
from goosebit.auth import create_token, set_session_cookie
from goosebit.db.models import User
from goosebit.settings import config
from goosebit.settings.schema import GOOGLE_OIDC_ISSUER, SSOSettings, https_url
from goosebit.users import UserManager

logger = logging.getLogger(__name__)
router = APIRouter(prefix="/sso", include_in_schema=False)
FLOW_LIFETIME = 600


class SSOError(Exception):
    pass


def _flow_cookie_name(state: str) -> str:
    return f"goosebit_sso_{sha256(state.encode()).hexdigest()}"


def _flow_serializer() -> URLSafeTimedSerializer:
    return URLSafeTimedSerializer(config.secret_key.raw_value, salt="goosebit-oidc-flow")


def _matches_issuer(settings: SSOSettings, issuer: Any) -> bool:
    return issuer == settings.issuer or (settings.issuer == GOOGLE_OIDC_ISSUER and issuer == "accounts.google.com")


def _oauth_client(settings: SSOSettings) -> AsyncOAuth2Client:
    return AsyncOAuth2Client(
        client_id=settings.client_id,
        client_secret=settings.client_secret.get_secret_value() if settings.client_secret is not None else None,
        token_endpoint_auth_method=settings.client_auth_method,
        redirect_uri=settings.redirect_uri,
        scope=" ".join(settings.scopes),
        code_challenge_method="S256",
        timeout=10,
    )


async def _get_json(client: AsyncOAuth2Client, url: str) -> dict[str, Any]:
    response = await client.request("GET", url, withhold_token=True)
    result = response.raise_for_status().json()
    if not isinstance(result, dict):
        raise SSOError("Expected a JSON object from the provider")
    return result


async def _discover(client: AsyncOAuth2Client, settings: SSOSettings) -> dict[str, str]:
    metadata = await _get_json(client, f"{settings.issuer.rstrip('/')}/.well-known/openid-configuration")
    if metadata.get("issuer") != settings.issuer:
        raise SSOError("Discovery issuer did not match the configured issuer")
    endpoints = {}
    for name in ("authorization_endpoint", "token_endpoint", "jwks_uri"):
        endpoint = metadata.get(name)
        if not isinstance(endpoint, str):
            raise SSOError(f"Discovery response is missing {name}")
        endpoints[name] = https_url(endpoint)
    return endpoints


async def _exchange_code(settings: SSOSettings, code: str, verifier: str, nonce: str) -> dict[str, Any]:
    async with _oauth_client(settings) as client:
        endpoints = await _discover(client, settings)
        auth = None
        if settings.client_auth_method == "client_secret_basic" and settings.client_secret is not None:
            # OAuth requires form-encoding each credential before applying Basic auth.
            auth = httpx2.BasicAuth(
                quote_plus(settings.client_id), quote_plus(settings.client_secret.get_secret_value())
            )
        client.register_compliance_hook("access_token_response", httpx2.Response.raise_for_status)
        try:
            tokens = await client.fetch_token(
                endpoints["token_endpoint"],
                grant_type="authorization_code",
                code=code,
                code_verifier=verifier,
                auth=auth,
            )
        except TypeError as exc:
            raise SSOError("Provider returned an invalid token response") from exc
        if not isinstance(id_token := tokens.get("id_token"), str):
            raise SSOError("Token response did not include an ID token")

        serialized_keys = (await _get_json(client, endpoints["jwks_uri"])).get("keys")
        if not isinstance(serialized_keys, list):
            raise SSOError("Provider returned an invalid signing key set")
        try:
            keys = KeySet.import_key_set({"keys": serialized_keys})
        except (KeyError, TypeError) as exc:
            raise SSOError("Provider returned an invalid signing key set") from exc
        claims = jwt.decode(id_token, keys, algorithms=[settings.signing_algorithm]).claims

    jwt.JWTClaimsRegistry(
        iss={"essential": True},
        sub={"essential": True},
        aud={"essential": True},
        exp={"essential": True},
        iat={"essential": True},
    ).validate(claims)
    if claims.get("nonce") != nonce:
        raise SSOError("Unexpected ID token nonce")
    if not _matches_issuer(settings, claims["iss"]):
        raise SSOError("Unexpected ID token issuer")
    if claims["aud"] not in (settings.client_id, [settings.client_id]):
        raise SSOError("Unexpected ID token audience")
    if claims.get("azp", settings.client_id) != settings.client_id:
        raise SSOError("Unexpected ID token authorized party")
    subject = claims["sub"]
    if len(subject) > 255 or not subject.isascii():
        raise SSOError("Invalid ID token subject")
    if (workspace_domain := settings.google.workspace_domain) is not None:
        hosted_domain = claims.get("hd")
        if not isinstance(hosted_domain, str) or hosted_domain.lower() != workspace_domain:
            raise SSOError("ID token does not match the configured Google Workspace domain")
    return claims


async def _sso_user(settings: SSOSettings, claims: dict[str, Any], setup: bool) -> User:
    subject = claims["sub"]
    identity = settings.identity_for_subject(subject)
    existing: User | None = await User.get_or_none(sso_identity=identity)
    if existing is not None:
        return existing

    fallback_username = f"sso-{identity}"
    if not await User.exists():
        if not setup or config.standard_login_enabled or subject != settings.bootstrap_admin_subject:
            raise SSOError("Initial admin setup is required")
        username, permissions = "admin", ["*"]
    elif setup:
        raise SSOError("Initial admin setup has already completed")
    else:
        email_verified = claims.get("email_verified") is True
        email = claims.get("email")
        link_username = settings.account_links.get(subject)
        if (
            link_username is None
            and settings.link_accounts_by_email
            and email_verified
            and isinstance(email, str)
            and "@" in email
            and email not in settings.account_links.values()
        ):
            hosted_domain = claims.get("hd")
            # Google cannot vouch for continued ownership of third-party email addresses.
            if (
                settings.issuer != GOOGLE_OIDC_ISSUER
                or email.lower().endswith("@gmail.com")
                or (isinstance(hosted_domain, str) and hosted_domain)
            ) and await User.filter(username=email).exists():
                link_username = email

        if link_username is not None:
            await User.filter(username=link_username, sso_identity__isnull=True).update(sso_identity=identity)
            linked: User | None = await User.get_or_none(username=link_username, sso_identity=identity)
            if linked is None:
                raise SSOError("Account link does not match an available user")
            await UserManager.invalidate_user(link_username)
            await sso_event(linked, "user.sso_link")
            return linked

        preferred = email if email_verified else claims.get("preferred_username")
        username = fallback_username
        if isinstance(preferred, str) and re.fullmatch(r"[A-Za-z0-9_.@+-]{1,191}", preferred):
            username = preferred
        permissions = settings.default_permissions

    defaults = {"hashed_pwd": "", "sso_identity": identity, "permissions": permissions}
    user: User | None
    created: bool
    try:
        user, created = await User.get_or_create(username=username, defaults=defaults)
        if user.sso_identity != identity and not setup:
            user, created = await User.get_or_create(username=fallback_username, defaults=defaults)
    except IntegrityError:
        # Concurrent first sign-ins can present different profile names for the same subject.
        user = await User.get_or_none(sso_identity=identity)
        created = False

    if user is None or user.sso_identity != identity:
        raise SSOError("Unable to allocate an account for the SSO identity")
    if created:
        users_count.set(await User.all().count())
        await sso_event(user, "user.create", ", ".join(user.permissions))
    return user


def _role_permissions(settings: SSOSettings, claims: dict[str, Any]) -> list[str]:
    roles: Any = claims.get(settings.roles_claim)
    if roles is None:
        # Claim names may contain dots (e.g. URLs), so the dotted path is only a fallback.
        roles = claims
        for key in settings.roles_claim.split("."):
            roles = roles.get(key) if isinstance(roles, dict) else None
    if not isinstance(roles, list):
        return []
    mapped = [settings.role_permissions.get(role, []) for role in roles if isinstance(role, str)]
    return sorted({permission for permissions in mapped for permission in permissions})


def _failure(request: Request, setup: bool = False) -> RedirectResponse:
    route = "setup_get" if setup else "login_get"
    return RedirectResponse(f"{request.url_for(route).path}?sso_error=1", status_code=303)


@router.get("/login")
async def sso_login(request: Request, setup: bool = False) -> RedirectResponse:
    settings = config.sso
    if settings is None:
        raise HTTPException(404, "SSO is disabled")
    users_exist = await User.exists()
    if users_exist and setup:
        return RedirectResponse(request.url_for("login_get").path, status_code=303)
    if not users_exist and (not setup or config.standard_login_enabled or settings.bootstrap_admin_subject is None):
        return RedirectResponse(request.url_for("setup_get").path, status_code=303)

    nonce = secrets.token_urlsafe(32)
    verifier = secrets.token_urlsafe(32)
    params = {"hd": settings.google.workspace_domain} if settings.google.workspace_domain else {}
    try:
        async with _oauth_client(settings) as client:
            endpoints = await _discover(client, settings)
            target, state = client.create_authorization_url(
                endpoints["authorization_endpoint"], nonce=nonce, code_verifier=verifier, **params
            )
    except (httpx2.HTTPError, ValueError, SSOError) as exc:
        logger.warning("SSO discovery failed (%s)", str(exc) if isinstance(exc, SSOError) else type(exc).__name__)
        return _failure(request, setup)

    response = RedirectResponse(target, status_code=303)
    response.headers["Cache-Control"] = "no-store"
    flow = {"state": state, "nonce": nonce, "verifier": verifier, "setup": setup, "provider": settings.provider_id}
    response.set_cookie(
        _flow_cookie_name(state),
        _flow_serializer().dumps(flow),
        max_age=FLOW_LIFETIME,
        path=request.url_for("sso_callback").path,
        secure=True,
        httponly=True,
        samesite="lax",
    )
    return response


@router.get("/callback")
async def sso_callback(request: Request) -> RedirectResponse:
    settings = config.sso
    code = request.query_params.get("code")
    state = request.query_params.get("state")
    cookie_name = _flow_cookie_name(state) if state else None
    flow_cookie = request.cookies.get(cookie_name) if cookie_name is not None else None
    setup = False
    try:
        if settings is None:
            raise SSOError("SSO is disabled")
        issuer = request.query_params.get("iss", settings.issuer)
        if not flow_cookie:
            raise SSOError("No pending sign-in for this authorization response")
        flow = _flow_serializer().loads(flow_cookie, max_age=FLOW_LIFETIME)
        setup = flow["setup"]
        if (
            not code
            or state != flow["state"]
            or not _matches_issuer(settings, issuer)
            or flow["provider"] != settings.provider_id
        ):
            raise SSOError("Invalid authorization response")
        claims = await _exchange_code(settings, code, flow["verifier"], flow["nonce"])
        user = await _sso_user(settings, claims, setup)
        # The identity provider owns permissions, so roles removed there are revoked at the next sign-in.
        if settings.role_permissions and (permissions := _role_permissions(settings, claims)) != user.permissions:
            user.permissions = permissions
            await UserManager.save_user(user, ["permissions"])
        if not user.enabled:
            raise SSOError("The linked user is disabled")
    except (BadData, httpx2.HTTPError, OAuthError, JoseError, IntegrityError, ValueError, SSOError) as exc:
        logger.warning("SSO sign-in failed (%s)", str(exc) if isinstance(exc, SSOError) else type(exc).__name__)
        response = _failure(request, setup)
    else:
        response = RedirectResponse(request.url_for("ui_root").path, status_code=303)
        token = create_token(
            user.username,
            sso_identity=user.sso_identity,
            sso_provider=settings.provider_id,
            sso_workspace_domain=settings.google.workspace_domain,
        )
        set_session_cookie(request, response, token, secure=True)

    if cookie_name is not None and flow_cookie is not None:
        response.delete_cookie(cookie_name, path=request.url_for("sso_callback").path, secure=True, httponly=True)
    response.headers["Cache-Control"] = "no-store"
    response.headers["Referrer-Policy"] = "no-referrer"
    return response
