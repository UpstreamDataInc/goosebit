import hashlib
import io
import ipaddress
from collections.abc import AsyncIterator
from pathlib import Path as LocalPath
from types import SimpleNamespace
from unittest.mock import AsyncMock, patch

import httpx2
import pytest
from anyio import Path

from goosebit.db.models import SoftwareImageFormat
from goosebit.updates.swdesc import parse_remote
from goosebit.util.remote import RemoteTarget

# resolved target of the test URL, so the tests do not depend on DNS
TARGET = RemoteTarget(
    url="https://example.com/image.raucb",
    host="example.com",
    port=443,
    addresses=[ipaddress.ip_address("93.184.215.14")],
)


class ImageStream(httpx2.AsyncByteStream):
    async def __aiter__(self) -> AsyncIterator[bytes]:
        for _ in range(5):
            yield b"x" * (2**18)


@pytest.mark.asyncio
@pytest.mark.parametrize("failure", [None, "http", "download", "parse"])
async def test_remote_streaming_and_cleanup(tmp_path: LocalPath, failure: str | None) -> None:
    class DownloadStream(ImageStream):
        async def __aiter__(self) -> AsyncIterator[bytes]:
            async for chunk in super().__aiter__():
                yield chunk
                if failure == "download":
                    raise httpx2.ReadError("Download failed")

    response = httpx2.Response(404 if failure == "http" else 200, stream=DownloadStream())
    client = httpx2.AsyncClient(transport=httpx2.MockTransport(lambda request: response))

    async def parse_download(file: Path) -> dict[str, int]:
        assert await file.read_bytes() == b"x" * (5 * 2**18)
        if failure == "parse":
            raise ValueError("Parse failed")
        return {"size": 5 * 2**18}

    parser = AsyncMock(side_effect=parse_download)
    with (
        patch("goosebit.util.remote.httpx2.AsyncClient", return_value=client),
        patch("goosebit.updates.swdesc.resolve_remote_url", AsyncMock(return_value=TARGET)),
        patch("goosebit.updates.swdesc.storage.get_temp_dir", AsyncMock(return_value=Path(tmp_path))),
        patch("goosebit.updates.swdesc.parse_file", parser),
    ):
        if failure is None:
            assert await parse_remote("https://example.com/image.raucb") == {"size": 5 * 2**18}
        else:
            error = {"http": httpx2.HTTPStatusError, "download": httpx2.ReadError, "parse": ValueError}[failure]
            with pytest.raises(error):
                await parse_remote("https://example.com/image.raucb")
    if failure in ("http", "download"):
        parser.assert_not_called()
    else:
        parser.assert_awaited_once()
    # Accessing response.content would fail for this unbuffered response.
    with pytest.raises(httpx2.ResponseNotRead):
        _ = response.content
    assert response.is_closed
    assert list(tmp_path.iterdir()) == []


@pytest.mark.asyncio
@pytest.mark.parametrize("failure", [None, "download", "parse", "initialize"])
async def test_remote_rauc_single_buffer(failure: str | None) -> None:
    bundle = (LocalPath(__file__).parent / "rauc/software-header.raucb").read_bytes() + b"\x00" * (2**19)
    buffer = io.BytesIO()

    class BundleStream(httpx2.AsyncByteStream):
        async def __aiter__(self) -> AsyncIterator[bytes]:
            yield bundle[:4]
            # Enough data to start the RAUC path before a download failure.
            yield bundle[4:]
            if failure == "download":
                raise httpx2.ReadError("Download failed")

    response = httpx2.Response(200, stream=BundleStream())
    client = httpx2.AsyncClient(transport=httpx2.MockTransport(lambda request: response))
    with (
        patch("goosebit.util.remote.httpx2.AsyncClient", return_value=client),
        patch("goosebit.updates.swdesc.resolve_remote_url", AsyncMock(return_value=TARGET)),
        patch("goosebit.updates.swdesc.io", SimpleNamespace(BytesIO=lambda: buffer)),
        patch("goosebit.updates.swdesc.storage.get_temp_dir", side_effect=AssertionError("Temporary file")),
        patch("goosebit.updates.swdesc.rauc.SquashFsImage.from_bytes", side_effect=AssertionError("Image copy")),
    ):
        if failure == "parse":
            with patch("goosebit.updates.swdesc.rauc._parse_manifest", side_effect=ValueError("Invalid manifest")):
                with pytest.raises(ValueError, match="Invalid manifest"):
                    await parse_remote("https://example.com/image.raucb")
        elif failure == "initialize":
            with patch("goosebit.updates.swdesc.rauc.SquashFsImage", side_effect=ValueError("Invalid image")):
                with pytest.raises(ValueError, match="Invalid image"):
                    await parse_remote("https://example.com/image.raucb")
        elif failure == "download":
            with pytest.raises(httpx2.ReadError):
                await parse_remote("https://example.com/image.raucb")
        else:
            result = await parse_remote("https://example.com/image.raucb")
            assert result["hash"] == hashlib.sha1(bundle).hexdigest()
            assert result["size"] == len(bundle)
            assert result["image_format"] == SoftwareImageFormat.RAUC
            assert str(result["version"]) == "8.8.1-11-g8c926e5+188370"
            assert result["compatibility"] == [{"hw_model": "rauc-test-goosebit", "hw_revision": "rev4.2b"}]
    assert buffer.closed
    assert response.is_closed
    with pytest.raises(httpx2.ResponseNotRead):
        _ = response.content
