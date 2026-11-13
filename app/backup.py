"""Back up and restore the app's data, from the command line.

    python -m app.backup create [--out DIR] [--keep N]   # safe while the app runs
    python -m app.backup verify FILE
    python -m app.backup restore FILE [--replace]        # stop the app first

A backup is one zip: a consistent snapshot of the database (SQLite's online backup, safe while the
app writes), the original files that snapshot refers to, and a manifest with every file's SHA-256.
Two things are left out on purpose:

- The search index (DATA_DIR/chroma_db). It is built from the originals, its files could be caught
  half-written by a copy taken while the app runs, and a vector-store upgrade can change its
  format. Restore rebuilds it from the originals (on the GPU when there is one), calling no model.
- The key that encrypts API keys pasted in Settings (DATA_DIR/secret.key), kept apart from the
  database by design. Restoring with --replace on the same machine keeps it. Anywhere else, set
  the same SECRET_KEY on both, or enter the keys again: until then they read as not set.

A backup holds everything people put in the app (documents, conversations, tasks, accounts with
their password hashes): keep it as carefully as the data folder itself, off this machine.

Restore never deletes anything: with --replace the current data folder is moved aside. Everyone
signs in again afterwards (sessions are not restored).
"""

import argparse
import hashlib
import json
import os
import re
import shutil
import sqlite3
import sys
import tempfile
import zipfile
from datetime import UTC, datetime
from pathlib import Path

from app.config import BASE_DIR, settings

FORMAT = 1
DEFAULT_OUT = BASE_DIR / "backups"
NAME_PREFIX = "varro-backup-"
DATABASE = "sentinel.db"  # see Settings.db_path
MANIFEST = "manifest.json"
# Stored files are named by the app (documents.STORAGE_EXT): nothing else is taken from a zip.
_UPLOAD = re.compile(r"^uploads/[a-f0-9]{32}\.(?:pdf|docx|txt|md)$")
MISSING_FILE = "The original file was missing from the backup, so it can't be searched. Add it again."
_CHUNK = 1024 * 1024


class BackupError(Exception):
    """A backup that can't be made, read or restored, with the reason to show."""


def _allowed(name: str) -> bool:
    return name == DATABASE or _UPLOAD.match(name) is not None


def _sha256(stream) -> tuple[str, int]:
    digest, size = hashlib.sha256(), 0
    while block := stream.read(_CHUNK):
        digest.update(block)
        size += len(block)
    return digest.hexdigest(), size


def _snapshot(target: Path) -> list[str]:
    """A consistent copy of the database, taken while the app may be writing (WAL mode). Returns
    the stored file names its documents refer to."""
    source = settings.data_dir / DATABASE
    if not source.exists():
        raise BackupError(f"There is no database to back up in {settings.data_dir}.")
    src = sqlite3.connect(source, timeout=30)
    dst = sqlite3.connect(target)
    try:
        src.backup(dst)
        return [row[0] for row in dst.execute("SELECT storage_name FROM documents ORDER BY created_at")]
    finally:
        dst.close()
        src.close()


def create(out_dir: Path = DEFAULT_OUT, keep: int | None = None) -> Path:
    """Write a backup zip into `out_dir` and return its path. With `keep`, older backups beyond
    the newest `keep` in that folder are removed."""
    out_dir.mkdir(parents=True, exist_ok=True)
    stamp = datetime.now(UTC).strftime("%Y%m%d-%H%M%S")
    final = out_dir / f"{NAME_PREFIX}{stamp}.zip"
    partial = final.with_name(final.name + ".part")  # never mistaken for a backup if this stops
    files: dict[str, dict] = {}
    missing: list[str] = []
    try:
        with tempfile.TemporaryDirectory(prefix="varro-backup-") as work:
            snapshot = Path(work) / DATABASE
            names = _snapshot(snapshot)
            with zipfile.ZipFile(partial, "w", allowZip64=True) as zf:
                _add(zf, snapshot, DATABASE, files, zipfile.ZIP_DEFLATED)
                for name in names:
                    arcname = f"uploads/{name}"
                    if not _UPLOAD.match(arcname):
                        missing.append(name)
                        continue
                    try:  # PDFs and Word files are compressed already
                        _add(zf, settings.upload_dir / name, arcname, files, zipfile.ZIP_STORED)
                    except FileNotFoundError:  # deleted after the snapshot was taken
                        missing.append(name)
                manifest = {
                    "format": FORMAT,
                    "created_at": datetime.now(UTC).isoformat(timespec="seconds"),
                    "documents": len(names),
                    "files": files,
                    "missing": missing,
                }
                zf.writestr(MANIFEST, json.dumps(manifest, indent=2))
        os.chmod(partial, 0o600)  # it holds everyone's data: readable by its owner only (POSIX)
        os.replace(partial, final)
    finally:
        partial.unlink(missing_ok=True)
    if keep:
        for old in sorted(out_dir.glob(f"{NAME_PREFIX}*.zip"))[:-keep]:
            old.unlink()
    return final


