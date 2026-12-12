"""Motor fault checks: config, analysis, and a live pit test + header status against the fake robot."""

from __future__ import annotations

import os
import shutil
import subprocess
import sys
import time
from pathlib import Path

import pytest

from hotwire.pitcheck import config as pc
from hotwire.pitcheck import motors as mc

ROOT = Path(__file__).parents[1]
NT_PORT = 15880
try:
    from hotwire.nt_pyntcore import available

    HAVE_PYNTCORE = available()[0]
except Exception:  # Smart App Control on / not installed
    HAVE_PYNTCORE = False
BACKENDS = ["builtin"] + (["pyntcore"] if HAVE_PYNTCORE else [])


def test_config_section():
    assert pc.load_text("signals: {}").motors == mc.MotorCheckCfg()  # on by default
    assert not pc.load_text("signals: {}\nmotors: false").motors.enabled
    cfg = pc.load_text("signals: {}\nmotors: {expect: [Intake/Pivot, /Shooter/Flywheel]}")
    assert cfg.motors.expect == ["Intake/Pivot", "Shooter/Flywheel"] and not cfg.errors
    bad = pc.load_text("signals: {}\nmotors: {expect: Intake/Pivot, colour: red}")
    assert len(bad.errors) == 2, bad.errors


def test_motors_from_topics():
    names = [
        "/HOT/Motors/Intake/Pivot/Faults",
        "/HOT/Motors/Intake/Pivot/Connected",
        "/HOT/Motors/Drive/FrontLeft/Steer/Faults",  # names may have several levels
        "/HOT/Motors/Shooter/Flywheel/Connected",  # no Faults topic: not a motor (yet)
        "/HOT/Motors/Faults",  # no name
        "/HOT/Pit/Step",
    ]
    assert mc.motors_in_topics(names) == ["Drive/FrontLeft/Steer", "Intake/Pivot"]
    assert mc.names(["RotorFault1", ""]) == ["RotorFault1"]
    assert mc.names("RotorFault1, SupplyCurrLimit") == ["RotorFault1", "SupplyCurrLimit"]
    assert mc.names("") == [] and mc.names(None) == []


def _rec() -> dict:
    r = "/HOT/Motors/"
    return {
        r + "Intake/Pivot/Faults": [(9.0, "")],
        r + "Intake/Pivot/StickyFaults": [(9.0, "Undervoltage")],
        r + "Intake/Pivot/Connected": [(9.0, 1.0)],
        r + "Shooter/Flywheel/Faults": [(9.0, "")],
        r + "Shooter/Flywheel/Connected": [(9.0, 1.0)],
        r + "Shooter/Flywheel2/Faults": [(9.0, "RotorFault1")],
        r + "Shooter/Flywheel2/Connected": [(9.0, 1.0)],
        r + "Intake/Roller/Faults": [(9.0, ""), (12.0, "SupplyCurrLimit")],
        r + "Intake/Roller/Connected": [(9.0, 1.0)],
        r + "Intake/Roller2/Faults": [(9.0, "")],
        r + "Intake/Roller2/Connected": [(9.0, 1.0), (11.5, 0.0)],
    }


def test_analysis():
    motors = mc.motors_in_recording(_rec()) + ["Intake/Roller3"]  # Roller3 expected, never published
    (r,) = mc.analyze_motors(mc.MotorCheckCfg(), _rec(), motors, 10.0, 14.0, final=True)
    assert r.check.name == mc.NAME and r.status == "fail"
    by = {m.kind: m for m in r.metrics}
    assert by["Shooter/Flywheel"].status == "pass"
    assert by["Shooter/Flywheel2"].status == "fail" and "RotorFault1 (the whole test)" in by["Shooter/Flywheel2"].detail
    assert by["Intake/Roller"].status == "fail" and "SupplyCurrLimit (from 2.0 s)" in by["Intake/Roller"].detail
    assert by["Intake/Roller2"].status == "fail" and "not connected" in by["Intake/Roller2"].detail
    assert by["Intake/Roller3"].status == "fail" and "not on NetworkTables" in by["Intake/Roller3"].detail
    assert by["Intake/Pivot"].status == "warn" and "Undervoltage" in by["Intake/Pivot"].detail
    assert r.note.startswith("Intake/Roller: SupplyCurrLimit") and "+3 more" in r.note


def test_analysis_edges():
    cfg = mc.MotorCheckCfg()
    ok = {k: v for k, v in _rec().items() if "Shooter/Flywheel/" in k}
    (r,) = mc.analyze_motors(cfg, ok, ["Shooter/Flywheel"], 10, 14, True)
    assert r.status == "pass" and r.note == "1 motors OK"
    (r,) = mc.analyze_motors(cfg, {}, [], 10, 14, True)  # older robot code: nothing published
    assert r.metrics[0].status == "info" and "older robot code" in r.note
    (r,) = mc.analyze_motors(cfg, {}, None, 10, 14, False)  # live, still looking
    assert r.status == "running"
    (r,) = mc.analyze_motors(cfg, _rec(), ["Shooter/Flywheel2"], 10, 14, False)  # live: a fault fails at once
    assert r.status == "fail"
    assert mc.analyze_motors(mc.MotorCheckCfg(enabled=False), _rec(), ["Intake/Pivot"], 10, 14, True) == []


