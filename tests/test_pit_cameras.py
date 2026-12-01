"""Pit test camera checks: config, analysis, and a live run against the fake robot + fake HOTVision."""

from __future__ import annotations

import os
import shutil
import subprocess
import sys
import time
from pathlib import Path

from hotwire.pitcheck import cameras as cc
from hotwire.pitcheck import config as pc

ROOT = Path(__file__).parents[1]
NT_PORT, WEB_PORT = 15860, 15861


def test_config_section():
    assert pc.load_text("signals: {}").cameras == cc.CameraCheckCfg()  # on by default
    assert not pc.load_text("signals: {}\ncameras: false").cameras.enabled
    cfg = pc.load_text("signals: {}\ncameras: {expect: [FRONT, LEFT], min_fps: 50, stream: false}")
    assert cfg.cameras.expect == ["FRONT", "LEFT"] and cfg.cameras.min_fps == 50 and not cfg.cameras.stream
    assert not cfg.errors
    bad = pc.load_text("signals: {}\ncameras: {expect: FRONT, min_fps: fast, colour: red}")
    assert len(bad.errors) == 3, bad.errors


def test_cameras_from_topics():
    names = [
        "/HOTVision/FRONT/connected", "/HOTVision/FRONT/capture_fps", "/HOTVision/FRONT/apriltag/fps",
        "/HOTVision/FRONT/status/fps", "/HOTVision/FRONT/objects/fps",
        "/HOTVision/BACK/apriltag/num_tags",  # merged entry: no 'connected', no camera
        "/HOTVision/heartbeat/seq", "/HOTVision/events/usb_disconnects", "/HOT/Drive/x",
    ]
    assert cc.cameras_in_topics(names) == {"FRONT": ["apriltag", "objects"]}
    assert cc.stream_pipeline(["objects", "apriltag"]) == "apriltag"
    assert cc.stream_pipeline([]) is None


def _rec():
    r = {}

    def ser(topic, pts):
        r[f"/HOTVision/{topic}"] = pts

    ser("FRONT/connected", [(10.0, 1.0)])
    ser("FRONT/capture_fps", [(10.0, 119.0), (11.0, 120.0), (12.0, 118.5)])
    ser("FRONT/status/restarts", [(10.0, 2.0), (14.0, 2.0)])
    ser("FRONT/status/frame_age_s", [(10.0, 0.01), (12.0, 0.02)])
    ser("LEFT/connected", [(10.0, 1.0), (12.5, 0.0), (13.0, 1.0)])  # dropped out for a moment
    ser("LEFT/capture_fps", [(10.0, 100.0), (12.5, 0.0), (13.0, 99.0)])
    ser("LEFT/status/restarts", [(10.0, 0.0), (13.0, 1.0)])
    ser("heartbeat/seq", [(10.0, 100.0), (14.0, 116.0)])
    ser("heartbeat/throttled", [(10.0, 0.0)])
    ser("events/usb_disconnects", [(10.0, 3.0), (12.5, 4.0)])
    ser("events/last_event", [(10.0, "old event"), (12.5, "LEFT: USB device gone")])
    return r


def test_analysis():
    cfg = cc.CameraCheckCfg(expect=["BACK_LEFT"])
    streams = {
        "FRONT": cc.StreamResult("apriltag", frames=110, fps=27.5, brightness=90, seconds=4, done=True),
        "LEFT": cc.StreamResult("apriltag", frames=0, error="timed out", seconds=4, done=True),
    }
    res = cc.analyze_cameras(cfg, _rec(), ["BACK_LEFT", "FRONT", "LEFT"], streams, 10.0, 14.0, final=True)
    by = {r.check.name: r for r in res}
    assert list(by) == ["Camera BACK_LEFT", "Camera FRONT", "Camera LEFT", cc.JETSON_NAME]
    assert by["Camera FRONT"].status == "pass", by["Camera FRONT"].metrics
    assert by["Camera BACK_LEFT"].status == "fail" and "not found" in by["Camera BACK_LEFT"].note
    left = {m.kind: m for m in by["Camera LEFT"].metrics}
    assert by["Camera LEFT"].status == "fail" and by["Camera LEFT"].note == "camera disconnected"
    assert left["connected"].detail == "disconnected at 2.5 s"
    assert left["capture fps"].status == "fail" and left["restarts"].value == 1
    assert left["stream fps"].status == "fail" and "timed out" in left["stream fps"].detail
    jet = {m.kind: m for m in by[cc.JETSON_NAME].metrics}
    assert jet["heartbeat"].status == "pass" and jet["USB disconnects"].status == "fail"
    assert jet["events"].value == 1 and "USB device gone" in jet["events"].detail  # the old event isn't counted

    # live: not done yet = running, a failure shows right away
    live = cc.analyze_cameras(cfg, _rec(), ["FRONT"], {"FRONT": cc.StreamResult("apriltag")}, 10.0, 14.0, final=False)
    assert live[0].status == "running" and live[0].metrics[-1].status == "pending"
    assert cc.analyze_cameras(cfg, {}, None, None, 0, 1, final=False)[0].status == "running"  # still looking
    assert cc.analyze_cameras(cfg, {}, None, None, 0, 1, final=True)[0].status == "warn"  # stopped too soon
    none = cc.analyze_cameras(cc.CameraCheckCfg(), {}, [], {}, 0, 5, final=True)
    assert none[0].status == "fail" and "HOTVision" in none[0].note
    assert cc.analyze_cameras(cc.CameraCheckCfg(enabled=False), _rec(), ["FRONT"], None, 10, 14, True) == []


