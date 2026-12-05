"""Robot log listing, download, verification and deletion.

Safety rules (keep them!):
1. A robot file is only deleted after the local copy's SHA-256 matches the
   SHA-256 computed *on the robot*. If the robot can't compute a hash, the
   file is never auto-deleted.
2. Files modified within ``in_use_seconds`` of the robot's own clock are
   "in use" (the log being written) and are never downloaded or deleted.
3. Downloads go to ``<file>.part`` and are renamed only after verification.

The ``RemoteFS`` protocol lets tests run the same logic on a local folder.
"""

from __future__ import annotations

import hashlib
import json
import posixpath
import re
import shlex
import threading
import time
from dataclasses import dataclass
from datetime import datetime, timedelta, timezone
from pathlib import Path
from typing import Callable, Protocol

from hotwire import folders
from hotwire.settings import data_dir

CHUNK = 256 * 1024
SANE_EPOCH = 1_735_689_600  # 2025-01-01: a robot file time before this is a clock that was never set


@dataclass
class RemoteFile:
    path: str  # absolute posix path on the robot
    rel: str  # path relative to the log dir
    size: int
    mtime: float  # robot clock
    in_use: bool = False

    @property
    def name(self) -> str:
        return posixpath.basename(self.path)


class RemoteFS(Protocol):
    def walk(self, root: str) -> list[tuple[str, int, float]]: ...  # (path, size, mtime)
    def now(self) -> float: ...
    def sha256(self, path: str) -> str | None: ...
    def open_read(self, path: str): ...
    def remove(self, path: str) -> None: ...
    def rmdir_if_empty(self, path: str) -> None: ...
    def disk(self, path: str) -> tuple[int, int] | None: ...  # (used, total) bytes


class SSHRemoteFS:
    """RemoteFS over an sshconn.Connection (SFTP + a few shell commands)."""

    def __init__(self, conn, stall_timeout: float = 30.0):
        self.conn = conn
        self.sftp = conn.sftp()
        # A stalled transfer raises socket.timeout instead of hanging forever.
        self.sftp.get_channel().settimeout(stall_timeout)

    def walk(self, root):
        import stat as st

        out = []
        stack = [root]
        while stack:
            d = stack.pop()
            try:
                entries = self.sftp.listdir_attr(d)
            except IOError:
                continue
            for e in entries:
                p = posixpath.join(d, e.filename)
                if st.S_ISDIR(e.st_mode or 0):
                    stack.append(p)
                elif st.S_ISREG(e.st_mode or 0):
                    out.append((p, int(e.st_size or 0), float(e.st_mtime or 0)))
        return out

    def now(self):
        rc, out, _ = self.conn.run("date +%s")
        try:
            return float(out.strip())
        except ValueError:
            return time.time()

    def sha256(self, path):
        rc, out, _ = self.conn.run(f"sha256sum -- {shlex.quote(path)}", timeout=120)
        if rc != 0:
            return None
        h = out.strip().split(" ", 1)[0].lower()
        return h if re.fullmatch(r"[0-9a-f]{64}", h) else None

    def open_read(self, path):
        f = self.sftp.open(path, "rb")
        # Unbounded prefetch (one request per 32 KB of the whole file) stalled the
        # SystemCore's sftp-server on a 375 MB log (2026-11-19). Keep 64 in flight.
        f.prefetch(self.sftp.stat(path).st_size, max_concurrent_requests=64)
        return f

    def remove(self, path):
        self.sftp.remove(path)

    def rmdir_if_empty(self, path):
        try:
            if not self.sftp.listdir(path):
                self.sftp.rmdir(path)
        except IOError:
            pass

    def disk(self, path):
        rc, out, _ = self.conn.run(f"df -k {shlex.quote(path)} | tail -1")
        parts = out.split()
        try:
            # Filesystem 1K-blocks Used Available Use% Mounted
            nums = [int(x) for x in parts if x.isdigit()]
            total, used = nums[0], nums[1]
            return used * 1024, total * 1024
        except (IndexError, ValueError):
            return None


