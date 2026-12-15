from typing import Annotated

from fastapi import APIRouter, Depends, HTTPException, Security
from tortoise.transactions import in_transaction

from goosebit.api.responses import StatusResponse
from goosebit.audit import audit, audit_many, change
from goosebit.auth import can_grant_permissions, validate_user_permissions
from goosebit.auth.permissions import SETTINGS_USERS_PERMISSIONS
from goosebit.db.models import APIKey, User
from goosebit.schema.users import UserSchema
from goosebit.settings import config as settings
from goosebit.users import UserManager, create_user

from ..permissions import Principal, check_expected_permissions, validate_grant
from .requests import (
    UserPatchRequest,
    UsersDeleteRequest,
    UsersPatchRequest,
    UsersPutRequest,
)
from .responses import SettingsUsersResponse

router = APIRouter(prefix="/users")
read_access = Security(validate_user_permissions, scopes=[SETTINGS_USERS_PERMISSIONS["read"]()])
write_access = Security(validate_user_permissions, scopes=[SETTINGS_USERS_PERMISSIONS["write"]()])
delete_access = Security(validate_user_permissions, scopes=[SETTINGS_USERS_PERMISSIONS["delete"]()])


def validate_create(config: UsersPutRequest, principal: Principal) -> UsersPutRequest:
    if not settings.standard_login_enabled:
        raise HTTPException(403, "Standard user creation is disabled")
    validate_grant(principal, config.permissions)
    return config


def validate_patch(config: UserPatchRequest, principal: Principal) -> UserPatchRequest:
    validate_grant(principal, config.permissions)
    return config


async def get_manageable_users(
    usernames: list[str], principal: User | APIKey, *, require_all: bool = True
) -> list[User]:
    users: list[User] = await User.filter(username__in=usernames).order_by("username").select_for_update()
    for user in users:
        if isinstance(principal, User) and user.username == principal.username:
            raise HTTPException(403, "You cannot modify your own user")
        if not can_grant_permissions(principal.permissions, user.permissions):
            raise HTTPException(403, f"Not enough permissions to modify user {user.username}")
    if require_all:
        missing = set(usernames) - {user.username for user in users}
        if missing:
            raise HTTPException(404, f"User with username {min(missing)} not found")
    return users


@router.get("", dependencies=[read_access])
async def settings_users_get() -> SettingsUsersResponse:
    users = [UserSchema.model_validate(user) for user in await User.all()]
    return SettingsUsersResponse(users=users)


@router.put("", dependencies=[write_access])
async def settings_users_put(
    config: Annotated[UsersPutRequest, Depends(validate_create)], principal: Principal
) -> StatusResponse:
    existed = await User.exists(username=config.username)
    await create_user(username=config.username, password=config.password, permissions=config.permissions)
    if not existed:  # create_user leaves an existing user as it is
        await audit(principal, "user.create", config.username, ", ".join(config.permissions))
    return StatusResponse(success=True)


async def delete_users(usernames: list[str], principal: User | APIKey, *, require_all: bool) -> StatusResponse:
    async with in_transaction():
        users = await get_manageable_users(usernames, principal, require_all=require_all)
        await User.filter(username__in=[user.username for user in users]).delete()
        await audit_many(principal, "user.delete", [user.username for user in users])
    for username in set(usernames):
        await UserManager.invalidate_user(username)
    await UserManager.refresh_count()
    return StatusResponse(success=True)


@router.delete("", dependencies=[delete_access])
async def settings_users_delete(config: UsersDeleteRequest, principal: Principal) -> StatusResponse:
    return await delete_users(config.usernames, principal, require_all=False)


@router.patch("", dependencies=[write_access])
async def settings_users_patch(config: UsersPatchRequest, principal: Principal) -> StatusResponse:
    async with in_transaction():
        users = await get_manageable_users(config.usernames, principal)
        await User.filter(username__in=config.usernames).update(enabled=config.enabled)
        action = "user.enable" if config.enabled else "user.disable"
        await audit_many(principal, action, [user.username for user in users if user.enabled != config.enabled])
    for username in set(config.usernames):
        await UserManager.invalidate_user(username)
    return StatusResponse(success=True)


async def update_user(username: str, config: UserPatchRequest, principal: User | APIKey) -> UserSchema:
    updates = config.model_dump(exclude_none=True, include={"enabled", "permissions"})
    async with in_transaction():
        [user] = await get_manageable_users([username], principal)
        check_expected_permissions(user.permissions, config.expected_permissions)
        if updates:
            old_enabled, old_permissions = user.enabled, user.permissions
            user.update_from_dict(updates)
            await user.save(update_fields=list(updates))
            if user.enabled != old_enabled:
                await audit(principal, "user.enable" if user.enabled else "user.disable", username)
            if user.permissions != old_permissions:
                detail = change(", ".join(old_permissions), ", ".join(user.permissions))
                await audit(principal, "user.permissions", username, detail)
    if updates:
        await UserManager.invalidate_user(username)
    return UserSchema.model_validate(user)


@router.patch("/{username:path}", dependencies=[write_access])
async def settings_user_patch(
    username: str, config: Annotated[UserPatchRequest, Depends(validate_patch)], principal: Principal
) -> UserSchema:
    return await update_user(username, config, principal)


@router.delete("/{username:path}", dependencies=[delete_access])
async def settings_user_delete(username: str, principal: Principal) -> StatusResponse:
    return await delete_users([username], principal, require_all=True)
