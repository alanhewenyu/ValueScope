"""Local temporary databases only. Never start the scheduler or use a broker."""
import builtins
from contextlib import closing
from datetime import datetime
import errno
import os
from pathlib import Path
import sqlite3
import time
from zoneinfo import ZoneInfo

import pytest

from backend.services import portfolio_db as db, portfolio_snapshot as snapshot


NOW = datetime(2027, 1, 1, 6, 2, tzinfo=ZoneInfo("Asia/Shanghai"))


def create(path, value):
    with closing(sqlite3.connect(path)) as conn:
        conn.execute("CREATE TABLE sample (v INTEGER)")
        conn.execute("INSERT INTO sample VALUES (?)", (value,))
        conn.commit()


def read(path):
    with closing(sqlite3.connect(path.as_uri() + "?mode=ro&immutable=1", uri=True)) as conn:
        assert conn.execute("PRAGMA integrity_check").fetchall() == [("ok",)]
        return conn.execute("SELECT v FROM sample ORDER BY v").fetchall()


@pytest.fixture
def books(tmp_path, monkeypatch):
    a, b = tmp_path / "a.db", tmp_path / "b.db"
    for n, p in enumerate((a, b), 1):
        create(p, n)
    folder = tmp_path / "backup"
    folder.mkdir()
    monkeypatch.setattr(db, "PORTFOLIOS", [("A", str(a)), ("B", str(b))])
    monkeypatch.setattr(db, "DB_PATH", str(a))
    monkeypatch.setattr(snapshot, "DB_PATH", str(a))
    monkeypatch.setattr(snapshot, "_now_cn", lambda: NOW)
    monkeypatch.setenv("BACKUP_DIR", str(folder))
    monkeypatch.setattr(time, "sleep", lambda _: None)
    return a, b, folder


def test_dataless_latest_is_not_opened_for_overwrite(books, monkeypatch):
    a, b, folder = books
    latest = folder / "a_latest.db"
    create(latest, 0)
    before = [p.read_bytes() for p in (a, b)]
    original_open = builtins.open

    def deny_direct_write(file, mode="r", *args, **kwargs):
        if not isinstance(file, int) and Path(file) == latest and "w" in mode:
            raise OSError(errno.EDEADLK, "Resource deadlock avoided")
        return original_open(file, mode, *args, **kwargs)

    monkeypatch.setattr(builtins, "open", deny_direct_write)
    assert snapshot.backup_db() is True
    for n, p in enumerate((a, b), 1):
        daily = folder / f"{p.stem}_2027-01-01.db"
        assert read(daily) == [(n,)]
        assert (folder / f"{p.stem}_latest.db").read_bytes() == daily.read_bytes()
        assert daily.stat().st_mode & 0o077 == 0
    assert before == [p.read_bytes() for p in (a, b)]


def test_locked_latest_keeps_old_and_finishes_other_book(books, monkeypatch, capsys):
    _, _, folder = books
    latest = folder / "a_latest.db"
    create(latest, 0)
    old = latest.read_bytes()
    attempts = []
    replace = os.replace

    def blocked(src, dst):
        if Path(dst) == latest:
            attempts.append(dst)
            raise OSError(errno.EDEADLK, "secret-path-must-not-be-logged")
        replace(src, dst)

    monkeypatch.setattr(os, "replace", blocked)
    assert snapshot.backup_db() is False
    assert len(attempts) == 3
    assert latest.read_bytes() == old
    assert read(folder / "a_2027-01-01.db") == [(1,)]
    assert read(folder / "b_latest.db") == [(2,)]
    assert read(folder / "b_2027-01-01.db") == [(2,)]
    assert len(list(folder.glob("*.db"))) == 4
    assert not list(folder.glob(".vs-backup-*"))
    text = capsys.readouterr().out
    assert "secret-path" not in text and str(folder) not in text
    assert "latest" in text and str(errno.EDEADLK) in text


