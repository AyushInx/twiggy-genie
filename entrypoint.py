"""Prepare persistent volume ownership as root, then exec serve.py as UID 10001."""

import os
import sys
from pathlib import Path

UID = 10001
GID = 10001

if hasattr(os, "geteuid") and os.geteuid() == 0:
    db_path = Path(os.getenv("TWIGGY_DB", "/data/twiggy.db")).resolve()
    db_dir = db_path.parent
    db_dir.mkdir(parents=True, exist_ok=True)
    os.chown(db_dir, UID, GID)
    for child in db_dir.iterdir():
        if child.is_symlink():
            continue
        if child.name == db_path.name or child.name.startswith(db_path.name + "-"):
            os.chown(child, UID, GID)
    os.setgroups([GID])
    os.setgid(GID)
    os.setuid(UID)
    if os.geteuid() != UID or os.getegid() != GID:
        raise SystemExit("Failed to drop privileges to UID 10001")

os.execvp(sys.executable, [sys.executable, "serve.py"])
