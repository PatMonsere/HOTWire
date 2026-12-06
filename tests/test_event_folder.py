"""Event folder: everything under <save>/<event>/ (folders.py), and the Jetson setup saved with a pit test."""

import json
import os
import time
from datetime import datetime, timedelta, timezone
from pathlib import Path

from hotwire import dslogs, folders, jetson, logsync
from hotwire.settings import Device, Settings


def rf(rel, mtime=1_790_000_000):
    return logsync.RemoteFile("/l/" + rel, rel, 1, mtime)


def test_settings_event():
    s = Settings()
    assert s.event() == ""
    s.event_name = 'Midland: Day/1 '
    assert s.event() == ""  # off
    s.event_on = True
    assert s.event() == "Midland_ Day_1"
    assert folders.safe_name("a.. ") == "a"


def test_destinations_in_event_folder():
    listed = [
        rf("WPILIB_20270315_141022_MIGA_Q12.wpilog"),
        rf("2027-03-15_09-10-17/2027-03-15_09-10-24.hoot"),  # Q12's .hoot (robot UTC-5)
        rf("WPILIB_20270315_153000_MIGA_Q13.wpilog"),
        rf("2027-03-15_10-29-58/2027-03-15_10-30-02.hoot"),
        rf("WPILIB_20270315_160000.wpilog"),  # practice
    ]
    m = logsync.match_logs("", "SC", listed)
    d = {f.name: logsync.destination("S", "SC", f, matches=m, event="Midland") for f in listed}
    assert d["WPILIB_20270315_141022_MIGA_Q12.wpilog"] == Path("S/Midland/Q12/WPILIB_20270315_141022_MIGA_Q12.wpilog")
    assert d["2027-03-15_09-10-24.hoot"] == Path("S/Midland/Q12/2027-03-15_09-10-17/2027-03-15_09-10-24.hoot")
    assert d["WPILIB_20270315_160000.wpilog"] == Path("S/Midland/misc/2027-03-15/WPILIB_20270315_160000.wpilog")
    # off: unchanged
    assert logsync.destination("S", "SC", listed[0]).parent == Path("S/SC/MIGA/Q12")
    assert folders.pit_root("S", "Midland") == Path("S/Midland/PitTests")
    assert folders.pit_root("S") == Path("S/PitTests")
    assert folders.base("S", "Jetson", "Midland") / "snapshots" == Path("S/Midland/snapshots")


def test_ds_logs_and_pit_tests_in_event_folder(tmp_path):
    save, ev = tmp_path / "save", "Midland"
    match_utc = datetime(2026, 11, 30, 18, 0, 0)
    q12 = save / ev / "Q12"
    q12.mkdir(parents=True)
    (q12 / f"WPILIB_{match_utc:%Y%m%d_%H%M%S}_MIGA_Q12.wpilog").write_bytes(b"robot")
    stamp = (match_utc - timedelta(minutes=10)).replace(tzinfo=timezone.utc).astimezone().strftime(dslogs.PIT_STAMP)
    run = folders.pit_root(save, ev) / stamp
    run.mkdir(parents=True)
    (run / "report.txt").write_text("ok")
    (save / "PitTests" / "2026-11-30_12-55-00").mkdir(parents=True)  # outside the event: not used

    done = dslogs.copy_pit_tests(save, "SystemCore", event=ev)
    assert [c.dest for c in done] == [q12 / "pit" / stamp]

    ds = tmp_path / "ds"
    ds.mkdir()
    old = time.time() - 3600
    for t in (match_utc + timedelta(seconds=3), match_utc + timedelta(hours=2)):
        p = ds / f"FIRST_DS_{t:%Y%m%d_%H%M%S}.wpilog"
        p.write_bytes(b"ds")
        os.utime(p, (old, old))
    res = dslogs.copy_new(ds, save, "SystemCore", days=10_000, event=ev)
    dests = sorted(c.dest.relative_to(save).as_posix() for c in res)
    assert dests == [
        f"{ev}/Q12/ds/FIRST_DS_{match_utc + timedelta(seconds=3):%Y%m%d_%H%M%S}.wpilog",
        f"{ev}/misc/2026-11-30/ds/FIRST_DS_{match_utc + timedelta(hours=2):%Y%m%d_%H%M%S}.wpilog",
    ]
    assert folders.event_folders(save, ["SystemCore", "Jetson"]) == [ev]


class FakeConn:
    def __init__(self):
        self.cmds = []

    def run(self, cmd, timeout=20):
        self.cmds.append(cmd)
        if cmd.startswith("cd "):
            return 0, "./camera_config.json\n./BACK_RIGHT.json\n", ""
        if cmd.startswith("cat "):
            return 0, '{"FRONT": {"K": [[1, 0, 0]]}}' if "camera_config" in cmd else "{}", ""
        if "v4l2-ctl" in cmd:
            return 0, "== /dev/v4l/by-id/x\nexposure_time_absolute ...", ""
        return 0, "== HOTVision version\nabc123", ""


def test_save_setup(tmp_path):
    dev = Device("Jetson", "jetson", "hotros")
    api = {"/api/cameras": {"FRONT": {"K": [[1, 0, 0]], "D": [0.1], "settings": {"gain": 1}}}}

    def api_get(path):
        if path not in api:
            raise OSError("404")
        return api[path]

    conn = FakeConn()
    problems = jetson.save_setup(tmp_path / "jetson", dev, api_get, conn)
    j = tmp_path / "jetson"
    assert json.loads((j / "cameras_live.json").read_text())["FRONT"]["D"] == [0.1]
    assert (j / "setup.txt").exists() and (j / "v4l2_controls.txt").exists()
    assert json.loads((j / "config" / "camera_config.json").read_text())["FRONT"]["K"]
    assert (j / "config" / "BACK_RIGHT.json").exists()
    assert problems == ["/api/nt/status: 404"]
    # read-only commands only
    assert not any(w in c for c in conn.cmds for w in (" rm ", "mv ", "> ", "tee ", "POST"))
    # no SSH: the web API part still works
    assert jetson.save_setup(tmp_path / "j2", dev, api_get, None) == ["/api/nt/status: 404"]
    assert (tmp_path / "j2" / "cameras_live.json").exists()


def test_old_competition_lock_setting_is_ignored(tmp_path, monkeypatch):
    """0.6.4 removed the Competition lock: a saved "competition_lock": true must not lock anything."""
    monkeypatch.setenv("HOTWIRE_HOME", str(tmp_path))
    Settings.path().parent.mkdir(parents=True, exist_ok=True)
    Settings.path().write_text(json.dumps({"competition_lock": True, "poll_seconds": 7}), encoding="utf-8")
    s = Settings.load()
    assert s.poll_seconds == 7 and not hasattr(s, "competition_lock")
    s.save()
    assert "competition_lock" not in Settings.path().read_text(encoding="utf-8")
