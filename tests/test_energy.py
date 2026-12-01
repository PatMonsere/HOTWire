"""Match energy from a robot log (hotwire/energy.py), and the pit-check charge keys."""

from __future__ import annotations

import struct
from pathlib import Path

import pytest

from hotwire import energy as en


def _wpilog(entries: list[tuple[int, str, str]], records: list[tuple[int, float, bytes]]) -> bytes:
    def rec(eid, ts_us, payload):
        return bytes([0b0111_1111]) + struct.pack("<IIQ", eid, len(payload), int(ts_us)) + payload

    def s(x: str) -> bytes:
        b = x.encode()
        return struct.pack("<I", len(b)) + b

    out = b"WPILOG" + struct.pack("<HI", 0x0100, 0)
    for eid, name, typ in entries:
        out += rec(0, 0, b"\x00" + struct.pack("<I", eid) + s(name) + s(typ) + s(""))
    for eid, t, payload in sorted(records, key=lambda r: r[1]):
        out += rec(eid, t * 1e6, payload)
    return out


def control_word(enabled: bool, mode: int) -> bytes:
    """2027 struct:ControlWord: robotMode bits 56-57, enabled bit 58, dsAttached bit 61."""
    return ((mode << 56) | (int(enabled) << 58) | (1 << 61)).to_bytes(8, "little")


def match_log(path: Path, with_control_word: bool = True, with_energy: bool = True) -> Path:
    """0-2 s disabled, 2-17 s auto, 17-20 s disabled, 20-30 s teleop, then disabled to 32 s.
    Drive draws 20 A while enabled, Intake 10 A in teleop only, both 0.5 A while disabled.
    Battery 12 V, 10.5 V from 25 to 26 s."""
    entries = [(3, "NT:/HOT/Robot/BatteryVolts", "double")]
    if with_energy:
        entries += [(1, "Energy/Drive", "double"), (2, "Energy/Intake", "double"), (4, "Energy/Total", "double")]
    if with_control_word:
        entries.append((5, "DS:controlWord", "struct:ControlWord"))
    recs = []
    drive = intake = 0.0
    dt = 0.02
    t = 0.0
    while t < 32.0:
        auto, teleop = 2 <= t < 17, 20 <= t < 30
        d_amps = 20.0 if (auto or teleop) else 0.5
        i_amps = 10.0 if teleop else 0.5
        drive += d_amps * dt / 3600
        intake += i_amps * dt / 3600
        if with_energy:
            recs += [(1, t, struct.pack("<d", drive)), (2, t, struct.pack("<d", intake)), (4, t, struct.pack("<d", drive + intake))]
        recs.append((3, t, struct.pack("<d", 10.5 if 25 <= t < 26 else 12.0)))
        t = round(t + dt, 6)
    if with_control_word:
        for ts, en_, mode in ((0, False, 0), (2, True, 1), (17, False, 1), (20, True, 2), (30, False, 2)):
            recs.append((5, ts, control_word(en_, mode)))
    path.write_bytes(_wpilog(entries, recs))
    return path


def test_match_energy(tmp_path):
    rep, series = en.analyze(match_log(tmp_path / "WPILIB_20261128_192647.wpilog"))
    assert rep.used_control_word and not rep.note
    assert rep.enabled_s == pytest.approx(25.0, abs=0.15)
    assert rep.auto_s == pytest.approx(15.0, abs=0.15)
    parts = {p.name: p for p in rep.parts}
    assert set(parts) == {"Drive", "Intake", "Total"}  # Drive + Intake = Total: no "Other"
    assert parts["Drive"].ah == pytest.approx(20 * 25 / 3600, rel=0.02)  # disabled 0.5 A not counted
    assert parts["Intake"].ah == pytest.approx((10 * 10 + 0.5 * 15) / 3600, rel=0.02)  # its 0.5 A in auto counts
    # energy = Ah * 3600 * V: drive 20 A at 12 V for 25 s, minus the 1 s at 10.5 V
    assert parts["Drive"].kj == pytest.approx((20 * 24 * 12 + 20 * 1 * 10.5) / 1000, rel=0.02)
    assert parts["Drive"].auto_kj == pytest.approx(20 * 15 * 12 / 1000, rel=0.02)
    assert parts["Intake"].auto_kj == pytest.approx(0.5 * 15 * 12 / 1000, rel=0.05)
    assert parts["Drive"].peak_w == pytest.approx(240, rel=0.05)
    assert parts["Drive"].share + parts["Intake"].share == pytest.approx(1.0, abs=0.01)
    assert rep.parts[0].name == "Drive" and rep.parts[-1].name == "Total"  # biggest first, Total last
    assert rep.total_kj == pytest.approx(parts["Drive"].kj + parts["Intake"].kj, rel=0.01)
    assert rep.v_min == pytest.approx(10.5) and rep.below_warn_s == pytest.approx(1.0, abs=0.1)
    assert rep.below_low_s == 0.0
    # plot series: cumulative kJ ends at the total, flat while disabled
    assert series.kj["Total"][-1] == pytest.approx(rep.total_kj, rel=0.01)
    i17, i19 = (abs(series.t - 15.5)).argmin(), (abs(series.t - 17.5)).argmin()  # t is from the first enable
    assert series.kj["Drive"][i19] == pytest.approx(series.kj["Drive"][i17], abs=0.01)
    assert [s[2] for s in series.spans] == ["auto", "teleop"]