# --------------------------------------------------------------- listing
def list_logs(fs: RemoteFS, log_dir: str, exts: list[str], in_use_seconds: int) -> list[RemoteFile]:
    now = fs.now()
    files = []
    exts_l = tuple(e.lower() for e in exts)
    for p, size, mtime in fs.walk(log_dir):
        if exts_l and not p.lower().endswith(exts_l):
            continue
        rel = posixpath.relpath(p, log_dir)
        files.append(RemoteFile(p, rel, size, mtime, in_use=(now - mtime) < in_use_seconds))
    files.sort(key=lambda f: f.mtime)
    return files


# --------------------------------------------------------------- organizing
# 2027 (SystemCore) names logs WPILIB_<date>_<time>[_EVENT_MATCH].wpilog, or
# WPILIB_TBD_<hash>.wpilog before the DS has sent the time; older WPILib used FRC_.
WPILOG_RE = re.compile(r"^(?:FRC|WPILIB)_(\d{8})_(\d{6})(?:_([A-Za-z0-9]+)_([A-Za-z]+\d+))?\.wpilog$")
DATE_RE = re.compile(r"(20\d\d)[-_]?(\d\d)[-_]?(\d\d)")


# Event + match anywhere in a name, e.g. ..._MIGA_Q12.wpilog or MIGA_E3_...hoot
MATCH_RE = re.compile(r"(?:^|[_\-/])[A-Za-z0-9]{2,}[_\-]((?:Q|E|P)\d{1,3})(?=[_\-./]|$)")


def is_match_log(rf: RemoteFile) -> bool:
    """True for logs recorded with the FMS attached (event + match in the name)."""
    m = WPILOG_RE.match(rf.name)
    if m:
        return bool(m.group(3))
    return bool(MATCH_RE.search(rf.rel))


# CTRE names each .hoot file from the robot's LOCAL clock (2026-11-28_14-26-49.hoot), while
# WPILIB_ names are UTC (WPILIB_20261128_192647.wpilog); both start within seconds of each other
# when the Driver Station connects to new robot code.
HOOT_RE = re.compile(r"^(\d{4})-(\d\d)-(\d\d)_(\d\d)-(\d\d)-(\d\d)\.hoot$")
HOOT_MATCH_S = 30  # a .hoot that starts this close to a match log belongs to that match
OFFSET_STEP_S = 900  # time zones are whole quarter hours


def _parse(fmt_groups: tuple[str, ...]) -> datetime | None:
    try:
        t = datetime(*(int(g) for g in fmt_groups))
    except ValueError:
        return None
    return t if t.year >= 2025 else None  # robot clock never set


def wpilog_time(name: str) -> datetime | None:
    """UTC start time (naive) from a WPILIB_/FRC_ name."""
    m = WPILOG_RE.match(name)
    if not m:
        return None
    d, t = m.group(1), m.group(2)
    return _parse((d[:4], d[4:6], d[6:], t[:2], t[2:4], t[4:]))


def hoot_time(name: str) -> datetime | None:
    """Robot LOCAL start time (naive) from a CTRE .hoot name."""
    m = HOOT_RE.match(name)
    return _parse(m.groups()) if m else None


def robot_utc_delta(wpilogs: list[datetime], hoots: list[datetime]) -> timedelta:
    """UTC minus the robot's local time. Learned from the logs: a .hoot and a .wpilog of the same
    robot run start within seconds, so the most common whole-quarter-hour gap between their names
    (seen at least twice) is the robot's time zone. Else the laptop's (the robot is set to it)."""
    votes: dict[int, int] = {}
    for h in hoots:
        for w in wpilogs:
            d = (w - h).total_seconds()
            q = round(d / OFFSET_STEP_S) * OFFSET_STEP_S
            if abs(d - q) <= 10 and abs(q) <= 14 * 3600:
                votes[q] = votes.get(q, 0) + 1
    if votes:
        q, n = max(votes.items(), key=lambda kv: kv[1])
        if n >= 2:
            return timedelta(seconds=q)
    off = datetime.now().astimezone().utcoffset() or timedelta(0)
    return -off


