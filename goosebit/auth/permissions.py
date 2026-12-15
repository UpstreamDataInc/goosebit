from typing import Any, Optional

from pydantic import BaseModel, Field, computed_field


class Permission(BaseModel):
    def model_post_init(self, ctx: Any) -> None:
        if self.sub_permissions is None:
            return
        for permission in self.sub_permissions:
            permission.parent_permission = self

    def __call__(self, *args: Any, **kwargs: Any) -> str:
        if self.parent_permission is None:
            return self.name
        return ".".join([self.parent_permission(), self.name])

    def __getitem__(self, item: str) -> "Permission":
        return self.sub_permissions_by_name[item]

    @property
    def sub_permissions_by_name(self) -> dict[str, "Permission"]:
        if self.sub_permissions is None:
            return {}
        return {item.name: item for item in self.sub_permissions}

    @computed_field  # type: ignore[prop-decorator]
    @property
    def value(self) -> str:
        return self()

    @computed_field  # type: ignore[prop-decorator]
    @property
    def parent(self) -> str | None:
        if self.parent_permission is not None:
            return self.parent_permission()
        return None

    name: str
    description: str

    parent_permission: Optional["Permission"] = Field(exclude=True, default=None)
    sub_permissions: list["Permission"] | None = None


READ_PERMISSION = Permission(name="read", description="Read access")
WRITE_PERMISSION = Permission(name="write", description="Write access")
DELETE_PERMISSION = Permission(name="delete", description="Delete access")

DEVICE_PERMISSIONS = Permission(
    name="device",
    description="Access to devices",
    sub_permissions=[
        READ_PERMISSION.model_copy(),
        WRITE_PERMISSION.model_copy(),
        DELETE_PERMISSION.model_copy(),
        # device authentication tokens are only returned to users holding this permission
        Permission(name="token", description="Read device authentication tokens"),
    ],
)
SOFTWARE_PERMISSIONS = Permission(
    name="software",
    description="Access to software",
    sub_permissions=[READ_PERMISSION.model_copy(), WRITE_PERMISSION.model_copy(), DELETE_PERMISSION.model_copy()],
)
ROLLOUT_PERMISSIONS = Permission(
    name="rollout",
    description="Access to rollouts",
    sub_permissions=[READ_PERMISSION.model_copy(), WRITE_PERMISSION.model_copy(), DELETE_PERMISSION.model_copy()],
)
AUDIT_PERMISSIONS = Permission(
    name="audit",
    description="Access to the audit log",
    sub_permissions=[READ_PERMISSION.model_copy()],
)
SETTINGS_USERS_PERMISSIONS = Permission(
    name="users",
    description="Access to user control",
    sub_permissions=[READ_PERMISSION.model_copy(), WRITE_PERMISSION.model_copy(), DELETE_PERMISSION.model_copy()],
)
SETTINGS_API_KEYS_PERMISSIONS = Permission(
    name="api_keys",
    description="Access to API key management",
    sub_permissions=[READ_PERMISSION.model_copy(), WRITE_PERMISSION.model_copy(), DELETE_PERMISSION.model_copy()],
)
SETTING_PERMISSIONS = Permission(
    name="settings",
    description="Access to settings",
    sub_permissions=[SETTINGS_USERS_PERMISSIONS, SETTINGS_API_KEYS_PERMISSIONS],
)

GOOSEBIT_PERMISSIONS = Permission(
    name="goosebit",
    description="Full access to GooseBit",
    sub_permissions=[
        DEVICE_PERMISSIONS,
        SOFTWARE_PERMISSIONS,
        ROLLOUT_PERMISSIONS,
        AUDIT_PERMISSIONS,
        SETTING_PERMISSIONS,
    ],
)


class PermissionHandler:
    def __init__(self, permissions: list[Permission]):
        self.permissions = permissions

    def append(self, permission: Permission) -> None:
        self.permissions.append(permission)

    def extend(self, permissions: list[Permission]) -> None:
        self.permissions.extend(permissions)


HANDLER = PermissionHandler([GOOSEBIT_PERMISSIONS])


def _permission_values(permissions: list[Permission]) -> set[str]:
    values: set[str] = set()
    for permission in permissions:
        values.add(permission.value)
        values |= _permission_values(permission.sub_permissions or [])
    return values


def is_known_permission(permission: str) -> bool:
    """Check that a permission string refers to a defined permission (optionally negated or as wildcard)."""
    name = permission[1:] if permission.startswith("!") else permission
    if name == "*":
        return True
    known = _permission_values(HANDLER.permissions)
    parts = name.removesuffix(".*").split(".")
    for value in known:
        scope = value.split(".")
        if len(parts) == len(scope) and all(part == "*" or part == segment for part, segment in zip(parts, scope)):
            return True
    return False
