from typing import Any, Callable

from pydantic import BaseModel, Field
from tortoise.queryset import QuerySet

from goosebit.schema.audit import AuditLogSchema
from goosebit.ui.bff.common.columns import (
    AuditColumns,
    orderable_names,
    searchable_names,
)
from goosebit.ui.bff.common.requests import DataTableRequest


class BFFAuditResponse(BaseModel):
    data: list[AuditLogSchema]
    draw: int
    records_total: int = Field(serialization_alias="recordsTotal")
    records_filtered: int = Field(serialization_alias="recordsFiltered")

    @classmethod
    async def convert(
        cls, dt_query: DataTableRequest, query: QuerySet[Any], search_filter: Callable[[str], Any]
    ) -> "BFFAuditResponse":
        dt_query = dt_query.restricted(searchable_names(AuditColumns), orderable_names(AuditColumns))
        total_records = await query.count()
        filtered = bool(dt_query.search.value) or any(column.search.searchable for column in dt_query.columns)
        if dt_query.search.value:
            query = query.filter(search_filter(dt_query.search.value))

        for column in dt_query.columns:
            query = query.filter(column.query)

        # the table only grows: do not count it twice for an unfiltered page
        filtered_records = await query.count() if filtered else total_records

        if dt_query.order_query:
            query = query.order_by(dt_query.order_query)

        if dt_query.length is not None:
            query = query.limit(dt_query.length)

        entries = await query.offset(dt_query.start).all()
        data = [AuditLogSchema.model_validate(r) for r in entries]

        return cls(data=data, draw=dt_query.draw, records_total=total_records, records_filtered=filtered_records)