@dataclass
class MatchLogs:
    """FMS match logs (from the robot's listing and the save folder), to put a match's .hoot files
    in the match folder too."""

    logs: list[tuple[datetime, str, str]]  # every .wpilog: (UTC start, EVENT, MATCH); "" for practice
    utc_delta: timedelta  # UTC - robot local time

    def match_for(self, rf: RemoteFile) -> tuple[str, str] | None:
        """(EVENT, MATCH) for a .hoot whose nearest .wpilog (by start) is a match log that
        started within HOOT_MATCH_S of it, else None."""
        t = hoot_time(rf.name)
        if t is None or not self.logs:
            return None
        t = t + self.utc_delta
        gap, ev, mt = min(((abs((lt - t).total_seconds()), ev, mt) for lt, ev, mt in self.logs))
        return (ev, mt) if gap <= HOOT_MATCH_S and ev else None


def match_logs(save_folder: str, device_name: str, listed: list[RemoteFile], event: str = "") -> MatchLogs:
    names = [rf.name for rf in listed]
    base = folders.base(save_folder, device_name, event) if str(save_folder).strip() else None
    if base is not None and base.is_dir():
        names += [p.name for p in base.rglob("*.wpilog")] + [p.name for p in base.rglob("*.hoot")]
    names = list(dict.fromkeys(names))
    logs = []
    for n in names:
        m = WPILOG_RE.match(n)
        t = wpilog_time(n)
        if m and t is not None:
            logs.append((t, (m.group(3) or "").upper(), (m.group(4) or "").upper()))
    wts = [t for n in names if (t := wpilog_time(n)) is not None]
    hts = [t for n in names if (t := hoot_time(n)) is not None]
    return MatchLogs(logs, robot_utc_delta(wts, hts))


def destination(
    save_folder: str,
    device_name: str,
    rf: RemoteFile,
    today: str | None = None,
    matches: MatchLogs | None = None,
    event: str = "",
) -> Path:
    """Where a robot file is saved locally.

    WPILIB_<date>_<time>_<EVENT>_<Q12>.wpilog -> <save>/<device>/<EVENT>/<Q12>/
    a .hoot that started with that match log  -> <save>/<device>/<EVENT>/<Q12>/<relative path>
    anything else                          -> <save>/<device>/<date>/<relative path>
    With an event folder: <save>/<event>/<Q12>/ and <save>/<event>/misc/<date>/ (folders.py).
    The date (UTC, like the WPILIB_ names, so a session's files share a folder):
    - a WPILIB_/FRC_ name: the date in the name (set from the Driver Station's clock);
    - other files (CTRE .hoot): the UTC date the robot last wrote it. Their folder name comes
      from the robot clock at code start, before the Driver Station set it, so it can be a day
      old (the SystemCore has no clock battery). By the time a file is downloaded the clock is set;
    - else a date in the path, else today's (laptop) date.
    """
    m = WPILOG_RE.match(rf.name)
    if m and m.group(3):
        return folders.match_dir(save_folder, device_name, m.group(3).upper(), m.group(4).upper(), event) / rf.name
    mm = matches.match_for(rf) if matches is not None else None
    if mm:
        return folders.match_dir(save_folder, device_name, mm[0], mm[1], event) / Path(*rf.rel.split("/"))
    dm = DATE_RE.search(rf.rel)
    if m:
        day = f"{m.group(1)[:4]}-{m.group(1)[4:6]}-{m.group(1)[6:]}"
    elif rf.mtime > SANE_EPOCH:
        day = datetime.fromtimestamp(rf.mtime, timezone.utc).strftime("%Y-%m-%d")
    elif dm:
        day = f"{dm.group(1)}-{dm.group(2)}-{dm.group(3)}"
    else:
        day = today or datetime.now().strftime("%Y-%m-%d")
    return folders.day_dir(save_folder, device_name, day, event) / Path(*rf.rel.split("/"))


# --------------------------------------------------------------- index
class Index:
    """Remembers what was downloaded: key -> {local, sha256, time}."""

    def __init__(self, path: Path | None = None):
        self.path = path or (data_dir() / "download_index.json")
        self._lock = threading.Lock()
        try:
            self.data = json.loads(self.path.read_text(encoding="utf-8"))
        except (OSError, ValueError):
            self.data = {}

    @staticmethod
    def key(device: str, rf: RemoteFile) -> str:
        return f"{device}|{rf.rel}|{rf.size}"

    def get(self, device: str, rf: RemoteFile) -> dict | None:
        e = self.data.get(self.key(device, rf))
        if e and Path(e["local"]).exists():
            return e
        return None

    def put(self, device: str, rf: RemoteFile, local: Path, sha: str) -> None:
        with self._lock:
            self.data[self.key(device, rf)] = {
                "local": str(local),
                "sha256": sha,
                "time": datetime.now().isoformat(timespec="seconds"),
            }
            tmp = self.path.with_suffix(".tmp")
            tmp.write_text(json.dumps(self.data, indent=1), encoding="utf-8")
            tmp.replace(self.path)


