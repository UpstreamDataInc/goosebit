from __future__ import annotations

import random
import string
from typing import AsyncIterator

from fastapi import APIRouter, File, Form, HTTPException, Security, UploadFile
from fastapi.requests import Request

from goosebit.api.responses import StatusResponse
from goosebit.audit import audit_software
from goosebit.auth import validate_user_permissions
from goosebit.auth.permissions import SOFTWARE_PERMISSIONS
from goosebit.db.models import Rollout, Software
from goosebit.schema.software import SoftwareSchema
from goosebit.settings import config
from goosebit.storage import storage
from goosebit.updates import check_remote_software_url, create_software_update
from goosebit.util.files import COPY_CHUNK_SIZE, FileTooLargeError, write_limited
from goosebit.util.path import validate_filename

from .requests import SoftwareDeleteRequest
from .responses import SoftwareResponse

router = APIRouter(prefix="/software", tags=["software"])
read_access = Security(validate_user_permissions, scopes=[SOFTWARE_PERMISSIONS["read"]()])
write_access = Security(validate_user_permissions, scopes=[SOFTWARE_PERMISSIONS["write"]()])
delete_access = Security(validate_user_permissions, scopes=[SOFTWARE_PERMISSIONS["delete"]()])


async def _upload_chunks(file: UploadFile) -> AsyncIterator[bytes]:
    while chunk := await file.read(COPY_CHUNK_SIZE):
        yield chunk


@router.get("", dependencies=[read_access])
async def software_get(_: Request) -> SoftwareResponse:
    software = await Software.all().prefetch_related("compatibility")
    return SoftwareResponse(software=[SoftwareSchema.model_validate(s) for s in software])


@router.delete("", dependencies=[delete_access])
async def software_delete(request: Request, delete_req: SoftwareDeleteRequest) -> StatusResponse:
    success = False
    for software_id in delete_req.software_ids:
        software = await Software.get_or_none(id=software_id)

        if software is None:
            continue

        rollout_count = await Rollout.filter(software=software).count()
        if rollout_count > 0:
            raise HTTPException(409, "Software is referenced by rollout")

        if software.uri:
            try:
                await storage.delete_file(software.uri)
            except ValueError:
                pass

        await software.delete()
        await audit_software(request.user, "software.delete", software)
        success = True
    return StatusResponse(success=success)


@router.put("", dependencies=[write_access])
async def put_update(
    request: Request,
    file: UploadFile | None = File(None),
    url: str | None = Form(None),
    update_timeout: int | None = Form(None, ge=1),
) -> dict[str, int]:
    if url is not None:
        # remote file
        await check_remote_software_url(url)
        software = await Software.get_or_none(uri=url)
        if software is not None:
            rollout_count = await Rollout.filter(software=software).count()
            if rollout_count == 0:
                await software.delete()
                await audit_software(request.user, "software.delete", software)
            else:
                raise HTTPException(409, "Software with same URL already exists and is referenced by rollout")

        software = await create_software_update(url, None, update_timeout)
    elif file is not None:
        # local file
        temp_dir = await storage.get_temp_dir()
        try:
            file_path = await validate_filename(file.filename or "unknown", temp_dir)
        except ValueError as e:
            raise HTTPException(400, f"Invalid filename: {e}")
        tmp_file_path = temp_dir.joinpath("".join(random.choices(string.ascii_lowercase, k=12)) + ".tmp")
        file_absolute_path = await file_path.absolute()
        try:
            # copy in chunks instead of reading the whole upload into memory
            await write_limited(_upload_chunks(file), tmp_file_path, config.max_software_size)
            software = await create_software_update(file_absolute_path.as_uri(), tmp_file_path, update_timeout)
        except FileTooLargeError as e:
            raise HTTPException(413, str(e))
        finally:
            await tmp_file_path.unlink(missing_ok=True)
    else:
        raise HTTPException(422)

    await audit_software(request.user, "software.upload", software)
    return {"id": software.id}
