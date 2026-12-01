"""Energy tab: how much battery each part of the robot used in a match (from the robot logs).

Left: the robot logs in the save folder (newest first) with a one-line summary each
(cached next to the log); "Show" picks which ones (today, last 2 / 7 days, last N logs).
Right: the selected log (the newest by default): header line, per-subsystem table (energy kJ,
%, Ah, average / peak power, auto / teleop, value at the cursor) and a plot of cumulative
energy (or power, or current) per subsystem over time, with the battery voltage below.
Click the plot (or drag the line) to move the cursor: the "At cursor" column shows each
part's energy so far, power and current at that time, and the line above the plot the time,
mode and battery voltage. Everything is read from local files (no robot connection), see
hotwire/energy.py.
"""

from __future__ import annotations

from pathlib import Path

import numpy as np
import pyqtgraph as pg
from PySide6.QtCore import Qt
from PySide6.QtGui import QColor, QFontMetrics
from PySide6.QtWidgets import (
    QAbstractItemView,
    QCheckBox,
    QComboBox,
    QFileDialog,
    QHBoxLayout,
    QHeaderView,
    QLabel,
    QPushButton,
    QSplitter,
    QTableWidget,
    QTableWidgetItem,
    QVBoxLayout,
    QWidget,
)

from hotwire import energy as en
from hotwire.ui.common import Job
from hotwire.ui.signal_strips import PLOT_BG, PLOT_FG  # noqa: F401  (also sets pyqtgraph's colors)

MODES = [("Energy (kJ)", "kj"), ("Power (W)", "watts"), ("Current (A)", "amps")]
PART_COLS = [
    "Subsystem", "Energy (kJ)", "Energy %", "Draw (Ah)", "Avg power (W)", "Peak power (W)",
    "Auto (kJ)", "Teleop (kJ)", "At cursor",
]
CURSOR_COL = len(PART_COLS) - 1
LOG_COLS = ["When", "Match", "Enabled", "Energy (kJ)", "Draw (Ah)", "Battery min (V)"]
DEFAULT_RANGE = "10"
CURSOR_WIDEST = "000.00 kJ · -0000 W · -000.0 A"  # sets the "At cursor" column width
CURSOR_HINT ="Click the plot to put a cursor there"


def _color(i: int) -> QColor:
    return pg.intColor(i, hues=9, values=1, maxValue=255, minValue=150, sat=200)


def _when(p: Path) -> str:
    """'Nov 28 14:26' (local time) from WPILIB_/FRC_<yyyymmdd>_<hhmmss> (UTC), else the file's time."""
    return en.log_time(p).strftime("%b %d %H:%M")


def _mmss(s: float) -> str:
    return f"{int(s // 60)}:{int(round(s % 60)):02d}"


def _right(text: str, bold: bool = False) -> QTableWidgetItem:
    it = QTableWidgetItem(text)
    it.setTextAlignment(Qt.AlignmentFlag.AlignRight | Qt.AlignmentFlag.AlignVCenter)
    if bold:
        fnt = it.font()
        fnt.setBold(True)
        it.setFont(fnt)
    return it