# --------------------------------------------------------------- transfer
class Cancelled(Exception):
    pass


ProgressCb = Callable[[int, int], None]  # (bytes_done, bytes_total)


def download(
    fs: RemoteFS,
    rf: RemoteFile,
    dest: Path,
    speed_limit_kbps: int = 0,
    progress: ProgressCb | None = None,
    cancel: threading.Event | None = None,
) -> str:
    """Copy rf to dest (via dest.part). Returns the local SHA-256."""
    dest.parent.mkdir(parents=True, exist_ok=True)
    part = dest.with_name(dest.name + ".part")
    h = hashlib.sha256()
    done = 0
    t0 = time.monotonic()
    rate = speed_limit_kbps * 1024 if speed_limit_kbps > 0 else 0
    try:
        with fs.open_read(rf.path) as src, open(part, "wb") as out:
            while True:
                if cancel is not None and cancel.is_set():
                    break
                chunk = src.read(CHUNK)
                if not chunk:
                    break
                out.write(chunk)
                h.update(chunk)
                done += len(chunk)
                if progress:
                    progress(done, rf.size)
                if rate:
                    ahead = done / rate - (time.monotonic() - t0)
                    if ahead > 0:
                        time.sleep(ahead)
    except Exception:
        part.unlink(missing_ok=True)  # stalled / dropped: don't leave a half file
        raise
    if done != rf.size and not (cancel is not None and cancel.is_set()):
        part.unlink(missing_ok=True)
        raise IOError(f"{rf.name}: got {done} of {rf.size} bytes")
    if cancel is not None and cancel.is_set():
        part.unlink(missing_ok=True)
        raise Cancelled()
    return h.hexdigest()


@dataclass
class SyncResult:
    rf: RemoteFile
    local: Path | None
    ok: bool
    deleted: bool
    message: str


def sync_file(
    fs: RemoteFS,
    device_name: str,
    rf: RemoteFile,
    save_folder: str,
    index: Index,
    delete_after: bool,
    speed_limit_kbps: int = 0,
    progress: ProgressCb | None = None,
    cancel: threading.Event | None = None,
    matches: MatchLogs | None = None,
    event: str = "",
) -> SyncResult:
    """Download, verify against the robot's own hash, record, optionally delete.
    matches: the match logs, so a match's .hoot goes to its match folder (match_logs())."""
    if rf.in_use:
        return SyncResult(rf, None, False, False, "skipped: in use (being written)")
    dest = destination(save_folder, device_name, rf, matches=matches, event=event)
    existing = index.get(device_name, rf)
    if existing:
        local_sha = existing["sha256"]
        dest = Path(existing["local"])
    else:
        if dest.exists():  # same name, different file: don't overwrite
            stem, n = dest.stem, 1
            while dest.exists():
                dest = dest.with_name(f"{stem}__{n}{dest.suffix}")
                n += 1
        local_sha = download(fs, rf, dest, speed_limit_kbps, progress, cancel)
    remote_sha = fs.sha256(rf.path)
    part = dest.with_name(dest.name + ".part")
    if remote_sha is None:
        if part.exists():
            part.replace(dest)
            index.put(device_name, rf, dest, local_sha)
        return SyncResult(rf, dest, True, False, "downloaded, but the robot could not hash it: NOT deleted")
    if remote_sha != local_sha:
        part.unlink(missing_ok=True)
        return SyncResult(rf, None, False, False, "checksum MISMATCH: local copy discarded, robot file kept")
    if part.exists():
        part.replace(dest)
    index.put(device_name, rf, dest, local_sha)
    deleted = False
    if delete_after:
        fs.remove(rf.path)
        parent = posixpath.dirname(rf.path)
        if posixpath.dirname(rf.rel):  # only clean sub-folders, never the log dir itself
            fs.rmdir_if_empty(parent)
        deleted = True
    return SyncResult(rf, dest, True, deleted, "verified" + (", deleted from robot" if deleted else ""))
