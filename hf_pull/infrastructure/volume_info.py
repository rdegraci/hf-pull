"""VolumeInfo: tell whether a folder lives on a network file system."""

from __future__ import annotations

import logging
import re
import subprocess
from pathlib import Path

_log = logging.getLogger(__name__)

NETWORK_FS_TYPES = frozenset(
    {"afpfs", "smbfs", "nfs", "nfs4", "cifs", "webdav", "fuse.sshfs", "sshfs"}
)

# macOS: "<dev> on <mount point> (<fstype>, ...)"
_MAC_LINE = re.compile(r"^.+? on (?P<mount>/.*?) \((?P<fstype>[^,)]+)")
# Linux: "<dev> on <mount point> type <fstype> (...)"
_LINUX_LINE = re.compile(r"^.+? on (?P<mount>/.*?) type (?P<fstype>\S+)")


def parse_mount_table(text: str) -> list[tuple[str, str]]:
    """Return ``(mount_point, fstype)`` pairs from ``mount`` output."""
    rows: list[tuple[str, str]] = []
    for line in text.splitlines():
        match = _LINUX_LINE.match(line) or _MAC_LINE.match(line)
        if match:
            rows.append((match.group("mount"), match.group("fstype").strip().lower()))
    return rows


def _read_mount_table() -> str:
    try:
        return subprocess.run(
            ["mount"], capture_output=True, text=True, timeout=5, check=False
        ).stdout
    except (OSError, subprocess.SubprocessError):
        _log.warning("could not read mount table; assuming local disk")
        return ""


def filesystem_type(path: Path | str, *, mount_table: str | None = None) -> str | None:
    """Return the file system type of the mount that holds ``path``."""
    target = Path(path).expanduser()
    try:
        target = target.resolve()
    except OSError:
        pass
    text = _read_mount_table() if mount_table is None else mount_table
    best: tuple[int, str] | None = None
    for mount_point, fstype in parse_mount_table(text):
        mount = Path(mount_point)
        if target == mount or mount in target.parents:
            depth = len(mount.parts)
            if best is None or depth > best[0]:
                best = (depth, fstype)
    return None if best is None else best[1]


def is_network_path(path: Path | str, *, mount_table: str | None = None) -> bool:
    """Return True when ``path`` is on a network file system (AFP, SMB, NFS, …)."""
    return filesystem_type(path, mount_table=mount_table) in NETWORK_FS_TYPES