def test_without_control_word_the_whole_log_counts(tmp_path):
    rep, _ = en.analyze(match_log(tmp_path / "a.wpilog", with_control_word=False))
    assert not rep.used_control_word and "whole log" in rep.note
    assert rep.enabled_s == pytest.approx(32.0, abs=0.1)


def test_log_without_energy_meters(tmp_path):
    rep, series = en.analyze(match_log(tmp_path / "a.wpilog", with_energy=False))
    assert series is None and not rep.parts and "Energy" in rep.note


def test_other_part_when_meters_dont_cover_the_total(tmp_path):
    p = match_log(tmp_path / "a.wpilog")
    # a log whose Total includes a part with no meter of its own: drop the Intake meter
    data = p.read_bytes().replace(b"Energy/Intake", b"Xnergy/Intake")
    p.write_bytes(data)
    rep, _ = en.analyze(p)
    names = [x.name for x in rep.parts]
    assert "Other (not metered)" in names and "Intake" not in names


def test_summary_is_cached_next_to_the_log(tmp_path):
    p = match_log(tmp_path / "WPILIB_20261128_192647.wpilog")
    rep = en.summary(p)
    assert en.cache_path(p).exists()
    again = en.summary(p)
    assert again.total_kj == pytest.approx(rep.total_kj) and [x.name for x in again.parts] == [x.name for x in rep.parts]
    assert en.find_logs(tmp_path) == [p]  # the cache file isn't a log


def test_energy_tab_shows_the_newest_log(tmp_path, monkeypatch):
    import os
    import time

    os.environ["QT_QPA_PLATFORM"] = "offscreen"
    monkeypatch.setenv("HOTWIRE_HOME", str(tmp_path / "home"))
    from PySide6.QtWidgets import QApplication

    from hotwire.settings import HostEntry, Settings
    from hotwire.ui.context import AppContext
    from hotwire.ui.energy_tab import EnergyTab

    app = QApplication.instance() or QApplication([])
    d = tmp_path / "save" / "SystemCore" / "2026-11-28"
    d.mkdir(parents=True)
    old = match_log(d / "WPILIB_20261128_180000.wpilog")
    os.utime(old, (time.time() - 3600, time.time() - 3600))
    new = match_log(d / "WPILIB_20261128_192647.wpilog")
    (d / "ds").mkdir()
    (d / "ds" / "FIRST_DS_20261128_192647.wpilog").write_bytes(b"WPILOG ds")  # the DS's own log: not listed
    s = Settings()
    s.save_folder = str(tmp_path / "save")
    s.nt_port = 15896
    s.system_server = False
    s.device("SystemCore").hosts = [HostEntry("127.0.0.1")]
    ctx = AppContext(s)
    try:
        tab = EnergyTab(ctx)
        tab.show()
        t = time.time()
        while time.time() - t < 10 and not (tab.report and tab._scan_job is None):
            app.processEvents()
            time.sleep(0.02)
        assert tab.logs == [new, old]
        assert tab.current == new and tab.report.name == new.name  # the newest is shown
        assert tab.parts.rowCount() == 3 and tab.parts.item(0, 0).text() == "Drive"
        assert tab.log_table.item(0, 3).text() == f"{tab.report.total_kj:.1f}"
        assert set(tab._checks) == {"Drive", "Intake", "Total"}
        assert tab.cursor_x is None and tab.parts.item(0, 8).text() == ""
        tab.set_cursor(10.0)  # in auto, drive at 20 A
        assert "Cursor 10.00 s" in tab.cursor_label.text() and "auto" in tab.cursor_label.text()
        kj, w, a = (float(x.split()[0]) for x in tab.parts.item(0, 8).text().split(" · "))
        assert kj == pytest.approx(2.4, abs=0.1) and a == pytest.approx(20, abs=1.5)
        assert all(ln.isVisible() and ln.value() == 10.0 for ln in tab._cursor_lines)
        tab.set_cursor(1e6)  # clamped to the end of the log
        assert tab.cursor_x == pytest.approx(float(tab.series.t[-1]))
        tab.mode.setCurrentIndex(1)  # power
        tab.load(old)
        while time.time() - t < 15 and tab.report.name != old.name:
            app.processEvents()
            time.sleep(0.02)
        assert tab.report.name == old.name
        tab.shutdown()
    finally:
        ctx.stop_nt()


