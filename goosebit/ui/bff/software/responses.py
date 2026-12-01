from typing import Any, Callable

from pydantic import BaseModel, Field
from tortoise.expressions import Q
from tortoise.queryset import QuerySet

from goosebit.schema.software import SoftwareSchema

from ..common.columns import SoftwareColumns, orderable_names, searchable_names
from ..common.requests import DataTableOrderDirection, DataTableRequest


class SoftwareUploadResponse(BaseModel):
    upload_id: str


class BFFSoftwareResponse(BaseModel):
    data: list[SoftwareSchema]
    draw: int
    records_total: int = Field(serialization_alias="recordsTotal")
    records_filtered: int = Field(serialization_alias="recordsFiltered")

    @classmethod
    async def convert(
        cls,
        dt_query: DataTableRequest,
        query: QuerySet[Any],
        search_filter: Callable[[str], Any],
        alt_filter: Q | None = None,
    ) -> "BFFSoftwareResponse":
        dt_query = dt_query.restricted(searchable_names(SoftwareColumns), orderable_names(SoftwareColumns))
        total_records = await query.count()

        if alt_filter is not None:
            query = query.filter(alt_filter)

        if dt_query.search.value:
            query = query.filter(search_filter(dt_query.search.value))

        for column in dt_query.columns:
            query = query.filter(column.query)

        filtered_records = await query.count()

        if len(dt_query.order) > 0 and dt_query.order[0].name == "version":
            # ordering cannot be delegated to database as semantic versioning sorting is not supported
            software = await query.all()
            reverse = dt_query.order[0].dir == DataTableOrderDirection.DESCENDING
            software.sort(key=lambda s: s.parsed_version, reverse=reverse)

            # in-memory paging
            if dt_query.length is None:
                software = software[dt_query.start :]
            else:
                software = software[dt_query.start : dt_query.start + dt_query.length]

        else:
            if dt_query.order_query:
                query = query.order_by(dt_query.order_query)

            # Apply ordering before database-side paging.
            if dt_query.length is not None:
                query = query.limit(dt_query.length)

            software = await query.offset(dt_query.start).all()
        data = [SoftwareSchema.model_validate(s) for s in software]

        return cls(data=data, draw=dt_query.draw, records_total=total_records, records_filtered=filtered_records)
