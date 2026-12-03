import hashlib
from unittest.mock import patch

import pytest
from anyio import Path
from PySquashfsImage import SquashFsImage

from goosebit.updates.swdesc.rauc import parse_file


@pytest.mark.asyncio
async def test_parse_software_header() -> None:
    resolved = await Path(__file__).resolve()
    swdesc_attrs = await parse_file(resolved.parent / "software-header.raucb")
    assert str(swdesc_attrs["version"]) == "8.8.1-11-g8c926e5+188370"
    assert swdesc_attrs["compatibility"] == [
        {"hw_model": "rauc-test-goosebit", "hw_revision": "rev4.2b"},
    ]
    bundle = await (resolved.parent / "software-header.raucb").read_bytes()
    assert swdesc_attrs["size"] == len(bundle)
    assert swdesc_attrs["hash"] == hashlib.sha1(bundle).hexdigest()


@pytest.mark.asyncio
@pytest.mark.parametrize("invalid_manifest", [False, True])
async def test_parse_closes_file_backed_image(invalid_manifest: bool) -> None:
    resolved = await Path(__file__).resolve()
    bundle = resolved.parent / "software-header.raucb"
    image = SquashFsImage.from_file(str(bundle))
    image_file = image._fd
    with (
        patch("goosebit.updates.swdesc.rauc.SquashFsImage.from_file", return_value=image) as from_file,
        patch("goosebit.updates.swdesc.rauc.SquashFsImage.from_bytes", side_effect=AssertionError("Full image read")),
    ):
        if invalid_manifest:
            with patch.object(image, "select", side_effect=ValueError("Invalid manifest")):
                with pytest.raises(ValueError, match="Invalid manifest"):
                    await parse_file(bundle)
        else:
            await parse_file(bundle)
    from_file.assert_called_once_with(str(bundle))
    assert image_file.closed
