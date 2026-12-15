from __future__ import annotations

from pydantic import BaseModel

from goosebit.schema.audit import AuditLogSchema


class AuditResponse(BaseModel):
    audit: list[AuditLogSchema]
