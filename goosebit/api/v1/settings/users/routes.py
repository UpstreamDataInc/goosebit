from __future__ import annotations

from fastapi import APIRouter, Depends, HTTPException, Security
from fastapi.requests import Request

from goosebit.api.responses import StatusResponse
from goosebit.auth import (
    can_grant_permissions,
    validate_current_user,
    validate_user_permissions,
)
from goosebit.auth.permissions import GOOSEBIT_PERMISSIONS, is_known_permission
from goosebit.db.models import User
from goosebit.users import UserManager, create_user

from .requests import UsersDeleteRequest, UsersPatchRequest, UsersPutRequest
from .responses import SettingsUsersResponse

router = APIRouter(prefix="/users")


async def _ensure_manageable(current_user: User, usernames: list[str]) -> None:
    # users must not manage themselves (lockout) or users holding permissions they do not have themselves
    for username in usernames:
        if username == current_user.username:
            raise HTTPException(403, "You cannot modify your own user")
        user = await User.get_or_none(username=username)
        if user is not None and not can_grant_permissions(current_user.permissions, user.permissions):
            raise HTTPException(403, f"Not enough permissions to modify user {username}")


@router.get(
    "",
    dependencies=[Security(validate_user_permissions, scopes=[GOOSEBIT_PERMISSIONS["settings"]["users"]["read"]()])],
)
async def settings_users_get(_: Request) -> SettingsUsersResponse:
    users = await User.all()
    return SettingsUsersResponse(users=users)


@router.put(
    "",
    dependencies=[Security(validate_user_permissions, scopes=[GOOSEBIT_PERMISSIONS["settings"]["users"]["write"]()])],
)
async def settings_users_put(
    _: Request, user: UsersPutRequest, current_user: User = Depends(validate_current_user)
) -> StatusResponse:
    unknown = [p for p in user.permissions if not is_known_permission(p)]
    if unknown:
        raise HTTPException(422, f"Unknown permissions: {', '.join(unknown)}")
    if not can_grant_permissions(current_user.permissions, user.permissions):
        raise HTTPException(403, "Cannot grant permissions you do not have yourself")
    await create_user(username=user.username, password=user.password, permissions=user.permissions)
    return StatusResponse(success=True)


@router.delete(
    "",
    dependencies=[Security(validate_user_permissions, scopes=[GOOSEBIT_PERMISSIONS["settings"]["users"]["delete"]()])],
)
async def settings_users_delete(
    _: Request, config: UsersDeleteRequest, current_user: User = Depends(validate_current_user)
) -> StatusResponse:
    await _ensure_manageable(current_user, config.usernames)
    await UserManager.delete_users(config.usernames)
    return StatusResponse(success=True)


@router.patch(
    "",
    dependencies=[Security(validate_user_permissions, scopes=[GOOSEBIT_PERMISSIONS["settings"]["users"]["delete"]()])],
)
async def settings_users_patch(
    _: Request, config: UsersPatchRequest, current_user: User = Depends(validate_current_user)
) -> StatusResponse:
    await _ensure_manageable(current_user, config.usernames)
    for username in config.usernames:
        if await User.get_or_none(username=username) is None:
            raise HTTPException(404, f"User with username {username} not found")

        user = await UserManager.get_user(username)
        await UserManager.update_enabled(user, config.enabled)
    return StatusResponse(success=True)
