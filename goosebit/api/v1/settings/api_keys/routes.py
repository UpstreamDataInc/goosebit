from typing import Annotated

from fastapi import APIRouter, Depends, HTTPException, Response, Security
from tortoise.transactions import in_transaction

from goosebit.api.responses import StatusResponse
from goosebit.audit import api_key_target, audit, audit_many, audit_update
from goosebit.auth import can_grant_permissions, validate_user_permissions
from goosebit.auth.api_keys import create_api_key
from goosebit.auth.permissions import SETTINGS_API_KEYS_PERMISSIONS
from goosebit.db.models import APIKey, User

from ..permissions import Principal, check_expected_permissions, validate_grant
from .requests import APIKeyCreate, APIKeyPatch, APIKeySelection, APIKeysPatch
from .responses import APIKeyCreated, APIKeySummary

router = APIRouter(prefix="/api-keys")
read_access = Security(validate_user_permissions, scopes=[SETTINGS_API_KEYS_PERMISSIONS["read"]()])
write_access = Security(validate_user_permissions, scopes=[SETTINGS_API_KEYS_PERMISSIONS["write"]()])
delete_access = Security(validate_user_permissions, scopes=[SETTINGS_API_KEYS_PERMISSIONS["delete"]()])


def validate_create(config: APIKeyCreate, principal: Principal) -> APIKeyCreate:
    validate_grant(principal, config.permissions)
    return config


def validate_patch(config: APIKeyPatch, principal: Principal) -> APIKeyPatch:
    validate_grant(principal, config.permissions)
    return config


async def get_manageable_keys(ids: list[int], principal: User | APIKey) -> list[APIKey]:
    keys: list[APIKey] = await APIKey.filter(id__in=ids).order_by("id").select_for_update()
    if len(keys) != len(set(ids)):
        raise HTTPException(404, "API key not found")
    for key in keys:
        if not can_grant_permissions(principal.permissions, key.permissions):
            raise HTTPException(403, f"Not enough permissions to modify API key #{key.id}")
    return keys


@router.get("", dependencies=[read_access])
async def settings_api_keys_get() -> list[APIKeySummary]:
    return [APIKeySummary.model_validate(key) for key in await APIKey.all().order_by("name", "id")]


@router.put("", status_code=201, dependencies=[write_access])
async def settings_api_keys_put(
    config: Annotated[APIKeyCreate, Depends(validate_create)], response: Response, principal: Principal
) -> APIKeyCreated:
    key, secret = await create_api_key(config.name, config.permissions, config.enabled)
    detail = ", ".join(config.permissions)
    if not config.enabled:
        detail = f"{detail} (disabled)".lstrip()
    await audit(principal, "api_key.create", api_key_target(key), detail)
    response.headers["Cache-Control"] = "no-store"
    return APIKeyCreated(**APIKeySummary.model_validate(key).model_dump(), key=secret)


@router.patch("", dependencies=[write_access])
async def settings_api_keys_bulk_patch(config: APIKeysPatch, principal: Principal) -> StatusResponse:
    async with in_transaction():
        keys = await get_manageable_keys(config.ids, principal)
        await APIKey.filter(id__in=config.ids).update(enabled=config.enabled)
        action = "api_key.enable" if config.enabled else "api_key.disable"
        await audit_many(principal, action, [api_key_target(key) for key in keys if key.enabled != config.enabled])
    return StatusResponse(success=True)


async def delete_keys(ids: list[int], principal: User | APIKey) -> StatusResponse:
    async with in_transaction():
        keys = await get_manageable_keys(ids, principal)
        await APIKey.filter(id__in=ids).delete()
        await audit_many(principal, "api_key.delete", [api_key_target(key) for key in keys])
    return StatusResponse(success=True)


@router.delete("", dependencies=[delete_access])
async def settings_api_keys_bulk_delete(config: APIKeySelection, principal: Principal) -> StatusResponse:
    return await delete_keys(config.ids, principal)


@router.patch("/{key_id}", dependencies=[write_access])
async def settings_api_keys_patch(
    key_id: int, config: Annotated[APIKeyPatch, Depends(validate_patch)], principal: Principal
) -> APIKeySummary:
    updates = config.model_dump(exclude_none=True, exclude={"expected_permissions"})
    async with in_transaction():
        [key] = await get_manageable_keys([key_id], principal)
        check_expected_permissions(key.permissions, config.expected_permissions)
        if updates:
            old = {field: getattr(key, field) for field in updates}
            key.update_from_dict(updates)
            await key.save(update_fields=list(updates))
            await audit_update(principal, "api_key", api_key_target(key), old, updates)
        return APIKeySummary.model_validate(key)


@router.delete("/{key_id}", dependencies=[delete_access])
async def settings_api_keys_delete(key_id: int, principal: Principal) -> StatusResponse:
    return await delete_keys([key_id], principal)
