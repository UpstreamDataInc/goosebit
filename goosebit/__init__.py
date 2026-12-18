import asyncio
import importlib.metadata
from contextlib import asynccontextmanager
from logging import getLogger
from typing import Annotated, AsyncGenerator, Awaitable, Callable

from fastapi import Depends, FastAPI, HTTPException
from fastapi.exception_handlers import http_exception_handler
from fastapi.requests import Request
from fastapi.responses import RedirectResponse, Response
from fastapi.security import OAuth2PasswordRequestForm
from opentelemetry.instrumentation.fastapi import FastAPIInstrumentor as Instrumentor
from prometheus_client import start_http_server
from starlette.exceptions import HTTPException as StarletteHTTPException
from tortoise.exceptions import ValidationError

from goosebit import api, db, health, plugins, ui, updater
from goosebit.api.telemetry.metrics import devices_count, users_count
from goosebit.auth import (
    SESSION_COOKIE,
    get_user_from_request,
    login_user,
    permissions,
    redirect_if_authenticated,
    redirect_if_users_exist,
    set_session_cookie,
    sso,
)
from goosebit.db.models import Device, User
from goosebit.device_manager import DeviceManager
from goosebit.settings import PWD_CXT, config  # type: ignore[attr-defined]
from goosebit.ui.nav import nav
from goosebit.ui.static import static
from goosebit.ui.templates import templates
from goosebit.users import create_initial_user

logger = getLogger(__name__)


async def timeout_loop() -> None:
    while True:
        await asyncio.sleep(60)
        try:
            await DeviceManager.timeout_stale_updates()
        except Exception:
            logger.exception("Checking for timed out updates failed")


@asynccontextmanager
async def lifespan(_: FastAPI) -> AsyncGenerator[None, None]:
    db_ready = await db.init()
    if not db_ready:
        logger.exception("DB does not exist, try running `poetry run aerich upgrade`.")

    logger.debug(f"Initialized storage backend: {config.storage.backend}")

    if db_ready:
        timeout_task = asyncio.create_task(timeout_loop())
        # Otherwise the gauges stay unset until a device or user is created or deleted.
        devices_count.set(await Device.all().count())
        users_count.set(await User.all().count())
        if config.metrics.prometheus.enable and config.metrics.prometheus.port:
            start_http_server(config.metrics.prometheus.port)
        yield
        timeout_task.cancel()
    await db.close()


app = FastAPI(
    title="gooseBit",
    summary="A simplistic, opinionated remote update server implementing hawkBit™'s DDI API.",
    version=importlib.metadata.version("goosebit"),
    lifespan=lifespan,
    license_info={
        "name": "Apache 2.0",
        "identifier": "Apache-2.0",
    },
    redoc_url=None,
)
if isinstance(config.tenant, list):
    for tenant in config.tenant:
        app.include_router(updater.router, prefix=f"/{tenant}")  # type: ignore[attr-defined]
elif isinstance(config.tenant, str):
    app.include_router(updater.router, prefix=f"/{config.tenant}")  # type: ignore[attr-defined]
app.include_router(ui.router)  # type: ignore[attr-defined]
app.include_router(api.router)  # type: ignore[attr-defined]
app.include_router(health.router)
app.include_router(sso.router)
app.mount("/static", static, name="static")
Instrumentor.instrument_app(app)

for plugin in plugins.load():
    if plugin.middleware is not None:
        logger.info(f"Adding middleware for plugin: {plugin.name}")
        app.add_middleware(plugin.middleware)  # type: ignore[arg-type]
    if plugin.router is not None:
        logger.info(f"Adding routing handler for plugin: {plugin.name}")
        app.include_router(router=plugin.router, prefix=plugin.url_prefix)
    if plugin.db_model_path is not None:
        logger.info(f"Adding db handler for plugin: {plugin.name}")
        db.config.add_models(plugin.db_model_path)
    if plugin.static_files is not None:
        logger.info(f"Adding static files handler for plugin: {plugin.name}")
        app.mount(f"{plugin.url_prefix}/static", plugin.static_files, name=plugin.static_files_name)
    if plugin.templates is not None:
        logger.info(f"Adding template handler for plugin: {plugin.name}")
        templates.add_template_handler(plugin.templates)  # type: ignore[attr-defined]
    if plugin.update_source_hook is not None:
        DeviceManager.add_update_source(plugin.update_source_hook)
    if plugin.config_data_hook is not None:
        DeviceManager.add_config_callback(plugin.config_data_hook)
    if plugin.permissions is not None:
        permissions.HANDLER.append(plugin.permissions)

