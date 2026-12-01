import hashlib
import io
import logging
import random
import string
from collections.abc import AsyncIterator
from typing import Any

from anyio import Path, open_file

from goosebit.db.models import SoftwareImageFormat
from goosebit.settings import config
from goosebit.storage import storage
from goosebit.util.files import limit_chunks
from goosebit.util.remote import resolve_remote_url, stream_remote

from . import rauc, swu

logger = logging.getLogger(__name__)


async def parse_remote(url: str) -> dict[str, Any]:
    target = await resolve_remote_url(url)
    async with stream_remote(target) as response:
        response.raise_for_status()
        # the RAUC path buffers the bundle in memory, the limit applies to both paths
        chunks = limit_chunks(response.aiter_bytes(chunk_size=2**18), config.max_software_size)
        first = await anext(chunks, b"")
        if first.startswith(rauc.MAGIC):
            # Feed the same seekable buffer to SquashFS; do not copy it with getvalue().
            # Close it even on parser errors: SquashFS caches retain image instances.
            with io.BytesIO() as buffer:
                digest = hashlib.sha1(first)
                buffer.write(first)
                async for chunk in chunks:
                    digest.update(chunk)
                    buffer.write(chunk)
                size = buffer.tell()
                buffer.seek(0)
                attributes = rauc.parse_stream(buffer)
                attributes.update(size=size, hash=digest.hexdigest(), image_format=SoftwareImageFormat.RAUC)
                return attributes
        return await _parse_download(first, chunks)


async def _parse_download(first: bytes, chunks: AsyncIterator[bytes]) -> dict[str, Any]:
    # Preserve the existing file-based path for non-RAUC image formats.
    temp_dir = await storage.get_temp_dir()
    tmp_file_path = temp_dir.joinpath("".join(random.choices(string.ascii_lowercase, k=12)) + ".tmp")
    try:
        async with await open_file(tmp_file_path, "wb") as f:
            await f.write(first)
            async for chunk in chunks:
                await f.write(chunk)
        return await parse_file(tmp_file_path)
    finally:
        await tmp_file_path.unlink(missing_ok=True)


async def parse_file(file: Path) -> dict[str, Any]:
    async with await open_file(file, "r+b") as f:
        magic = await f.read(4)
    if magic == swu.MAGIC:
        image_format = SoftwareImageFormat.SWU
        attributes = await swu.parse_file(file)
    elif magic == rauc.MAGIC:
        image_format = SoftwareImageFormat.RAUC
        attributes = await rauc.parse_file(file)
    else:
        logger.warning(f"Unknown file format, magic={magic.decode()}")
        raise ValueError(f"Unknown file format, magic={magic.decode()}")
    attributes["image_format"] = image_format  # type: ignore[index]
    return attributes  # type: ignore[return-value]
