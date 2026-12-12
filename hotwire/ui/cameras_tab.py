"""Cameras tab: live HOTVision streams, camera status, and image tuning.

Left: one tile per camera, sized so all of them fill the tab's height (2 columns
for up to 4 cameras, 3 for 5-6). Right: the selected camera's settings
(exposure, gain, gamma, contrast, brightness), Tune / Keep / Undo, and a before/now
comparison.

Streams only run while: the tab is visible, the window isn't minimized,
"Streams on" is ticked and the gate allows it. Anything else stops them,
and HOTVision stops encoding as soon as the connection closes.

Tuning (hotwire/camtune.py) runs from the laptop through HOTVision's API and
only with the robot disabled and no FMS. HOTVision saves every settings change,
so the settings from before are kept in a "pending" file on the laptop until
Keep or Undo; quitting puts them back, and after a crash HOTWire offers to.
"""

from __future__ import annotations

import json
import math
import time
from dataclasses import dataclass, field
from datetime import datetime
from pathlib import Path

from PySide6.QtCore import Qt, QTimer, QUrl, Signal
from PySide6.QtGui import QColor, QDesktopServices, QImage, QPixmap
from PySide6.QtWidgets import (
    QAbstractItemView,
    QCheckBox,
    QComboBox,
    QDialog,
    QDialogButtonBox,
    QFileDialog,
    QFormLayout,
    QFrame,
    QGridLayout,
    QGroupBox,
    QHBoxLayout,
    QHeaderView,
    QLabel,
    QMessageBox,
    QPushButton,
    QScrollArea,
    QSizePolicy,
    QSlider,
    QSpinBox,
    QTableWidget,
    QTableWidgetItem,
    QVBoxLayout,
    QWidget,
)

from hotwire import camspots as cs
from hotwire import camtune as ct
from hotwire import folders, jetson, sshconn
from hotwire.settings import data_dir
from hotwire.streams import StreamReader, StreamStats, http_get_json, http_post_json
from hotwire.ui.common import Job, STATUS_COLORS

NT_ROOT = "/HOTVision"
# Subtables under a camera that aren't pipelines (no stream): camera health from the heartbeat
NOT_PIPELINES = {"status"}
# apriltag topics taken from every NT update while measuring (HOTVision publishes the last two since 0.7)
POSE_KEYS = ("robot_pose2d", "decision_margin_mean", "reproj_error_px")
PENDING_FILE = "camera_tune_pending.json"
PANEL_W = 400
TILE_TEXT_H = 118  # title row + 3 text lines + margins under/over the picture


def _settings_url(cam: str) -> str:
    return f"/api/cameras/{cam}/settings"


# ====================================================================== tile
class Tile(QFrame):
    clicked = Signal(str)
    double_clicked = Signal(str)
    aspect_changed = Signal()

    def __init__(self, cam: str):
        super().__init__()
        self.cam = cam
        self.setObjectName("camtile")
        self.setFrameShape(QFrame.Shape.StyledPanel)
        self.title = QLabel(f"<b>{cam}</b>")
        self.pipe = QComboBox()
        self.img = QLabel("stream off")
        self.img.setAlignment(Qt.AlignmentFlag.AlignCenter)
        self.img.setMinimumSize(160, 100)
        self.img.setStyleSheet("background:#111; color:#888;")
        self.aspect = 800 / 1280  # height / width, updated from the first frame
        self.nt_line = QLabel()
        self.stream_line = QLabel()
        self.flags = QLabel()
        for lab in (self.nt_line, self.stream_line, self.flags):
            # long text must not widen the tile (the full text is in the tooltip)
            lab.setSizePolicy(QSizePolicy.Policy.Ignored, QSizePolicy.Policy.Preferred)
        head = QHBoxLayout()
        head.addWidget(self.title)
        head.addStretch(1)
        head.addWidget(self.pipe)
        lay = QVBoxLayout(self)
        lay.addLayout(head)
        lay.addWidget(self.img, 0, Qt.AlignmentFlag.AlignHCenter)
        lay.addWidget(self.nt_line)
        lay.addWidget(self.stream_line)
        lay.addWidget(self.flags)
        self.reader: StreamReader | None = None
        self.nt_problems: list[str] = []
        self.stream_problems: list[str] = []
        self.last_image: QImage | None = None
        self.before_image: QImage | None = None
        self.show_before = False
        self.set_selected(False)

    def mousePressEvent(self, e):
        self.clicked.emit(self.cam)

    def mouseDoubleClickEvent(self, e):
        self.double_clicked.emit(self.cam)

    def set_selected(self, on: bool) -> None:
        color = "#3a6ea5" if on else "transparent"
        self.setStyleSheet(f"QFrame#camtile {{ border: 2px solid {color}; border-radius: 4px; }}")

    def fit(self, pic_w: float, pic_h: float) -> None:
        self.img.setFixedSize(max(160, int(pic_w)), max(100, int(pic_h)))
        self._redraw()

    def show_frame(self, img: QImage):
        self.last_image = img
        if img.width() > 0:
            aspect = img.height() / img.width()
            if abs(aspect - self.aspect) > 0.01:
                self.aspect = aspect
                self.aspect_changed.emit()  # the tab re-fits every tile
        if not self.show_before:
            self._draw(img)
        if self.reader is not None:
            self.reader.frame_shown()  # the reader may send the next frame (at most one waits)

    def set_show_before(self, on: bool) -> None:
        self.show_before = on and self.before_image is not None
        self._redraw()

    def _redraw(self):
        if self.show_before:
            self._draw(self.before_image)
        elif self.reader is not None:
            self._draw(self.last_image)

    def _draw(self, img: QImage | None):
        if img is None:
            return
        pm = QPixmap.fromImage(img).scaled(
            self.img.size(), Qt.AspectRatioMode.KeepAspectRatio, Qt.TransformationMode.SmoothTransformation
        )
        if self.show_before:
            from PySide6.QtGui import QColor, QPainter

            p = QPainter(pm)
            p.fillRect(0, 0, 86, 22, QColor(0, 0, 0, 170))
            p.setPen(QColor("#ffd45a"))
            p.drawText(8, 16, "BEFORE")
            p.end()
        self.img.setPixmap(pm)

    def show_stats(self, st: StreamStats, sharp_min: float):
        p = []
        if st.error:
            p.append(f"stream error: {st.error}")
        if st.stalled:
            p.append("STALLED (no frames)")
        if st.frozen:
            p.append("FROZEN picture")
        if st.dark:
            p.append("too DARK")
        if st.washed:
            p.append("WASHED OUT")
        if sharp_min > 0 and st.sharpness < sharp_min and st.frames > 10:
            p.append("BLURRY / out of focus")
        self.stream_problems = p
        text = (
            f"stream {st.fps:4.1f} fps · brightness {st.brightness:3.0f} · contrast {st.contrast:3.0f}"
            f" · sharpness {st.sharpness:5.0f}" + (f" · reconnects {st.reconnects}" if st.reconnects else "")
        )
        self.stream_line.setText(text)
        self.stream_line.setToolTip(text)
        self._show_flags()

    def _show_flags(self):
        probs = self.nt_problems + self.stream_problems
        if probs:
            self.flags.setText("⚠ " + " · ".join(probs))
            self.flags.setStyleSheet(f"color:{STATUS_COLORS['fail']}; font-weight:600;")
        else:
            self.flags.setText("✓ OK")
            self.flags.setStyleSheet(f"color:{STATUS_COLORS['pass']}; font-weight:600;")
        self.flags.setToolTip(self.flags.text())

    def stop(self):
        if self.reader:
            self.reader.stop()
            self.reader = None
            self.img.setPixmap(QPixmap())
            self.img.setText("stream off")


# ====================================================================== tuning run state
@dataclass
class CamRun:
    """One tuning run: one camera, or several cameras that all get the SAME settings (group)."""

    cams: list[str]
    tune: ct.TuneRun
    framerates: dict[str, float | None]
    group: bool = False
    colls: dict[str, ct.Collector] = field(default_factory=dict)
    state: str = "next"  # next | applying | settle | measure
    phase: str = "trial"  # trial | orig (group: measuring each camera at its own settings first)
    t0: float = 0.0
    t_wall: float = 0.0  # time.time() when measuring started (frame times from the stream readers)
    applied: dict[str, dict] = field(default_factory=dict)  # settings HOTVision has right now, per camera
    last_seq: dict[str, int] = field(default_factory=dict)
    posts_left: int = 0
    orig: tuple[float, dict[str, ct.Measure]] | None = None  # group: (mean score, per-camera measures)
    last_ms: dict[str, ct.Measure] = field(default_factory=dict)  # per-camera measures of the last trial
    first_ms: dict[str, ct.Measure] = field(default_factory=dict)
    spot: bool = False  # tuning across spots: tune is a camspots.SpotIter, trials are {cam: settings}

    def __post_init__(self):
        for c in self.cams:
            self.colls.setdefault(c, ct.Collector())

    @property
    def name(self) -> str:
        if self.spot:
            return "Spots"
        return "All cameras (same settings)" if self.group else self.cams[0]