if config.sso is not None:
    unknown_permissions = [rule for rule in config.sso.default_permissions if not permissions.is_known_permission(rule)]
    if unknown_permissions:
        raise ValueError(f"Unknown SSO default permissions: {', '.join(unknown_permissions)}")
    for role, rules in config.sso.role_permissions.items():
        if unknown_permissions := [rule for rule in rules if not permissions.is_known_permission(rule)]:
            raise ValueError(f"Unknown SSO permissions for role {role}: {', '.join(unknown_permissions)}")


# Custom exception handler for Tortoise ValidationError
@app.exception_handler(ValidationError)
async def tortoise_validation_exception_handler(request: Request, exc: ValidationError) -> None:
    raise HTTPException(422, str(exc))


# Extend default handler to do logging
@app.exception_handler(StarletteHTTPException)
async def custom_http_exception_handler(request: Request, exc: StarletteHTTPException) -> Response:
    logger.warning(f"HTTPException, request={request.url}, status={exc.status_code}, detail={exc.detail}")
    return await http_exception_handler(request, exc)


@app.middleware("http")
async def attach_user(request: Request, call_next: Callable[[Request], Awaitable[Response]]) -> Response:
    request.scope["user"] = await get_user_from_request(request)
    return await call_next(request)


@app.middleware("http")
async def attach_nav(request: Request, call_next: Callable[[Request], Awaitable[Response]]) -> Response:
    request.scope["nav"] = nav.get()
    return await call_next(request)


@app.middleware("http")
async def attach_config(request: Request, call_next: Callable[[Request], Awaitable[Response]]) -> Response:
    request.scope["config"] = config
    return await call_next(request)


@app.get("/", include_in_schema=False)
def root_redirect(request: Request) -> RedirectResponse:
    return RedirectResponse(request.url_for("ui_root"))


@app.get("/login", include_in_schema=False, dependencies=[Depends(redirect_if_authenticated)])
async def login_get(request: Request) -> Response:
    if not config.standard_login_enabled and not request.query_params.get("sso_error"):
        return RedirectResponse(request.url_for("sso_login").path, status_code=303)
    return templates.TemplateResponse(request, "login.html.jinja")


@app.post("/login", include_in_schema=False)
async def login_post(
    request: Request, response: Response, form_data: Annotated[OAuth2PasswordRequestForm, Depends()]
) -> dict[str, str]:
    token = await login_user(form_data.username, form_data.password)
    set_session_cookie(request, response, token)
    return {"access_token": token, "token_type": "bearer"}


# Setup is only allowed while no user exists, otherwise anyone could create an admin account
@app.get("/setup", include_in_schema=False, dependencies=[Depends(redirect_if_users_exist)])
async def setup_get(request: Request) -> Response:
    return templates.TemplateResponse(request, "setup.html.jinja")


@app.post("/setup", include_in_schema=False, dependencies=[Depends(redirect_if_users_exist)])
async def setup_post(
    request: Request, response: Response, form_data: Annotated[OAuth2PasswordRequestForm, Depends()]
) -> dict[str, str]:
    if not config.standard_login_enabled:
        raise HTTPException(403, "Use SSO to set up the initial admin")
    await create_initial_user(form_data.username, PWD_CXT.hash(form_data.password))
    token = await login_user(form_data.username, form_data.password)
    set_session_cookie(request, response, token)
    return {"access_token": token, "token_type": "bearer"}


@app.get("/logout", include_in_schema=False)
async def logout(request: Request) -> RedirectResponse:
    resp = RedirectResponse(request.url_for("login_get"), status_code=302)
    resp.delete_cookie(key=SESSION_COOKIE, path="/", httponly=True, samesite="lax")
    return resp
