"""Track observations in the engine's columnar layout (contracts/README.md §3, ``tracks.bin``).

``char[4] "PTRK"; uint32 version = 1; uint64 n_records;`` then 20-byte little-endian records
``{uint32 track_id; uint32 frame_index; float32 bx, by, bz}`` sorted by frame, then track.
"""

from __future__ import annotations

import struct
from collections.abc import Iterator, Sequence
from typing import Any

import numpy as np
import numpy.typing as npt

MAGIC = b"PTRK"
VERSION = 1
HEADER_SIZE = 16
RECORD_DTYPE = np.dtype([("track_id", "<u4"), ("frame_index", "<u4"), ("bx", "<f4"), ("by", "<f4"), ("bz", "<f4")])
assert RECORD_DTYPE.itemsize == 20

Records = npt.NDArray[Any]


def make_records(track_ids: Any, frame_index: int | Any, bearings: Any) -> Records:
    b = np.asarray(bearings, dtype=np.float32).reshape(-1, 3)
    rec = np.empty(len(b), dtype=RECORD_DTYPE)
    rec["track_id"] = track_ids
    rec["frame_index"] = frame_index
    rec["bx"], rec["by"], rec["bz"] = b[:, 0], b[:, 1], b[:, 2]
    return rec


def header(n_records: int) -> bytes:
    return MAGIC + struct.pack("<IQ", VERSION, n_records)


def parse_header(data: bytes) -> int:
    if len(data) < HEADER_SIZE or data[:4] != MAGIC:
        raise ValueError("not a PTRK tracks file")
    version, n = struct.unpack("<IQ", data[4:16])
    if version != VERSION:
        raise ValueError(f"unsupported tracks version {version}")
    return int(n)


def encode(records: Records) -> bytes:
    return header(len(records)) + np.ascontiguousarray(records, dtype=RECORD_DTYPE).tobytes()


def decode(data: bytes) -> Records:
    n = parse_header(data)
    return np.frombuffer(data, dtype=RECORD_DTYPE, count=n, offset=HEADER_SIZE)


def frame_slice(records: Records, start_index: int, end_index: int) -> Records:
    """Records with ``start_index <= frame_index <= end_index`` (``records`` sorted by frame)."""
    frames = records["frame_index"]
    lo = int(np.searchsorted(frames, start_index, side="left"))
    hi = int(np.searchsorted(frames, end_index, side="right"))
    return records[lo:hi]


def split_by_trails(records: Records, trails: Sequence[tuple[int, int]]) -> Iterator[Records]:
    """Rewrite track ids so that no track spans two trails; yields one sorted chunk per trail.

    Within a trail, tracks seen in fewer than two frames are dropped (they constrain nothing).
    New ids are dense, starting at 0, increasing over the trails.
    """
    next_id = 0
    for start, end in trails:
        chunk = frame_slice(records, start, end)
        if len(chunk) == 0:
            continue
        ids, inverse, counts = np.unique(chunk["track_id"], return_inverse=True, return_counts=True)
        keep_track = counts >= 2
        new_ids = np.cumsum(keep_track) - 1 + next_id
        keep = keep_track[inverse]
        out = np.array(chunk[keep], dtype=RECORD_DTYPE)
        out["track_id"] = new_ids[inverse[keep]]
        out = out[np.lexsort((out["track_id"], out["frame_index"]))]
        next_id += int(keep_track.sum())
        if len(out):
            yield out


def offset_records(records: Records, frame_offset: int, track_offset: int) -> Records:
    out = np.array(records, dtype=RECORD_DTYPE)
    out["frame_index"] += np.uint32(frame_offset)
    out["track_id"] += np.uint32(track_offset)
    return out
