"""Hold-to-run pit test: the robot's step list / state (pitcheck/steps.py), grading a step's last
full attempt, and the Pit Test tab's table, banner and automatic start / stop (fake robot)."""

from __future__ import annotations

import os
import subprocess
import sys
import time
from pathlib import Path

from hotwire.pitcheck import analyze as an
from hotwire.pitcheck import config as pc
from hotwire.pitcheck import steps as ps

os.environ["QT_QPA_PLATFORM"] = "offscreen"
ROOT = Path(__file__).parents[1]

CHECKS = """# test checks for the fake robot's hold-to-run pit test
step_signal: HOT/Pit/Step
cameras: false
motors: false
signals:
  ext_pos: HOT/Intake/Extend/IntakeExtendPosition
  ext_amps: HOT/Intake/Extend/IntakeExtendSupply Current
  floor_vel: HOT/Indexer/Floor/IndexerFloorVelocity
checks:
  - name: Intake out
    start_step: "1/6"
    window: 1.5
    expect:
      ext_pos: { final: 0.065, tolerance: 0.05 }
      ext_amps: { peak_max: 100 }
  - name: Indexer spins
    start_step: "2/6"
    window: 1.0
    expect:
      floor_vel: { peak_min: 30 }
"""


def cfg_from(tmp_path) -> pc.PitConfig:
    p = tmp_path / "checks.yaml"
    p.write_text(CHECKS, encoding="utf-8")
    cfg = pc.load(p)
    assert not cfg.errors, cfg.errors
    return cfg


def test_status_topics_banner_and_auto_action():
    t = ps.topics("/HOT/Pit/Step")
    assert t["state"] == "/HOT/Pit/State" and t["steps"] == "/HOT/Pit/Steps" and t["held"] == "/HOT/Pit/Held"
    vals = {"step": "2/6 Indexer", "state": "running", "held": True, "index": 2, "count": 6, "steps": ["1/6 A", "2/6 B"]}
    st = ps.PitStatus.from_values(vals.get)
    text, color = st.banner()
    assert "Step 2/6 Indexer" in text and "RUNNING" in text and "triggers held" in text and color == "running"
    assert ps.PitStatus(step="2/6 X", state="paused").banner()[1] == "warn"
    assert "hold both triggers" in ps.PitStatus(step="2/6 X", state="paused").banner()[0]
    assert ps.PitStatus(state="finished", count=6).banner() == ("✓  All 6 steps done", "pass")
    assert ps.PitStatus(step="4/6 X", state="aborted").banner()[1] == "fail"
    # older robot code: the step name only (" (running)" dropped)
    old = ps.PitStatus.from_values({"step": "3/6 Shooter (running)"}.get)
    assert old.state == "" and old.banner() == ("Robot pit step:  3/6 Shooter", "info")
    # recording starts with the first step, stops when the robot finishes or is aborted
    run1 = ps.PitStatus(state="running", index=1)
    assert ps.auto_action("idle", run1, recording=False) == "start"
    assert ps.auto_action("running", run1, recording=False) is None  # already running: no edge
    assert ps.auto_action("step done", ps.PitStatus(state="running", index=3), recording=False) is None
    assert ps.auto_action("running", ps.PitStatus(state="finished"), recording=True) == "stop"
    assert ps.auto_action("running", ps.PitStatus(state="aborted"), recording=True) == "stop"
    assert ps.auto_action("", old, recording=True) is None  # no State: never automatic
    # checks file vs the robot's steps
    robot = [f"{i}/6 Step {i}" for i in range(1, 7)]
    assert ps.steps_mismatch(robot, ["1/6", "3/6"]) == ""
    assert "7 pit steps" in ps.steps_mismatch(robot + ["7/7 x"], ["1/6"])
    assert ps.steps_mismatch([], ["1/6"]) == ""


