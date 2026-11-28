"""Pit Test tab: pick the checks file on the tab, "wrong checks file?" hint. Battery color defaults."""

from __future__ import annotations

import json
import os
import shutil
import time
from pathlib import Path

os.environ["QT_QPA_PLATFORM"] = "offscreen"
ROOT = Path(__file__).parents[1]


def test_pick_checks_file_on_the_tab_and_wrong_file_hint(tmp_path, monkeypatch):
    monkeypatch.setenv("HOTWIRE_HOME", str(tmp_path / "home"))
    from PySide6.QtWidgets import QApplication

    from hotwire.settings import HostEntry, Settings
    from hotwire.ui.context import AppContext
    from hotwire.ui.pit_tab import PitTab, config_description

    app = QApplication.instance() or QApplication([])
    f2026 = tmp_path / "pit_checks.yaml"
    f2027 = tmp_path / "pit_checks_2027.yaml"
    shutil.copy(ROOT / "examples" / "pit_checks.yaml", f2026)
    shutil.copy(ROOT / "examples" / "pit_checks_2027.yaml", f2027)
    s = Settings()
    s.save_folder = str(tmp_path / "save")
    s.nt_port = 15898  # nothing listens there: no robot
    s.system_server = False
    s.device("SystemCore").hosts = [HostEntry("127.0.0.1")]
    s.pit_config = str(f2026)
    s.save()
    ctx = AppContext(s)
    try:
        tab = PitTab(ctx)
        assert tab.cfg_combo.itemData(0) == str(f2026)
        assert "2026" in config_description(f2026) and "2027" in config_description(f2027)

        # pick the 2027 file right on the tab: used now, saved, and the old one stays in the list
        tab.use_config(f2027)
        assert ctx.settings.pit_config == str(f2027)
        assert Settings.load().pit_config == str(f2027)
        assert [tab.cfg_combo.itemData(i) for i in range(tab.cfg_combo.count())] == [str(f2027), str(f2026)]
        assert "2027" in tab.cfg_label.text() and len(tab.cfg.checks) == 6
        tab._cfg_picked(1)  # and back to the 2026 file from the list
        assert ctx.settings.pit_config == str(f2026)

        # a recording with none of this file's signals: "wrong checks file?"
        tab.rec = {"/HOT/Pit/Intake/PivotPosition": [(0.0, 0.6), (1.0, 0.07)], "/HOT/Pit/Step": [(0.0, "1/6 Intake stow")]}
        tab.run_analysis(final=True)
        assert not tab.hint.isHidden() and "Wrong checks file" in tab.hint.text(), tab.hint.text()
        tab.use_config(f2027)  # the right file: the hint goes away
        assert tab.hint.isHidden()
        app.processEvents()
    finally:
        ctx.stop_nt()
        time.sleep(0.1)


def test_battery_colors_moved_to_the_new_defaults(tmp_path, monkeypatch):
    monkeypatch.setenv("HOTWIRE_HOME", str(tmp_path))
    from hotwire.settings import Settings

    assert (Settings().battery_warn_v, Settings().battery_low_v) == (11.5, 11.0)
    # a settings file saved by an older HOTWire still has 12.3 / 12.0: moved to the new defaults
    Settings.path().write_text(json.dumps({"battery_warn_v": 12.3, "battery_low_v": 12.0}))
    s = Settings.load()
    assert (s.battery_warn_v, s.battery_low_v) == (11.5, 11.0)
    # values someone chose on purpose stay
    Settings.path().write_text(json.dumps({"battery_warn_v": 12.1, "battery_low_v": 11.8}))
    s = Settings.load()
    assert (s.battery_warn_v, s.battery_low_v) == (12.1, 11.8)
