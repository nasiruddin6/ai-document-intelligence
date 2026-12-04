"""Local file storage for uploaded documents.

Layout::

    <storage_dir>/
        .incoming/                  temp files while an upload is checked
        documents/ab/ab12...ef.pdf  final files, sharded by the first 2 hex chars

Safety rules:

* Stored names are generated here (``<uuid4 hex>.<ext>``), never derived from
  user input. Every path is resolved and checked to be inside the storage root
  before use, so a tampered name (``../../etc/passwd``) cannot escape it.
* Files are written with mode 0640: no execute bit, not world-readable.
* Temp and final files share a filesystem, so ``os.replace`` is atomic: a
  reader never sees a half-written document.
"""

from __future__ import annotations

import hashlib
import os
import re
import uuid
from dataclasses import dataclass
from pathlib import Path
from typing import BinaryIO

from app.services.ingestion.file_validation import FileRejectedError

CHUNK_SIZE = 1024 * 1024
FILE_MODE = 0o640
DIR_MODE = 0o750
_STORED_NAME = re.compile(r"^[0-9a-f]{32}\.[a-z]{3,4}$")


class StoragePathError(ValueError):
    """A path would point outside the storage root."""


@dataclass
class StagedFile:
    """An uploaded file copied to a temp location and hashed."""

    path: Path
    size: int
    sha256: str

    def discard(self) -> None:
        self.path.unlink(missing_ok=True)


class LocalFileStorage:
    def __init__(self, root: Path) -> None:
        self.root = root.resolve()
        self.incoming_dir = self.root / ".incoming"
        self.documents_dir = self.root / "documents"

    def ensure_dirs(self) -> None:
        for directory in (self.root, self.incoming_dir, self.documents_dir):
            directory.mkdir(mode=DIR_MODE, parents=True, exist_ok=True)

    @staticmethod
    def new_stored_filename(extension: str) -> str:
        return f"{uuid.uuid4().hex}.{extension}"

    def _inside_root(self, path: Path) -> Path:
        resolved = path.resolve()
        if not resolved.is_relative_to(self.root):
            raise StoragePathError("path escapes the storage root")
        return resolved

    def path_for(self, stored_filename: str) -> Path:
        """Absolute path of a stored document. Rejects anything but our own names."""
        if not _STORED_NAME.fullmatch(stored_filename):
            raise StoragePathError(f"invalid stored filename {stored_filename!r}")
        return self._inside_root(self.documents_dir / stored_filename[:2] / stored_filename)

    def stage(self, source: BinaryIO, *, max_bytes: int) -> StagedFile:
        """Copy ``source`` to a temp file while hashing it.

        Stops reading as soon as ``max_bytes`` is exceeded, so an oversized
        file never fills the disk. Raises ``file_too_large`` / ``empty_file``.
        """
        self.ensure_dirs()
        temp_path = self._inside_root(self.incoming_dir / f"{uuid.uuid4().hex}.part")
        digest = hashlib.sha256()
        size = 0
        fd = os.open(temp_path, os.O_WRONLY | os.O_CREAT | os.O_EXCL, FILE_MODE)
        try:
            with os.fdopen(fd, "wb") as target:
                while chunk := source.read(CHUNK_SIZE):
                    size += len(chunk)
                    if size > max_bytes:
                        raise FileRejectedError(
                            "file_too_large",
                            f"File exceeds the maximum size of {max_bytes // (1024 * 1024)} MB.",
                        )
                    digest.update(chunk)
                    target.write(chunk)
            if size == 0:
                raise FileRejectedError("empty_file", "The file is empty.")
        except BaseException:
            temp_path.unlink(missing_ok=True)
            raise
        return StagedFile(path=temp_path, size=size, sha256=digest.hexdigest())

    def commit(self, staged: StagedFile, stored_filename: str) -> Path:
        """Atomically move a staged file to its final location."""
        final_path = self.path_for(stored_filename)
        final_path.parent.mkdir(mode=DIR_MODE, parents=True, exist_ok=True)
        os.replace(staged.path, final_path)
        os.chmod(final_path, FILE_MODE)
        return final_path

    def delete(self, stored_filename: str) -> None:
        self.path_for(stored_filename).unlink(missing_ok=True)