def test_pit_check_charge_keys():
    from hotwire.pitcheck import analyze as an
    from hotwire.pitcheck import config as pc

    cfg = pc.load_text(
        """
signals:
  amps: HOT/Pit/Intake/RollerAmps
  meter: Energy/Intake
checks:
  - name: Roller
    start_when: amps > 1
    window: 2.0
    expect:
      amps: { mah_max: 5 }
      meter: { rise_max: 0.004 }
"""
    )
    assert not cfg.errors, cfg.errors
    rec = {"/HOT/Pit/Intake/RollerAmps": [], "/Energy/Intake": []}
    ah = 0.0
    for i in range(400):
        t = i / 100
        a = 6.0 if t >= 1.0 else 0.0  # 6 A for 2 s = 12 A*s = 3.33 mAh
        ah += a * 0.01 / 3600
        rec["/HOT/Pit/Intake/RollerAmps"].append((t, a))
        rec["/Energy/Intake"].append((t, ah))
    res = an.analyze(cfg, rec, final=True)
    m = {mt.kind: mt for mt in res[0].metrics}
    assert m["charge mAh"].value == pytest.approx(3.33, rel=0.03) and m["charge mAh"].status == "pass"
    assert m["rise"].value == pytest.approx(0.00333, rel=0.05) and m["rise"].status == "pass"
    sugg = {s.key: s.new for s in an.learn(cfg, rec)}
    assert sugg["mah_max"] == pytest.approx(5.0, rel=0.05)  # 1.5 x 3.33


def test_log_time_and_ranges(tmp_path):
    from datetime import datetime, timedelta

    now = datetime.now().astimezone()

    def named(t: datetime) -> Path:
        p = tmp_path / f"WPILIB_{t.astimezone(timezone.utc):%Y%m%d_%H%M%S}.wpilog"
        p.write_bytes(b"x")
        return p

    from datetime import timezone

    today = named(now.replace(hour=0, minute=30) if now.hour else now)
    yesterday = named(now.replace(hour=12, minute=0) - timedelta(days=1))
    last_week = named(now - timedelta(days=5))
    old = named(now - timedelta(days=30))
    unset = tmp_path / "WPILIB_19700101_000012.wpilog"  # robot clock not set: the file time counts
    unset.write_bytes(b"x")
    assert en.log_time(today).date() == now.date()
    assert en.log_time(unset).date() == now.date()
    logs = en.find_logs(tmp_path)
    assert logs[-3:] == [yesterday, last_week, old] and set(logs[:2]) == {today, unset}
    assert set(en.pick_logs(logs, "today", now)) == {today, unset}
    assert en.pick_logs(logs, "2d", now)[-1] == yesterday
    assert en.pick_logs(logs, "7d", now)[-1] == last_week
    assert en.pick_logs(logs, "10", now) == logs and en.pick_logs(logs, "2", now) == logs[:2]
    assert en.pick_logs(logs, "all", now) == logs