def test_one_transient_deadlock_retries_and_succeeds(books, monkeypatch):
    _, _, folder = books
    replace = os.replace
    attempts = []

    def transient(src, dst):
        if Path(dst).name == "a_latest.db":
            attempts.append(dst)
            if len(attempts) == 1:
                raise OSError(errno.EDEADLK, "transient")
        replace(src, dst)

    monkeypatch.setattr(os, "replace", transient)
    assert snapshot.backup_db() is True
    assert len(attempts) == 2
    assert read(folder / "a_latest.db") == [(1,)]


def test_invalid_source_skipped_without_replacing_prior_files(books):
    a, _, folder = books
    a.write_bytes(b"invalid database")
    latest = folder / "a_latest.db"
    create(latest, 10)
    assert snapshot.backup_db() is False
    assert read(latest) == [(10,)]
    assert not (folder / "a_2027-01-01.db").exists()
    assert read(folder / "b_latest.db") == [(2,)]


def test_missing_source_is_not_created(books):
    a, _, folder = books
    a.unlink()
    assert snapshot.backup_db() is False
    assert not a.exists()
    assert read(folder / "b_latest.db") == [(2,)]


def test_online_backup_includes_committed_wal_only(books):
    a, _, folder = books
    with closing(sqlite3.connect(a)) as writer:
        writer.execute("PRAGMA journal_mode=WAL")
        writer.execute("INSERT INTO sample VALUES (3)")
        writer.commit()
        writer.execute("INSERT INTO sample VALUES (4)")
        assert snapshot.backup_db() is True
        assert read(folder / "a_latest.db") == [(1,), (3,)]
    assert len(list(folder.glob("*.db"))) == 4
    assert not list(folder.glob(".vs-backup-*"))


def test_preserve_monthly_and_prune_expired_daily_only_on_success(books):
    a, _, folder = books
    (folder / ".valuescope-retention-v1").write_text("2026-11-15")
    for name in ("a_2026-12-01.db", "a_2026-12-20.db", "b_2026-12-20.db",
                 "b_2026-12-01.db", "b_2026-12-26.db", "unrelated.db"):
        create(folder / name, 10)
    a.unlink()
    assert snapshot.backup_db() is False
    assert (folder / "a_2026-12-20.db").exists()
    assert not (folder / "b_2026-12-20.db").exists()
    for name in ("a_2026-12-01.db", "b_2026-12-01.db", "b_2026-12-26.db", "unrelated.db"):
        assert (folder / name).exists()


def test_default_folder_and_single_book(books, monkeypatch):
    a, _, _ = books
    monkeypatch.setattr(db, "PORTFOLIOS", [])
    monkeypatch.delenv("BACKUP_DIR")
    assert snapshot.backup_db() is True
    assert read(a.parent / "backups/a_latest.db") == [(1,)]



@pytest.mark.parametrize("mode", ["disk_full", "truncated"])
def test_partial_copy_cannot_damage_last_good_backup(books, monkeypatch, mode):
    from backend.services import portfolio_backup as backup

    _, _, folder = books
    previous = [folder / "a_latest.db", folder / "a_2027-01-01.db"]
    for old in previous:
        create(old, 9)
    original = backup.shutil.copyfileobj
    calls = []

    def corrupt_first(src, dst):
        calls.append(True)
        if len(calls) == 1:
            dst.write(b"partial")
            if mode == "disk_full":
                raise OSError(errno.ENOSPC, "full")
            return
        original(src, dst)

    monkeypatch.setattr(backup.shutil, "copyfileobj", corrupt_first)
    assert snapshot.backup_db() is False
    for path in previous:
        assert read(path) == [(9,)]
    assert read(folder / "b_latest.db") == [(2,)]
    assert not list(folder.glob(".vs-backup-*"))


def test_destination_with_journal_is_left_untouched(books):
    _, _, folder = books
    target = folder / "a_latest.db"
    create(target, 7)
    journal = folder / "a_latest.db-wal"
    journal.write_bytes(b"pending")
    assert snapshot.backup_db() is False
    assert journal.read_bytes() == b"pending"
    assert read(target) == [(7,)]
    assert read(folder / "b_latest.db") == [(2,)]
    journal.write_bytes(b"")
    assert snapshot.backup_db() is True
    assert read(target) == [(1,)]


