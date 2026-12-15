from typing import Annotated

from pydantic import BaseModel, StringConstraints

KeyName = Annotated[str, StringConstraints(strip_whitespace=True, min_length=1, max_length=255)]


class APIKeyCreate(BaseModel):
    name: KeyName
    permissions: list[str]
    enabled: bool = True


class APIKeyPatch(BaseModel):
    name: KeyName | None = None
    permissions: list[str] | None = None
    expected_permissions: list[str] | None = None
    enabled: bool | None = None


class APIKeySelection(BaseModel):
    ids: list[int]


class APIKeysPatch(APIKeySelection):
    enabled: bool