# ====================================================================== tab
class CamerasTab(QWidget):
    def __init__(self, ctx):
        super().__init__()
        self.ctx = ctx
        self.tiles: dict[str, Tile] = {}
        self.solo: str | None = None
        self.selected: str | None = None
        self._nt_uid = None
        self._fast_uid = None
        self.config_fps: dict[str, float] = {}
        self._confirmed_unknown = False
        # tuning
        self.pending = ct.PendingStore(data_dir() / PENDING_FILE)
        self.runs: dict[str, CamRun] = {}
        self.review: dict[str, dict] = {}  # cam -> before/after for the compare table
        self.owned: set[str] = set()  # cams changed by this HOTWire session (not to ask about)
        self.ranges: dict[str, dict] = {}
        self._asked_recover = False
        self._session_start = time.time()
        self._tune_dev = None
        self.spot_session: cs.SpotSession | None = None  # tuning across spots (between spots: paused)
        self.spot_report: Path | None = None
        ctx.tick.connect(self._nt_sync)  # drop the subscription while the FMS is attached
        ctx.tick.connect(self._recovery_check)

        # --- top bar
        top = QHBoxLayout()
        self.cb_streams = QCheckBox("Streams on")
        self.cb_streams.toggled.connect(self._streams_toggled)
        top.addWidget(self.cb_streams)
        self.dev_combo = QComboBox()
        top.addWidget(QLabel("Jetson:"))
        top.addWidget(self.dev_combo)
        b_cfg = QPushButton("Read camera config")
        b_cfg.setToolTip("Reads the configured fps for each camera from the Jetson (SSH)")
        b_cfg.clicked.connect(self.read_config)
        top.addWidget(b_cfg)
        self.b_all = QPushButton("Show all cameras")
        self.b_all.clicked.connect(lambda: self._set_solo(None))
        self.b_all.setVisible(False)
        top.addWidget(self.b_all)
        top.addStretch(1)
        self.info = QLabel("Click a camera to select it; double-click to stream only that one.")
        top.addWidget(self.info)

        # --- left: camera tiles
        self.grid_host = QWidget()
        self.grid = QGridLayout(self.grid_host)
        self.grid.setAlignment(Qt.AlignmentFlag.AlignTop | Qt.AlignmentFlag.AlignLeft)
        self.scroll = QScrollArea()
        self.scroll.setWidgetResizable(True)
        self.scroll.setWidget(self.grid_host)

        # --- right: settings + tuning panel (scrolls by itself, so it never makes the tab
        # taller than the window: the camera tiles always fill exactly the visible height)
        panel_scroll = QScrollArea()
        panel_scroll.setWidgetResizable(True)
        panel_scroll.setFrameShape(QFrame.Shape.NoFrame)
        panel_scroll.setHorizontalScrollBarPolicy(Qt.ScrollBarPolicy.ScrollBarAlwaysOff)
        panel_scroll.setWidget(self._build_panel())
        panel_scroll.setFixedWidth(PANEL_W + 18)
        panel_scroll.setMinimumHeight(120)

        body = QHBoxLayout()
        body.addWidget(self.scroll, 1)
        body.addWidget(panel_scroll, 0)
        lay = QVBoxLayout(self)
        lay.addLayout(top)
        lay.addLayout(body, 1)

        self.timer = QTimer(self)
        self.timer.timeout.connect(self._tick)
        self.timer.start(1000)
        self.tune_timer = QTimer(self)
        self.tune_timer.setInterval(100)
        self.tune_timer.timeout.connect(self._tune_tick)
        ctx.settings_changed.connect(self._load_devices)
        self._load_devices()

    # ------------------------------------------------------------ panel
    def _build_panel(self) -> QWidget:
        w = QWidget()
        w.setFixedWidth(PANEL_W)
        v = QVBoxLayout(w)
        v.setContentsMargins(4, 0, 0, 0)

        row = QHBoxLayout()
        row.addWidget(QLabel("Camera:"))
        self.sel_combo = QComboBox()
        self.sel_combo.currentTextChanged.connect(lambda c: self._select(c) if c else None)
        row.addWidget(self.sel_combo, 1)
        v.addLayout(row)

        g = QGroupBox("Settings")
        f = QFormLayout(g)
        # a slider plus a small number box (no up/down arrows) per setting; they follow each other.
        # Nothing is sent to the camera until Apply.
        self.spins: dict[str, QSpinBox] = {}
        self.sliders: dict[str, QSlider] = {}
        for k in ct.TUNE_KEYS:
            sl = QSlider(Qt.Orientation.Horizontal)
            sb = QSpinBox()
            sb.setButtonSymbols(QSpinBox.ButtonSymbols.NoButtons)
            sb.setAlignment(Qt.AlignmentFlag.AlignRight)
            sb.setFixedWidth(64)
            sb.setKeyboardTracking(False)
            for w_ in (sl, sb):
                w_.setRange(-100000, 100000)
            sl.valueChanged.connect(sb.setValue)
            sb.valueChanged.connect(sl.setValue)
            self.spins[k], self.sliders[k] = sb, sl
            row_ = QHBoxLayout()
            row_.addWidget(sl, 1)
            row_.addWidget(sb)
            f.addRow(ct.LABELS[k] + ":", row_)
        br = QHBoxLayout()
        self.b_read = QPushButton("Read from camera")
        self.b_read.clicked.connect(self.read_settings)
        self.b_apply = QPushButton("Apply")
        self.b_apply.setToolTip("Send these settings to the camera (Keep or Undo afterwards)")
        self.b_apply.clicked.connect(self.apply_settings)
        br.addWidget(self.b_read)
        br.addWidget(self.b_apply)
        f.addRow(br)
        v.addWidget(g)

        t = QGroupBox("Tuning")
        tv = QVBoxLayout(t)
        hint = QLabel(
            "Park the robot so each camera sees 2+ tags, robot disabled. Tries exposure, gain, gamma, "
            "contrast and brightness (about 25 s, all cameras at once) and keeps the best."
        )
        hint.setWordWrap(True)
        hint.setStyleSheet("color:#666;")
        tv.addWidget(hint)
        tb = QHBoxLayout()
        self.b_tune = QPushButton("Tune this camera")
        self.b_tune.clicked.connect(lambda: self.start_tuning([self.selected] if self.selected else []))
        self.b_tune_all = QPushButton("Tune all")
        self.b_tune_all.clicked.connect(lambda: self.start_tuning(sorted(self.tiles)))
        self.b_stop = QPushButton("Stop")
        self.b_stop.clicked.connect(lambda: self.abort_tuning("Stopped"))
        for b in (self.b_tune, self.b_tune_all, self.b_stop):
            tb.addWidget(b)
        tv.addLayout(tb)
        tb2 = QHBoxLayout()
        self.b_tune_same = QPushButton("Tune all, same settings")
        self.b_tune_same.setToolTip(
            "One set of settings for every camera (for cameras of the same model): each try is sent to all "
            "cameras and scored on all of them. Kept only if it beats each camera's own settings."
        )
        self.b_tune_same.clicked.connect(lambda: self.start_tuning(sorted(self.tiles), same=True))
        self.b_restore = QPushButton("Restore from file…")
        self.b_restore.setToolTip(
            "Send a saved set of camera settings back. HOTWire saves every camera's settings to "
            "<save folder>/<Jetson>/camera_settings/ (or <event folder>/camera_settings/) before it changes anything."
        )
        self.b_restore.clicked.connect(self.restore_from_file)
        tb2.addWidget(self.b_tune_same)
        tb2.addWidget(self.b_restore)
        tv.addLayout(tb2)
        self.tune_status = QLabel("")
        self.tune_status.setWordWrap(True)
        tv.addWidget(self.tune_status)

        self.compare = QTableWidget(0, 2)
        self.compare.setHorizontalHeaderLabels(["Before", "Now"])
        self.compare.horizontalHeader().setSectionResizeMode(QHeaderView.ResizeMode.Stretch)
        self.compare.setEditTriggers(QAbstractItemView.EditTrigger.NoEditTriggers)
        self.compare.setSelectionMode(QAbstractItemView.SelectionMode.NoSelection)
        self.compare.verticalHeader().setDefaultSectionSize(20)
        self.compare.verticalHeader().setSectionResizeMode(QHeaderView.ResizeMode.Fixed)
        # no scrollbars of its own: the table is sized to show every row (_fit_compare)
        self.compare.setVerticalScrollBarPolicy(Qt.ScrollBarPolicy.ScrollBarAlwaysOff)
        self.compare.setHorizontalScrollBarPolicy(Qt.ScrollBarPolicy.ScrollBarAlwaysOff)
        tv.addWidget(self.compare, 1)

        kb = QHBoxLayout()
        self.b_before = QPushButton("Show before")
        self.b_before.setCheckable(True)
        self.b_before.setToolTip("Show the picture from before tuning in the camera's tile")
        self.b_before.toggled.connect(self._show_before_toggled)
        self.b_keep = QPushButton("Keep")
        self.b_keep.clicked.connect(lambda: self.keep([self.selected]) if self.selected else None)
        self.b_undo = QPushButton("Undo")
        self.b_undo.clicked.connect(lambda: self.undo([self.selected]) if self.selected else None)
        for b in (self.b_before, self.b_keep, self.b_undo):
            kb.addWidget(b)
        tv.addLayout(kb)
        ab = QHBoxLayout()
        self.b_keep_all = QPushButton("Keep all")
        self.b_keep_all.clicked.connect(lambda: self.keep(self._changed_cams()))
        self.b_undo_all = QPushButton("Undo all")
        self.b_undo_all.clicked.connect(lambda: self.undo(self._changed_cams()))
        ab.addWidget(self.b_keep_all)
        ab.addWidget(self.b_undo_all)
        tv.addLayout(ab)
        v.addWidget(t, 1)
        v.addWidget(self._build_spots_box())
        self._refresh_panel()
        return w

    def _build_spots_box(self) -> QGroupBox:
        g = QGroupBox("Tune across spots (field)")
        gv = QVBoxLayout(g)
        hint = QLabel(
            "Drive the robot to a spot, robot disabled and standing still, and press Measure. Every camera tries the "
            "same list of settings at every spot (about 25 s per spot). After the last spot, Choose settings picks, "
            "per camera, the settings whose worst spot is best. A report shows every try at every spot."
        )
        hint.setWordWrap(True)
        hint.setStyleSheet("color:#666;")
        gv.addWidget(hint)
        r1 = QHBoxLayout()
        r1.addWidget(QLabel("Spots:"))
        self.spot_count = QSpinBox()
        self.spot_count.setRange(2, 8)
        self.spot_count.setValue(4)
        self.spot_count.valueChanged.connect(self._spot_count_changed)
        r1.addWidget(self.spot_count)
        r1.addWidget(QLabel("Rank by:"))
        self.spot_rank = QComboBox()
        for k, label in cs.RANKS.items():
            self.spot_rank.addItem(label, k)
        self.spot_rank.setToolTip(
            "Worst spot: the settings whose worst spot is least bad (ties: average). "
            "Average: the best average over the spots."
        )
        self.spot_rank.currentIndexChanged.connect(lambda _i: self._spot_rank_changed())
        r1.addWidget(self.spot_rank)
        r1.addStretch(1)
        gv.addLayout(r1)
        self.spot_same = QCheckBox("Same settings on all cameras")
        self.spot_same.setToolTip("One set of settings for every camera, scored on all of them (cameras of the same model)")
        gv.addWidget(self.spot_same)
        r2 = QHBoxLayout()
        self.b_spot = QPushButton("Measure spot 1 of 4")
        self.b_spot.clicked.connect(self.measure_spot)
        self.b_spot_choose = QPushButton("Choose settings")
        self.b_spot_choose.clicked.connect(self.choose_spots)
        self.b_spot_cancel = QPushButton("Cancel")
        self.b_spot_cancel.setToolTip("Forget the spots measured so far (the cameras are on their own settings between spots)")
        self.b_spot_cancel.clicked.connect(self.cancel_spots)
        for b in (self.b_spot, self.b_spot_choose, self.b_spot_cancel):
            r2.addWidget(b)
        gv.addLayout(r2)
        self.spot_status = QLabel("")
        self.spot_status.setWordWrap(True)
        gv.addWidget(self.spot_status)
        self.b_spot_report = QPushButton("Open report")
        self.b_spot_report.setToolTip("Every camera at every spot: each try's settings, measures, score and shortfall")
        self.b_spot_report.clicked.connect(self.open_spot_report)
        gv.addWidget(self.b_spot_report)
        return g

    def _changed_cams(self) -> list[str]:
        dev = self.device()
        cams = {c for c, r in self.review.items() if not r.get("unchanged")}
        if dev:
            cams |= set(self.pending.cameras(dev.name))
        return sorted(cams - set(self.runs))

    def _load_devices(self):
        self.dev_combo.clear()
        for d in self.ctx.settings.devices_of("jetson"):
            self.dev_combo.addItem(d.name)

    def device(self):
        return self.ctx.settings.device(self.dev_combo.currentText())

    # ------------------------------------------------------------ visibility
    def showEvent(self, e):
        self._nt_sync()
        super().showEvent(e)
        QTimer.singleShot(0, self._fit_tiles)

    def hideEvent(self, e):
        try:
            if self.runs:  # streams stop when the tab is hidden, and tuning needs them
                self.abort_tuning("Stopped: Cameras tab closed")
            self.stop_all()
            self._nt_unsubscribe()
        except RuntimeError:
            pass  # widgets already deleted (app shutting down; shutdown() handled it)
        super().hideEvent(e)

    def _nt_sync(self, _state=None):
        """NT4 only announces subscribed topics: subscribe to HOTVision while visible,
        but not while the robot is on the field (FMS attached)."""
        if self.isVisible() and not self.ctx.state.fms_attached:
            if self._nt_uid is None:
                self._nt_uid = self.ctx.nt.subscribe([NT_ROOT + "/"], prefix=True, periodic=0.25)
        else:
            self._nt_unsubscribe()

    def _nt_unsubscribe(self):
        if self._nt_uid is not None:
            self.ctx.nt.unsubscribe(self._nt_uid)
            self._nt_uid = None

    def resizeEvent(self, e):
        super().resizeEvent(e)
        self._fit_tiles()

    # ------------------------------------------------------------ layout
    def _visible_tiles(self) -> list[Tile]:
        return [t for name, t in sorted(self.tiles.items()) if self.solo is None or name == self.solo]

    def _relayout(self):
        for t in self.tiles.values():
            self.grid.removeWidget(t)
            t.setVisible(False)
        tiles = self._visible_tiles()
        cols = 1 if len(tiles) <= 1 else 2 if len(tiles) <= 4 else 3
        for i, t in enumerate(tiles):
            self.grid.addWidget(t, i // cols, i % cols)
            t.setVisible(True)
        self._fit_tiles()

    def _fit_tiles(self):
        """All tiles fill the tab's height: pictures as tall as the rows allow, width from the camera's shape."""
        tiles = self._visible_tiles()
        if not tiles:
            return
        cols = 1 if len(tiles) <= 1 else 2 if len(tiles) <= 4 else 3
        rows = math.ceil(len(tiles) / cols)
        vp = self.scroll.viewport()
        m = self.grid.contentsMargins()
        sp = self.grid.spacing()
        avail_h = vp.height() - m.top() - m.bottom() - (rows - 1) * sp
        avail_w = vp.width() - m.left() - m.right() - (cols - 1) * sp
        pic_h_max = avail_h / rows - TILE_TEXT_H
        pic_w_max = avail_w / cols - 24
        for t in tiles:
            pic_h = pic_h_max
            pic_w = pic_h / t.aspect
            if pic_w > pic_w_max:
                pic_w = pic_w_max
                pic_h = pic_w * t.aspect
            t.fit(pic_w, pic_h)

    def window_minimized(self, minimized: bool):
        if minimized:
            if self.runs:
                self.abort_tuning("Stopped: window minimized")
            self.stop_all()

    def stop_all(self):
        for t in self.tiles.values():
            t.stop()

    def _streams_toggled(self, on: bool):
        if not on:
            if self.runs:
                self.abort_tuning("Stopped: streams turned off")
            self.stop_all()
            self._confirmed_unknown = False
            return
        g = self.ctx.gate(manual=True, transfer=False)
        if not g.allowed:
            QMessageBox.warning(self, "Not allowed now", g.reason)
            self.cb_streams.setChecked(False)
            return
        if g.needs_confirm and not self._confirmed_unknown:
            r = QMessageBox.question(
                self, "Robot state unknown", "Can't read the robot's state. Only stream in the pits. Continue?"
            )
            if r != QMessageBox.StandardButton.Yes:
                self.cb_streams.setChecked(False)
                return
            self._confirmed_unknown = True

    def _set_solo(self, cam: str | None):
        if cam is not None and set(self.runs) - {cam}:
            return  # tuning needs every tuned camera's stream (one camera alone is fine if it's the only one)
        self.solo = cam
        self.b_all.setVisible(cam is not None)
        for name, t in self.tiles.items():
            if cam is not None and name != cam:
                t.stop()
        self._relayout()

    def _toggle_solo(self, cam: str):
        self._set_solo(None if self.solo == cam else cam)

    def _select(self, cam: str):
        if cam not in self.tiles:
            return
        if self.selected and self.selected in self.tiles:
            self.tiles[self.selected].set_show_before(False)
        self.selected = cam
        for name, t in self.tiles.items():
            t.set_selected(name == cam)
        if self.sel_combo.currentText() != cam:
            self.sel_combo.setCurrentText(cam)
        self.b_before.setChecked(False)
        rev = self.review.get(cam)
        if rev and rev.get("after"):
            self._fill_spins(rev["after"])
        self._refresh_panel()

    # ------------------------------------------------------------ camera list (NT)
    def _cameras_from_nt(self) -> dict[str, list[str]]:
        """{camera: [pipelines]} for real cameras.

        Only cameras with a 'connected' topic count: HOTVision also publishes a
        merged 'BACK' entry (BACK_LEFT + BACK_RIGHT) that has no stream.
        """
        cams: dict[str, list[str]] = {}
        real: set[str] = set()
        for t in self.ctx.nt.topics():
            parts = t.name.split("/")
            if len(parts) >= 4 and "/" + parts[1] == NT_ROOT:
                cam = parts[2]
                cams.setdefault(cam, [])
                if len(parts) == 4 and parts[3] == "connected":
                    real.add(cam)
                if len(parts) >= 5 and parts[3] not in NOT_PIPELINES and parts[3] not in cams[cam]:
                    cams[cam].append(parts[3])
        return {c: p for c, p in cams.items() if c in real}

    def _tick(self):
        if not self.isVisible():
            return
        cams = self._cameras_from_nt()
        if not self.ctx.nt.connected:
            self.info.setText("Robot NetworkTables not connected: camera list comes from NT.")
        added = False
        for cam, pipes in sorted(cams.items()):
            if cam not in self.tiles:
                t = Tile(cam)
                t.clicked.connect(self._select)
                t.double_clicked.connect(self._toggle_solo)
                t.aspect_changed.connect(self._fit_tiles)
                self.tiles[cam] = t
                self.sel_combo.addItem(cam)
                added = True
            t = self.tiles[cam]
            if [t.pipe.itemText(i) for i in range(t.pipe.count())] != pipes:
                t.pipe.clear()
                t.pipe.addItems(pipes)
            self._update_nt(t)
        if added:
            self._relayout()
            if self.selected is None:
                self._select(sorted(self.tiles)[0])
        # gate: stop everything the moment it's not allowed
        allowed = self.ctx.gate(manual=True, transfer=False).allowed
        want = self.cb_streams.isChecked() and allowed and not self.window().isMinimized()
        if self.cb_streams.isChecked() and not allowed:
            self.cb_streams.setChecked(False)
            self.ctx.log("Cameras: streams stopped (robot on field)")
        dev = self.device()
        for name, t in self.tiles.items():
            run = want and dev is not None and (self.solo is None or self.solo == name) and t.pipe.count() > 0
            pipe = t.pipe.currentText()
            if run and (t.reader is None or t.reader.pipeline != pipe):
                t.stop()
                r = StreamReader(dev, self.ctx.settings, name, pipe)
                r.frame.connect(t.show_frame)
                r.stats.connect(lambda st, t=t: t.show_stats(st, self.ctx.settings.stream_sharpness_min))
                t.reader = r
                r.start()
            elif not run and t.reader is not None:
                t.stop()

    def _update_nt(self, t: Tile):
        nt = self.ctx.nt
        base = f"{NT_ROOT}/{t.cam}"
        connected = nt.get(f"{base}/connected")
        cap = nt.get(f"{base}/capture_fps")
        pipe = t.pipe.currentText() or "apriltag"
        lat = nt.get(f"{base}/{pipe}/latency")
        tags = nt.get(f"{base}/{pipe}/num_tags")
        want_fps = self.config_fps.get(t.cam)
        probs = []
        if connected is False:
            probs.append("camera NOT CONNECTED")
        if cap is not None and want_fps and cap < 0.8 * want_fps:
            probs.append(f"capture fps low ({cap:.0f} of {want_fps:.0f})")
        t.nt_problems = probs
        parts = [f"NT: {'connected' if connected else 'not connected' if connected is False else '?'}"]
        if cap is not None:
            parts.append(f"capture {cap:.1f}" + (f"/{want_fps:.0f}" if want_fps else "") + " fps")
        if lat is not None:
            parts.append(f"latency {float(lat):.0f} ms")
        if tags is not None:
            parts.append(f"tags {int(tags)}")
        t.nt_line.setText(" · ".join(parts))
        t.nt_line.setToolTip(t.nt_line.text())
        t._show_flags()

    # ------------------------------------------------------------ config fps
    def read_config(self):
        dev = self.device()
        if dev is None:
            return
        g = self.ctx.gate(manual=True, transfer=False)
        if not g.allowed:
            QMessageBox.warning(self, "Not allowed now", g.reason)
            return

        def work(job):
            with sshconn.connect(dev, self.ctx.settings) as conn:
                return jetson.read_camera_config(conn, dev)

        def done(fps):
            self.config_fps = fps
            self.ctx.log(f"Cameras: configured fps {fps}")

        Job(work).start(done, lambda e: QMessageBox.warning(self, "Jetson", e))

    # ================================================================== settings (manual)
    def _fill_spins(self, settings: dict):
        """Show these settings; slider ranges are the camera's real ones (v4l2-ctl), else estimated."""
        for k, sb in self.spins.items():
            cur = float(settings.get(k, sb.value()))
            lo, hi, step = self.ranges.get(self.selected or "", {}).get(k) or ct.fallback_range(k, cur)
            lo, hi = int(math.floor(min(lo, cur))), int(math.ceil(max(hi, cur)))
            for w_ in (sb, self.sliders[k]):
                w_.blockSignals(True)
                w_.setRange(lo, hi)
                w_.setValue(int(round(cur)))
                w_.blockSignals(False)
            self.sliders[k].setSingleStep(max(1, int(step)))
            self.sliders[k].setPageStep(max(1, (hi - lo) // 20))
            self.sliders[k].setToolTip(f"{lo} .. {hi}")

    def _change_gate(self) -> bool:
        """Settings changes: robot disabled, no FMS (asks if the state is unknown)."""
        g = self.ctx.gate(manual=True, transfer=True)
        if not g.allowed:
            QMessageBox.warning(self, "Not allowed now", g.reason)
            return False
        if g.needs_confirm and not self._confirmed_unknown:
            r = QMessageBox.question(
                self,
                "Robot state unknown",
                "Can't read the robot's state. Only change camera settings in the pits or during "
                "practice setup (robot disabled). Continue?",
            )
            if r != QMessageBox.StandardButton.Yes:
                return False
            self._confirmed_unknown = True
        return True

    def read_settings(self):
        dev, cam = self.device(), self.selected
        if dev is None or not cam:
            return
        if not self.ctx.gate(manual=True, transfer=False).allowed:
            return

        s = self.ctx.settings
        need_ranges = cam not in self.ranges

        def work(job):
            info = ct.parse_cameras(http_get_json(dev, s, "/api/cameras"))
            ranges = {}
            if need_ranges and cam in info:
                try:  # the camera's real slider ranges (read-only); estimated if SSH fails
                    with sshconn.connect(dev, s) as conn:
                        ranges = jetson.read_v4l2_ranges(conn, {cam: info[cam].index})
                except Exception:
                    pass
            return info, ranges

        def done(res):
            info, ranges = res
            self.ranges.update(ranges)
            c = info.get(cam)
            if c is None:
                QMessageBox.warning(self, "Camera", f"HOTVision doesn't know a camera named {cam}.")
                return
            self._fill_spins(c.settings)

        Job(work).start(done, lambda e: QMessageBox.warning(self, "HOTVision", e))

    def apply_settings(self):
        dev, cam = self.device(), self.selected
        if dev is None or not cam or cam in self.runs or not self._change_gate():
            return
        new = {k: float(sb.value()) for k, sb in self.spins.items()}
        s = self.ctx.settings
        pending = self.pending
        backup = self._backup_needed(dev)
        # this session's change: mark it BEFORE the pending entry is written in the background, or the
        # crash-recovery check (every second) sees a pending camera it doesn't own and asks about it
        # (seen 2026-11-28: "Camera tuning wasn't finished" right after Apply)
        self.owned.add(cam)

        def work(job):
            raw = http_get_json(dev, s, "/api/cameras")
            note_b = self._write_backup(dev, raw, "before-apply") if backup else ""
            cur = ct.parse_cameras(raw).get(cam)
            if cur is None:
                raise RuntimeError(f"HOTVision doesn't know a camera named {cam}")
            pending.add(dev.name, cam, cur.settings)  # before the first change only
            http_post_json(dev, s, _settings_url(cam), new)
            return pending.get(dev.name, cam), note_b

        def done(res):
            before, note_b = res
            if note_b:
                self.ctx.log(f"Cameras: all camera settings saved to {note_b} before changing anything")
            self.owned.add(cam)
            rev = self.review.setdefault(cam, {})
            rev.update(before=before, after=new)
            self.ctx.log(f"Cameras: {cam} settings applied ({_fmt_settings(new)}). Keep or Undo.")
            self._refresh_panel()

        Job(work).start(done, lambda e: QMessageBox.warning(self, "HOTVision", e))

    # ================================================================== tuning
    def _unique_runs(self) -> list[CamRun]:
        """self.runs maps each camera to its run; a 'same settings' run is shared by its cameras."""
        seen: dict[int, CamRun] = {}
        for r in self.runs.values():
            seen.setdefault(id(r), r)
        return list(seen.values())

    def _drop_run(self, run: CamRun):
        for c in run.cams:
            if self.runs.get(c) is run:
                self.runs.pop(c)

    def _tuning_preflight(self, cams: list[str]) -> bool:
        """Checks before tuning or measuring a spot; turns the streams on (the picture measures need them)."""
        if self.device() is None:
            QMessageBox.warning(self, "Tuning", "No Jetson device in Settings.")
            return False
        if not self._change_gate():
            return False
        if not self.ctx.nt.connected:
            QMessageBox.warning(self, "Tuning", "Robot NetworkTables isn't connected (tuning scores from NT).")
            return False
        # stay on the one camera you're looking at when that's the one being tuned
        if self.solo is not None and set(cams) - {self.solo}:
            self._set_solo(None)
        if not self.cb_streams.isChecked():
            self.cb_streams.setChecked(True)
            if not self.cb_streams.isChecked():
                return False
        return True

    def start_tuning(self, cams: list[str], same: bool = False):
        """Tune these cameras (each its own settings), or with same=True one set of settings for all of them."""
        cams = [c for c in cams if c]
        dev = self.device()
        if self.runs or not cams or self.spot_session is not None:
            return
        if not self._tuning_preflight(cams):
            return
        self.tune_status.setText("Reading camera settings…")
        s = self.ctx.settings
        self._tune_dev = dev
        backup = self._backup_needed(dev)

        def work(job):
            raw = http_get_json(dev, s, "/api/cameras")
            note_b = self._write_backup(dev, raw, "before-tune") if backup else ""
            info = ct.parse_cameras(raw)
            ranges, note = {}, ""
            try:
                with sshconn.connect(dev, s) as conn:
                    ranges = jetson.read_v4l2_ranges(conn, {c: info[c].index for c in cams if c in info})
            except Exception as e:  # tuning still works with estimated ranges
                note = str(e).splitlines()[0][:120]
            return info, ranges, note, note_b

        def done(res):
            info, ranges, note, note_b = res
            if note_b:
                self.ctx.log(f"Cameras: all camera settings saved to {note_b} before changing anything")
            if note:
                self.ctx.log(f"Cameras: couldn't read the cameras' setting ranges over SSH ({note}); estimating them")
            self.ranges.update(ranges)
            found = []
            for cam in cams:
                c = info.get(cam)
                if c is None or not c.settings:
                    self.ctx.log(f"Cameras: {cam}: not found in HOTVision, skipped")
                    continue
                self.pending.add(dev.name, cam, c.settings)  # saved BEFORE the first change
                self.owned.add(cam)
                self.review[cam] = {"before": self.pending.get(dev.name, cam) or c.settings}
                if cam in self.tiles:
                    self.tiles[cam].before_image = None
                found.append(c)
            if not found:
                self.tune_status.setText("Nothing to tune.")
                return
            if same and len(found) > 1:
                start = ct.common_start([c.settings for c in found])
                rng = ct.common_ranges([ranges.get(c.name) or {} for c in found])
                fr = min((c.framerate for c in found if c.framerate), default=None)
                run = CamRun([c.name for c in found], ct.TuneRun(start, rng, fr), {c.name: c.framerate for c in found}, group=True)
                run.applied = {c.name: dict(ct.tuned_settings(c.settings)) for c in found}
                for c in found:
                    self.runs[c.name] = run
            else:
                for c in found:
                    run = CamRun([c.name], ct.TuneRun(c.settings, ranges.get(c.name, {}), c.framerate), {c.name: c.framerate})
                    run.applied = {c.name: dict(run.tune.before)}
                    self.runs[c.name] = run
            self._fast_subscribe(sorted(self.runs))
            what = "with the same settings" if same and len(found) > 1 else ""
            self.ctx.log(f"Cameras: tuning {', '.join(sorted(self.runs))} {what}".rstrip())
            self.tune_timer.start()
            self._refresh_panel()

        Job(work).start(done, lambda e: (self.tune_status.setText(""), QMessageBox.warning(self, "HOTVision", e)))

    def _tune_tick(self):
        if not self.runs:
            self._tuning_stopped()
            return
        g = self.ctx.gate(manual=True, transfer=True)
        if not g.allowed:
            self.abort_tuning(f"Tuning stopped: {g.reason}")
            return
        dev, s, nt = self._tune_dev, self.ctx.settings, self.ctx.nt
        now = time.monotonic()
        for run in self._unique_runs():
            if run.state == "next":
                if run.group and run.orig is None and run.phase != "orig":
                    run.phase = "orig"  # first measure every camera at its own settings
                    run.state, run.t0 = "settle", now
                    continue
                run.phase = "trial"
                trial = run.tune.next_trial()
                if trial is None:
                    self._finish(run)
                    continue
                per = trial if run.spot else {c: trial for c in run.cams}
                targets = [c for c in per if run.applied.get(c) != per[c]]
                if not targets:
                    run.state, run.t0 = "settle", now
                    continue
                run.state, run.posts_left = "applying", len(targets)
                for cam in targets:

                    def ok(_res, run=run, cam=cam, trial=per[cam]):
                        if self.runs.get(cam) is not run:
                            return
                        run.applied[cam] = trial
                        run.posts_left -= 1
                        if run.posts_left <= 0:
                            run.state, run.t0 = "settle", time.monotonic()

                    def bad(err, run=run):
                        if any(self.runs.get(c) is run for c in run.cams):
                            self._run_failed(run, err)

                    Job(lambda job, cam=cam, trial=per[cam]: http_post_json(dev, s, _settings_url(cam), trial)).start(ok, bad)
            elif run.state == "settle" and now - run.t0 >= ct.SETTLE_S:
                for cam in run.cams:
                    run.colls[cam].reset()
                    tile = self.tiles.get(cam)
                    run.last_seq[cam] = tile.reader.st.image_seq if tile and tile.reader else -1
                run.state, run.t0, run.t_wall = "measure", now, time.time()
            elif run.state == "measure":
                for cam in run.cams:
                    self._sample(run, cam, nt)
                if now - run.t0 >= ct.MEASURE_S:
                    for cam in run.cams:  # every frame of the window: pulsing from light flicker
                        tile = self.tiles.get(cam)
                        if tile is not None and tile.reader is not None:
                            run.colls[cam].set_frames(tile.reader.brightness_since(run.t_wall))
                    ms = {cam: run.colls[cam].result() for cam in run.cams}
                    scores = [ct.score(ms[c], run.framerates.get(c)) for c in run.cams]
                    sc = sum(scores) / len(scores)
                    run.state = "next"
                    if run.spot:
                        first = run.tune.done_trials == 0
                        run.tune.report(ms, dict(zip(run.cams, scores)))
                        run.last_ms = ms
                        if first:
                            self._grab_before_images(run.cams)
                        continue
                    if run.phase == "orig":
                        run.orig = (sc, ms)
                        self._grab_before_images(run.cams)
                        continue
                    first = run.tune.done_trials == 0
                    run.tune.report(sc, ms[run.cams[0]] if len(run.cams) == 1 else ct.mean_measure(list(ms.values())))
                    run.last_ms = ms
                    if first:
                        run.first_ms = ms
                        if not run.group:
                            self._grab_before_images(run.cams)
        self._refresh_status()
        if int(now * 10) % 3 == 0:
            self._refresh_panel()

    def _sample(self, run: CamRun, cam: str, nt):
        base = f"{NT_ROOT}/{cam}"
        coll = run.colls[cam]
        tags = nt.get(f"{base}/apriltag/num_tags")
        if isinstance(tags, (int, float)):
            coll.add_tags(tags)
        fps = nt.get(f"{base}/capture_fps")
        if isinstance(fps, (int, float)):
            coll.add_fps(fps)
        amb = nt.get(f"{base}/apriltag/ambiguity")
        if nt.get(f"{base}/apriltag/has_pose") and isinstance(amb, (int, float)):
            coll.add_ambiguity(amb)
        tile = self.tiles.get(cam)
        st = tile.reader.st if tile and tile.reader else None
        if st is not None and st.image_seq != run.last_seq.get(cam, -1):
            run.last_seq[cam] = st.image_seq
            coll.add_image(st.brightness, st.blown, st.crushed, st.contrast)

    def _grab_before_images(self, cams: list[str]):
        for cam in cams:
            tile = self.tiles.get(cam)
            if tile is not None and tile.last_image is not None:
                tile.before_image = tile.last_image.copy()

    def _finish(self, run: CamRun):
        if run.spot:
            self._spot_done(run)
            return
        self._drop_run(run)
        tune = run.tune
        if tune.no_effect:
            names = ", ".join(ct.LABELS[k].lower() for k in tune.no_effect)
            self.ctx.log(f"Cameras: {run.name}: changing {names} made no difference on this camera, left as it was")
        undo: list[str] = []
        if run.group:
            orig_sc, orig_ms = run.orig or (None, {})
            beaten = orig_sc is None or (tune.after_score or -1e9) >= orig_sc + ct.MIN_GAIN
            if not beaten:
                undo = list(run.cams)
                self.ctx.log(
                    "Cameras: same settings for all didn't clearly beat each camera's own settings: "
                    "putting the old settings back"
                )
            else:
                for cam in run.cams:
                    rev = self.review.setdefault(cam, {})
                    bm, am = orig_ms.get(cam), run.last_ms.get(cam)
                    rev.update(
                        after=tune.best,
                        before_m=bm,
                        after_m=am,
                        before_score=ct.score(bm, run.framerates.get(cam)) if bm else None,
                        after_score=ct.score(am, run.framerates.get(cam)) if am else None,
                    )
                tags = (
                    f"tags {sum(m.tags for m in orig_ms.values()) / len(orig_ms):.1f} → {tune.after_measure.tags:.1f}"
                    if orig_ms and tune.after_measure
                    else ""
                )
                self.ctx.log(
                    f"Cameras: all cameras tuned to the same settings ({_fmt_settings(tune.best)}) {tags}. Keep or Undo."
                )
        else:
            cam = run.cams[0]
            if tune.kept_before:
                # nothing clearly better: the camera is back on its old settings, nothing to keep or undo,
                # but the table still shows what was measured
                self.review[cam] = {
                    "before": tune.before,
                    "after": tune.best,
                    "before_m": tune.before_measure,
                    "after_m": tune.after_measure,
                    "before_score": tune.before_score,
                    "after_score": tune.after_score,
                    "unchanged": True,
                }
                dev = self.device() or self._tune_dev
                if dev is not None:
                    self.pending.remove(dev.name, cam)
                self.owned.discard(cam)
                self.ctx.log(f"Cameras: {cam}: no setting decoded clearly more tags, kept the old settings")
            else:
                rev = self.review.setdefault(cam, {})
                rev.update(
                    after=tune.best,
                    before_m=tune.before_measure,
                    after_m=tune.after_measure,
                    before_score=tune.before_score,
                    after_score=tune.after_score,
                )
                b, a = tune.before_measure, tune.after_measure
                tags = f"tags {b.tags:.1f} → {a.tags:.1f}" if b and a else ""
                self.ctx.log(f"Cameras: {cam} tuned ({_fmt_settings(tune.best)}) {tags}. Keep or Undo.")
        if self.selected in run.cams:
            self._fill_spins(tune.best if not undo else self.review.get(self.selected, {}).get("before", tune.best))
        if undo:
            self.undo(undo, quiet=True)
        if not self.runs:
            self._tuning_stopped()
            self.ctx.notify.emit("HOTWire", "Camera tuning done")
        self._refresh_panel()

    def _tuning_stopped(self):
        self.tune_timer.stop()
        self._fast_unsubscribe()
        self._refresh_status()

    def _fast_subscribe(self, cams: list[str]):
        """While tuning: the tuned cameras' topics every 50 ms, and every pose / margin / reprojection update."""
        self._fast_unsubscribe()
        self._fast_uid = self.ctx.nt.subscribe([f"{NT_ROOT}/{c}/" for c in cams], prefix=True, periodic=0.05)
        self.ctx.nt.add_listener(self._on_nt_value)

    def _fast_unsubscribe(self):
        self.ctx.nt.remove_listener(self._on_nt_value)
        if self._fast_uid is not None:
            self.ctx.nt.unsubscribe(self._fast_uid)
            self._fast_uid = None

    def _on_nt_value(self, name: str, _ts: int, v):
        """NT thread: a pose / decision margin / reprojection update for a camera being measured."""
        parts = name.split("/")  # "", HOTVision, cam, apriltag, key
        if len(parts) != 5 or parts[3] != "apriltag" or parts[4] not in POSE_KEYS:
            return
        cam, key = parts[2], parts[4]
        run = self.runs.get(cam)
        if run is None or run.state != "measure":
            return
        coll = run.colls.get(cam)
        if coll is None:
            return
        nt, base = self.ctx.nt, f"{NT_ROOT}/{cam}/apriltag"
        if key == "robot_pose2d":
            pose = ct.decode_pose2d(v)
            if pose is not None and nt.get(f"{base}/has_pose"):
                coll.add_pose(*pose)
        elif not isinstance(v, (int, float)) or isinstance(v, bool):
            return
        elif key == "decision_margin_mean":
            if (nt.get(f"{base}/num_tags") or 0) > 0:
                low = nt.get(f"{base}/decision_margin_min")
                coll.add_margin(v, low if isinstance(low, (int, float)) else None)
        elif nt.get(f"{base}/has_pose"):
            coll.add_reproj(v)

    def _run_failed(self, run: CamRun, err: str):
        self._drop_run(run)
        self.ctx.log(f"Cameras: {run.name}: tuning failed ({err.splitlines()[0][:120]}); putting the old settings back")
        self.undo(list(run.cams), quiet=True)
        if not self.runs:
            self._tuning_stopped()

    # ================================================================== tuning across spots
    def _spot_dir(self, dev, sess: cs.SpotSession) -> Path:
        return self._backup_dir(dev) / f"{sess.stamp}_spots"

    def measure_spot(self):
        """Measure every camera at the spot the robot is at now (starts a session at the first spot)."""
        cams = sorted(self.tiles)
        dev = self.device()
        if self.runs or not cams:
            return
        if not self._tuning_preflight(cams):
            return
        sess = self.spot_session
        s = self.ctx.settings
        self._tune_dev = dev
        backup = sess is None and self._backup_needed(dev)
        need_ranges = sess is None
        self.spot_status.setText("Reading camera settings…")

        def work(job):
            raw = http_get_json(dev, s, "/api/cameras")
            note_b = self._write_backup(dev, raw, "before-spots") if backup else ""
            info = ct.parse_cameras(raw)
            ranges, note = {}, ""
            if need_ranges:
                try:
                    with sshconn.connect(dev, s) as conn:
                        ranges = jetson.read_v4l2_ranges(conn, {c: info[c].index for c in cams if c in info})
                except Exception as e:  # estimated ranges still work
                    note = str(e).splitlines()[0][:120]
            return info, ranges, note, note_b

        def done(res):
            info, ranges, note, note_b = res
            if self.runs:
                return
            if note_b:
                self.ctx.log(f"Cameras: all camera settings saved to {note_b} before changing anything")
            if note:
                self.ctx.log(f"Cameras: couldn't read the cameras' setting ranges over SSH ({note}); estimating them")
            self.ranges.update(ranges)
            nonlocal sess
            if sess is None:
                found = {c: info[c] for c in cams if c in info and info[c].settings}
                if not found:
                    self.spot_status.setText("No cameras to tune.")
                    return
                sess = cs.SpotSession(
                    found, {c: self.ranges.get(c, {}) for c in found}, self.spot_count.value(),
                    same=self.spot_same.isChecked(), rank=self.spot_rank.currentData() or "worst", device=dev.name,
                )
                self.spot_session = sess
                n = sess.n_slots()
                self.ctx.log(
                    f"Cameras: tuning across {sess.n_spots} spots ({', '.join(sess.cams)}"
                    f"{', same settings' if sess.same else ''}): {n} settings per camera per spot"
                )
            else:
                # the cameras must still be on the settings they had at spot 1, or the spots don't compare
                moved = [c for c in sess.cams if c in info and info[c].settings != sess.own[c]]
                if moved:
                    QMessageBox.warning(
                        self, "Tune across spots",
                        f"The settings of {', '.join(moved)} changed since spot 1 (someone applied or tuned them). "
                        "Cancel and start the spots again.",
                    )
                    self.spot_status.setText("Camera settings changed since spot 1: Cancel and start again.")
                    return
            index = sess.next_spot()
            if index > sess.n_spots:
                return
            for cam in sess.cams:
                self.pending.add(dev.name, cam, sess.own[cam])  # saved BEFORE the first change
                self.owned.add(cam)
                if cam in self.tiles:
                    self.tiles[cam].before_image = None
            it = sess.spot_iter(index)
            run = CamRun(list(sess.cams), it, dict(sess.framerates), spot=True)  # type: ignore[arg-type]
            run.applied = {c: dict(sess.own[c]) for c in sess.cams}
            for c in sess.cams:
                self.runs[c] = run
            self._fast_subscribe(list(sess.cams))
            self.ctx.log(f"Cameras: measuring spot {index} of {sess.n_spots}")
            self.tune_timer.start()
            self._refresh_panel()

        Job(work).start(done, lambda e: (self.spot_status.setText(""), QMessageBox.warning(self, "HOTVision", e)))

    def _spot_done(self, run: CamRun):
        """A spot is measured: the cameras are back on their own settings (nothing pending)."""
        self._drop_run(run)
        sess, it = self.spot_session, run.tune
        dev = self.device() or self._tune_dev
        for cam in run.cams:
            if dev is not None:
                self.pending.remove(dev.name, cam)
            self.owned.discard(cam)
        if not self.runs:
            self._tuning_stopped()
        if sess is None or dev is None:
            self._refresh_panel()
            return
        try:
            self.spot_report = sess.write_report(self._spot_dir(dev, sess))
        except OSError as e:
            self.ctx.log(f"Cameras: couldn't write the spots report ({e})")
        pose = sess.spots[it.index].pose() if it.index in sess.spots else None
        where = f" (robot at x {pose[0]:.2f} m, y {pose[1]:.2f} m, {pose[2]:.0f}°)" if pose else ""
        self.ctx.log(f"Cameras: spot {it.index} of {sess.n_spots} measured{where}; report in {self.spot_report}")
        if sess.complete:
            self.ctx.notify.emit("HOTWire", "All spots measured: press Choose settings")
        else:
            self.ctx.notify.emit("HOTWire", f"Spot {it.index} done: drive to spot {sess.next_spot()}")
        self._refresh_panel()

    def choose_spots(self):
        sess, dev = self.spot_session, self.device()
        if sess is None or self.runs or dev is None or not sess.spots:
            return
        if not sess.complete:
            r = QMessageBox.question(
                self, "Choose settings",
                f"Only {len(sess.spots)} of {sess.n_spots} spots are measured. Choose from those?",
            )
            if r != QMessageBox.StandardButton.Yes:
                return
        sess.rank = self.spot_rank.currentData() or sess.rank
        choices = sess.choose()
        changed = {c: ch for c, ch in choices.items() if ch.changed}
        folder = self._spot_dir(dev, sess)
        try:
            self.spot_report = sess.write_report(folder, choices, final=True)
            prof = self._backup_dir(dev) / f"{self.ctx.settings.event() or 'field_' + sess.stamp[:10]}_field.json"
            prof.write_text(json.dumps(sess.profile(choices), indent=1), encoding="utf-8")
            (folder / "field_profile.json").write_text(json.dumps(sess.profile(choices), indent=1), encoding="utf-8")
        except OSError as e:
            QMessageBox.warning(self, "Tune across spots", f"Couldn't save the report: {e}")
            return
        for c, ch in sorted(choices.items()):
            what = f"try {ch.slot} ({_fmt_settings(ch.settings)})" if ch.changed else "own settings"
            self.ctx.log(f"Cameras: {c}: {what}: {ch.reason}")
        self.ctx.log(f"Cameras: field profile saved to {prof} (Restore from file can send it again)")
        if not changed:
            self.spot_session = None
            self.spot_status.setText("No camera changed: their own settings were as good. See the report.")
            self._refresh_panel()
            return
        if not self._change_gate():
            return
        s = self.ctx.settings
        for cam in changed:
            self.pending.add(dev.name, cam, sess.own[cam])
            self.owned.add(cam)

        def work(job):
            for cam, ch in changed.items():
                http_post_json(dev, s, _settings_url(cam), ch.settings)

        def done(_):
            for cam, ch in changed.items():
                self.review[cam] = {"before": sess.own[cam], "after": ch.settings}
            if self.selected in changed:
                self._fill_spins(changed[self.selected].settings)
            self.spot_session = None
            self.spot_status.setText(
                f"Changed {', '.join(sorted(changed))}: Keep or Undo. Field profile: {prof.name}"
            )
            self._refresh_panel()

        def failed(e):
            QMessageBox.warning(self, "HOTVision", e)
            self.undo(sorted(changed), quiet=True)

        Job(work).start(done, failed)

    def cancel_spots(self):
        sess = self.spot_session
        if sess is None or self.runs:
            return
        if sess.spots:
            r = QMessageBox.question(
                self, "Cancel", f"Forget the {len(sess.spots)} spot(s) measured so far? (The report stays saved.)"
            )
            if r != QMessageBox.StandardButton.Yes:
                return
        self.spot_session = None
        self.ctx.log("Cameras: tuning across spots cancelled")
        self._refresh_panel()

    def open_spot_report(self):
        if self.spot_report is not None and self.spot_report.exists():
            QDesktopServices.openUrl(QUrl.fromLocalFile(str(self.spot_report)))

    def _spot_count_changed(self, n: int):
        sess = self.spot_session
        if sess is not None:
            sess.n_spots = max(n, len(sess.spots))
        self._refresh_spots()

    def _spot_rank_changed(self):
        sess = self.spot_session
        if sess is not None:
            sess.rank = self.spot_rank.currentData() or sess.rank
        self._refresh_spots()

    def _refresh_spots(self):
        if not hasattr(self, "b_spot"):
            return
        sess, busy = self.spot_session, bool(self.runs)
        n = sess.n_spots if sess else self.spot_count.value()
        k = sess.next_spot() if sess else 1
        self.b_spot.setText(f"Measure spot {min(k, n)} of {n}")
        self.b_spot.setEnabled(not busy and (sess is None or not sess.complete) and not self._changed_cams())
        self.b_spot_choose.setEnabled(not busy and sess is not None and bool(sess.spots))
        self.b_spot_cancel.setEnabled(not busy and sess is not None)
        self.spot_same.setEnabled(sess is None)
        self.b_spot_report.setEnabled(self.spot_report is not None)
        spot_run = next((r for r in self._unique_runs() if r.spot), None)
        if spot_run is not None:
            self.spot_status.setText(f"Measuring {spot_run.tune.progress}. Keep the robot still.")
        elif sess is not None:
            done = ", ".join(str(i) for i in sorted(sess.spots)) or "none"
            nxt = "All spots measured: press Choose settings." if sess.complete else f"Drive to spot {k}, then Measure."
            self.spot_status.setText(f"Spots measured: {done}. {nxt}")

    # ------------------------------------------------------------ backup / restore (whole camera config)
    def _backup_dir(self, dev) -> Path:
        s = self.ctx.settings
        return folders.base(s.save_folder, dev.name, s.event()) / "camera_settings"

    def _backup_needed(self, dev) -> bool:
        """A backup before the first change since the last Keep/Undo (nothing pending yet)."""
        return not self.pending.cameras(dev.name)

    def _write_backup(self, dev, api: dict, why: str) -> str:
        """Every camera's full settings (HOTVision GET /api/cameras) to <save>/<device>/camera_settings/."""
        d = self._backup_dir(dev)
        d.mkdir(parents=True, exist_ok=True)
        p = d / f"{datetime.now():%Y-%m-%d_%H-%M-%S}_{why}.json"
        cams = {n: c.get("settings", {}) for n, c in (api or {}).items() if isinstance(c, dict)}
        p.write_text(
            json.dumps({"device": dev.name, "time": datetime.now().isoformat(timespec="seconds"), "cameras": cams}, indent=1),
            encoding="utf-8",
        )
        return str(p)

    def restore_from_file(self):
        dev = self.device()
        if dev is None or self.runs:
            return
        start = self._backup_dir(dev)
        path, _ = QFileDialog.getOpenFileName(
            self, "Restore camera settings from a backup", str(start if start.exists() else self.ctx.settings.save_folder),
            "Camera settings (*.json)",
        )
        if not path:
            return
        try:
            data = json.loads(Path(path).read_text(encoding="utf-8"))
            saved = data.get("cameras", data) if isinstance(data, dict) else {}
            saved = {n: s for n, s in saved.items() if isinstance(s, dict) and s}
        except (OSError, ValueError) as e:
            QMessageBox.warning(self, "Restore", f"Can't read {path}: {e}")
            return
        if not saved:
            QMessageBox.warning(self, "Restore", "No camera settings in that file.")
            return
        s = self.ctx.settings
        Job(lambda job: http_get_json(dev, s, "/api/cameras")).start(
            lambda now: self._confirm_restore(dev, Path(path), saved, now),
            lambda e: QMessageBox.warning(self, "HOTVision", e),
        )

    def _confirm_restore(self, dev, path: Path, saved: dict, now_api: dict):
        cams = [c for c in sorted(saved) if c in now_api]
        if not cams:
            QMessageBox.warning(self, "Restore", "None of the cameras in that file are in HOTVision now.")
            return
        keys = list(ct.TUNE_KEYS)
        dlg = QDialog(self)
        dlg.setWindowTitle(f"Restore {path.name}")
        lay = QVBoxLayout(dlg)
        lay.addWidget(QLabel(f"Send these settings to {len(cams)} camera(s)? (left: in the file, right: now)"))
        tbl = QTableWidget(len(cams), len(keys))
        tbl.setHorizontalHeaderLabels([ct.LABELS.get(k, k.capitalize()) for k in keys])
        tbl.setVerticalHeaderLabels(cams)
        tbl.setEditTriggers(QAbstractItemView.EditTrigger.NoEditTriggers)
        for r, cam in enumerate(cams):
            cur = now_api[cam].get("settings", {})
            for c, k in enumerate(keys):
                a, b = saved[cam].get(k), cur.get(k)
                it = QTableWidgetItem(f"{_v(a)}  ←  {_v(b)}" if a != b else _v(a))
                if a != b:
                    it.setForeground(QColor("#c73636"))
                tbl.setItem(r, c, it)
        tbl.resizeColumnsToContents()
        lay.addWidget(tbl)
        bb = QDialogButtonBox(QDialogButtonBox.StandardButton.Ok | QDialogButtonBox.StandardButton.Cancel)
        bb.accepted.connect(dlg.accept)
        bb.rejected.connect(dlg.reject)
        lay.addWidget(bb)
        dlg.resize(760, 140 + 26 * len(cams))
        if not dlg.exec() or not self._change_gate():
            return
        s = self.ctx.settings

        def work(job):
            backup = self._write_backup(dev, http_get_json(dev, s, "/api/cameras"), "before-restore")
            for cam in cams:
                http_post_json(dev, s, _settings_url(cam), saved[cam])
            return backup

        def done(backup):
            for cam in cams:
                self.pending.remove(dev.name, cam)
                self.owned.discard(cam)
                self.review.pop(cam, None)
                if cam in self.tiles:
                    self.tiles[cam].before_image = None
            self.ctx.log(f"Cameras: settings from {path.name} sent to {', '.join(cams)} (previous ones saved to {backup})")
            if self.selected in cams:
                self._fill_spins(ct.tuned_settings(saved[self.selected]))
            self._refresh_panel()

        Job(work).start(done, lambda e: QMessageBox.warning(self, "HOTVision", e))

    def abort_tuning(self, reason: str):
        """Stop tuning; put the old settings back if HOTWire may still talk to the Jetson."""
        if not self.runs:
            return
        cams = sorted(self.runs)
        spot = next((r.tune.index for r in self._unique_runs() if r.spot), None)
        self.runs.clear()
        self._tuning_stopped()
        self.ctx.log(f"Cameras: {reason} ({', '.join(cams)})")
        if spot is not None:
            self.ctx.log(f"Cameras: spot {spot} wasn't finished; the spots before it are kept. Measure it again.")
        if self.ctx.gate(manual=True, transfer=False).allowed:
            self.undo(cams, quiet=True)
        else:
            self.ctx.log("Cameras: old settings will be put back when HOTWire can reach the Jetson again")
        self.tune_status.setText(reason)
        self._refresh_panel()

    # ------------------------------------------------------------ keep / undo
    def keep(self, cams: list[str]):
        dev = self.device()
        for cam in cams:
            if not cam or cam in self.runs or dev is None:
                continue
            if self.pending.get(dev.name, cam) is None and cam not in self.review:
                continue
            self.pending.remove(dev.name, cam)
            self.owned.discard(cam)
            self.review.pop(cam, None)
            if cam in self.tiles:
                self.tiles[cam].before_image = None
                self.tiles[cam].set_show_before(False)
            self.ctx.log(f"Cameras: {cam}: new settings kept")
        self.b_before.setChecked(False)
        self._refresh_panel()

    def undo(self, cams: list[str], quiet: bool = False):
        dev = self.device() or self._tune_dev
        if dev is None:
            return
        todo = {c: self.pending.get(dev.name, c) for c in cams if c and c not in self.runs}
        todo = {c: b for c, b in todo.items() if b}
        if not todo:
            return
        g = self.ctx.gate(manual=True, transfer=False)  # putting settings back is OK while enabled, not on the field
        if not g.allowed:
            if not quiet:
                QMessageBox.warning(self, "Not allowed now", g.reason)
            return
        s = self.ctx.settings

        def work(job):
            done, failed = [], {}
            for cam, before in todo.items():
                try:
                    http_post_json(dev, s, _settings_url(cam), before)
                    done.append(cam)
                except Exception as e:
                    failed[cam] = str(e).splitlines()[0][:120]
            return done, failed

        def finished(res):
            done, failed = res
            for cam in done:
                self.pending.remove(dev.name, cam)
                self.owned.discard(cam)
                self.review.pop(cam, None)
                if cam in self.tiles:
                    self.tiles[cam].before_image = None
                    self.tiles[cam].set_show_before(False)
                if cam == self.selected:
                    self._fill_spins(todo[cam])
                self.ctx.log(f"Cameras: {cam}: settings from before put back ({_fmt_settings(todo[cam])})")
            for cam, err in failed.items():
                self.ctx.log(f"Cameras: {cam}: couldn't put the old settings back ({err}); will offer again")
            self.b_before.setChecked(False)
            self._refresh_panel()

        Job(work).start(finished, lambda e: self.ctx.log(f"Cameras: undo failed: {e}"))

    def _recovery_check(self, _state=None):
        """A tuning run from an earlier HOTWire session (closed or crashed before Keep/Undo): offer to undo it."""
        if self._asked_recover or self.runs:
            return
        dev = self.device()
        if dev is None or not self.ctx.nt.connected:
            return
        # only changes from an EARLIER session (saved before this one started), never this session's own
        entries = self.pending.load().get(dev.name, {})
        stale = {
            c: dict(e["before"])
            for c, e in entries.items()
            if c not in self.owned and float(e.get("time", 0)) < self._session_start
        }
        if not stale or not self.ctx.gate(manual=True, transfer=False).allowed:
            return
        self._asked_recover = True
        r = QMessageBox.question(
            self,
            "Camera tuning wasn't finished",
            f"Camera settings on {', '.join(sorted(stale))} were changed by HOTWire, but it closed before "
            "Keep or Undo.\n\nPut back the settings from before? (No = keep the current settings.)",
        )
        if r == QMessageBox.StandardButton.Yes:
            self.undo(sorted(stale), quiet=True)
        else:
            for cam in stale:
                self.pending.remove(dev.name, cam)
            self.ctx.log(f"Cameras: kept the current settings on {', '.join(sorted(stale))}")

    def shutdown(self):
        """Quitting: stop streams and tuning; put back settings that weren't kept (short, blocking)."""
        self.tune_timer.stop()
        self.runs.clear()
        self._fast_unsubscribe()
        self.stop_all()
        dev = self.device() or self._tune_dev
        if dev is None:
            return
        cams = {c: b for c, b in self.pending.cameras(dev.name).items() if c in self.owned}
        if not cams or not self.ctx.gate(manual=True, transfer=False).allowed:
            return
        for cam, before in cams.items():
            try:
                http_post_json(dev, self.ctx.settings, _settings_url(cam), before)
                self.pending.remove(dev.name, cam)
                self.ctx.log(f"Cameras: {cam}: not kept, settings from before put back")
            except Exception as e:  # the next start offers to put them back
                self.ctx.log(f"Cameras: {cam}: couldn't put the old settings back on quit ({e})")

    # ------------------------------------------------------------ panel text
    def _show_before_toggled(self, on: bool):
        t = self.tiles.get(self.selected or "")
        if t is None:
            return
        if on and t.before_image is None:
            self.b_before.setChecked(False)
            return
        t.set_show_before(on)

    def _refresh_status(self):
        lines = []
        for r in sorted(self._unique_runs(), key=lambda r: r.name):
            what = "measuring each camera's own settings" if r.phase == "orig" else r.tune.progress
            lines.append(f"{r.name}: {what}")
        waiting = set(self._changed_cams())
        lines += [f"{c}: changed — Keep or Undo" for c in sorted(waiting)]
        same = sorted(c for c, r in self.review.items() if r.get("unchanged") and c not in self.runs)
        lines += [f"{c}: no change — kept the old settings" for c in same]
        self.tune_status.setText("\n".join(lines))
        busy = bool(self.runs)
        spots = self.spot_session is not None
        for b in (self.b_tune, self.b_tune_all, self.b_tune_same, self.b_restore, self.b_apply):
            b.setEnabled(not busy and not spots)
        self.b_stop.setEnabled(busy)
        self._refresh_spots()

    def _fit_compare(self):
        """Exactly as tall as its header plus every row, so it never needs its own scrollbar."""
        t = self.compare
        h = t.horizontalHeader().sizeHint().height() + t.rowCount() * t.verticalHeader().defaultSectionSize()
        t.setFixedHeight(h + 2 * t.frameWidth() + 2)

    def _refresh_panel(self):
        self._refresh_status()
        cam = self.selected
        run = self.runs.get(cam or "")
        rev = self.review.get(cam or "", {})
        if run is not None and (run.group or run.spot):
            before, after = rev.get("before"), None
            bm = run.orig[1].get(cam) if run.orig else None
            am, bs, as_ = None, None, None
        elif run is not None:
            before, after = run.tune.before, None
            bm, am = run.tune.before_measure, None
            bs, as_ = run.tune.before_score, None
        else:
            before, after = rev.get("before"), rev.get("after")
            bm, am = rev.get("before_m"), rev.get("after_m")
            bs, as_ = rev.get("before_score"), rev.get("after_score")
        rows: list[tuple[str, str, str]] = []
        for k in ct.TUNE_KEYS:
            rows.append((ct.LABELS[k], _num(before, k), _num(after, k)))
        for label, fn in (
            ("Tags per frame", lambda m: f"{m.tags:.2f}"),
            ("Capture fps", lambda m: "-" if m.fps is None else f"{m.fps:.0f}"),
            ("Ambiguity", lambda m: "-" if m.ambiguity is None else f"{m.ambiguity:.2f}"),
            ("Picture brightness", lambda m: "-" if m.mean is None else f"{m.mean:.0f}"),
            ("Picture contrast", lambda m: "-" if m.contrast is None else f"{m.contrast:.0f}"),
            ("Blown highlights", lambda m: "-" if m.blown is None else f"{m.blown * 100:.1f} %"),
            ("Crushed shadows", lambda m: "-" if m.crushed is None else f"{m.crushed * 100:.1f} %"),
            ("Pulsing (flicker)", lambda m: "-" if m.pulse is None else f"{m.pulse * 100:.1f} %"),
            ("Pose jitter", lambda m: "-" if m.pos_jitter is None else f"{m.pos_jitter * 100:.1f} cm, {m.head_jitter or 0:.1f}°"),
            ("Decision margin", lambda m: "-" if m.margin is None else f"{m.margin:.0f} (min {m.margin_min:.0f})"),
            ("Reprojection error", lambda m: "-" if m.reproj is None else f"{m.reproj:.2f} px"),
            ("Picture", lambda m: ct.picture_problem(m) or ("OK" if m.mean is not None else "-")),
        ):
            rows.append((label, fn(bm) if bm else "", fn(am) if am else ""))
        rows.append(("Score", "" if bs is None else f"{bs:.1f}", "" if as_ is None else f"{as_:.1f}"))
        if self.compare.rowCount() != len(rows):
            self.compare.setRowCount(len(rows))
            self._fit_compare()
        self.compare.setVerticalHeaderLabels([r[0] for r in rows])
        for i, (_, b, a) in enumerate(rows):
            self.compare.setItem(i, 0, QTableWidgetItem(b))
            self.compare.setItem(i, 1, QTableWidgetItem(a))
        changed = bool(cam) and cam in self._changed_cams()
        self.b_keep.setEnabled(changed)
        self.b_undo.setEnabled(changed)
        self.b_before.setEnabled(bool(cam) and cam in self.tiles and self.tiles[cam].before_image is not None)
        self.b_keep_all.setEnabled(bool(self._changed_cams()))
        self.b_undo_all.setEnabled(bool(self._changed_cams()))


def _num(d: dict | None, k: str) -> str:
    if not d or k not in d:
        return ""
    v = d[k]
    return f"{v:.0f}" if float(v).is_integer() else f"{v:.1f}"


def _v(x) -> str:
    if x is None:
        return "-"
    return f"{x:.0f}" if isinstance(x, (int, float)) and float(x).is_integer() else str(x)


def _fmt_settings(d: dict) -> str:
    return ", ".join(f"{ct.LABELS.get(k, k).lower()} {_num(d, k)}" for k in ct.TUNE_KEYS if k in d)
