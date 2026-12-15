from datetime import datetime

from pydantic import BaseModel, ConfigDict


class APIKeySummary(BaseModel):
    model_config = ConfigDict(from_attributes=True)

    id: int
    name: str
    permissions: list[str]
    enabled: bool
    last_used_at: datetime | None


class APIKeyCreated(APIKeySummary):
    key: str