class EnergyTab(QWidget):
    def __init__(self, ctx):
        super().__init__()
        self.ctx = ctx
        self.logs: list[Path] = []
        self.current: Path | None = None
        self.report: en.EnergyReport | None = None
        self.series: en.EnergySeries | None = None
        self._scan_job = None
        self._load_job = None
        self._scanned = False
        self._rescan = False
        self._checks: dict[str, QCheckBox] = {}
        self.cursor_x: float | None = None
        self._cursor_lines: list[pg.InfiniteLine] = []

        # --- top bar
        top = QHBoxLayout()
        top.addWidget(QLabel("Show:"))
        self.range = QComboBox()
        for text, key in en.RANGES:
            self.range.addItem(text, key)
        self.range.setCurrentIndex(self.range.findData(DEFAULT_RANGE))
        self.range.setToolTip("Which robot logs to list. Days are calendar days on this laptop.")
        self.range.currentIndexChanged.connect(self.scan)
        top.addWidget(self.range)
        b_refresh = QPushButton("Refresh")
        b_refresh.setToolTip("Look for new robot logs in the save folder")
        b_refresh.clicked.connect(self.scan)
        b_open = QPushButton("Open log…")
        b_open.clicked.connect(self.open_log)
        top.addWidget(b_refresh)
        top.addWidget(b_open)
        self.count = QLabel("")
        top.addWidget(self.count)
        top.addSpacing(12)
        self.info = QLabel(
            "Battery used by each part of the robot, from the robot's Energy/... meters in the pulled logs. "
            "Only enabled time counts."
        )
        self.info.setStyleSheet("color:palette(placeholder-text);")
        top.addWidget(self.info, 1)

        # --- left: logs
        self.log_table = QTableWidget(0, len(LOG_COLS))
        self.log_table.setHorizontalHeaderLabels(LOG_COLS)
        self.log_table.setEditTriggers(QAbstractItemView.EditTrigger.NoEditTriggers)
        self.log_table.setSelectionBehavior(QAbstractItemView.SelectionBehavior.SelectRows)
        self.log_table.setSelectionMode(QAbstractItemView.SelectionMode.SingleSelection)
        self.log_table.verticalHeader().setVisible(False)
        self.log_table.horizontalHeader().setSectionResizeMode(QHeaderView.ResizeMode.ResizeToContents)
        self.log_table.horizontalHeader().setSectionResizeMode(0, QHeaderView.ResizeMode.Stretch)
        self.log_table.itemSelectionChanged.connect(self._log_selected)

        # --- right: one match
        self.header = QLabel("No log yet")
        f = self.header.font()
        f.setPointSize(f.pointSize() + 3)
        f.setBold(True)
        self.header.setFont(f)
        self.header.setWordWrap(True)
        self.sub = QLabel("")
        self.sub.setWordWrap(True)
        self.parts = QTableWidget(0, len(PART_COLS))
        self.parts.setHorizontalHeaderLabels(PART_COLS)
        self.parts.setEditTriggers(QAbstractItemView.EditTrigger.NoEditTriggers)
        self.parts.setSelectionMode(QAbstractItemView.SelectionMode.NoSelection)
        self.parts.verticalHeader().setVisible(False)
        self.parts.horizontalHeader().setSectionResizeMode(QHeaderView.ResizeMode.Stretch)
        # fixed width for the widest value, so moving the cursor doesn't shift the other columns
        self.parts.horizontalHeader().setSectionResizeMode(CURSOR_COL, QHeaderView.ResizeMode.Fixed)
        bold = self.parts.font()
        bold.setBold(True)
        self.parts.setColumnWidth(CURSOR_COL, QFontMetrics(bold).horizontalAdvance(CURSOR_WIDEST) + 24)
        self.parts.horizontalHeaderItem(CURSOR_COL).setToolTip(
            "At the cursor: energy used so far, power and current"
        )
        self.parts.setVerticalScrollBarPolicy(Qt.ScrollBarPolicy.ScrollBarAlwaysOff)

        ctl = QHBoxLayout()
        ctl.addWidget(QLabel("Plot:"))
        self.mode = QComboBox()
        for text, key in MODES:
            self.mode.addItem(text, key)
        self.mode.currentIndexChanged.connect(self._plot)
        ctl.addWidget(self.mode)
        ctl.addSpacing(12)
        self.check_row = QHBoxLayout()
        ctl.addLayout(self.check_row)
        ctl.addStretch(1)
        self.cursor_label = QLabel("")
        ctl.addWidget(self.cursor_label)

        self.plot = pg.PlotWidget()
        self.plot.showGrid(x=True, y=True, alpha=0.25)
        self.plot.addLegend(offset=(10, 10))
        self.plot.setLabel("bottom", "time since first enable (s)")
        self.vplot = pg.PlotWidget()
        self.vplot.setMaximumHeight(140)
        self.vplot.showGrid(x=True, y=True, alpha=0.25)
        self.vplot.setLabel("left", "Battery (V)")
        self.vplot.setXLink(self.plot)
        for w in (self.plot, self.vplot):
            w.scene().sigMouseClicked.connect(lambda ev, w=w: self._plot_clicked(w, ev))

        right = QWidget()
        rv = QVBoxLayout(right)
        rv.setContentsMargins(0, 0, 0, 0)
        rv.addWidget(self.header)
        rv.addWidget(self.sub)
        rv.addWidget(self.parts)
        rv.addLayout(ctl)
        rv.addWidget(self.plot, 3)
        rv.addWidget(self.vplot, 1)

        split = QSplitter(Qt.Orientation.Horizontal)
        split.addWidget(self.log_table)
        split.addWidget(right)
        split.setSizes([430, 900])
        split.setStretchFactor(1, 1)

        lay = QVBoxLayout(self)
        lay.addLayout(top)
        lay.addWidget(split, 1)
        ctx.settings_changed.connect(lambda: self.scan() if self._scanned else None)

    def shutdown(self):
        """Quitting: stop reading logs in the background (local files only, nothing on the robot)."""
        self._rescan = False
        if self._scan_job is not None:
            self._scan_job.cancel.set()

    # ------------------------------------------------------------ logs list
    def showEvent(self, e):
        super().showEvent(e)
        self.scan()  # new logs may have been pulled since last time

    def scan(self, *_):
        if self._scan_job is not None:  # a scan is running: stop it and start over when it ends
            self._rescan = True
            self._scan_job.cancel.set()
            return
        folder = self.ctx.settings.save_folder
        rng = self.range.currentData()
        self._scanned = True

        def work(job):
            found = en.find_logs(folder)
            logs = en.pick_logs(found, rng)
            job.progress.emit(("list", logs, len(found)))
            for p in logs:
                if job.cancel.is_set():
                    break
                try:
                    job.progress.emit(("summary", p, en.summary(p)))
                except Exception as ex:  # a broken or half-written log: skip it
                    job.progress.emit(("error", p, str(ex)))
            return len(logs)

        def progress(msg):
            if self._rescan:
                return  # stale: a new scan follows
            if msg[0] == "list":
                self._fill_logs(msg[1], msg[2])
            elif msg[0] == "summary":
                self._fill_summary(msg[1], msg[2])
            elif msg[0] == "error":
                self._fill_error(msg[1], msg[2])

        def done(_n):
            self._scan_job = None
            if self._rescan:
                self._rescan = False
                self.scan()

        def failed(err):
            self._scan_job = None
            self._rescan = False
            self.info.setText(f"Couldn't read the logs: {err.splitlines()[0]}")

        self._scan_job = Job(work).start(done, failed, progress)

    def _fill_logs(self, logs: list[Path], found: int):
        selected = self.current
        self.logs = logs
        self.count.setText(f"{len(logs)} of {found} logs")
        self.log_table.blockSignals(True)
        self.log_table.setRowCount(len(logs))
        for r, p in enumerate(logs):
            it = QTableWidgetItem(_when(p))
            it.setToolTip(str(p))
            self.log_table.setItem(r, 0, it)
            for c in range(1, len(LOG_COLS)):
                self.log_table.setItem(r, c, QTableWidgetItem("…" if c == 1 else ""))
        self.log_table.blockSignals(False)
        if not logs:
            if self.current is not None:
                return  # keep showing the log that's open
            if found:
                self.header.setText(f"No robot logs from {self.range.currentText().lower()}")
                self.sub.setText(f"There are {found} older ones: pick a longer range next to Show.")
            else:
                self.header.setText("No robot logs in the save folder yet")
                self.sub.setText(f"Save folder: {self.ctx.settings.save_folder}. Pull logs on the Logs tab.")
            return
        if selected in logs:
            self.log_table.blockSignals(True)
            self.log_table.selectRow(logs.index(selected))
            self.log_table.blockSignals(False)
        else:
            self.log_table.selectRow(0)  # the newest log by default
            if self.current != logs[0]:
                self.load(logs[0])

    def _row_of(self, p: Path) -> int:
        try:
            return self.logs.index(p)
        except ValueError:
            return -1

    def _fill_summary(self, p: Path, rep: en.EnergyReport):
        r = self._row_of(p)
        if r < 0:
            return
        match = f"{rep.event} {rep.match}".strip() or "practice"
        vals = [
            match,
            _mmss(rep.enabled_s) if rep.enabled_s else "-",
            f"{rep.total_kj:.1f}" if rep.parts else "-",
            f"{rep.total_ah:.3f}" if rep.parts else "-",
            f"{rep.v_min:.2f}" if rep.v_min is not None else "-",
        ]
        for c, v in enumerate(vals, start=1):
            it = QTableWidgetItem(v)
            if c == 5 and rep.v_min is not None:
                low = self.ctx.settings.battery_low_v
                warn = self.ctx.settings.battery_warn_v
                it.setForeground(QColor("#c73636" if rep.v_min < low else "#d08b00" if rep.v_min < warn else "#2e9d4f"))
            if rep.note and not rep.parts:
                it.setToolTip(rep.note)
            self.log_table.setItem(r, c, it)

    def _fill_error(self, p: Path, err: str):
        r = self._row_of(p)
        if r >= 0:
            it = QTableWidgetItem("can't read")
            it.setToolTip(err)
            self.log_table.setItem(r, 1, it)

    def _log_selected(self):
        rows = {i.row() for i in self.log_table.selectedItems()}
        if rows:
            r = min(rows)
            if 0 <= r < len(self.logs) and self.logs[r] != self.current:
                self.load(self.logs[r])

    def open_log(self):
        start = str(self.current.parent if self.current else self.ctx.settings.save_folder)
        path, _ = QFileDialog.getOpenFileName(self, "Open a robot log", start, "Robot logs (*.wpilog)")
        if path:
            self.load(Path(path))

    # ------------------------------------------------------------ one log
    def load(self, path: Path):
        self.current = path
        self.header.setText(f"Reading {path.name}…")
        self.sub.setText("")

        def done(res):
            self._load_job = None
            if path != self.current:
                return  # another log was picked meanwhile
            self.report, self.series = res
            self._show()

        def failed(err):
            self._load_job = None
            self.header.setText(f"Can't read {path.name}")
            self.sub.setText(err.splitlines()[0])

        self._load_job = Job(lambda job: en.analyze(path)).start(done, failed)

    def _show(self):
        rep, s = self.report, self.series
        match = f"{rep.event} {rep.match}".strip()
        self.header.setText(f"{rep.name}" + (f"  ·  {match}" if match else ""))
        if not rep.parts:
            self.sub.setText(rep.note)
            self.parts.setRowCount(0)
            self.series = None
            self._set_checks([])
            self._plot()
            return
        bits = [f"enabled {_mmss(rep.enabled_s)}"]
        if rep.auto_s:
            bits.append(f"auto {_mmss(rep.auto_s)}, teleop {_mmss(rep.teleop_s)}")
        bits.append(f"total {rep.total_kj:.1f} kJ, {rep.total_ah:.3f} Ah")
        if rep.v_min is not None:
            bits.append(f"battery lowest {rep.v_min:.2f} V (avg {rep.v_avg:.2f} V)")
            bits.append(f"{rep.below_warn_s:.1f} s below {en.WARN_V:g} V, {rep.below_low_s:.1f} s below {en.LOW_V:g} V")
        if rep.note:
            bits.append(rep.note)
        self.sub.setText("  ·  ".join(bits))

        self.parts.setRowCount(len(rep.parts))
        for r, p in enumerate(rep.parts):
            vals = [
                p.name,
                f"{p.kj:.2f}",
                f"{p.share * 100:.1f} %",
                f"{p.ah:.3f}",
                f"{p.avg_w:.0f}",
                f"{p.peak_w:.0f}" if p.peak_w else "-",
                f"{p.auto_kj:.2f}",
                f"{p.teleop_kj:.2f}",
            ]
            bold = p.name in en.TOTAL_NAMES
            for c, v in enumerate(vals):
                it = _right(v, bold) if c else QTableWidgetItem(v)
                if not c and bold:
                    fnt = it.font()
                    fnt.setBold(True)
                    it.setFont(fnt)
                self.parts.setItem(r, c, it)
        h = self.parts.horizontalHeader().sizeHint().height() + len(rep.parts) * self.parts.verticalHeader().defaultSectionSize()
        self.parts.setFixedHeight(h + 2 * self.parts.frameWidth() + 2)
        self._set_checks([p.name for p in rep.parts if s is not None and p.name in s.kj])
        if s is not None and self.cursor_x is not None and len(s.t) and not (s.t[0] <= self.cursor_x <= s.t[-1]):
            self.cursor_x = None  # the new log is shorter
        self._plot()

    def _set_checks(self, names: list[str]):
        if list(self._checks) == names:
            return
        while self.check_row.count():
            w = self.check_row.takeAt(0).widget()
            if w is not None:
                w.deleteLater()
        self._checks = {}
        for n in names:
            cb = QCheckBox(n)
            cb.setChecked(True)
            cb.toggled.connect(self._plot)
            self.check_row.addWidget(cb)
            self._checks[n] = cb

    def _plot(self, *_):
        s = self.series
        self.plot.clear()
        self.vplot.clear()
        self._cursor_lines = []
        if s is None:
            self._update_cursor()
            return
        key = self.mode.currentData()
        data = getattr(s, key)
        self.plot.setLabel("left", self.mode.currentText())
        for a, b, md in s.spans:  # enabled time shaded (auto a bit stronger)
            col = (64, 160, 255, 45) if md == "auto" else (120, 200, 120, 28)
            for p in (self.plot, self.vplot):
                region = pg.LinearRegionItem((a, b), movable=False, brush=pg.mkBrush(*col), pen=pg.mkPen(None))
                region.setZValue(-10)
                p.addItem(region)
        for i, name in enumerate(self._checks):
            if not self._checks[name].isChecked() or name not in data:
                continue
            width = 2.5 if name in en.TOTAL_NAMES else 1.6
            self.plot.plot(s.t, data[name], pen=pg.mkPen(_color(i), width=width), name=name)
        if s.volts is not None:
            self.vplot.plot(s.t, s.volts, pen=pg.mkPen("#f0c040", width=1.4))
            for v, col in ((en.WARN_V, "#d08b00"), (en.LOW_V, "#c73636")):
                self.vplot.addItem(pg.InfiniteLine(pos=v, angle=0, pen=pg.mkPen(col, style=Qt.PenStyle.DashLine)))
            lo = float(np.nanmin(s.volts)) if np.isfinite(s.volts).any() else 9.0
            self.vplot.setYRange(min(lo, en.LOW_V) - 0.3, max(13.0, float(np.nanmax(s.volts)) + 0.2))
        if len(s.t):
            for w in (self.plot, self.vplot):
                line = pg.InfiniteLine(
                    pos=self.cursor_x if self.cursor_x is not None else float(s.t[0]),
                    angle=90, movable=True,
                    pen=pg.mkPen("#e8e8e8", width=1.5, style=Qt.PenStyle.DashLine),
                    hoverPen=pg.mkPen("#ffffff", width=2.5),
                )
                line.setVisible(self.cursor_x is not None)
                line.setZValue(20)
                line.sigPositionChanged.connect(lambda ln: self.set_cursor(ln.value()))
                w.addItem(line, ignoreBounds=True)
                self._cursor_lines.append(line)
        self._update_cursor()

    # ------------------------------------------------------------ cursor
    def _plot_clicked(self, w: pg.PlotWidget, ev):
        if ev.button() != Qt.MouseButton.LeftButton or self.series is None:
            return
        vb = w.getPlotItem().vb
        if vb.sceneBoundingRect().contains(ev.scenePos()):
            self.set_cursor(vb.mapSceneToView(ev.scenePos()).x())

    def set_cursor(self, x: float | None):
        s = self.series
        if x is not None and s is not None and len(s.t):
            x = float(min(max(x, s.t[0]), s.t[-1]))
        self.cursor_x = x
        for line in self._cursor_lines:
            line.blockSignals(True)
            if x is not None:
                line.setValue(x)
            line.setVisible(x is not None)
            line.blockSignals(False)
        self._update_cursor()

    def _update_cursor(self):
        """The "At cursor" column and the time / mode / battery line for the cursor's time."""
        s, rep, x = self.series, self.report, self.cursor_x
        if s is None or rep is None or x is None or not len(s.t):
            self.cursor_label.setText(CURSOR_HINT if s is not None else "")
            self.cursor_label.setStyleSheet("color:palette(placeholder-text);")
            for r in range(self.parts.rowCount()):
                self.parts.setItem(r, CURSOR_COL, QTableWidgetItem(""))
            return
        mode = next((md for a, b, md in s.spans if a <= x <= b), "disabled")
        bits = [f"Cursor {x:.2f} s", mode]
        if s.volts is not None:
            v = float(np.interp(x, s.t, s.volts))
            if np.isfinite(v):
                bits.append(f"battery {v:.2f} V")
        self.cursor_label.setText("  ·  ".join(bits))
        self.cursor_label.setStyleSheet("font-weight:bold;")
        for r, p in enumerate(rep.parts):
            if p.name in s.kj:
                kj, w, a = (float(np.interp(x, s.t, d[p.name])) for d in (s.kj, s.watts, s.amps))
                text = f"{kj:.2f} kJ · {w:.0f} W · {a:.1f} A"
            else:
                text = "-"
            self.parts.setItem(r, CURSOR_COL, _right(text, p.name in en.TOTAL_NAMES))
