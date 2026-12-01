"""Driver Station log copies: where they go, what's skipped, moves once the robot log arrives."""

from __future__ import annotations

import os
import time
from pathlib import Path

from hotwire import dslogs


def _ds(d: Path, name: str, age_s: float = 600, data: bytes = b"WPILOG ds") -> Path:
    p = d / name
    p.write_bytes(data)
    t = time.time() - age_s
    os.utime(p, (t, t))
    return p


def test_copy_rules(tmp_path):
    ds, save = tmp_path / "ds", tmp_path / "save"
    ds.mkdir()
    now = time.time()
    day = time.strftime("%Y%m%d", time.gmtime(now))
    iso = time.strftime("%Y-%m-%d", time.gmtime(now))
    # a practice robot log already saved, and a match log
    (save / "SystemCore" / iso).mkdir(parents=True)
    (save / "SystemCore" / iso / f"WPILIB_{day}_120000.wpilog").write_bytes(b"robot")
    (save / "SystemCore" / "MIGA" / "Q12").mkdir(parents=True)
    (save / "SystemCore" / "MIGA" / "Q12" / f"WPILIB_{day}_130010_MIGA_Q12.wpilog").write_bytes(b"robot")
    _ds(ds, f"FIRST_DS_{day}_120002.wpilog")  # 2 s after the practice log
    _ds(ds, f"FIRST_DS_{day}_130000.wpilog")  # 10 s before the match log
    _ds(ds, f"FIRST_DS_{day}_140000.wpilog")  # no robot log near it
    _ds(ds, f"FIRST_DS_{day}_150000.wpilog", age_s=5)  # still being written
    _ds(ds, "FIRST_DS_20200101_000000.wpilog")  # too old
    (ds / "notes.txt").write_text("x")

    done = dslogs.copy_new(ds, save, "SystemCore", in_use_seconds=60, days=14, now=now)
    dests = sorted(str(c.dest.relative_to(save)).replace("\\", "/") for c in done)
    assert dests == [
        f"SystemCore/{iso}/ds/FIRST_DS_{day}_120002.wpilog",
        f"SystemCore/{iso}/ds/FIRST_DS_{day}_140000.wpilog",
        f"SystemCore/MIGA/Q12/ds/FIRST_DS_{day}_130000.wpilog",
    ]
    assert (ds / f"FIRST_DS_{day}_120002.wpilog").exists()  # originals stay
    assert dslogs.copy_new(ds, save, "SystemCore", now=now) == []  # nothing new

    # the robot log for 14:00 arrives later as a match log: the copy moves next to it
    (save / "SystemCore" / "MIGA" / "Q13").mkdir(parents=True)
    (save / "SystemCore" / "MIGA" / "Q13" / f"WPILIB_{day}_140005_MIGA_Q13.wpilog").write_bytes(b"robot")
    done = dslogs.copy_new(ds, save, "SystemCore", now=now)
    assert [c.action for c in done] == ["moved"]
    assert (save / "SystemCore" / "MIGA" / "Q13" / "ds" / f"FIRST_DS_{day}_140000.wpilog").exists()
    assert not (save / "SystemCore" / iso / "ds" / f"FIRST_DS_{day}_140000.wpilog").exists()


def test_missing_folders(tmp_path):
    assert dslogs.copy_new(tmp_path / "nope", tmp_path / "save", "SystemCore") == []
    assert dslogs.name_time("FIRST_DS_20261125_234634.wpilog").hour == 23
    assert dslogs.name_time("random.wpilog") is None


def test_newest_pit_test_goes_next_to_the_match_log(tmp_path):
    from datetime import datetime, timedelta

    save = tmp_path / "save"
    match_utc = datetime(2026, 11, 30, 18, 0, 0)  # FMS match log start (UTC, as in the name)
    local = lambda m: (match_utc - timedelta(minutes=m)).replace(tzinfo=__import__("datetime").timezone.utc).astimezone()
    for minutes in (90, 40, 10):  # too old, older, newest
        run = save / "PitTests" / local(minutes).strftime(dslogs.PIT_STAMP)
        run.mkdir(parents=True)
        (run / "report.txt").write_text(f"{minutes} min before")
    after = save / "PitTests" / local(-5).strftime(dslogs.PIT_STAMP)  # after the match started
    after.mkdir()
    q12 = save / "SystemCore" / "MIGA" / "Q12"
    q12.mkdir(parents=True)
    (q12 / f"WPILIB_{match_utc:%Y%m%d_%H%M%S}_MIGA_Q12.wpilog").write_bytes(b"robot")
    practice = save / "SystemCore" / "2026-11-30"
    practice.mkdir(parents=True)
    (practice / f"WPILIB_{match_utc:%Y%m%d_%H%M%S}.wpilog").write_bytes(b"robot")  # practice: no copy

    done = dslogs.copy_pit_tests(save, "SystemCore")
    assert len(done) == 1
    newest = local(10).strftime(dslogs.PIT_STAMP)
    assert done[0].dest == q12 / "pit" / newest
    assert (q12 / "pit" / newest / "report.txt").read_text() == "10 min before"
    assert [d.name for d in (q12 / "pit").iterdir()] == [newest]
    assert not (practice / "pit").exists()
    assert (save / "PitTests" / newest / "report.txt").exists()  # the original stays
    assert dslogs.copy_pit_tests(save, "SystemCore") == []  # already there
    assert dslogs.copy_pit_tests(tmp_path / "nope", "SystemCore") == []
