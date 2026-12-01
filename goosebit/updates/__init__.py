from __future__ import annotations

from typing import Any
from urllib.parse import unquote, urlparse
from urllib.request import url2pathname

from anyio import Path
from fastapi import HTTPException
from fastapi.requests import Request
from tortoise.expressions import Q

from goosebit.db.models import Device, Hardware, Software
from goosebit.device_manager import DeviceManager
from goosebit.schema.updates import UpdateChunk, UpdateChunkArtifact
from goosebit.storage import storage
from goosebit.util.files import FileTooLargeError
from goosebit.util.remote import (
    RemoteSoftwareDisabledError,
    RemoteUrlError,
    resolve_remote_url,
)

from . import swdesc


async def check_remote_software_url(url: str) -> None:
    """Reject disabled or forbidden software URLs before any existing software is touched."""
    try:
        await resolve_remote_url(url)
    except RemoteSoftwareDisabledError as e:
        raise HTTPException(403, str(e))
    except RemoteUrlError as e:
        raise HTTPException(422, f"Software URL not allowed: {e}")


async def create_software_update(uri: str, temp_file: Path | None, update_timeout: int | None = None) -> Software:
    parsed_uri = urlparse(uri)

    # parse image header into update_info
    if parsed_uri.scheme == "file":
        if temp_file is None:
            raise HTTPException(500, "Temporary file missing, cannot parse file information")
        try:
            update_info = await swdesc.parse_file(temp_file)
        except Exception:
            raise HTTPException(422, "Software image header cannot be parsed")

    elif parsed_uri.scheme.startswith("http"):
        try:
            update_info = await swdesc.parse_remote(uri)
        except RemoteSoftwareDisabledError as e:
            raise HTTPException(403, str(e))
        except RemoteUrlError as e:
            raise HTTPException(422, f"Software URL not allowed: {e}")
        except FileTooLargeError as e:
            raise HTTPException(413, str(e))
        except Exception:
            raise HTTPException(422, "Software image header cannot be parsed")
    else:
        raise HTTPException(422, "Software URI protocol unknown")

    if update_info is None:
        raise HTTPException(422, "Software image header contains invalid data")

    # check for collisions
    is_colliding = await _is_software_colliding(update_info)
    if is_colliding:
        raise HTTPException(409, "Software with same version and overlapping compatibility already exists")

    # for local file: rename temp file to final name
    if parsed_uri.scheme == "file":
        if temp_file is None:
            raise HTTPException(500, "Temporary file missing, cannot parse file information")
        filename = Path(url2pathname(unquote(parsed_uri.path))).name

        dest_path = Path(update_info["hash"]).joinpath(filename)
        uri = await storage.store_file(Path(temp_file), dest_path)

    # create software
    software = await Software.create(
        uri=uri,
        version=str(update_info["version"]),
        size=update_info["size"],
        hash=update_info["hash"],
        image_format=update_info["image_format"],
    )

    # without an explicit value the model default applies
    if update_timeout is not None:
        software.update_timeout = update_timeout

    # create compatibility information
    for comp in update_info["compatibility"]:
        model = comp.get("hw_model", "default")
        revision = comp.get("hw_revision", "default")
        await software.compatibility.add((await Hardware.get_or_create(model=model, revision=revision))[0])
    await software.save()
    return software  # type: ignore[no-any-return]


async def _is_software_colliding(update_info: dict[str, Any]) -> bool:
    version = update_info["version"]
    compatibility = update_info["compatibility"]

    # Extract hardware model and revision from compatibility info
    hw_model_revisions = [(hw["hw_model"], hw["hw_revision"]) for hw in compatibility]

    # Build the query for hardware matching the provided model and revision
    hardware_query = Q()
    for hw_model, hw_revision in hw_model_revisions:
        hardware_query |= Q(model=hw_model, revision=hw_revision)

    # Find the hardware IDs matching the provided model and revision
    hardware_ids = await Hardware.filter(hardware_query).values_list("id", flat=True)

    # Check if any existing software with the same version is compatible with any of these hardware IDs
    is_colliding = await Software.filter(version=version, compatibility__in=hardware_ids).exists()

    return is_colliding  # type: ignore[no-any-return]


async def generate_chunk(request: Request, device: Device) -> list[UpdateChunk]:
    _, software = await DeviceManager.get_update(device)
    if software is None:
        return []

    # For remote http(s) URLs, pass the original URL directly to the device.
    # This preserves credentials in the URL and allows relative path resolution (e.g. for casync).
    # For s3:// or file:// URIs, use the download endpoint which handles proxying.
    parsed_uri = urlparse(software.uri)
    if parsed_uri.scheme in ("http", "https"):
        href = software.uri
    else:
        href = str(request.url_for("download_artifact", dev_id=device.id))

    return [
        UpdateChunk(
            name=software.path.name,
            version=software.version,
            artifacts=[
                UpdateChunkArtifact(
                    filename=software.path.name,
                    hashes={"sha1": software.hash},
                    size=software.size,
                    links={"download": {"href": href}},
                )
            ],
        )
    ]
