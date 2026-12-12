"""Camera tuning end to end: Cameras tab vs the fake robot's fake HOTVision web API.

Tunes two cameras, checks the result and the before picture, Keep / Undo, the
crash recovery (a pending tuning from an earlier session is put back) and that
quitting puts back settings that weren't kept.
"""

from __future__ import annotations

import os
import subprocess
import sys
import tempfile
import time
from pathlib import Path

os.environ["QT_QPA_PLATFORM"] = "offscreen"

ROOT = Path(__file__).parents[1]
NT_PORT, WEB_PORT = 15850, 15851


def test_camera_tuning_end_to_end(tmp_path, monkeypatch):
    monkeypatch.setenv("HOTWIRE_HOME", tempfile.mkdtemp(prefix="hotwire_camtune_"))
    from PySide6.QtWidgets import QApplication, QMessageBox

    from hotwire import camtune as ct
    from hotwire.app import MainWindow
    from hotwire.settings import HostEntry, Settings
    from hotwire.streams import http_get_json
    from hotwire.ui.context import AppContext

    sys.path.insert(0, str(ROOT / "tools"))
    from fake_robot import FAKE_BEST

    # faster steps for the test (the fake camera changes instantly)
    monkeypatch.setattr(ct, "SETTLE_S", 0.15)
    monkeypatch.setattr(ct, "MEASURE_S", 0.45)
    asked = []
    monkeypatch.setattr(QMessageBox, "question", lambda *a, **k: (asked.append(a[2]), QMessageBox.StandardButton.Yes)[1])
    monkeypatch.setattr(QMessageBox, "warning", lambda *a, **k: asked.append(("warning", a[2])))

    errors = []
    sys.excepthook = lambda *a: errors.append(a)
    p = subprocess.Popen(
        [sys.executable, str(ROOT / "tools" / "fake_robot.py"), "--port", str(NT_PORT), "--web-port", str(WEB_PORT)]
    )
    try:
        time.sleep(1.0)
        app = QApplication.instance() or QApplication([])
        s = Settings()
        s.save_folder = str(tmp_path / "save")
        s.nt_port = NT_PORT
        s.device("SystemCore").hosts = [HostEntry("127.0.0.1")]
        s.device("SystemCore").auto = False
        jet = s.device("Jetson")
        jet.hosts = [HostEntry("127.0.0.1")]
        jet.web_port = WEB_PORT
        s.save()
        ctx = AppContext(s)
        w = MainWindow(ctx)
        w.show()
        cams = w.cams_tab

        def spin(sec, until=None):
            t = time.time()
            while time.time() - t < sec:
                app.processEvents()
                if until is not None and until():
                    return True
                time.sleep(0.02)
            return until() if until else True

        def cam_settings(cam):
            return ct.tuned_settings(http_get_json(jet, s, "/api/cameras")[cam]["settings"])

        start = cam_settings("BACK_RIGHT")
        assert spin(5, lambda: ctx.state.known), ctx.state
        w.show_tab(cams)
        assert spin(5, lambda: len(cams.tiles) == 4), list(cams.tiles)
        # layout: tiles fill the height, the panel sits on the right
        assert cams.compare.isVisible()

        # ---- tune two cameras at once
        cams.start_tuning(["BACK_RIGHT", "LEFT"])
        assert spin(5, lambda: bool(cams.runs)), cams.tune_status.text()
        assert set(cams.pending.cameras("Jetson")) == {"BACK_RIGHT", "LEFT"}  # "before" saved first
        assert spin(60, lambda: not cams.runs), cams.tune_status.text()
        assert not errors, errors
        rev = cams.review["BACK_RIGHT"]
        assert rev["after_m"].tags > rev["before_m"].tags + 1.0, (rev["before_m"], rev["after_m"])
        tuned = cam_settings("BACK_RIGHT")
        # the fake tag counts are noisy (and the SSH ranges are estimated here), so check direction:
        # exposure (the big one) lands near the best, the others don't move away from it
        assert abs(tuned["exposure_time_absolute"] - FAKE_BEST["exposure_time_absolute"]) <= 25, tuned
        for k in ("gamma", "contrast"):
            assert abs(tuned[k] - FAKE_BEST[k]) <= abs(start[k] - FAKE_BEST[k]), (k, start, tuned)
        # before picture for "Show before"
        cams._select("BACK_RIGHT")
        assert cams.tiles["BACK_RIGHT"].before_image is not None
        cams.b_before.setChecked(True)
        assert cams.tiles["BACK_RIGHT"].show_before
        assert "Keep or Undo" in cams.tune_status.text()

        # ---- Keep one, Undo the other
        cams.keep(["BACK_RIGHT"])
        assert "BACK_RIGHT" not in cams.pending.cameras("Jetson")
        assert cam_settings("BACK_RIGHT") == tuned
        left_start = start  # all fake cameras start the same
        cams.undo(["LEFT"])
        assert spin(5, lambda: not cams.pending.cameras("Jetson"))
        assert cam_settings("LEFT") == left_start

        # ---- crash recovery: a pending tuning from an "earlier session" is offered back
        cams.pending.add("Jetson", "FRONT", left_start)
        d = cams.pending.load()  # it's from an earlier session: saved before this one started
        d["Jetson"]["FRONT"]["time"] = cams._session_start - 60
        cams.pending._save(d)
        from hotwire.streams import http_post_json

        http_post_json(jet, s, "/api/cameras/FRONT/settings", FAKE_BEST)  # what the crashed run left behind
        cams._asked_recover = False
        assert spin(5, lambda: not cams.pending.cameras("Jetson")), cams.pending.cameras("Jetson")
        assert any("wasn't" in str(q) or "closed before" in str(q) for q in asked), asked
        assert cam_settings("FRONT") == left_start

        # ---- a backup of every camera was saved before the first change
        backups = sorted((tmp_path / "save" / "Jetson" / "camera_settings").glob("*_before-tune.json"))
        assert backups, "no backup file before tuning"
        import json as _json

        first_backup = _json.loads(backups[0].read_text())
        assert set(first_backup["cameras"]) == {"LEFT", "FRONT", "BACK_LEFT", "BACK_RIGHT"}
        assert ct.tuned_settings(first_backup["cameras"]["BACK_RIGHT"]) == start

        # ---- "Tune this camera" with one camera shown alone stays on that camera
        cams._set_solo("FRONT")
        cams._select("FRONT")
        cams.start_tuning(["FRONT"])
        assert spin(5, lambda: bool(cams.runs))
        assert cams.solo == "FRONT"
        assert spin(60, lambda: not cams.runs), cams.tune_status.text()
        assert cams.solo == "FRONT"
        cams.undo(["FRONT"])
        assert spin(5, lambda: "FRONT" not in cams.pending.cameras("Jetson"))
        cams._set_solo(None)

        # ---- "Tune all, same settings": one set of settings on every camera
        cams.start_tuning(sorted(cams.tiles), same=True)
        assert spin(5, lambda: bool(cams.runs))
        assert len(cams._unique_runs()) == 1 and cams._unique_runs()[0].group
        assert spin(90, lambda: not cams.runs), cams.tune_status.text()
        assert not errors, errors
        now = {c: cam_settings(c) for c in ("LEFT", "FRONT", "BACK_LEFT", "BACK_RIGHT")}
        assert len({tuple(sorted(v.items())) for v in now.values()}) == 1, now  # all the same
        assert set(cams.pending.cameras("Jetson")) == {"LEFT", "FRONT", "BACK_LEFT", "BACK_RIGHT"}
        cams.keep(cams._changed_cams())
        assert not cams.pending.cameras("Jetson")

        # ---- Restore from file: put the first backup back on every camera
        from PySide6.QtWidgets import QDialog, QFileDialog

        monkeypatch.setattr(QFileDialog, "getOpenFileName", lambda *a, **k: (str(backups[0]), ""))
        monkeypatch.setattr(QDialog, "exec", lambda self: 1)
        cams.restore_from_file()
        want = {c: ct.tuned_settings(first_backup["cameras"][c]) for c in first_backup["cameras"]}
        assert spin(15, lambda: all(cam_settings(c) == v for c, v in want.items())), {c: cam_settings(c) for c in want}
        assert list((tmp_path / "save" / "Jetson" / "camera_settings").glob("*_before-restore.json"))

        # ---- quitting puts back settings that weren't kept
        cams._select("BACK_LEFT")
        cams._asked_recover = False  # Apply must not trigger "tuning wasn't finished" (0.5.3 bug)
        n_asked = len(asked)
        cams.spins["exposure_time_absolute"].setValue(40)
        cams.spins["gamma"].setValue(200)
        cams.apply_settings()
        assert spin(5, lambda: cams.review.get("BACK_LEFT", {}).get("after"))  # Apply finished
        assert "BACK_LEFT" in cams.pending.cameras("Jetson")
        assert cam_settings("BACK_LEFT")["exposure_time_absolute"] == 40.0
        spin(2.5)  # a few crash-recovery checks (one per second)
        assert len(asked) == n_asked, asked[n_asked:]
        w.close()
        assert cam_settings("BACK_LEFT") == left_start
        assert not cams.pending.cameras("Jetson")
        assert not errors, errors
    finally:
        p.kill()


