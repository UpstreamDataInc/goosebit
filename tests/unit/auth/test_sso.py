import base64
import os
from hashlib import sha256
from pathlib import Path
from time import time
from typing import Any
from urllib.parse import parse_qs, urlsplit

import httpx2
import pytest
from authlib.integrations.httpx_client import AsyncOAuth2Client
from httpx2 import ASGITransport, AsyncClient, Response
from joserfc import jwt
from joserfc.jwk import RSAKey
from pydantic import SecretStr, ValidationError
from pydantic_settings import SettingsError

from goosebit.auth.migrate_sso_client import migrate_sso_client
from goosebit.db.models import AuditLog, User
from goosebit.settings import config
from goosebit.settings.schema import (
    GOOGLE_OIDC_ISSUER,
    GoogleSSOSettings,
    GooseBitSettings,
    SSOSettings,
)
from goosebit.users import UserManager

ISSUER = "https://identity.example"
APP_URL = "https://goosebit.example"
ADMIN = "testing@goosebit.test"
DEVICE_READ = "goosebit.device.read"
MEMBER = "member@example.com"
VIEWER_PERMISSIONS = [DEVICE_READ, "goosebit.software.read"]
ROLE_PERMISSIONS = {"admin": ["*"], "viewer": VIEWER_PERMISSIONS, "operator": ["goosebit.device.write"]}


@pytest.fixture
def oidc(monkeypatch: pytest.MonkeyPatch, request: pytest.FixtureRequest) -> dict[str, Any]:
    google = getattr(request, "param", None) == "google"
    public_client = getattr(request, "param", None) == "public"
    issuer = GOOGLE_OIDC_ISSUER if google else ISSUER
    authorize_url = f"{issuer}/o/oauth2/v2/auth" if google else f"{issuer}/authorize"
    token_url = "https://oauth2.googleapis.com/token" if google else f"{issuer}/token"
    jwks_url = "https://www.googleapis.com/oauth2/v3/certs" if google else f"{issuer}/jwks"
    settings = SSOSettings(
        issuer=issuer,
        client_id="goosebit.apps.googleusercontent.com" if google else "goosebit:client",
        client_secret=None if public_client else SecretStr("oidc-secret"),
        client_auth_method="client_secret_post" if google else "none" if public_client else "client_secret_basic",
        redirect_uri=f"{APP_URL}/sso/callback",
        google=GoogleSSOSettings(workspace_domain="Example.COM" if google else None),
        bootstrap_admin_subject="admin-subject",
        default_permissions=[DEVICE_READ],
    )
    monkeypatch.setattr(config, "sso", settings)
    signing_key = RSAKey.generate_key(2048, parameters={"kid": "test-key"})
    claims: dict[str, Any] = {"authorization_endpoint": authorize_url, "issuer": issuer}

    def provider(request: httpx2.Request) -> httpx2.Response:
        if str(request.url) == f"{issuer}/.well-known/openid-configuration":
            return httpx2.Response(
                200,
                json={
                    "issuer": issuer,
                    "authorization_endpoint": authorize_url,
                    "token_endpoint": token_url,
                    "jwks_uri": jwks_url,
                },
            )
        if str(request.url) == jwks_url:
            assert "authorization" not in request.headers
            return httpx2.Response(200, json={"keys": [signing_key.as_dict(private=False)]})
        assert str(request.url) == token_url
        assert request.method == "POST"
        form = parse_qs(request.content.decode())
        if google or public_client:
            assert "authorization" not in request.headers
            assert form["client_id"] == [settings.client_id]
            assert form.get("client_secret") == (None if public_client else ["oidc-secret"])
        else:
            assert request.headers["authorization"] == (
                "Basic " + base64.b64encode(b"goosebit%3Aclient:oidc-secret").decode()
            )
        assert form["grant_type"] == ["authorization_code"]
        assert form["redirect_uri"] == [settings.redirect_uri]
        assert form["code"] == ["provider-code"]
        verifier = form["code_verifier"][0]
        challenge = base64.urlsafe_b64encode(sha256(verifier.encode()).digest()).rstrip(b"=").decode()
        assert challenge == claims["challenge"]
        payload = {
            "iss": issuer,
            "sub": "member-subject",
            "aud": settings.client_id,
            "exp": int(time()) + 60,
            "iat": int(time()),
            "nonce": [claims["nonce"]] if claims.get("array_nonce") else claims["nonce"],
            "email": ADMIN,
            "email_verified": True,
            "permissions": ["*"],
            "roles": ["admin"],
            **claims.get("overrides", {}),
        }
        token = jwt.encode({"alg": "RS256", "kid": "test-key"}, payload, signing_key)
        return httpx2.Response(claims.get("token_status", 200), json={"id_token": token, "access_token": "unused"})

    def client_for_provider(**kwargs: Any) -> AsyncOAuth2Client:
        return AsyncOAuth2Client(transport=httpx2.MockTransport(provider), **kwargs)

    monkeypatch.setattr("goosebit.auth.sso.AsyncOAuth2Client", client_for_provider)
    return claims


