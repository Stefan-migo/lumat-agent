"""Safe whitelisted access to backup files (no traversal, symlinks or temp files)."""

from __future__ import annotations

import errno
import os
import re
import stat
from pathlib import Path
from typing import BinaryIO

FILENAME_RE = re.compile(r"^lumat-\d{8}T\d{6}Z\.sql\.gz$")


class BackupNotFound(Exception):
    """The requested backup is not present."""


class UnsafeBackup(Exception):
    """The requested name/path is not a safe regular backup file."""


class BackupUnavailable(Exception):
    """The backup exists in metadata but its file cannot be served safely."""

    def __init__(self, reason: str) -> None:
        super().__init__(reason)
        self.reason = reason


def is_valid_backup_filename(value: object) -> bool:
    return isinstance(value, str) and bool(FILENAME_RE.fullmatch(value))


def validate_backup_filename(value: object) -> str:
    if not is_valid_backup_filename(value):
        raise BackupNotFound("backup not found")
    return value  # type: ignore[return-value]


def open_backup_file(backups_dir: Path, filename: str) -> tuple[BinaryIO, os.stat_result]:
    """Open a strictly whitelisted regular backup file without following symlinks."""
    if not is_valid_backup_filename(filename):
        raise UnsafeBackup("invalid backup id")
    flags = (
        os.O_RDONLY
        | getattr(os, "O_CLOEXEC", 0)
        | getattr(os, "O_NONBLOCK", 0)
    )
    nofollow = getattr(os, "O_NOFOLLOW", 0)
    try:
        dir_fd = os.open(
            str(backups_dir),
            os.O_RDONLY | getattr(os, "O_DIRECTORY", 0) | getattr(os, "O_CLOEXEC", 0),
        )
    except FileNotFoundError as exc:
        raise BackupNotFound("backup directory unavailable") from exc
    except OSError as exc:
        if exc.errno in (errno.ENOTDIR, errno.ELOOP):
            raise UnsafeBackup("backup directory unavailable") from exc
        raise BackupUnavailable("backup directory unavailable") from exc
    try:
        try:
            fd = os.open(filename, flags | nofollow, dir_fd=dir_fd)
        except FileNotFoundError as exc:
            raise BackupNotFound("backup not found") from exc
        except OSError as exc:
            if exc.errno == errno.ENOENT:
                raise BackupNotFound("backup not found") from exc
            if exc.errno in (errno.ELOOP, errno.ENOTDIR):
                raise UnsafeBackup("unsafe backup file") from exc
            raise BackupUnavailable("backup unavailable") from exc
    finally:
        os.close(dir_fd)
    try:
        try:
            info = os.fstat(fd)
        except OSError as exc:
            raise BackupUnavailable("backup unavailable") from exc
        if not stat.S_ISREG(info.st_mode):
            raise UnsafeBackup("backup is not a regular file")
        try:
            handle = os.fdopen(fd, "rb", buffering=0)
        except OSError as exc:
            raise BackupUnavailable("backup unavailable") from exc
    except Exception:
        try:
            os.close(fd)
        except OSError:
            pass
        raise
    return handle, info
