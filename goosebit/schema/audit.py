from __future__ import annotations

from datetime import datetime
from typing import Any

from pydantic import BaseModel, ConfigDict, field_serializer


class AuditLogSchema(BaseModel):
    model_config = ConfigDict(from_attributes=True)

    id: int
    created_at: datetime
    source: str
    actor: str
    action: str
    target: str | None
    detail: str | None

    @field_serializer("created_at")
    def serialize_created_at(self, created_at: datetime, _info: Any) -> int:
        return int(created_at.timestamp() * 1000)