async def start_sign_in(client: AsyncClient, oidc: dict[str, Any], path: str) -> dict[str, list[str]]:
    start = await client.get(path)
    assert start.status_code == 303
    assert "HttpOnly" in start.headers["set-cookie"]
    target = urlsplit(start.headers["location"])
    assert target._replace(query="").geturl() == oidc["authorization_endpoint"]
    params = parse_qs(target.query)
    assert config.sso is not None
    workspace_domain = config.sso.google.workspace_domain
    assert params.get("hd") == ([workspace_domain] if workspace_domain else None)
    assert params["code_challenge_method"] == ["S256"]
    return params


async def finish_sign_in(client: AsyncClient, oidc: dict[str, Any], params: dict[str, list[str]]) -> Response:
    oidc["challenge"] = params["code_challenge"][0]
    oidc["nonce"] = params["nonce"][0]
    return await client.get(
        "/sso/callback", params={"code": "provider-code", "state": params["state"][0], "iss": oidc["issuer"]}
    )


async def sign_in(client: AsyncClient, oidc: dict[str, Any], path: str = "/sso/login") -> Response:
    return await finish_sign_in(client, oidc, await start_sign_in(client, oidc, path))


@pytest.mark.asyncio
@pytest.mark.parametrize("oidc", ["google"], indirect=True)
@pytest.mark.parametrize("issuer", [GOOGLE_OIDC_ISSUER, "accounts.google.com"])
async def test_google_workspace_sign_in(test_app: Any, oidc: dict[str, Any], issuer: str) -> None:
    oidc["overrides"] = {"iss": issuer, "email": "member@example.com", "hd": "example.com"}
    async with AsyncClient(transport=ASGITransport(app=test_app), base_url=APP_URL) as client:
        assert (await sign_in(client, oidc)).headers["location"] == "/ui"
        assert await User.filter(username="member@example.com").exists()
        assert (await client.get("/api/v1/devices")).status_code == 200

        assert config.sso is not None
        config.sso.google.workspace_domain = "other.example"
        assert (await client.get("/api/v1/devices")).status_code == 401


@pytest.mark.asyncio
@pytest.mark.parametrize("oidc", ["google"], indirect=True)
@pytest.mark.parametrize("claims", [{}, {"hd": "other.example"}, {"hd": ["example.com"]}])
async def test_google_workspace_requires_matching_hosted_domain(
    test_app: Any, oidc: dict[str, Any], claims: dict[str, Any]
) -> None:
    oidc["overrides"] = {"email": "member@example.com", **claims}
    async with AsyncClient(transport=ASGITransport(app=test_app), base_url=APP_URL) as client:
        assert (await sign_in(client, oidc)).headers["location"] == "/login?sso_error=1"
        assert "session_id" not in client.cookies
        assert await User.all().count() == 1