def test_live_status():
    vals = {
        "/HOT/Motors/A/Faults": [],
        "/HOT/Motors/A/Connected": True,
        "/HOT/Motors/B/Faults": ["RotorFault1"],
        "/HOT/Motors/C/Faults": [],
        "/HOT/Motors/C/Connected": False,
    }
    n, problems = mc.live_status(list(vals), vals.get)
    assert n == 3 and problems == ["B: RotorFault1", "C: not connected"]


@pytest.mark.parametrize("backend", BACKENDS)
def test_pit_test_checks_motor_faults_live(tmp_path, monkeypatch, backend):
    """Against the fake robot with one faulted and one sticky motor: the header status sees the
    fault, the pit test records the motors' fault topics, grades them, saves them and drops every
    subscription it opened."""
    os.environ["QT_QPA_PLATFORM"] = "offscreen"
    monkeypatch.setenv("HOTWIRE_HOME", str(tmp_path / "home"))
    from PySide6.QtWidgets import QApplication

    from hotwire.pitcheck.recorder import load_csv
    from hotwire.settings import HostEntry, Settings
    from hotwire.ui.context import AppContext
    from hotwire.ui.pit_tab import PitTab

    p = subprocess.Popen(
        [sys.executable, str(ROOT / "tools" / "fake_robot.py"), "--port", str(NT_PORT),
         "--motor-fault", "Shooter/Flywheel2=RotorFault1", "--motor-sticky", "Intake/Pivot=Undervoltage"],
        stdout=subprocess.DEVNULL,
    )
    try:
        time.sleep(1.0)
        app = QApplication.instance() or QApplication([])
        f = tmp_path / "pit_checks.yaml"
        shutil.copy(ROOT / "examples" / "pit_checks_2027.yaml", f)
        s = Settings()
        s.save_folder = str(tmp_path / "save")
        s.nt_port = NT_PORT
        s.nt_backend = backend
        s.system_server = False
        s.device("SystemCore").hosts = [HostEntry("127.0.0.1")]
        s.device("SystemCore").auto = False
        s.device("Jetson").hosts = []
        s.pit_config = str(f)
        s.save()
        ctx = AppContext(s)
        last = [0.0]

        def spin(sec, until):
            t = time.time()
            while time.time() - t < sec:
                app.processEvents()
                if time.time() - last[0] > 0.5:  # the app's tick (MainWindow isn't here)
                    last[0] = time.time()
                    ctx.update_state()
                if until():
                    return True
                time.sleep(0.02)
            return until()

        try:
            assert spin(5, lambda: ctx.nt.connected and ctx.state.known)
            # header status (outside the pit test)
            assert spin(3, lambda: ctx.motor_faults()[0] == 4), ctx.motor_faults()
            assert ctx.motor_faults()[1] == ["Shooter/Flywheel2: RotorFault1"]

            tab = PitTab(ctx)
            assert ("–", mc.NAME, None, "") in tab.planned_rows()  # planned before the run
            tab.start_recording()
            assert tab.recorder is not None
            assert spin(4, lambda: tab.motor_list is not None), "motors never looked up"
            assert tab.motor_list == ["Intake/Pivot", "Intake/Roller", "Shooter/Flywheel", "Shooter/Flywheel2"]
            assert spin(3, lambda: any(r.check.name == mc.NAME and r.status == "fail" for r in tab.results))
            tab.stop_recording()
            (r,) = [r for r in tab.results if r.check.name == mc.NAME]
            by = {m.kind: m.status for m in r.metrics}
            assert by == {"Intake/Pivot": "warn", "Intake/Roller": "pass", "Shooter/Flywheel": "pass",
                          "Shooter/Flywheel2": "fail"}, r.metrics
            assert "RotorFault1" in r.note
            # everything the motor check opened is closed
            assert tab._motors.rec is None and tab._motors._disc_uid is None
            run = sorted((tmp_path / "save" / "PitTests").iterdir())[-1]
            assert "Motor faults" in (run / "report.txt").read_text(encoding="utf-8")
            rec = load_csv(run / "recording.csv")
            assert ("RotorFault1" in [v for _, v in rec["/HOT/Motors/Shooter/Flywheel2/Faults"]])
            # re-analyzing the saved recording finds the same fault
            tab.rec, tab.rec_source = rec, str(run / "recording.csv")
            tab.run_analysis(final=True)
            (again,) = [r for r in tab.results if r.check.name == mc.NAME]
            assert {m.kind: m.status for m in again.metrics} == by
            tab.shutdown()
        finally:
            ctx.stop_nt()
    finally:
        p.terminate()
        p.wait(5)
