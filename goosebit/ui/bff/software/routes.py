from __future__ import annotations

import re
import time
import uuid
from typing import Annotated

from anyio import Path, open_file
from fastapi import APIRouter, Depends, Form, HTTPException, Query, Security, UploadFile
from fastapi.requests import Request
from tortoise.expressions import Q

from goosebit.api.v1.software import routes
from goosebit.auth import validate_user_permissions
from goosebit.auth.permissions import GOOSEBIT_PERMISSIONS
from goosebit.db.models import Hardware, Rollout, Software
from goosebit.settings import config
from goosebit.storage import storage
from goosebit.ui.bff.common.requests import DataTableRequest
from goosebit.ui.bff.common.util import parse_datatables_query
from goosebit.updates import check_remote_software_url, create_software_update
from goosebit.util.files import COPY_CHUNK_SIZE
from goosebit.util.path import validate_filename

from ..common.columns import SoftwareColumns
from ..common.responses import DTColumns
from .responses import BFFSoftwareResponse, SoftwareUploadResponse

router = APIRouter(prefix="/software")

UPLOAD_PREFIX = "upload-"
UPLOAD_ID_PATTERN = re.compile(r"[0-9a-f]{32}")
# seconds without a new chunk after which an upload is considered aborted
UPLOAD_MAX_IDLE = 60 * 60


@router.get(
    "",
    dependencies=[Security(validate_user_permissions, scopes=[GOOSEBIT_PERMISSIONS["software"]["read"]()])],
)
async def software_get(
    dt_query: Annotated[DataTableRequest, Depends(parse_datatables_query)],
    ids: list[str] = Query(default=None),
) -> BFFSoftwareResponse:
    filters: list[Q] = []

    if ids is not None:
        hardware = await Hardware.filter(devices__id__in=ids).distinct()
        filters.append(Q(*[Q(compatibility__id=c.id) for c in hardware], join_type="AND"))

    def search_filter(search_value: str) -> Q:
        base_filter = Q(Q(uri__icontains=search_value), Q(version__icontains=search_value), join_type="OR")
        return Q(base_filter, join_type="AND")

    query = Software.all().prefetch_related("compatibility")

    return await BFFSoftwareResponse.convert(dt_query, query, search_filter, Q(*filters))


@router.api_route(
    "",
    methods=["QUERY"],
    dependencies=[Security(validate_user_permissions, scopes=[GOOSEBIT_PERMISSIONS["software"]["read"]()])],
)
async def software_query(dt_query: DataTableRequest, ids: list[str] = Query(default=None)) -> BFFSoftwareResponse:
    return await software_get(dt_query, ids)


@router.post(
    "",
    dependencies=[Security(validate_user_permissions, scopes=[GOOSEBIT_PERMISSIONS["software"]["read"]()])],
)
async def software_post(dt_query: DataTableRequest) -> BFFSoftwareResponse:
    def search_filter(search_value: str) -> Q:
        return Q(uri__icontains=search_value) | Q(version__icontains=search_value)

    query = Software.all().prefetch_related("compatibility")

    return await BFFSoftwareResponse.convert(dt_query, query, search_filter)


router.add_api_route(
    "",
    routes.software_delete,
    methods=["DELETE"],
    dependencies=[Security(validate_user_permissions, scopes=[GOOSEBIT_PERMISSIONS["software"]["delete"]()])],
    name="bff_software_delete",
)


@router.put(
    "",
    dependencies=[Security(validate_user_permissions, scopes=[GOOSEBIT_PERMISSIONS["software"]["write"]()])],
)
async def put_update(
    request: Request,
    url: str = Form(default=None),
    chunk: UploadFile = Form(default=None),
    init: bool = Form(default=None),
    done: bool = Form(default=None),
    filename: str = Form(default=None),
    update_timeout: int | None = Form(default=None, ge=1),
    upload_id: str = Form(default=None),
) -> SoftwareUploadResponse | None:
    if url is not None:
        # remote file
        await check_remote_software_url(url)
        software = await Software.get_or_none(uri=url)
        if software is not None:
            rollout_count = await Rollout.filter(software=software).count()
            if rollout_count == 0:
                await software.delete()
            else:
                raise HTTPException(409, "Software with same URL already exists and is referenced by rollout")

        await create_software_update(url, None, update_timeout)
    else:
        # local file, uploaded in chunks; each upload gets its own temporary file
        temp_dir = Path(await storage.get_temp_dir())

        try:
            file_path = await validate_filename(filename, temp_dir)
        except ValueError as e:
            raise HTTPException(400, f"Invalid filename: {e}")

        if init:
            await _remove_stale_uploads(temp_dir)
            upload_id = uuid.uuid4().hex
            temp_file = _upload_temp_file(temp_dir, upload_id)
            # exclusive create, never continue or replace another upload
            async with await open_file(temp_file, "xb"):
                pass
        else:
            if upload_id is None or not UPLOAD_ID_PATTERN.fullmatch(upload_id):
                raise HTTPException(400, "Invalid or missing upload id")
            temp_file = _upload_temp_file(temp_dir, upload_id)
            if not await temp_file.is_file():
                raise HTTPException(404, "Upload not found or expired")

        async with await open_file(temp_file, "ab") as f:
            while data := await chunk.read(COPY_CHUNK_SIZE):
                await f.write(data)

        max_size = config.max_software_size
        if max_size is not None and (await temp_file.stat()).st_size > max_size:
            await temp_file.unlink(missing_ok=True)
            raise HTTPException(413, f"File exceeds the maximum size of {max_size} bytes")

        if done:
            try:
                absolute = await file_path.absolute()
                await create_software_update(absolute.as_uri(), temp_file, update_timeout)
            finally:
                await temp_file.unlink(missing_ok=True)

        return SoftwareUploadResponse(upload_id=upload_id)

    return None


def _upload_temp_file(temp_dir: Path, upload_id: str) -> Path:
    return temp_dir.joinpath(f"{UPLOAD_PREFIX}{upload_id}.tmp")


async def _remove_stale_uploads(temp_dir: Path) -> None:
    # remove files of uploads that received no chunk for UPLOAD_MAX_IDLE seconds (aborted uploads)
    now = time.time()
    async for path in temp_dir.glob(f"{UPLOAD_PREFIX}*.tmp"):
        try:
            if now - (await path.stat()).st_mtime > UPLOAD_MAX_IDLE:
                await path.unlink(missing_ok=True)
        except FileNotFoundError:
            pass


@router.get(
    "/columns",
    dependencies=[Security(validate_user_permissions, scopes=[GOOSEBIT_PERMISSIONS["software"]["read"]()])],
    response_model_exclude_none=True,
)
async def devices_get_columns() -> DTColumns:
    columns = list(
        filter(
            None,
            [
                SoftwareColumns.id,
                SoftwareColumns.name,
                SoftwareColumns.version,
                SoftwareColumns.compatibility,
                SoftwareColumns.size,
                SoftwareColumns.update_timeout,
                SoftwareColumns.created_at,
            ],
        )
    )
    return DTColumns(columns=columns)