def test_google_sso_reads_yaml_with_environment_overrides(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    for name in list(os.environ):
        if name.upper() == "GOOSEBIT_SSO" or name.upper().startswith("GOOSEBIT_SSO__"):
            monkeypatch.delenv(name)
    yaml_config = tmp_path / "goosebit.yaml"
    yaml_config.write_text(
        "sso:\n"
        "  issuer: https://accounts.google.com\n"
        "  client_id: goosebit.apps.googleusercontent.com\n"
        "  client_auth_method: client_secret_post\n"
        '  client_secret: "yaml-test-secret"\n'
        "  redirect_uri: https://goosebit.example/sso/callback\n"
        "  google:\n"
        "    workspace_domain: example.com\n"
        "  account_links:\n"
        "    TeamUser: member@example.com\n"
        "    AnotherUser: another@example.com\n"
    )
    monkeypatch.setenv("GOOSEBIT_SETTINGS", str(yaml_config))
    sso = GooseBitSettings().sso
    assert sso is not None and sso.client_secret == SecretStr("yaml-test-secret")
    assert sso.google.workspace_domain == "example.com"
    assert sso.account_links == {"TeamUser": "member@example.com", "AnotherUser": "another@example.com"}
    monkeypatch.setenv("GOOSEBIT_SSO__CLIENT_SECRET", "env-test-secret")
    monkeypatch.setenv("GOOSEBIT_SSO__GOOGLE__WORKSPACE_DOMAIN", "Other.Example")
    monkeypatch.setenv("GOOSEBIT_SSO__ACCOUNT_LINKS", '{"TeamUser":"other@example.com"}')
    sso = GooseBitSettings().sso
    assert sso is not None and sso.client_secret == SecretStr("env-test-secret")
    assert sso.google.workspace_domain == "other.example"
    assert sso.account_links == {"TeamUser": "other@example.com", "AnotherUser": "another@example.com"}

    monkeypatch.setenv("GOOSEBIT_SSO__ACCOUNT_LINKS", "{}")
    sso = GooseBitSettings().sso
    assert sso is not None and sso.account_links["TeamUser"] == "member@example.com"

    with monkeypatch.context() as nested:
        nested.setenv("GooseBit_Sso__Account_Links__TeamUser", "member@example.com")
        with pytest.raises(SettingsError, match="JSON object in GOOSEBIT_SSO__ACCOUNT_LINKS"):
            GooseBitSettings()

    monkeypatch.setenv("GOOSEBIT_SSO__WORKSPACE_DOMAIN", "legacy.example")
    with pytest.raises(ValidationError, match=r"sso\.workspace_domain"):
        GooseBitSettings()


@pytest.mark.parametrize("issuer, domain", [(ISSUER, "example.com"), (GOOGLE_OIDC_ISSUER, "*.example.com")])
def test_workspace_domain_config_rejects_other_providers_and_wildcards(issuer: str, domain: str) -> None:
    with pytest.raises(ValidationError, match="workspace_domain"):
        SSOSettings.model_validate(
            {
                "issuer": issuer,
                "client_id": "goosebit",
                "client_secret": "test-secret",
                "redirect_uri": f"{APP_URL}/sso/callback",
                "google": {"workspace_domain": domain},
            }
        )


@pytest.mark.asyncio
@pytest.mark.parametrize("oidc", [None, "public"], indirect=True)
async def test_sso_provisions_local_permissions_without_linking_by_email(test_app: Any, oidc: dict[str, Any]) -> None:
    async with AsyncClient(transport=ASGITransport(app=test_app), base_url=APP_URL) as client:
        login = await client.get("/login")
        assert "Sign in with SSO" in login.text and 'id="login_form"' in login.text
        assert (await sign_in(client, oidc)).headers["location"] == "/ui"
        assert (await client.get("/api/v1/devices")).status_code == 200
        assert (await client.get("/api/v1/settings/users")).status_code == 403
        user = await User.exclude(username=ADMIN).get()
        assert user.permissions == [DEVICE_READ]
        assert not user.hashed_pwd

        # Existing SSO accounts retain administrator-managed permissions across sign-ins.
        user.permissions = ["goosebit.software.read"]
        await UserManager.save_user(user, ["permissions"])
        await client.get("/logout")
        assert (await sign_in(client, oidc)).headers["location"] == "/ui"
        assert (await client.get("/api/v1/software")).status_code == 200
        assert (await client.get("/api/v1/devices")).status_code == 403
        assert await User.all().count() == 2
        log = [(e.source, e.actor, e.action, e.target, e.detail) for e in await AuditLog.all()]
        assert log == [("sso", user.username, "user.create", user.username, DEVICE_READ)]

        await UserManager.update_enabled(user, False)
        await client.get("/logout")
        assert (await sign_in(client, oidc)).headers["location"].endswith("/login?sso_error=1")


@pytest.mark.asyncio
async def test_sso_only_links_existing_admin_and_keeps_api_keys(
    test_app: Any, oidc: dict[str, Any], monkeypatch: pytest.MonkeyPatch
) -> None:
    assert config.sso is not None
    config.sso.account_links["member-subject"] = ADMIN
    async with AsyncClient(transport=ASGITransport(app=test_app), base_url=APP_URL) as client:
        credentials = {"username": ADMIN, "password": "test"}
        local = await client.post("/login", data=credentials)
        assert local.status_code == 200
        monkeypatch.setattr(config, "standard_login_enabled", False)
        assert (await client.get("/api/v1/settings/users")).status_code == 401
        assert (await client.post("/login", data=credentials)).status_code == 403
        login = await client.get("/login")
        assert login.status_code == 303
        assert login.headers["location"] == "/sso/login"

        failed = await client.get("/sso/callback?error=access_denied", follow_redirects=True)
        assert failed.status_code == 200 and failed.url.path == "/login"
        assert "SSO sign-in failed" in failed.text and "Sign in with SSO" in failed.text
        assert 'id="login_form"' not in failed.text

        assert (await sign_in(client, oidc, login.headers["location"])).headers["location"] == "/ui"
        admin = await User.get(username=ADMIN)
        assert admin.permissions == ["*"] and admin.hashed_pwd and admin.sso_identity
        log = [(e.source, e.actor, e.action, e.target) for e in await AuditLog.all()]
        assert log == [("sso", ADMIN, "user.sso_link", ADMIN)]
        assert await User.all().count() == 1
        settings = await client.get("/ui/settings")
        assert 'id="create-user-modal"' not in settings.text
        assert 'id="edit-user-modal"' in settings.text
        assert 'id="settings-api-keys-tab"' in settings.text
        for prefix in ("/api/v1", "/ui/bff"):
            response = await client.put(
                f"{prefix}/settings/users", json={"username": "local", "password": "example", "permissions": []}
            )
            assert response.status_code == 403
        key = await client.put("/api/v1/settings/api-keys", json={"name": "Inventory", "permissions": [DEVICE_READ]})
        assert key.status_code == 201
        logged_out = await client.get("/logout")
        assert "session_id" not in client.cookies
        login = await client.get(logged_out.headers["location"])
        assert login.headers["location"] == "/sso/login"
        response = await client.get("/api/v1/devices", headers={"Authorization": f"Bearer {key.json()['key']}"})
        assert response.status_code == 200


@pytest.mark.asyncio
@pytest.mark.parametrize("oidc", ["google"], indirect=True)
@pytest.mark.parametrize(
    "email_verified, hosted_domain, should_link",
    [(True, "example.com", True), (False, "example.com", False), (True, None, False)],
)
async def test_sso_email_link_requires_verified_authoritative_email(
    test_app: Any, oidc: dict[str, Any], email_verified: bool, hosted_domain: str | None, should_link: bool
) -> None:
    assert config.sso is not None
    config.sso.link_accounts_by_email = True
    config.sso.google.workspace_domain = hosted_domain
    oidc["overrides"] = {"email_verified": email_verified, "hd": hosted_domain}
    async with AsyncClient(transport=ASGITransport(app=test_app), base_url=APP_URL) as client:
        assert (await sign_in(client, oidc)).headers["location"] == "/ui"
        admin = await User.get(username=ADMIN)
        assert bool(admin.sso_identity) is should_link
        assert admin.permissions == ["*"]
        assert (await client.get("/api/v1/settings/users")).status_code == (200 if should_link else 403)
        assert await User.all().count() == (1 if should_link else 2)

        if should_link:
            await client.get("/logout")
            oidc["overrides"]["sub"] = "another-subject"
            assert (await sign_in(client, oidc)).headers["location"] == "/login?sso_error=1"
            assert "session_id" not in client.cookies


@pytest.mark.asyncio
async def test_sso_only_requires_explicit_admin_setup(
    test_app: Any, oidc: dict[str, Any], monkeypatch: pytest.MonkeyPatch
) -> None:
    await User.all().delete()
    monkeypatch.setattr(config, "standard_login_enabled", False)
    async with AsyncClient(transport=ASGITransport(app=test_app), base_url=APP_URL) as client:
        assert (await client.get("/login")).headers["location"] == f"{APP_URL}/setup"
        assert (await client.get("/sso/login")).headers["location"] == "/setup"
        setup_page = await client.get("/setup")
        assert "Set up admin with SSO" in setup_page.text
        assert (await client.post("/setup", data={"username": ADMIN, "password": "test"})).status_code == 403
        setup_path = "/sso/login?setup=true"
        assert (await sign_in(client, oidc, setup_path)).headers["location"].endswith("/setup?sso_error=1")
        assert not await User.exists()
        oidc["overrides"] = {"sub": "admin-subject"}
        assert (await sign_in(client, oidc, setup_path)).headers["location"] == "/ui"
        admin = await User.get(username="admin")
        assert admin.permissions == ["*"]
        assert (await client.get("/api/v1/settings/users")).status_code == 200


@pytest.mark.asyncio
@pytest.mark.parametrize("overrides", [{"aud": "wrong-client"}, {"nonce": "wrong-nonce"}])
async def test_sso_rejects_unmatched_id_token(test_app: Any, oidc: dict[str, Any], overrides: dict[str, Any]) -> None:
    oidc["overrides"] = overrides
    async with AsyncClient(transport=ASGITransport(app=test_app), base_url=APP_URL) as client:
        assert (await sign_in(client, oidc)).headers["location"].endswith("/login?sso_error=1")
        assert "session_id" not in client.cookies
        assert await User.all().count() == 1


@pytest.mark.asyncio
async def test_sso_requires_a_string_nonce(test_app: Any, oidc: dict[str, Any]) -> None:
    oidc["array_nonce"] = True
    async with AsyncClient(transport=ASGITransport(app=test_app), base_url=APP_URL) as client:
        assert (await sign_in(client, oidc)).headers["location"] == "/login?sso_error=1"
        assert "session_id" not in client.cookies


@pytest.mark.asyncio
async def test_sso_rejects_token_from_failed_exchange(test_app: Any, oidc: dict[str, Any]) -> None:
    oidc["token_status"] = 400
    async with AsyncClient(transport=ASGITransport(app=test_app), base_url=APP_URL) as client:
        assert (await sign_in(client, oidc)).headers["location"] == "/login?sso_error=1"
        assert "session_id" not in client.cookies
        assert await User.all().count() == 1


@pytest.mark.asyncio
async def test_sso_requires_browser_state(test_app: Any, oidc: dict[str, Any]) -> None:
    async with AsyncClient(transport=ASGITransport(app=test_app), base_url=APP_URL) as client:
        await client.get("/sso/login")
        response = await client.get("/sso/callback", params={"code": "provider-code", "state": "unrelated"})
        assert response.headers["location"].endswith("/login?sso_error=1")
        assert "session_id" not in client.cookies
        assert await User.all().count() == 1


@pytest.mark.asyncio
@pytest.mark.parametrize("callback_order", [(0, 1), (1, 0)])
async def test_sso_keeps_pending_sign_ins_independent(
    test_app: Any, oidc: dict[str, Any], callback_order: tuple[int, int]
) -> None:
    async with AsyncClient(transport=ASGITransport(app=test_app), base_url=APP_URL) as client:
        flows = [await start_sign_in(client, oidc, "/sso/login") for _ in range(2)]
        unrelated = await client.get("/sso/callback", params={"code": "provider-code", "state": "unrelated"})
        assert unrelated.headers["location"] == "/login?sso_error=1"
        for index in callback_order:
            assert (await finish_sign_in(client, oidc, flows[index])).headers["location"] == "/ui"
            assert (await finish_sign_in(client, oidc, flows[index])).headers["location"] == "/login?sso_error=1"


@pytest.mark.asyncio
async def test_sso_shows_access_pending_until_permissions_are_granted(test_app: Any, oidc: dict[str, Any]) -> None:
    assert config.sso is not None
    config.sso.default_permissions = []
    oidc["overrides"] = {"email": "member@example.com"}
    async with AsyncClient(transport=ASGITransport(app=test_app), base_url=APP_URL) as client:
        start = await sign_in(client, oidc)
        pending = await client.get(start.headers["location"])
        assert pending.status_code == 403
        assert pending.headers["content-type"].startswith("text/html")
        assert "<title>Access pending</title>" in pending.text and "member@example.com" in pending.text
        assert 'href="/ui">Retry' in pending.text and 'href="/logout">Sign out' in pending.text
        assert (await client.get("/login", follow_redirects=True)).url.path == "/ui"
        assert (await client.get("/ui/devices", follow_redirects=True)).url.path == "/ui"
        assert (await client.get("/api/v1/devices")).status_code == 403

        user = await User.get(username="member@example.com")
        user.permissions = ["goosebit.software.read"]
        await UserManager.save_user(user, ["permissions"])
        retry = await client.get("/ui", follow_redirects=True)
        assert retry.status_code == 200 and retry.url.path == "/ui/software"
        await client.get("/logout")
        assert "session_id" not in client.cookies


@pytest.mark.asyncio
@pytest.mark.parametrize("oidc", ["google"], indirect=True)
async def test_sso_client_migration_preserves_existing_accounts(
    test_app: Any, oidc: dict[str, Any], monkeypatch: pytest.MonkeyPatch
) -> None:
    settings = config.sso
    assert settings is not None
    monkeypatch.setattr(config, "standard_login_enabled", False)
    settings.account_links["admin-subject"] = ADMIN
    settings.link_accounts_by_email = True
    await User.create(username="linked@example.com", hashed_pwd="", permissions=["goosebit.software.read"])
    accounts = {
        "admin-subject": (ADMIN, ["*"]),
        "linked-subject": ("linked@example.com", ["goosebit.software.read"]),
        "member-subject": ("member@example.com", [DEVICE_READ]),
    }
    async with AsyncClient(transport=ASGITransport(app=test_app), base_url=APP_URL) as client:
        for subject, (username, _) in accounts.items():
            oidc["overrides"] = {"sub": subject, "email": username, "hd": "example.com"}
            assert (await sign_in(client, oidc)).headers["location"] == "/ui"

        new_client_id = "replacement.apps.googleusercontent.com"
        with pytest.raises(ValueError, match="No existing account links to subject"):
            await migrate_sso_client(settings, new_client_id, ["admin-subject", "unknown-subject"])
        assert (await User.get(username=ADMIN)).sso_identity == settings.identity_for_subject("admin-subject")

        await migrate_sso_client(settings, new_client_id, list(accounts))
        settings.client_id = new_client_id
        assert (await client.get("/api/v1/devices")).status_code == 401
        for subject, (username, permissions) in accounts.items():
            oidc["overrides"] = {"sub": subject, "email": username, "hd": "example.com"}
            assert (await sign_in(client, oidc)).headers["location"] == "/ui"
            assert (await client.get("/ui", follow_redirects=True)).status_code == 200
            user = await User.get(sso_identity=settings.identity_for_subject(subject))
            assert user.username == username and user.permissions == permissions
        assert await User.all().count() == len(accounts)


@pytest.mark.asyncio
async def test_sso_client_migration_rolls_back_on_identity_conflict(test_app: Any, oidc: dict[str, Any]) -> None:
    settings = config.sso
    assert settings is not None
    replacement = settings.model_copy(update={"client_id": "replacement"})
    for subject in ("first", "second"):
        await User.create(username=subject, hashed_pwd="", sso_identity=settings.identity_for_subject(subject))
    await User.create(username="conflict", hashed_pwd="", sso_identity=replacement.identity_for_subject("second"))

    with pytest.raises(ValueError, match="already uses one of these subjects"):
        await migrate_sso_client(settings, replacement.client_id, ["first", "second"])
    assert (await User.get(username="first")).sso_identity == settings.identity_for_subject("first")
    assert (await User.get(username="second")).sso_identity == settings.identity_for_subject("second")


@pytest.mark.asyncio
async def test_sso_client_migration_requires_opt_in_to_omit_linked_accounts(
    test_app: Any, oidc: dict[str, Any]
) -> None:
    settings = config.sso
    assert settings is not None
    replacement = settings.model_copy(update={"client_id": "replacement"})
    admin = await User.get(username=ADMIN)
    admin.sso_identity = settings.identity_for_subject("admin-subject")
    await admin.save(update_fields=["sso_identity"])
    member_identity = settings.identity_for_subject("member-subject")
    member = await User.create(username="member", hashed_pwd="", sso_identity=member_identity)
    await User.create(username="password-only", hashed_pwd=admin.hashed_pwd)

    with pytest.raises(ValueError, match=rf"Linked accounts omitted: \['{ADMIN}'\].*--allow-partial"):
        await migrate_sso_client(settings, replacement.client_id, ["member-subject"])
    await member.refresh_from_db()
    assert member.sso_identity == member_identity

    omitted = await migrate_sso_client(settings, replacement.client_id, ["member-subject"], allow_partial=True)
    assert omitted == [ADMIN]
    await member.refresh_from_db()
    await admin.refresh_from_db()
    assert member.sso_identity == replacement.identity_for_subject("member-subject")
    assert admin.sso_identity == settings.identity_for_subject("admin-subject")


def map_roles(roles_claim: str = "roles") -> None:
    assert config.sso is not None
    config.sso.default_permissions = []
    config.sso.roles_claim = roles_claim
    config.sso.role_permissions = ROLE_PERMISSIONS


@pytest.mark.asyncio
@pytest.mark.parametrize("roles_claim", ["roles", "realm_access.roles", "https://goosebit.example/roles"])
async def test_sso_role_permissions_replace_permissions_at_every_sign_in(
    test_app: Any, oidc: dict[str, Any], roles_claim: str
) -> None:
    map_roles(roles_claim)

    def with_roles(*roles: str) -> dict[str, Any]:
        nested = roles_claim == "realm_access.roles"
        return {"email": MEMBER, **({"realm_access": {"roles": roles}} if nested else {roles_claim: roles})}

    async with AsyncClient(transport=ASGITransport(app=test_app), base_url=APP_URL) as client:
        oidc["overrides"] = with_roles("viewer", "unmapped")
        assert (await sign_in(client, oidc)).headers["location"] == "/ui"
        user = await User.get(username=MEMBER)
        assert user.permissions == VIEWER_PERMISSIONS
        assert (await client.get("/api/v1/devices")).status_code == 200
        assert (await client.get("/api/v1/settings/users")).status_code == 403

        # Administrator changes only last until the next sign-in.
        user.permissions = ["*"]
        await UserManager.save_user(user, ["permissions"])
        await client.get("/logout")
        oidc["overrides"] = with_roles("viewer", "operator")
        assert (await sign_in(client, oidc)).headers["location"] == "/ui"
        permissions = [DEVICE_READ, "goosebit.device.write", "goosebit.software.read"]
        assert (await User.get(username=MEMBER)).permissions == permissions
        assert (await client.get("/api/v1/settings/users")).status_code == 403

        # Roles removed at the identity provider are revoked at the next sign-in.
        await client.get("/logout")
        oidc["overrides"] = with_roles("viewer")
        assert (await sign_in(client, oidc)).headers["location"] == "/ui"
        assert (await User.get(username=MEMBER)).permissions == VIEWER_PERMISSIONS
        assert await User.all().count() == 2


@pytest.mark.asyncio
@pytest.mark.parametrize("roles", [["unmapped"], "viewer", [{"name": "viewer"}], None])
async def test_sso_role_permissions_require_a_mapped_role(test_app: Any, oidc: dict[str, Any], roles: Any) -> None:
    map_roles()
    async with AsyncClient(transport=ASGITransport(app=test_app), base_url=APP_URL) as client:
        # First as a new account, then as an existing account whose roles were removed.
        for _ in range(2):
            oidc["overrides"] = {"email": MEMBER, "roles": roles}
            assert (await sign_in(client, oidc)).headers["location"] == "/ui"
            assert (await User.get(username=MEMBER)).permissions == []
            pending = await client.get("/ui")
            assert pending.status_code == 403 and "<title>Access pending</title>" in pending.text
            assert (await client.get("/api/v1/devices")).status_code == 403

            # Retry signs in again, so a role granted at the identity provider applies.
            assert 'href="/sso/login">Retry' in pending.text
            oidc["overrides"] = {"email": MEMBER, "roles": ["viewer"]}
            assert (await sign_in(client, oidc, "/sso/login")).headers["location"] == "/ui"
            assert (await client.get("/api/v1/devices")).status_code == 200
        assert await User.all().count() == 2


@pytest.mark.asyncio
async def test_sso_role_permissions_apply_to_linked_accounts_unless_disabled(
    test_app: Any, oidc: dict[str, Any]
) -> None:
    map_roles()
    assert config.sso is not None
    config.sso.account_links["member-subject"] = ADMIN
    async with AsyncClient(transport=ASGITransport(app=test_app), base_url=APP_URL) as client:
        oidc["overrides"] = {"roles": ["viewer"]}
        assert (await sign_in(client, oidc)).headers["location"] == "/ui"
        admin = await User.get(username=ADMIN)
        assert admin.sso_identity and admin.permissions == VIEWER_PERMISSIONS
        assert (await client.get("/api/v1/settings/users")).status_code == 403

        await client.get("/logout")
        oidc["overrides"] = {"roles": ["admin"]}
        assert (await sign_in(client, oidc)).headers["location"] == "/ui"
        assert "identity provider roles at every sign-in" in (await client.get("/ui/settings")).text

        await UserManager.update_enabled(await User.get(username=ADMIN), False)
        await client.get("/logout")
        assert (await sign_in(client, oidc)).headers["location"] == "/login?sso_error=1"
        assert "session_id" not in client.cookies
        assert not (await User.get(username=ADMIN)).enabled


@pytest.mark.asyncio
@pytest.mark.parametrize("roles, permissions", [(["admin"], ["*"]), (["viewer"], VIEWER_PERMISSIONS)])
async def test_sso_role_permissions_apply_to_bootstrap_admin(
    test_app: Any, oidc: dict[str, Any], monkeypatch: pytest.MonkeyPatch, roles: list[str], permissions: list[str]
) -> None:
    await User.all().delete()
    monkeypatch.setattr(config, "standard_login_enabled", False)
    map_roles()
    oidc["overrides"] = {"sub": "admin-subject", "roles": roles}
    async with AsyncClient(transport=ASGITransport(app=test_app), base_url=APP_URL) as client:
        assert (await sign_in(client, oidc, "/sso/login?setup=true")).headers["location"] == "/ui"
        assert (await User.get(username="admin")).permissions == permissions


@pytest.mark.parametrize(
    "settings, error",
    [
        ({"roles_claim": ""}, "roles_claim"),
        ({"role_permissions": {"admin": ["*"]}, "default_permissions": [DEVICE_READ]}, "cannot be combined"),
    ],
)
def test_role_permissions_config_rejects_invalid_settings(settings: dict[str, Any], error: str) -> None:
    with pytest.raises(ValidationError, match=error):
        SSOSettings.model_validate(
            {
                "issuer": ISSUER,
                "client_id": "goosebit",
                "client_secret": "test-secret",
                "redirect_uri": f"{APP_URL}/sso/callback",
                **settings,
            }
        )


def test_role_permissions_read_yaml_with_environment_overrides(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    for name in list(os.environ):
        if name.upper() == "GOOSEBIT_SSO" or name.upper().startswith("GOOSEBIT_SSO__"):
            monkeypatch.delenv(name)
    yaml_config = tmp_path / "goosebit.yaml"
    yaml_config.write_text(
        "sso:\n"
        f"  issuer: {ISSUER}\n"
        "  client_id: goosebit\n"
        '  client_secret: "yaml-test-secret"\n'
        f"  redirect_uri: {APP_URL}/sso/callback\n"
        "  roles_claim: realm_access.roles\n"
        "  role_permissions:\n"
        '    GooseBit-Admin: ["*"]\n'
    )
    monkeypatch.setenv("GOOSEBIT_SETTINGS", str(yaml_config))
    monkeypatch.setenv("GOOSEBIT_SSO__ROLE_PERMISSIONS", '{"Viewer":["goosebit.device.read"]}')
    sso = GooseBitSettings().sso
    assert sso is not None and sso.roles_claim == "realm_access.roles"
    assert sso.role_permissions == {"GooseBit-Admin": ["*"], "Viewer": [DEVICE_READ]}

    monkeypatch.setenv("GOOSEBIT_SSO__ROLE_PERMISSIONS__VIEWER", '["goosebit.device.read"]')
    with pytest.raises(SettingsError, match="JSON object in GOOSEBIT_SSO__ROLE_PERMISSIONS"):
        GooseBitSettings()
