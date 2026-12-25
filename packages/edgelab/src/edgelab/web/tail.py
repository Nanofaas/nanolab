"""Read JSON Lines files while another process appends to them."""

import json
import os
from pathlib import Path


class JsonlTail:
    """Return each complete row once, a bounded piece of the file at a time."""

    def __init__(self, path: Path, *, chunk_bytes: int = 8 * 1024 * 1024) -> None:
        """Start at the beginning of `path`, which may not exist yet."""
        self.path = path
        self.chunk_bytes = chunk_bytes
        self.behind = False
        self.rejected = 0
        self._offset = 0
        self._inode: int | None = None

    def read(self) -> list[dict]:
        """Return the next complete rows; an unfinished last line waits."""
        try:
            stream = self.path.open("rb")
        except FileNotFoundError:
            self.behind = False
            return []
        with stream:
            found = os.fstat(stream.fileno())
            if found.st_ino != self._inode or found.st_size < self._offset:
                self._inode, self._offset, self.rejected = found.st_ino, 0, 0
            stream.seek(self._offset)
            data = stream.read(self.chunk_bytes)
            if b"\n" not in data:
                data += stream.readline()
        complete = data[: data.rfind(b"\n") + 1]
        self._offset += len(complete)
        self.behind = bool(complete) and self._offset < found.st_size
        rows = []
        for line in complete.splitlines():
            if not line.strip():
                continue
            try:
                row = json.loads(line)
            except ValueError:
                row = None
            if isinstance(row, dict):
                rows.append(row)
            else:
                self.rejected += 1
        return rows