SPOT_NT_PORT, SPOT_WEB_PORT = 15852, 15853


def test_tune_across_spots_end_to_end(tmp_path, monkeypatch):
    """Measure 2 spots (one interrupted and measured again), choose, report + field profile, Keep."""
    monkeypatch.setenv("HOTWIRE_HOME", tempfile.mkdtemp(prefix="hotwire_camspots_"))
    from PySide6.QtWidgets import QApplication, QMessageBox

    from hotwire import camtune as ct
    from hotwire.app import MainWindow
    from hotwire.settings import HostEntry, Settings
    from hotwire.streams import http_get_json
    from hotwire.ui.context import AppContext

    monkeypatch.setattr(ct, "SETTLE_S", 0.1)
    monkeypatch.setattr(ct, "MEASURE_S", 0.45)
    asked = []
    monkeypatch.setattr(QMessageBox, "question", lambda *a, **k: (asked.append(a[2]), QMessageBox.StandardButton.Yes)[1])
    monkeypatch.setattr(QMessageBox, "warning", lambda *a, **k: asked.append(("warning", a[2])))
    errors = []
    sys.excepthook = lambda *a: errors.append(a)
    p = subprocess.Popen(
        [sys.executable, str(ROOT / "tools" / "fake_robot.py"), "--port", str(SPOT_NT_PORT), "--web-port", str(SPOT_WEB_PORT)]
    )
    try:
        time.sleep(1.0)
        app = QApplication.instance() or QApplication([])
        s = Settings()
        s.save_folder = str(tmp_path / "save")
        s.nt_port = SPOT_NT_PORT
        s.device("SystemCore").hosts = [HostEntry("127.0.0.1")]
        s.device("SystemCore").auto = False
        jet = s.device("Jetson")
        jet.hosts = [HostEntry("127.0.0.1")]
        jet.web_port = SPOT_WEB_PORT
        s.save()
        ctx = AppContext(s)
        w = MainWindow(ctx)
        w.show()
        cams = w.cams_tab

        def spin(sec, until=None):
            t = time.time()
            while time.time() - t < sec:
                app.processEvents()
                if until is not None and until():
                    return True
                time.sleep(0.02)
            return until() if until else True

        def cam_settings(cam):
            return ct.tuned_settings(http_get_json(jet, s, "/api/cameras")[cam]["settings"])

        start = {c: cam_settings(c) for c in ("LEFT", "FRONT")}
        assert spin(5, lambda: ctx.state.known), ctx.state
        w.show_tab(cams)
        assert spin(5, lambda: len(cams.tiles) == 4), list(cams.tiles)
        # two cameras keep the test short (the others aren't in the tab's camera list then)
        for c in ("BACK_LEFT", "BACK_RIGHT"):
            cams.tiles.pop(c).stop()
        cams.spot_count.setValue(2)

        # ---- spot 1
        cams.measure_spot()
        assert spin(5, lambda: bool(cams.runs)), cams.spot_status.text()
        sess = cams.spot_session
        assert sess is not None and set(sess.cams) == {"LEFT", "FRONT"}
        assert set(cams.pending.cameras("Jetson")) == {"LEFT", "FRONT"}  # "before" saved first
        assert spin(60, lambda: not cams.runs), cams.spot_status.text()
        assert not errors, errors
        assert 1 in sess.spots
        assert not cams.pending.cameras("Jetson")  # back on their own settings between spots
        assert {c: cam_settings(c) for c in start} == start
        seen = [t.measure for t in sess.spots[1].trials["LEFT"] if t and t.measure.tags > 1]
        assert seen, "no try saw tags"
        m0 = seen[0]
        assert m0.pos_jitter is not None and m0.margin is not None and m0.reproj is not None, m0
        assert abs(m0.pose[0] - 4.2) < 0.1, m0.pose  # fake robot stands at x 4.2 m
        assert cams.spot_report is not None and cams.spot_report.exists()
        assert "Measure spot 2 of 2" == cams.b_spot.text()

        # ---- spot 2, interrupted: the old settings go back, spot 1 is kept
        cams.measure_spot()
        assert spin(5, lambda: bool(cams.runs))
        assert spin(10, lambda: cams.runs and next(iter(cams.runs.values())).tune.done_trials >= 3)
        cams.abort_tuning("Stopped")
        assert spin(5, lambda: not cams.pending.cameras("Jetson"))
        assert {c: cam_settings(c) for c in start} == start
        assert list(sess.spots) == [1] and cams.spot_session is sess

        # ---- spot 2 again, then choose
        cams.measure_spot()
        assert spin(5, lambda: bool(cams.runs))
        assert spin(60, lambda: not cams.runs), cams.spot_status.text()
        assert sess.complete
        cams.choose_spots()
        assert spin(10, lambda: cams.spot_session is None)
        assert not errors, errors
        changed = cams._changed_cams()
        assert changed, "the fake cameras start far off; spots should change them"
        for c in changed:
            assert cam_settings(c) == cams.review[c]["after"] != start[c]
        folder = cams.spot_report.parent
        text = cams.spot_report.read_text(encoding="utf-8")
        assert "Spot 2" in text and "LEFT" in text and "FRONT" in text and "(so far)" not in text
        assert (folder / "report.csv").exists() and (folder / "field_profile.json").exists()
        prof = list((tmp_path / "save" / "Jetson" / "camera_settings").glob("*_field.json"))
        assert prof, "no field profile"
        assert list((tmp_path / "save" / "Jetson" / "camera_settings").glob("*_before-spots.json"))
        cams.keep(changed)
        assert not cams.pending.cameras("Jetson")
        w.close()
        assert not errors, errors
    finally:
        p.kill()
