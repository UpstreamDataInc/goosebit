from __future__ import annotations

from typing import AsyncIterable, AsyncIterator

from anyio import Path, open_file

COPY_CHUNK_SIZE = 1024 * 1024


class FileTooLargeError(ValueError):
    pass


async def write_limited(chunks: AsyncIterable[bytes], destination: Path, max_size: int | None) -> int:
    """Write chunks to a file without holding the whole content in memory, enforcing an optional size limit."""
    size = 0
    async with await open_file(destination, "wb") as f:
        async for chunk in chunks:
            size += len(chunk)
            if max_size is not None and size > max_size:
                raise FileTooLargeError(f"File exceeds the maximum size of {max_size} bytes")
            await f.write(chunk)
    return size


async def limit_chunks(chunks: AsyncIterable[bytes], max_size: int | None) -> AsyncIterator[bytes]:
    """Pass chunks through, raising FileTooLargeError once their total size exceeds max_size."""
    size = 0
    async for chunk in chunks:
        size += len(chunk)
        if max_size is not None and size > max_size:
            raise FileTooLargeError(f"File exceeds the maximum size of {max_size} bytes")
        yield chunk
