from fastapi import APIRouter, HTTPException, Response, Security
from fastapi.requests import Request
from fastapi.responses import FileResponse, RedirectResponse, StreamingResponse

from goosebit.auth import validate_user_permissions
from goosebit.auth.permissions import GOOSEBIT_PERMISSIONS
from goosebit.db.models import Software
from goosebit.storage import storage

router = APIRouter(prefix="/download", tags=["download"])


@router.get(
    "/{file_id}",
    dependencies=[Security(validate_user_permissions, scopes=[GOOSEBIT_PERMISSIONS["software"]["read"]()])],
)
async def download_file(_: Request, file_id: int) -> Response:
    software = await Software.get_or_none(id=file_id)
    if software is None:
        raise HTTPException(404)
    if software.local:
        return FileResponse(
            software.path,
            media_type="application/octet-stream",
            filename=software.path.name,
        )

    try:
        url = await storage.get_download_url(software.uri)
        return RedirectResponse(url=url)
    except ValueError:
        # Fallback to streaming if redirect fails.
        file_stream = storage.get_file_stream(software.uri)
        return StreamingResponse(
            file_stream,
            media_type="application/octet-stream",
            headers={"Content-Disposition": f"attachment; filename={software.path.name}"},
        )