def test_pit_test_checks_the_cameras_live(tmp_path, monkeypatch):
    """Record a pit test against the fake robot: cameras found, health recorded, streams watched
    and closed, results in the tree and the saved report."""
    os.environ["QT_QPA_PLATFORM"] = "offscreen"
    monkeypatch.setenv("HOTWIRE_HOME", str(tmp_path / "home"))
    monkeypatch.setattr(cc, "STREAM_S", 2.0)
    from PySide6.QtWidgets import QApplication

    from hotwire.settings import HostEntry, Settings
    from hotwire.ui.context import AppContext
    from hotwire.ui.pit_tab import PitTab

    p = subprocess.Popen(
        [sys.executable, str(ROOT / "tools" / "fake_robot.py"), "--port", str(NT_PORT), "--web-port", str(WEB_PORT)],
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
        s.system_server = False
        s.device("SystemCore").hosts = [HostEntry("127.0.0.1")]
        s.device("SystemCore").auto = False
        jet = s.device("Jetson")
        jet.hosts = [HostEntry("127.0.0.1")]
        jet.web_port = WEB_PORT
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
            tab = PitTab(ctx)
            assert spin(5, lambda: ctx.nt.connected and ctx.state.known)
            tab.start_recording()
            assert tab.recorder is not None
            assert spin(4, lambda: tab.cam_list is not None), "cameras never looked up"
            assert tab.cam_list == ["BACK_LEFT", "BACK_RIGHT", "FRONT", "LEFT"]
            assert set(tab._cam_readers) == set(tab.cam_list)  # one stream per camera
            names = [r.check.name for r in tab.results]
            assert "Camera FRONT" in names or spin(1, lambda: "Camera FRONT" in [r.check.name for r in tab.results])
            assert spin(5, lambda: not tab._cam_readers), "streams not closed after STREAM_S"
            assert all(r.done and r.frames > 0 for r in tab.cam_streams.values()), tab.cam_streams
            spin(0.6, lambda: False)  # a couple of heartbeats
            tab.stop_recording()
            cams = {r.check.name: r for r in tab.results if r.check.name.startswith("Camera ")}
            assert set(cams) == {f"Camera {c}" for c in tab.cam_list}
            for name, r in cams.items():
                kinds = {m.kind: m.status for m in r.metrics}
                assert kinds["connected"] == "pass" and kinds["capture fps"] == "pass", (name, r.metrics)
                assert kinds["stream fps"] in ("pass", "warn"), (name, r.metrics)
            jetson = next(r for r in tab.results if r.check.name == cc.JETSON_NAME)
            assert {m.kind: m.status for m in jetson.metrics}["heartbeat"] == "pass", jetson.metrics
            # everything the camera check opened is closed
            assert tab._cam_rec is None and tab._cam_disc_uid is None and not tab._cam_readers
            run = sorted((tmp_path / "save" / "PitTests").iterdir())[-1]
            assert "Camera FRONT" in (run / "report.txt").read_text(encoding="utf-8")
            assert "/HOTVision/FRONT/connected" in (run / "recording.csv").read_text(encoding="utf-8")
            # the tree shows them, and re-analyzing the saved recording finds the cameras again
            assert tab.tree.topLevelItemCount() == len(tab.results)
            from hotwire.pitcheck.recorder import load_csv

            tab.rec, tab.rec_source = load_csv(run / "recording.csv"), str(run / "recording.csv")
            tab.run_analysis(final=True)
            again = [r.check.name for r in tab.results if r.check.name.startswith("Camera ")]
            assert sorted(again) == sorted(cams)
            tab.shutdown()
        finally:
            ctx.stop_nt()
    finally:
        p.terminate()
        p.wait(5)
