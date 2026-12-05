"""Logs tab: list robot log files, Auto/Manual download, verify, delete."""

from __future__ import annotations

import os
import time
from datetime import datetime
from pathlib import Path

from PySide6.QtCore import QRect, Qt, QTimer
from PySide6.QtGui import QColor
from PySide6.QtWidgets import (
    QAbstractItemView,
    QButtonGroup,
    QCheckBox,
    QComboBox,
    QHBoxLayout,
    QHeaderView,
    QLabel,
    QMessageBox,
    QProgressBar,
    QPushButton,
    QRadioButton,
    QStyledItemDelegate,
    QTableWidget,
    QTableWidgetItem,
    QVBoxLayout,
    QWidget,
)

from hotwire import dslogs, folders, logsync, sshconn
from hotwire.ui.common import Job, status_color

AUTO_RECHECK_S = 60  # while allowed, look for new files this often


ROW_GREEN = QColor(60, 170, 90, 70)
ROW_RED = QColor(200, 55, 55, 80)


class RowProgressDelegate(QStyledItemDelegate):
    """Paints each file's download progress as a bar sliding across its whole row:
    green while downloading / when done, red when it failed."""

    def __init__(self, tab: "LogsTab"):
        super().__init__(tab.table)
        self.tab = tab

    def paint(self, painter, option, index):
        state = self.tab.row_state.get(self.tab.row_key(index.row()))
        if state is not None:
            frac, color = state
            view = self.tab.table.viewport()
            bar = QRect(0, option.rect.top(), int(view.width() * max(0.0, min(frac, 1.0))), option.rect.height())
            painter.fillRect(bar.intersected(option.rect), color)
        super().paint(painter, option, index)


def _size(n: int) -> str:
    for unit in ("B", "KB", "MB", "GB"):
        if n < 1024 or unit == "GB":
            return f"{n:.0f} {unit}" if unit == "B" else f"{n:.1f} {unit}"
        n /= 1024
    return str(n)


