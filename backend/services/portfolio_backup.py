"""Create verified, independent SQLite backups for the Beijing morning job."""
from __future__ import annotations

from collections import Counter
from contextlib import closing
from datetime import date, timedelta
import errno
import filecmp
import os
from pathlib import Path
import shutil
import sqlite3
import tempfile
import time

_TRANSIENT = {errno.EDEADLK, errno.EAGAIN, errno.EBUSY, errno.EINTR}


def _build_image(source: Path, image: Path):
    """Use SQLite's online backup API so committed WAL transactions are included."""
    if not source.is_file() or source.stat().st_size == 0:
        raise ValueError("missing or empty source")
    deadline = time.monotonic() + 30

    def progress(_status, _remaining, _total):
        # sqlite3.backup can retry BUSY indefinitely, even with connect(timeout=...).
        if time.monotonic() >= deadline:
            raise TimeoutError("backup did not finish")

    with closing(sqlite3.connect(source.absolute().as_uri() + "?mode=ro", uri=True, timeout=2)) as src, \
         closing(sqlite3.connect(image)) as dst:
        src.backup(dst, pages=256, progress=progress, sleep=0.1)
        # A backup must work on its own, even if the live database uses WAL.
        if dst.execute("PRAGMA journal_mode=DELETE").fetchone()[0] != "delete":
            raise sqlite3.DatabaseError("could not make standalone image")
        if dst.execute("PRAGMA integrity_check").fetchall() != [("ok",)]:
            raise sqlite3.DatabaseError("invalid backup image")


def _check_destination(path: Path, protected: set[str]):
    # Replacing a database with an outstanding journal could replay unrelated
    # transactions when it is opened again. Never remove those files here.
    if path.is_symlink() or str(path.resolve()).casefold() in protected:
        raise ValueError("unsafe backup destination")
    for suffix in ("-wal", "-journal"):
        sidecar = Path(str(path) + suffix)
        if sidecar.is_symlink() or (sidecar.exists() and sidecar.stat().st_size):
            raise ValueError("destination has an outstanding journal")


def _publish(image: Path, target: Path, protected: set[str]):
    # Stage beside the destination for same-filesystem atomic replacement.
    # Do not open/truncate a cloud placeholder or copy metadata from it.
    for attempt in range(3):
        try:
            fd, name = tempfile.mkstemp(dir=target.parent, prefix=".vs-backup-")
            staged = Path(name)
            try:
                with os.fdopen(fd, "wb") as output, image.open("rb") as stream:
                    shutil.copyfileobj(stream, output)
                    output.flush()
                    os.fsync(output.fileno())
                if not filecmp.cmp(image, staged, shallow=False):
                    raise OSError(errno.EIO, "staged copy differs")
                _check_destination(target, protected)
                os.replace(staged, target)
                return
            except BaseException:
                staged.unlink(missing_ok=True)
                raise
        except OSError as exc:
            if exc.errno not in _TRANSIENT or attempt == 2:
                raise
            time.sleep(0.5 * (attempt + 1))


def _prune(folder: Path, prefix: str, day: date, keep_daily: int, protected: set[str]):
    # A long outage may have left a backlog of old backups. Only rotate
    # dates managed since this version first succeeded in this directory.
    marker = folder / ".valuescope-retention-v1"
    if marker.is_symlink():
        raise ValueError("unsafe retention marker")
    try:
        with marker.open("x", encoding="ascii") as f:
            f.write(day.isoformat())
        return
    except FileExistsError:
        if not marker.is_file() or marker.stat().st_size != 10:
            raise ValueError("invalid retention marker")
        since = date.fromisoformat(marker.read_text(encoding="ascii"))
    cutoff = day - timedelta(days=keep_daily)
    for path in folder.iterdir():
        if not path.name.startswith(prefix) or path.suffix != ".db":
            continue
        stamp = path.stem[len(prefix):]
        try:
            old = date.fromisoformat(stamp)
        except ValueError:
            continue
        if stamp == old.isoformat() and old.day != 1 and since <= old < cutoff:
            _check_destination(path, protected)
            path.unlink()


def backup_books(sources: list[Path], folder: Path, day: date, keep_daily: int = 7) -> bool:
    """Report a partial failure without preventing any other ledger's backup."""
    prefixes = Counter(p.stem.casefold() for p in sources)
    protected = {str(p.resolve()).casefold() for p in sources}
    succeeded = 0
    for index, source in enumerate(sources, 1):
        stage = "prepare"
        try:
            if prefixes[source.stem.casefold()] != 1 or keep_daily < 0:
                raise ValueError("ambiguous backup configuration")
            folder.mkdir(parents=True, exist_ok=True, mode=0o700)
            prefix = source.stem + "_"
            with tempfile.TemporaryDirectory(prefix="vs-sqlite-") as tmp:
                image = Path(tmp) / "image.db"
                stage = "sqlite"
                _build_image(source, image)
                stage = "daily"
                _publish(image, folder / f"{prefix}{day.isoformat()}.db", protected)
                stage = "latest"
                _publish(image, folder / f"{prefix}latest.db", protected)
            stage = "retention"
            _prune(folder, prefix, day, keep_daily, protected)
            succeeded += 1
            print(f"Backup book {index}: daily and latest verified for {day}", flush=True)
        except Exception as exc:
            # OSError text can include the full private path. Log only the stage and code.
            code = getattr(exc, "errno", None)
            print(f"Backup book {index} failed at {stage}: {type(exc).__name__}"
                  + (f" errno={code}" if code is not None else ""), flush=True)
    print(f"Backups complete: {succeeded}/{len(sources)}", flush=True)
    return bool(sources) and succeeded == len(sources)
