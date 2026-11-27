import hashlib
import random

import pytest

from app.chunking import MAX_CHUNK_SIZE, MIN_CHUNK_SIZE, chunk_content


def _deterministic_bytes(length: int, seed: int = 2026) -> bytes:
    rng = random.Random(seed)
    return bytes(rng.randrange(256) for _ in range(length))


@pytest.mark.parametrize(
    "data",
    [
        b"",
        b"a",
        b"a" * (MIN_CHUNK_SIZE - 1),
        b"a" * MIN_CHUNK_SIZE,
        b"a" * (MIN_CHUNK_SIZE + 1),
        b"a" * MAX_CHUNK_SIZE,
        b"a" * (MAX_CHUNK_SIZE + 1),
        bytes(range(256)),
        _deterministic_bytes(8_192),
    ],
)
def test_chunk_content_is_lossless_for_edge_sizes(data):
    chunks = chunk_content(data)

    assert b"".join(chunks) == data


def test_empty_content_has_one_empty_chunk():
    assert chunk_content(b"") == [b""]


def test_chunking_is_deterministic():
    data = _deterministic_bytes(25_000)

    first_run = chunk_content(data)
    second_run = chunk_content(data)

    assert first_run == second_run
    assert [
        hashlib.sha256(chunk).hexdigest() for chunk in first_run
    ] == [
        hashlib.sha256(chunk).hexdigest() for chunk in second_run
    ]


@pytest.mark.parametrize(
    "length",
    [
        MIN_CHUNK_SIZE,
        MIN_CHUNK_SIZE + 1,
        MAX_CHUNK_SIZE - 1,
        MAX_CHUNK_SIZE,
        MAX_CHUNK_SIZE + 1,
        8_192,
        50_000,
    ],
)
def test_chunk_sizes_respect_minimum_and_maximum_bounds(length):
    chunks = chunk_content(_deterministic_bytes(length))

    assert all(len(chunk) <= MAX_CHUNK_SIZE for chunk in chunks)

    # The final chunk can be smaller than MIN_CHUNK_SIZE because there may be
    # insufficient remaining bytes to form another valid boundary.
    assert all(len(chunk) >= MIN_CHUNK_SIZE for chunk in chunks[:-1])


def test_repetitive_data_is_forced_to_maximum_chunk_size():
    data = b"\x00" * (MAX_CHUNK_SIZE * 3 + 17)

    chunks = chunk_content(data)

    assert [len(chunk) for chunk in chunks] == [
        MAX_CHUNK_SIZE,
        MAX_CHUNK_SIZE,
        MAX_CHUNK_SIZE,
        17,
    ]
    assert b"".join(chunks) == data


def test_small_edit_resynchronises_with_existing_later_chunks():
    """
    An insertion changes nearby chunks, but after the 64-byte Gear window has
    passed the edit, later boundaries should align again with old content.
    """
    original_data = _deterministic_bytes(80_000, seed=1337)
    edited_data = original_data[:500] + b"X" + original_data[500:]

    original_hashes = [
        hashlib.sha256(chunk).hexdigest()
        for chunk in chunk_content(original_data)
    ]
    edited_hashes = [
        hashlib.sha256(chunk).hexdigest()
        for chunk in chunk_content(edited_data)
    ]

    shared_hashes = set(original_hashes) & set(edited_hashes)

    # A one-byte insertion should disturb only local chunks, leaving many
    # later chunks reusable after the rolling window re-synchronises.
    assert len(shared_hashes) >= 100


def test_one_byte_edit_does_not_change_every_chunk():
    original_data = _deterministic_bytes(40_000, seed=99)
    edited_data = original_data[:1_000] + b"Z" + original_data[1_000:]

    original_hashes = {
        hashlib.sha256(chunk).hexdigest()
        for chunk in chunk_content(original_data)
    }
    edited_hashes = {
        hashlib.sha256(chunk).hexdigest()
        for chunk in chunk_content(edited_data)
    }

    assert original_hashes & edited_hashes
    assert len(original_hashes & edited_hashes) > len(original_hashes) // 2