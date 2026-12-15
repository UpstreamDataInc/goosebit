from pydantic import BaseModel, Field

from goosebit.api.v1.settings.api_keys.responses import APIKeySummary


class BFFAPIKeysResponse(BaseModel):
    data: list[APIKeySummary]
    draw: int
    records_total: int = Field(serialization_alias="recordsTotal")
    records_filtered: int = Field(serialization_alias="recordsFiltered")
