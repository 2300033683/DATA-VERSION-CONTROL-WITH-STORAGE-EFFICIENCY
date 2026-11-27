"""
Content-defined chunking (CDC) for large artefacts.
"""
import random
from typing import BinaryIO, Iterator, List

MIN_CHUNK_SIZE = 64 * 1024
AVG_BITS = 18
MAX_CHUNK_SIZE = 1024 * 1024
STREAM_READ_SIZE = 1024 * 1024

_MOD = (1 << 64) - 1
_SHIFT = 64 - AVG_BITS

_rng = random.Random(1337)
_GEAR = [_rng.getrandbits(64) for _ in range(256)]


def _chunk_blocks(blocks: Iterator[bytes]) -> Iterator[bytes]:
    """
    Chunk a sequence of byte blocks while preserving rolling-hash state across
    block boundaries. Memory use is bounded by one maximum-sized chunk.
    """
    current_chunk = bytearray()
    rolling_hash = 0
    saw_data = False

    gear = _GEAR
    mask = _MOD
    shift = _SHIFT

    for block in blocks:
        if not block:
            continue

        saw_data = True

        for byte in block:
            current_chunk.append(byte)
            rolling_hash = ((rolling_hash << 1) + gear[byte]) & mask
            chunk_length = len(current_chunk)

            has_content_boundary = (
                chunk_length >= MIN_CHUNK_SIZE
                and (rolling_hash >> shift) == 0
            )
            has_reached_maximum = chunk_length >= MAX_CHUNK_SIZE

            if has_content_boundary or has_reached_maximum:
                yield bytes(current_chunk)
                current_chunk.clear()

    if current_chunk:
        yield bytes(current_chunk)
    elif not saw_data:
        yield b""


def chunk_content(data: bytes) -> List[bytes]:
    """Split in-memory content into deterministic CDC chunks."""
    return list(_chunk_blocks(iter((data,))))


def iter_file_chunks(
    file_handle: BinaryIO,
    read_size: int = STREAM_READ_SIZE,
) -> Iterator[bytes]:
    """
    Stream deterministic CDC chunks from an already-open binary file.

    The output is identical to chunk_content(file_handle.read()), without
    loading the whole file into memory.
    """
    if read_size <= 0:
        raise ValueError("read_size must be positive")

    def blocks() -> Iterator[bytes]:
        while True:
            block = file_handle.read(read_size)
            if not block:
                return
            yield block

    yield from _chunk_blocks(blocks())