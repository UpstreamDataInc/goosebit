from typing import Annotated

from fastapi import Depends, HTTPException

from goosebit.auth import can_grant_permissions, validate_current_user
from goosebit.auth.permissions import is_known_permission
from goosebit.db.models import APIKey, User

Principal = Annotated[User | APIKey, Depends(validate_current_user)]


def validate_grant(principal: User | APIKey, permissions: list[str] | None) -> None:
    if permissions is None:
        return
    unknown = [permission for permission in permissions if not is_known_permission(permission)]
    if unknown:
        raise HTTPException(422, f"Unknown permissions: {', '.join(unknown)}")
    if not can_grant_permissions(principal.permissions, permissions):
        raise HTTPException(403, "Cannot grant permissions you do not have yourself")


def check_expected_permissions(current: list[str], expected: list[str] | None) -> None:
    if expected is not None and current != expected:
        raise HTTPException(409, "Permissions have changed. Reload and review the latest permissions before saving.")
