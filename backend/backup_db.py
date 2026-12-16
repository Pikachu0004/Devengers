"""
Atomic SQLite Database Backup & Disaster Recovery Utility for Devengers.
Uses SQLite's online hot backup API (`conn.backup`) + gzip compression + retention pruning.

Usage:
    python3 backend/backup_db.py                   # Create verified compressed snapshot
    python3 backend/backup_db.py --restore <file>  # Restore snapshot safely (creates pre-restore backup)
"""

import argparse
import glob
import gzip
import os
import shutil
import sqlite3
from datetime import datetime, timezone

from db import DB_PATH

BACKEND_DIR = os.path.dirname(os.path.abspath(__file__))
DEFAULT_BACKUP_DIR = os.path.abspath(os.path.join(BACKEND_DIR, "..", "backups"))


def create_backup(backup_dir: str = DEFAULT_BACKUP_DIR, retain: int = 14) -> dict:
    """Takes a hot consistent SQLite backup, verifies PRAGMA integrity_check, gzips it, and prunes old snapshots."""
    if not os.path.exists(DB_PATH):
        raise FileNotFoundError(f"Database file not found at {DB_PATH}")

    os.makedirs(backup_dir, exist_ok=True)
    ts = datetime.now(timezone.utc).strftime("%Y%m%d_%H%M%S")
    raw_dest = os.path.join(backup_dir, f"devengers_{ts}.db")
    gz_dest = raw_dest + ".gz"

    src = sqlite3.connect(DB_PATH, timeout=15.0)
    dst = sqlite3.connect(raw_dest, timeout=15.0)
    try:
        src.backup(dst)
        dst.commit()
        chk = dst.execute("PRAGMA integrity_check;").fetchone()
        if not chk or chk[0] != "ok":
            raise RuntimeError(f"Backup integrity check failed: {chk}")
    finally:
        dst.close()
        src.close()

    with open(raw_dest, "rb") as f_in, gzip.open(gz_dest, "wb", compresslevel=6) as f_out:
        shutil.copyfileobj(f_in, f_out)
    os.remove(raw_dest)

    try:
        os.chmod(gz_dest, 0o600)
    except Exception:
        pass

    # Retention rotation
    snapshots = sorted(glob.glob(os.path.join(backup_dir, "devengers_*.db.gz")))
    pruned = 0
    if retain > 0 and len(snapshots) > retain:
        for old_path in snapshots[:-retain]:
            os.remove(old_path)
            pruned += 1

    return {
        "success": True,
        "backup_file": gz_dest,
        "size_bytes": os.path.getsize(gz_dest),
        "retained_count": min(len(snapshots), retain) if retain > 0 else len(snapshots),
        "pruned": pruned,
    }


def restore_backup(snapshot_path: str, backup_dir: str = DEFAULT_BACKUP_DIR) -> dict:
    """Safely restores a .db or .db.gz backup after taking a pre-restore safety snapshot."""
    if not os.path.exists(snapshot_path):
        raise FileNotFoundError(f"Snapshot not found: {snapshot_path}")

    pre_snap = None
    if os.path.exists(DB_PATH):
        pre_snap = create_backup(backup_dir=backup_dir, retain=30)["backup_file"]

    os.makedirs(os.path.dirname(os.path.abspath(DB_PATH)), exist_ok=True)
    tmp_db = DB_PATH + ".restore_tmp"
    if snapshot_path.endswith(".gz"):
        with gzip.open(snapshot_path, "rb") as f_in, open(tmp_db, "wb") as f_out:
            shutil.copyfileobj(f_in, f_out)
    else:
        shutil.copy2(snapshot_path, tmp_db)

    chk_conn = sqlite3.connect(tmp_db)
    try:
        chk = chk_conn.execute("PRAGMA integrity_check;").fetchone()
        if not chk or chk[0] != "ok":
            raise RuntimeError(f"Snapshot integrity check failed: {chk}")
    finally:
        chk_conn.close()

    shutil.move(tmp_db, DB_PATH)
    try:
        os.chmod(DB_PATH, 0o600)
    except Exception:
        pass
    return {"success": True, "restored_from": snapshot_path, "pre_restore_snapshot": pre_snap}


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description="Devengers SQLite Atomic Backup & Restore")
    parser.add_argument("--restore", dest="restore_file", help="Path to .db or .db.gz backup to restore")
    parser.add_argument("--retain", type=int, default=14, help="Number of snapshots to retain")
    args = parser.parse_args()

    if args.restore_file:
        print(restore_backup(args.restore_file))
    else:
        print(create_backup(retain=args.retain))
