from pydantic import BaseModel


class UsersSelection(BaseModel):
    usernames: list[str]


class UsersPutRequest(BaseModel):
    username: str
    password: str
    permissions: list[str]


class UserPermissionsPatchRequest(BaseModel):
    username: str
    permissions: list[str]
    expected_permissions: list[str] | None = None


class UsersPatchRequest(UsersSelection):
    enabled: bool


class UserPatchRequest(BaseModel):
    enabled: bool | None = None
    permissions: list[str] | None = None
    expected_permissions: list[str] | None = None


class UsersDeleteRequest(UsersSelection):
    pass