def test_last_full_attempt_timeout_and_abort(tmp_path):
    cfg = cfg_from(tmp_path)
    pos = [(t / 10, 0.6 - min(t / 10, 1.0) * 0.535) for t in range(0, 101)]  # 0.6 -> 0.065 over 1 s
    rec = {
        "/HOT/Pit/Step": [(0.0, "1/6 Intake out"), (5.0, "2/6 Indexer spins")],
        # step 1: running, let go at 0.5 s (paused), held again at 2.0 s (restart), done at 4.0 s
        "/HOT/Pit/State": [(0.0, "running"), (0.5, "paused"), (2.0, "running"), (4.0, "step done"),
                           (5.0, "running"), (5.3, "timed out")],  # fmt: skip
        "/HOT/Intake/Extend/IntakeExtendPosition": pos,
        "/HOT/Intake/Extend/IntakeExtendSupply Current": [(0.0, 5.0)],
        "/HOT/Indexer/Floor/IndexerFloorVelocity": [(0.0, 0.0), (5.1, 50.0)],
    }
    res = an.analyze(cfg, rec, final=True)
    r1, r2 = res
    assert r1.start == 2.0 and r1.step_end == 4.0 and r1.step_how == "step done"  # the last full attempt
    assert r1.status == "pass", r1
    assert r2.status == "fail" and "timed out" in r2.note and r2.step_how == "timed out"
    # aborted during step 1: step 2 was never run ("not run", not "not seen")
    rec2 = {"/HOT/Pit/Step": [(0.0, "1/6 Intake out")], "/HOT/Pit/State": [(0.0, "running"), (1.0, "aborted")],
            "/HOT/Intake/Extend/IntakeExtendPosition": pos}  # fmt: skip
    r1, r2 = an.analyze(cfg, rec2, final=True)
    assert r1.step_end == 1.0 and r2.status == "not run"
    # older robot code (no State): as before, the step starts at the step name
    old = {k: v for k, v in rec.items() if k != "/HOT/Pit/State"}
    r1, _ = an.analyze(cfg, old, final=True)
    assert r1.start == 0.0 and r1.step_end == 5.0 and r1.step_how == ""
    assert "/HOT/Pit/State" in cfg.all_topics()


def test_pit_tab_table_banner_auto_start_and_stop(tmp_path, monkeypatch):
    monkeypatch.setenv("HOTWIRE_HOME", str(tmp_path / "home"))
    from PySide6.QtWidgets import QApplication

    from hotwire.settings import HostEntry, Settings
    from hotwire.ui.context import AppContext
    from hotwire.ui.pit_tab import COL_CHECK, COL_STATUS, COL_STEP, PitTab

    app = QApplication.instance() or QApplication([])
    (tmp_path / "checks.yaml").write_text(CHECKS, encoding="utf-8")
    # 1 s into the cycle: the robot starts step 1 a second after the fake robot starts
    fake = subprocess.Popen([sys.executable, str(ROOT / "tools" / "fake_robot.py"), "--port", "15870",
                             "--pit-status", "--pit-start", "0.5"])  # fmt: skip
    s = Settings()
    s.save_folder = str(tmp_path / "save")
    s.nt_port = 15870
    s.system_server = False
    s.device("SystemCore").hosts = [HostEntry("127.0.0.1")]
    s.devices = [d for d in s.devices if d.kind != "jetson"]
    s.pit_config = str(tmp_path / "checks.yaml")
    s.save()
    ctx = AppContext(s)
    tab = PitTab(ctx)

    def spin(sec, until=None):
        t = time.time()
        while time.time() - t < sec:
            app.processEvents()
            ctx.update_state()
            if until is not None and until():
                return True
            time.sleep(0.05)
        return False

    def rows():
        return [
            (tab.tree.topLevelItem(i).text(COL_STEP), tab.tree.topLevelItem(i).text(COL_CHECK),
             tab.tree.topLevelItem(i).text(COL_STATUS))
            for i in range(tab.tree.topLevelItemCount())
        ]  # fmt: skip

    try:
        # planned rows before anything runs
        assert rows() == [("1/6", "Intake out", "○ Waiting"), ("2/6", "Indexer spins", "○ Waiting")]
        tab.show()
        assert spin(8, lambda: tab.recorder is not None), "recording didn't start with the robot's first step"
        assert "RUNNING" in tab.step_label.text(), tab.step_label.text()
        # the robot's step list adds the steps without checks, in order
        assert [r[0] for r in rows()] == ["1/6", "2/6", "3/6", "4/6", "5/6", "6/6"], rows()
        assert rows()[2][2] == "○ No checks" and rows()[2][1] == "Shooter presets"
        assert spin(6, lambda: tab.results and tab.results[0].status == "pass"), [r.status for r in tab.results]
        # step 1 runs until 8.85 s into the cycle, then "step done"
        assert spin(10, lambda: tab.results[0].step_how == "step done"), tab.results[0]
        assert tab.tree.topLevelItem(0).text(3).endswith(" s")  # Time column
        # stopping by hand still works; the saved report has the step timing
        tab.stop_recording()
        runs = list((tmp_path / "save" / "PitTests").glob("*/report.json"))
        assert runs and '"step_time_s"' in runs[0].read_text()
        # a robot whose test finishes: recording stops by itself (finished -> STOP_DELAY_S)
        tab.status = ps.PitStatus()
        tab._prev_state = "running"
        tab.start_recording()
        tab._auto_record(ps.PitStatus(state="finished", count=6))
        assert tab._auto_stop_at > 0
        tab._auto_stop_at = time.time() - 0.01
        tab._auto_record(ps.PitStatus(state="finished", count=6))
        assert tab.recorder is None
    finally:
        tab.shutdown()
        ctx.stop_nt()
        fake.kill()
        fake.wait()
        tab.hide()
        app.processEvents()