def _add(zf: zipfile.ZipFile, path: Path, arcname: str, files: dict, compression: int) -> None:
    with path.open("rb") as f:
        sha, size = _sha256(f)
    zf.write(path, arcname, compress_type=compression)
    files[arcname] = {"sha256": sha, "size": size}


def verify(path: Path) -> dict:
    """Check a backup: its manifest, that it holds only what the app writes, every file's SHA-256,
    and the database's own integrity check. Returns the manifest."""
    try:
        with zipfile.ZipFile(path) as zf:
            names = set(zf.namelist())
            if MANIFEST not in names:
                raise BackupError("This is not a Varro backup (it has no manifest).")
            manifest = json.loads(zf.read(MANIFEST))
            if manifest.get("format") != FORMAT:
                raise BackupError(
                    f"This backup's format ({manifest.get('format')}) isn't one this version reads."
                )
            files = manifest.get("files", {})
            unexpected = [n for n in names - {MANIFEST} if n not in files or not _allowed(n)]
            if unexpected or not all(_allowed(n) for n in files) or DATABASE not in files:
                raise BackupError("This backup holds files the app never writes, so it won't be used.")
            for name, info in files.items():
                if name not in names:
                    raise BackupError(f"{name} is listed in the manifest but missing from the backup.")
                with zf.open(name) as f:
                    if _sha256(f) != (info["sha256"], info["size"]):
                        raise BackupError(f"{name} is damaged (its checksum doesn't match).")
            with tempfile.TemporaryDirectory(prefix="varro-verify-") as work:
                database = Path(work) / DATABASE
                with zf.open(DATABASE) as src, database.open("wb") as dst:
                    shutil.copyfileobj(src, dst, _CHUNK)
                conn = sqlite3.connect(database)
                try:
                    status = conn.execute("PRAGMA integrity_check").fetchone()[0]
                finally:
                    conn.close()
                if status != "ok":
                    raise BackupError("The database in this backup fails SQLite's integrity check.")
    except (zipfile.BadZipFile, json.JSONDecodeError, KeyError, TypeError) as exc:
        raise BackupError(f"This backup can't be read ({type(exc).__name__}).") from None
    return manifest


def restore(path: Path, replace: bool = False, progress=print) -> dict:
    """Restore a backup into DATA_DIR, then rebuild the search index. The app must be stopped."""
    manifest = verify(path)
    data = settings.data_dir
    in_use = data.exists() and any(data.iterdir())
    if in_use and not replace:
        raise BackupError(
            f"{data} already holds data. Stop the app, then restore with --replace: the current data "
            "folder is moved aside, never deleted."
        )
    stamp = datetime.now(UTC).strftime("%Y%m%d-%H%M%S")
    aside = data.with_name(f"{data.name}-before-restore-{stamp}") if in_use else None
    data.parent.mkdir(parents=True, exist_ok=True)
    # Unpacked next to the data folder, so moving it into place is a rename on the same disk.
    with tempfile.TemporaryDirectory(prefix="varro-restore-", dir=data.parent) as work:
        staged = Path(work) / "data"
        (staged / "uploads").mkdir(parents=True)
        with zipfile.ZipFile(path) as zf:
            for name in manifest["files"]:
                with zf.open(name) as src, (staged / name).open("wb") as dst:
                    shutil.copyfileobj(src, dst, _CHUNK)
        if aside is not None:
            try:
                os.replace(data, aside)
            except PermissionError:
                raise BackupError(f"{data} is in use. Stop the app, then restore again.") from None
            key = aside / "secret.key"
            if key.exists():  # same machine: saved API keys stay readable
                shutil.copy2(key, staged / "secret.key")
        elif data.exists():
            data.rmdir()  # empty, checked above
        os.replace(staged, data)
    _settle(manifest)
    rebuilt, failed = _rebuild(progress)
    from app.services import audit

    audit.record(
        "backup.restored",
        user_id=None,
        detail={"count": rebuilt, "reason": f"{failed} not rebuilt, from {manifest['created_at']}"},
    )
    return {
        "documents": manifest["documents"],
        "rebuilt": rebuilt,
        "failed": failed,
        "missing": len(manifest["missing"]),
        "moved_aside": str(aside) if aside else None,
    }