class LogsTab(QWidget):
    def __init__(self, ctx):
        super().__init__()
        self.ctx = ctx
        self.files: list[logsync.RemoteFile] = []
        self.job: Job | None = None
        self._last_auto = 0.0
        self._auto_pending = False
        self.ds_job: Job | None = None
        self._last_ds = 0.0

        top = QHBoxLayout()
        top.addWidget(QLabel("Device:"))
        self.dev_combo = QComboBox()
        top.addWidget(self.dev_combo)
        top.addSpacing(16)
        self.rb_auto = QRadioButton("Auto")
        self.rb_manual = QRadioButton("Manual")
        grp = QButtonGroup(self)
        grp.addButton(self.rb_auto)
        grp.addButton(self.rb_manual)
        top.addWidget(QLabel("Mode:"))
        top.addWidget(self.rb_auto)
        top.addWidget(self.rb_manual)
        top.addSpacing(16)
        self.disk_label = QLabel("Robot disk: ?")
        top.addWidget(self.disk_label)
        top.addStretch(1)
        btn_open = QPushButton("Open save folder")
        btn_open.clicked.connect(self._open_folder)
        top.addWidget(btn_open)

        ev = QHBoxLayout()
        self.cb_event = QCheckBox("Event folder:")
        self.cb_event.setToolTip(
            "Turn on at a competition: from now on everything HOTWire saves goes into one folder\n"
            "inside the save folder: a folder per FMS match (robot log, .hoot, Driver Station log,\n"
            "pit test), misc\\<date> for practice and other logs, PitTests, Jetson snapshots and\n"
            "camera settings. Turn it off after the event."
        )
        self.event_combo = QComboBox()
        self.event_combo.setEditable(True)
        self.event_combo.setMinimumWidth(240)
        self.event_combo.lineEdit().setPlaceholderText("event name, e.g. 2027 Midland")
        self.event_combo.setInsertPolicy(QComboBox.InsertPolicy.NoInsert)
        self.save_label = QLabel()
        self.save_label.setTextInteractionFlags(Qt.TextInteractionFlag.TextSelectableByMouse)
        ev.addWidget(self.cb_event)
        ev.addWidget(self.event_combo)
        ev.addSpacing(12)
        ev.addWidget(self.save_label, 1)

        self.table = QTableWidget(0, 5)
        self.table.setHorizontalHeaderLabels(["", "File", "Size", "Modified (robot clock)", "Status"])
        hdr = self.table.horizontalHeader()
        for col in (0, 2, 3, 4):  # fit contents and header text ("Modified (robot clock)")
            hdr.setSectionResizeMode(col, QHeaderView.ResizeMode.ResizeToContents)
        hdr.setSectionResizeMode(1, QHeaderView.ResizeMode.Stretch)
        self.table.setMinimumHeight(90)
        self.table.setSelectionBehavior(QAbstractItemView.SelectionBehavior.SelectRows)
        self.table.setEditTriggers(QAbstractItemView.EditTrigger.NoEditTriggers)
        self.table.verticalHeader().setVisible(False)
        # download progress per row: {file rel path: (fraction 0..1, color)}
        self.row_state: dict[str, tuple[float, QColor]] = {}
        self.table.setItemDelegate(RowProgressDelegate(self))

        sel = QHBoxLayout()
        sel.addWidget(QLabel("Select:"))
        for text, tip, pick in (
            ("All", "Tick every file (files being written are skipped)", lambda f: True),
            ("None", "Untick every file", lambda f: False),
            ("New practice logs", "Tick practice logs that aren't saved on this laptop yet", self._is_new_practice),
        ):
            b = QPushButton(text)
            b.setToolTip(tip)
            b.clicked.connect(lambda _=False, p=pick: self._select(p))
            sel.addWidget(b)
        sel.addStretch(1)

        btns = QHBoxLayout()
        self.btn_refresh = QPushButton("Refresh")
        self.btn_download = QPushButton("Download selected")
        self.btn_delete = QPushButton("Delete selected from robot…")
        self.btn_cancel = QPushButton("Cancel")
        self.cb_delete = QCheckBox("Delete from robot after verified download")
        for b in (self.btn_refresh, self.btn_download, self.btn_delete, self.btn_cancel):
            btns.addWidget(b)
        btns.addWidget(self.cb_delete)
        btns.addStretch(1)
        self.btn_ds = QPushButton("Copy Driver Station logs")
        self.btn_ds.setToolTip(
            "Copy this laptop's Driver Station logs (robot console, errors, alerts) into the save folder,\n"
            "next to the robot log of the same session (a 'ds' folder). Auto mode does this too."
        )
        self.btn_ds.clicked.connect(lambda: self.copy_ds_logs(manual=True))
        btns.addWidget(self.btn_ds)
        self.progress = QProgressBar()
        self.progress.setVisible(False)
        self.status = QLabel("")

        lay = QVBoxLayout(self)
        lay.addLayout(top)
        lay.addLayout(ev)
        lay.addLayout(sel)
        lay.addWidget(self.table, 1)
        lay.addLayout(btns)
        lay.addWidget(self.progress)
        lay.addWidget(self.status)

        self.btn_refresh.clicked.connect(lambda: self.refresh(manual=True))
        self.btn_download.clicked.connect(self.download_selected)
        self.btn_delete.clicked.connect(self.delete_selected)
        self.btn_cancel.clicked.connect(self._cancel)
        self.rb_auto.toggled.connect(self._mode_changed)
        self.cb_delete.toggled.connect(self._delete_toggled)
        self.cb_event.toggled.connect(self._event_changed)
        self.event_combo.lineEdit().editingFinished.connect(self._event_changed)
        self.event_combo.activated.connect(self._event_changed)
        ctx.robot_connected.connect(self._on_robot_connected)
        ctx.settings_changed.connect(self.load_settings)

        self.timer = QTimer(self)
        self.timer.timeout.connect(self._auto_tick)
        self.load_settings()
        self.rb_auto.setChecked(True)
        self._set_busy(False)

    # ------------------------------------------------------------ settings
    def load_settings(self):
        s = self.ctx.settings
        cur = self.dev_combo.currentText()
        self.dev_combo.clear()
        for d in s.devices:
            if d.kind in ("systemcore", "other"):
                self.dev_combo.addItem(d.name)
        if cur:
            i = self.dev_combo.findText(cur)
            if i >= 0:
                self.dev_combo.setCurrentIndex(i)
        self.cb_delete.setChecked(s.delete_after_verify)
        self._show_event()
        self.timer.start(max(1, s.poll_seconds) * 1000)

    def device(self):
        return self.ctx.settings.device(self.dev_combo.currentText())

    def _delete_toggled(self, on):
        self.ctx.settings.delete_after_verify = on
        self.ctx.settings.save()

    # ------------------------------------------------------------ event folder
    def _show_event(self):
        s = self.ctx.settings
        names = folders.event_folders(s.save_folder, [d.name for d in s.devices])
        for w in (self.cb_event, self.event_combo):
            w.blockSignals(True)
        self.event_combo.clear()
        self.event_combo.addItems(names)
        self.event_combo.setEditText(s.event_name)
        self.cb_event.setChecked(s.event_on)
        for w in (self.cb_event, self.event_combo):
            w.blockSignals(False)
        ev = s.event()
        if ev:
            self.save_label.setText(f"Saving to: {Path(s.save_folder) / ev}")
            self.save_label.setStyleSheet("font-weight: bold;")
        else:
            self.save_label.setText(f"Saving to: {s.save_folder}")
            self.save_label.setStyleSheet("")

    def _event_changed(self, *_):
        s = self.ctx.settings
        name = folders.safe_name(self.event_combo.currentText())
        on = self.cb_event.isChecked()
        if on and not name:
            QMessageBox.information(self, "Event folder", "Type the event's name first (it becomes the folder name).")
            self.cb_event.blockSignals(True)
            self.cb_event.setChecked(False)
            self.cb_event.blockSignals(False)
            on = False
        if (on, name) == (s.event_on, s.event_name):
            return
        s.event_on, s.event_name = on, name
        s.save()
        self.ctx.log(f"Event folder: {Path(s.save_folder) / name}" if on else "Event folder off")
        self.ctx.settings_changed.emit()  # also refreshes this tab and the window title

    def _open_folder(self):
        s = self.ctx.settings
        p = Path(s.save_folder) / s.event() if s.event() else Path(s.save_folder)
        p.mkdir(parents=True, exist_ok=True)
        os.startfile(str(p))  # noqa: S606 (Windows only)

    def _mode_changed(self, auto: bool):
        self.ctx.log(f"Logs: {'Auto' if auto else 'Manual'} mode")
        if auto:
            self._auto_pending = True

    # ------------------------------------------------------------ auto
    def _on_robot_connected(self):
        self._auto_pending = True  # tether just plugged in / robot booted

    # ------------------------------------------------------------ Driver Station logs
    def copy_ds_logs(self, manual: bool = False):
        """Copies new DS logs from this laptop, and the pit tests of the hour before each match
        log into its folder (local files only: no robot connection needed)."""
        s = self.ctx.settings
        if self.ds_job is not None:
            return
        self._last_ds = time.time()
        dev = self.device()
        name = dev.name if dev else "SystemCore"
        ctx = self.ctx
        event = s.event()

        def work(job):
            pits = dslogs.copy_pit_tests(s.save_folder, name, event=event)
            if not (manual or s.copy_ds_logs):
                return [], pits
            return (
                dslogs.copy_new(s.ds_log_dir, s.save_folder, name, s.in_use_seconds, s.ds_log_days, event=event),
                pits,
            )

        def done(out):
            self.ds_job = None
            res, pits = out
            for c in res:
                ctx.log(f"Driver Station log {c.action}: {c.src.name} -> {c.dest.parent}")
            for c in pits:
                ctx.log(f"Pit test {c.src.name} copied next to the match log: {c.dest.parent.parent}")
            if manual:
                msg = f"Driver Station logs: {len(res)} copied or moved" if res else "Driver Station logs: up to date"
                self.status.setText(msg)
                if not Path(s.ds_log_dir).is_dir():
                    self.status.setText(f"Driver Station log folder not found: {s.ds_log_dir}")

        def fail(err):
            self.ds_job = None
            ctx.log(f"Driver Station logs: {err.splitlines()[0][:200]}")

        self.ds_job = Job(work).start(done, fail)

    def _auto_tick(self):
        if self.rb_auto.isChecked() and time.time() - self._last_ds > AUTO_RECHECK_S:
            self.copy_ds_logs()
        if not self.rb_auto.isChecked() or self.job is not None:
            return
        dev = self.device()
        if dev is None or not dev.auto:
            return
        due = self._auto_pending or (time.time() - self._last_auto > AUTO_RECHECK_S)
        if not due:
            return
        g = self.ctx.gate(manual=False)
        if not g.allowed:
            self.status.setText(f"Auto: waiting ({g.reason})")
            return
        self._auto_pending = False
        self._last_auto = time.time()
        self._start_sync(dev, None, delete=self.cb_delete.isChecked(), auto=True)

    # ------------------------------------------------------------ manual
    def _manual_gate(self) -> bool:
        g = self.ctx.gate(manual=True)
        if not g.allowed:
            QMessageBox.warning(self, "Not allowed now", g.reason)
            return False
        if g.needs_confirm:
            r = QMessageBox.question(
                self,
                "Robot state unknown",
                "HOTWire can't read the robot's state (is robot code running?).\n\n"
                "Only continue if the robot is in the PITS, not on the field.\n\nContinue?",
            )
            return r == QMessageBox.StandardButton.Yes
        return True

    def refresh(self, manual=True):
        dev = self.device()
        if dev is None or self.job is not None:
            return
        if manual and not self._manual_gate():
            return
        self._set_busy(True, "Listing robot files…")

        def work(job):
            with sshconn.connect(dev, self.ctx.settings) as conn:
                fs = logsync.SSHRemoteFS(conn)
                files = logsync.list_logs(fs, dev.log_dir, dev.log_exts, self.ctx.settings.in_use_seconds)
                return files, fs.disk(dev.log_dir)

        self.job = Job(work).start(self._listed, self._failed)

    def _listed(self, res):
        files, disk = res
        self._set_busy(False)
        self._show_files(files, disk)
        self.status.setText(f"{len(files)} log files on robot")

    def selected_files(self) -> list[logsync.RemoteFile]:
        out = []
        for row in range(self.table.rowCount()):
            it = self.table.item(row, 0)
            if it and it.checkState() == Qt.CheckState.Checked:
                out.append(self.files[row])
        return out

    def row_key(self, row: int) -> str | None:
        return self.files[row].rel if 0 <= row < len(self.files) else None

    def _set_row(self, rel: str, frac: float, color: QColor) -> None:
        self.row_state[rel] = (frac, color)
        self.table.viewport().update()

    def _is_new_practice(self, f: logsync.RemoteFile) -> bool:
        dev = self.device()
        return not self._is_match(f) and not (dev and self.ctx.index.get(dev.name, f))

    def _select(self, pick):
        for row, f in enumerate(self.files):
            it = self.table.item(row, 0)
            if it is None or f.in_use:
                continue
            it.setCheckState(Qt.CheckState.Checked if pick(f) else Qt.CheckState.Unchecked)

    def download_selected(self):
        dev = self.device()
        sel = self.selected_files()
        if dev is None or not sel or self.job is not None:
            if not sel:
                QMessageBox.information(self, "Nothing selected", "Tick the files to download first.")
            return
        if not self._manual_gate():
            return
        self._start_sync(dev, sel, delete=self.cb_delete.isChecked(), auto=False)

    def delete_selected(self):
        dev = self.device()
        sel = [f for f in self.selected_files() if not f.in_use]
        if dev is None or not sel or self.job is not None:
            return
        unsaved = [f for f in sel if not self.ctx.index.get(dev.name, f)]
        msg = f"Permanently delete {len(sel)} file(s) from {dev.name}?"
        if unsaved:
            msg += f"\n\n⚠ {len(unsaved)} of them have NOT been downloaded to this laptop."
        if QMessageBox.question(self, "Delete from robot", msg) != QMessageBox.StandardButton.Yes:
            return
        if not self._manual_gate():
            return
        self._set_busy(True, "Deleting…")

        def work(job):
            n = 0
            with sshconn.connect(dev, self.ctx.settings) as conn:
                fs = logsync.SSHRemoteFS(conn)
                for f in sel:
                    fs.remove(f.path)
                    self.ctx.log(f"Deleted from {dev.name}: {f.rel}")
                    n += 1
                files = logsync.list_logs(fs, dev.log_dir, dev.log_exts, self.ctx.settings.in_use_seconds)
                return n, files, fs.disk(dev.log_dir)

        def done(res):
            n, files, disk = res
            self._set_busy(False)
            self._show_files(files, disk)
            self.status.setText(f"Deleted {n} file(s)")

        self.job = Job(work).start(done, self._failed)

    # ------------------------------------------------------------ sync
    def _start_sync(self, dev, only: list | None, delete: bool, auto: bool):
        s = self.ctx.settings
        ctx = self.ctx
        self._set_busy(True, "Connecting…")
        self.row_state.clear()
        current: list[str] = []  # rel path of the file being downloaded (to mark it red if the job fails)

        event = s.event()  # the folder in use when the sync started

        def still_allowed():
            return ctx.gate(manual=not auto).allowed

        def work(job):
            results = []
            with sshconn.connect(dev, s) as conn:
                fs = logsync.SSHRemoteFS(conn)
                files = logsync.list_logs(fs, dev.log_dir, dev.log_exts, s.in_use_seconds)
                job.progress.emit(("files", files, fs.disk(dev.log_dir)))
                matches = logsync.match_logs(s.save_folder, dev.name, files, event)  # a match's .hoot goes with it
                if only is not None:
                    keys = {f.rel for f in only}
                    targets = [f for f in files if f.rel in keys]
                else:
                    targets = [f for f in files if not f.in_use and (delete or not ctx.index.get(dev.name, f))]
                    if s.auto_match_logs_only:
                        targets = [f for f in targets if logsync.is_match_log(f) or matches.match_for(f)]
                for i, f in enumerate(targets):
                    if job.cancel.is_set():
                        break
                    if not still_allowed():
                        ctx.log("Stopped: robot state changed (enabled / on field / lock)")
                        break

                    def prog(done, total, i=i, f=f):
                        if not still_allowed():
                            job.cancel.set()
                        job.progress.emit(("bytes", i, len(targets), f.rel, done, total))

                    try:
                        r = logsync.sync_file(
                            fs, dev.name, f, s.save_folder, ctx.index, delete, s.speed_limit_kbps, prog, job.cancel,
                            matches, event,
                        )
                    except logsync.Cancelled:
                        ctx.log(f"Cancelled: {f.rel}")
                        job.progress.emit(("cancelled", f.rel))
                        break
                    results.append(r)
                    job.progress.emit(("result", r))
                    ctx.log(f"{dev.name}: {f.rel}: {r.message}")
                files = logsync.list_logs(fs, dev.log_dir, dev.log_exts, s.in_use_seconds)
                return results, files, fs.disk(dev.log_dir)

        def on_progress(p):
            if p[0] == "files":
                self._show_files(p[1], p[2])
            elif p[0] == "result":
                r = p[1]
                if "in use" not in r.message:
                    self._set_row(r.rf.rel, 1.0, ROW_GREEN if r.ok else ROW_RED)
                current.clear()
            elif p[0] == "cancelled":
                self.row_state.pop(p[1], None)
                self.table.viewport().update()
                current.clear()
            else:
                _, i, n, rel, done, total = p
                self.progress.setMaximum(max(total, 1))
                self.progress.setValue(done)
                self.status.setText(f"[{i + 1}/{n}] {Path(rel).name}  {_size(done)} / {_size(total)}")
                current[:] = [rel]
                self._set_row(rel, done / total if total else 0.0, ROW_GREEN)

        def on_done(res):
            results, files, disk = res
            self._set_busy(False)
            self._show_files(files, disk)
            ok = [r for r in results if r.ok]
            bad = [r for r in results if not r.ok and "in use" not in r.message]
            if results:
                size = sum(r.rf.size for r in ok)
                msg = f"Pulled {len(ok)} file(s), {_size(size)}" + (f"; {len(bad)} problem(s)" if bad else " ✓")
                self.status.setText(msg)
                ctx.notify.emit("HOTWire", msg)
            else:
                self.status.setText(f"Up to date ({datetime.now():%H:%M:%S})")
            if ok:
                self.copy_ds_logs()  # their DS logs can now go next to them

        def on_fail(err):
            for rel in current:
                self._set_row(rel, 1.0, ROW_RED)
            self._failed(err, quiet=auto)

        self.job = Job(work).start(on_done, on_fail, on_progress)

    # ------------------------------------------------------------ ui helpers
    def _failed(self, err, quiet=False):
        self._set_busy(False)
        self.status.setText(err.splitlines()[0][:200])
        self.ctx.log(f"Logs: {err.splitlines()[0]}")
        if not quiet:
            QMessageBox.warning(self, "HOTWire", err)

    def _cancel(self):
        if self.job:
            self.job.cancel.set()

    def _set_busy(self, busy: bool, text: str = ""):
        if not busy:
            self.job = None
        for b in (self.btn_refresh, self.btn_download, self.btn_delete):
            b.setEnabled(not busy)
        self.btn_cancel.setEnabled(busy)
        self.progress.setVisible(busy)
        self.progress.setValue(0)
        if text:
            self.status.setText(text)

    def _is_match(self, f) -> bool:
        m = getattr(self, "_matches", None)
        return logsync.is_match_log(f) or (m is not None and m.match_for(f) is not None)

    def _show_files(self, files, disk):
        dev = self.device()
        checked = {f.rel for f in self.selected_files()} if self.files else set()
        self.files = files
        # a match's .hoot counts as part of the match (by its start time; robot listing only, no disk)
        self._matches = logsync.match_logs("", dev.name if dev else "", files)
        if disk:
            used, total = disk
            pct = 100 * used / total if total else 0
            self.disk_label.setText(f"Robot disk: {_size(used)} / {_size(total)} ({pct:.0f}%)")
            self.disk_label.setStyleSheet("color:#c73636; font-weight:600;" if pct > 85 else "")
        self.table.setRowCount(len(files))
        for row, f in enumerate(files):
            cb = QTableWidgetItem()
            cb.setFlags(Qt.ItemFlag.ItemIsUserCheckable | Qt.ItemFlag.ItemIsEnabled)
            cb.setCheckState(Qt.CheckState.Checked if f.rel in checked else Qt.CheckState.Unchecked)
            if f.in_use:
                cb.setFlags(Qt.ItemFlag.NoItemFlags)
            self.table.setItem(row, 0, cb)
            self.table.setItem(row, 1, QTableWidgetItem(f.rel))
            self.table.setItem(row, 2, QTableWidgetItem(_size(f.size)))
            self.table.setItem(row, 3, QTableWidgetItem(datetime.fromtimestamp(f.mtime).strftime("%Y-%m-%d %H:%M")))
            if f.in_use:
                st, color = "in use 🔒", "pending"
            elif dev and self.ctx.index.get(dev.name, f):
                st, color = "✓ saved", "pass"
            elif self._is_match(f):
                st, color = "new match log", "running"
            else:
                st, color = "practice (manual)" if self.ctx.settings.auto_match_logs_only else "new", "info"
            item = QTableWidgetItem(st)
            item.setForeground(status_color(color))
            self.table.setItem(row, 4, item)
        self.table.resizeColumnToContents(0)
