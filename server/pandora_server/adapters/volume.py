"""``VolumeBlobStore``: blobs as files under a root directory (the Fly volume)."""

from __future__ import annotations

import os
import shutil
import uuid
from pathlib import Path
from typing import Any, BinaryIO, cast

import numpy as np
import numpy.typing as npt


class _AtomicFile:
    """File object wrapper that renames the temporary file into place on a clean ``close()``."""

    def __init__(self, tmp: Path, final: Path) -> None:
        self._tmp, self._final = tmp, final
        self._f = open(tmp, "wb")  # noqa: SIM115
        self._aborted = False

    def write(self, data: bytes) -> int:
        return self._f.write(data)

    def seek(self, pos: int, whence: int = 0) -> int:
        return self._f.seek(pos, whence)

    def tell(self) -> int:
        return self._f.tell()

    def flush(self) -> None:
        self._f.flush()

    def abort(self) -> None:
        self._aborted = True
        self.close()

    def close(self) -> None:
        if self._f.closed:
            return
        self._f.close()
        if self._aborted:
            self._tmp.unlink(missing_ok=True)
        else:
            os.replace(self._tmp, self._final)

    def __enter__(self) -> _AtomicFile:
        return self

    def __exit__(self, exc_type: Any, *_: Any) -> None:
        if exc_type is not None:
            self._aborted = True
        self.close()


class VolumeBlobStore:
    def __init__(self, root: str | Path) -> None:
        self.root = Path(root).resolve()
        self.root.mkdir(parents=True, exist_ok=True)

    def path(self, key: str) -> Path:
        p = (self.root / key).resolve()
        if p != self.root and self.root not in p.parents:
            raise ValueError(f"blob key escapes the store: {key!r}")
        return p

    def exists(self, key: str) -> bool:
        return self.path(key).is_file()

    def size(self, key: str) -> int:
        return self.path(key).stat().st_size

    def read_bytes(self, key: str) -> bytes:
        return self.path(key).read_bytes()

    def write_bytes(self, key: str, data: bytes) -> None:
        with self.open_write(key) as f:
            f.write(data)

    def open_write(self, key: str) -> BinaryIO:
        final = self.path(key)
        final.parent.mkdir(parents=True, exist_ok=True)
        tmp = final.with_name(f".{final.name}.{uuid.uuid4().hex[:8]}.tmp")
        return cast(BinaryIO, _AtomicFile(tmp, final))

    def open_append(self, key: str) -> BinaryIO:
        p = self.path(key)
        p.parent.mkdir(parents=True, exist_ok=True)
        return open(p, "ab")  # noqa: SIM115

    def truncate(self, key: str, size: int) -> None:
        p = self.path(key)
        p.parent.mkdir(parents=True, exist_ok=True)
        with open(p, "ab") as f:
            f.truncate(size)

    def read_array(self, key: str, dtype: Any, offset: int = 0) -> npt.NDArray[Any]:
        p = self.path(key)
        dt = np.dtype(dtype)
        n = (p.stat().st_size - offset) // dt.itemsize
        if n <= 0:
            return np.empty(0, dtype=dt)
        return np.memmap(p, dtype=dt, mode="r", offset=offset, shape=(n,))

    def delete(self, key: str) -> None:
        self.path(key).unlink(missing_ok=True)

    def delete_prefix(self, prefix: str) -> None:
        p = self.path(prefix)
        if p == self.root:
            raise ValueError("refusing to delete the whole store")
        if p.is_dir():
            shutil.rmtree(p, ignore_errors=True)
        else:
            p.unlink(missing_ok=True)

    def disk_usage(self) -> tuple[int, int]:
        usage = shutil.disk_usage(self.root)
        return usage.total, usage.free

    def rename(self, src: str, dst: str) -> None:
        d = self.path(dst)
        d.parent.mkdir(parents=True, exist_ok=True)
        os.replace(self.path(src), d)