def _settle(manifest: dict) -> None:
    """Bring the restored database up to this version, sign everyone out, and mark documents
    whose original file didn't make it into the backup."""
    from app import db

    db.init_db()
    with db.connect() as conn:
        conn.execute("DELETE FROM sessions")
        conn.executemany(
            "UPDATE documents SET status = 'failed', progress = '', error = ? WHERE storage_name = ?",
            [(MISSING_FILE, name) for name in manifest["missing"]],
        )


def _rebuild(progress) -> tuple[int, int]:
    """Build the search index again from the restored originals; documents still waiting to be
    read when the backup was taken are read when the app next starts."""
    from app import db
    from app.services import documents

    with db.connect() as conn:
        ids = [
            row["id"]
            for row in conn.execute("SELECT id FROM documents WHERE status = 'ready' ORDER BY created_at")
        ]
    rebuilt = failed = 0
    for i, document_id in enumerate(ids, 1):
        try:
            documents.reindex(document_id)
            rebuilt += 1
        except Exception as exc:  # one unreadable file must not stop the rest
            failed += 1
            with db.connect() as conn:
                conn.execute(
                    "UPDATE documents SET status = 'failed', progress = '', error = ? WHERE id = ?",
                    ("This file could not be read again after a restore. Add it again.", document_id),
                )
            progress(f"  could not rebuild document {document_id} ({type(exc).__name__})")
        if i % 25 == 0 or i == len(ids):
            progress(f"  search index: {i} of {len(ids)} documents")
    return rebuilt, failed


def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(prog="python -m app.backup", description=__doc__.split("\n\n")[0])
    commands = parser.add_subparsers(dest="command", required=True)
    make = commands.add_parser("create", help="back up DATA_DIR (safe while the app runs)")
    make.add_argument(
        "--out", type=Path, default=DEFAULT_OUT, help=f"folder for the backup (default {DEFAULT_OUT})"
    )
    make.add_argument("--keep", type=int, default=None, help="keep only the newest N backups in that folder")
    check = commands.add_parser("verify", help="check a backup's files and database")
    check.add_argument("file", type=Path)
    back = commands.add_parser("restore", help="restore a backup into DATA_DIR (stop the app first)")
    back.add_argument("file", type=Path)
    back.add_argument("--replace", action="store_true", help="move the current data folder aside first")
    return parser


def main(argv=None) -> int:
    args = build_parser().parse_args(argv)
    try:
        if args.command == "create":
            if args.keep is not None and args.keep < 1:
                raise BackupError("--keep must be 1 or more.")
            out = create(args.out, args.keep)
            size = out.stat().st_size / 1_000_000
            print(f"Backed up to {out} ({size:.1f} MB). Copy it off this machine.")
        elif args.command == "verify":
            manifest = verify(args.file)
            print(
                f"OK: {manifest['documents']} documents, {len(manifest['files']) - 1} files, "
                f"made {manifest['created_at']}."
            )
            if manifest["missing"]:
                print(f"{len(manifest['missing'])} files were already gone when it was made.")
        else:
            print(f"Restoring {args.file} into {settings.data_dir} ...")
            result = restore(args.file, args.replace)
            if result["moved_aside"]:
                print(f"The previous data folder is now {result['moved_aside']}.")
            print(
                f"Restored {result['documents']} documents; rebuilt the search index for "
                f"{result['rebuilt']}, {result['failed'] + result['missing']} need adding again. "
                "Everyone signs in again."
            )
    except BackupError as exc:
        print(f"Error: {exc}", file=sys.stderr)
        return 1
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
