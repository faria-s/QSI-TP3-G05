"""Helpers shared by campaign.py and aggregate.py."""
import os
from pathlib import Path


def fix_permissions(path: Path, ref: Path) -> None:
    """Files made as root inside the container are unreadable on the host: give them the owner of
    `ref` (the bind-mounted repo) and make them world-readable. Best effort, never fails the run."""
    try:
        st_ref = ref.stat()
        uid, gid = st_ref.st_uid, st_ref.st_gid
    except OSError:
        uid = gid = None
    for p in [path, *path.rglob("*")]:
        try:
            if uid is not None and (p.stat().st_uid, p.stat().st_gid) != (uid, gid):
                os.chown(p, uid, gid)
            p.chmod(p.stat().st_mode | 0o444 | (0o111 if p.is_dir() else 0) | 0o200)
        except OSError:
            pass