def test_collision_with_other_ledger_cannot_replace_source(books, monkeypatch):
    a, b, folder = books
    other = folder / "a_latest.db"
    b.rename(other)
    monkeypatch.setattr(db, "PORTFOLIOS", [("A", str(a)), ("B", str(other))])
    assert snapshot.backup_db() is False
    assert read(other) == [(2,)]
    assert read(folder / "a_latest_latest.db") == [(2,)]


def test_same_filename_in_separate_folders_fails_closed(books, monkeypatch):
    a, b, folder = books
    other = folder.parent / "sub" / a.name
    other.parent.mkdir()
    b.rename(other)
    monkeypatch.setattr(db, "PORTFOLIOS", [("A", str(a)), ("B", str(other))])
    assert snapshot.backup_db() is False
    assert not list(folder.iterdir())


def test_rerun_backups_after_year_end_capture_does_not_reprice(books, monkeypatch):
    a, b, folder = books
    monkeypatch.setattr(snapshot, "_capture", lambda *a, **kw: pytest.fail("duplicate capture"))
    for path in (a, b):
        db.init_db(str(path))
        with closing(db.get_conn(str(path))) as c, c:
            db.upsert_snapshot(c, "2027-01-01", 100, 100, 0, 100, 0, 0,
                               capital=100, units=100, unit_nav=1, priced_on="2026-12-31")
    for _ in range(2):
        assert snapshot.run_scheduled([str(a), str(b)]) == 0
    for file in [a, b, *folder.glob("*.db")]:
        with closing(sqlite3.connect(file.as_uri() + "?mode=ro", uri=True)) as c:
            assert c.execute("SELECT date, priced_on, unit_nav FROM daily_snapshots").fetchall() == [
                ("2027-01-01", "2026-12-31", 1)]
    assert len(list(folder.glob("*.db"))) == 4


@pytest.mark.parametrize("captured,backed_up,code", [
    (None, False, 0), (True, False, 1), (False, True, 1), (False, False, 1), (True, True, 0)])
def test_job_exit_status(monkeypatch, captured, backed_up, code):
    calls = []
    monkeypatch.setattr(snapshot, "run_morning", lambda paths: captured)
    monkeypatch.setattr(snapshot, "backup_db", lambda **kw: calls.append(1) or backed_up)
    assert snapshot.run_scheduled([]) == code
    assert len(calls) == int(captured is not None)


def test_first_success_does_not_purge_legacy_backups(books, monkeypatch):
    _, _, folder = books
    old = folder / "a_2026-12-02.db"
    create(old, 12)
    original = old.read_bytes()
    assert snapshot.backup_db() is True
    assert old.read_bytes() == original
    monkeypatch.setattr(snapshot, "_now_cn", lambda: NOW.replace(day=2))
    assert snapshot.backup_db() is True
    monkeypatch.setattr(snapshot, "_now_cn", lambda: NOW.replace(day=12))
    assert snapshot.backup_db() is True
    assert old.read_bytes() == original
    assert (folder / "a_2027-01-01.db").is_file()
    assert not (folder / "a_2027-01-02.db").exists()


def test_invalid_retention_marker_never_removes_old_backups(books):
    _, _, folder = books
    old = folder / "a_2026-12-02.db"
    create(old, 12)
    (folder / ".valuescope-retention-v1").write_text("broken")
    assert snapshot.backup_db() is False
    assert read(old) == [(12,)]
    assert read(folder / "a_latest.db") == [(1,)]
    assert read(folder / "b_latest.db") == [(2,)]


def test_job_backs_up_only_the_books_passed_to_capture(books, monkeypatch):
    _, b, folder = books
    monkeypatch.setattr(snapshot, "run_morning", lambda paths: True)
    assert snapshot.run_scheduled(iter([str(b)])) == 0
    assert not (folder / "a_latest.db").exists()
    assert read(folder / "b_latest.db") == [(2,)]
