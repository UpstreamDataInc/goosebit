import configparser
import logging
import re
from typing import Any, BinaryIO

import semver
from anyio import Path, open_file
from PySquashfsImage import SquashFsImage

from goosebit.settings import config

from .func import sha1_hash_file

MAGIC = b"hsqs"

logger = logging.getLogger(__name__)


async def parse_file(file: Path) -> dict[str, Any]:
    # Read only the SquashFS metadata and manifest, not the complete bundle.
    # Closing is essential: PySquashfsImage's method cache retains image instances.
    with SquashFsImage.from_file(str(file)) as image:
        swdesc_attrs = _parse_manifest(image)

    stat = await file.stat()
    swdesc_attrs["size"] = stat.st_size
    async with await open_file(file, "rb") as f:
        swdesc_attrs["hash"] = await sha1_hash_file(f)
    return swdesc_attrs


def parse_stream(stream: BinaryIO) -> dict[str, Any]:
    # The caller owns and closes the buffer, including if image initialization fails.
    with SquashFsImage(stream, closefd=False) as image:
        return _parse_manifest(image)


def _parse_manifest(image: SquashFsImage) -> dict[str, Any]:
    manifest = configparser.ConfigParser()
    manifest.read_string(image.select("manifest.raucm").read_bytes().decode("utf-8"))
    return parse_descriptor(manifest)


def parse_descriptor(manifest: configparser.ConfigParser) -> dict[str, Any]:
    swdesc_attrs = {}
    try:
        swdesc_attrs["version"] = semver.Version.parse(manifest["update"].get("version"))
        hw_model = manifest["update"]["compatible"]
        hw_revision = "default"
        if config.rauc_compatible_pattern is not None:
            pattern = re.compile(config.rauc_compatible_pattern)
            m = pattern.match(manifest["update"]["compatible"])
            if m:
                hw_model = m.group("hw_boardname")
                hw_revision = m.group("hw_revision") or "default"
        swdesc_attrs["compatibility"] = [{"hw_model": hw_model, "hw_revision": hw_revision}]
    except KeyError as e:
        logger.warning(f"Parsing RAUC descriptor failed, error={e}")
        raise ValueError("Parsing RAUC descriptor failed", e)

    return swdesc_attrs
