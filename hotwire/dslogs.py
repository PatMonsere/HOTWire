"""Copy the Driver Station's own logs next to the robot logs.

The 2027 Driver Station writes FIRST_DS_<UTC date>_<time>.wpilog files on this laptop
(C:\\Users\\Public\\Documents\\FIRSTDriverStation\\Logs). They hold what the robot log doesn't:
the robot's console output and errors, alerts and connection status. A DS log starts at the
same moment (within a few seconds) as the robot log of that session, when the DS connects to
new robot code, so the times in the names match.

Where a copy goes:
  - next to the robot log whose name time is within MATCH_WINDOW_S: <that folder>/ds/
    (also FMS match folders <save>/<device>/<EVENT>/<MATCH>/ds/)
  - otherwise <save>/<device>/<date from the name>/ds/, the same date folder as practice logs.
With an event folder on, those are <save>/<event>/<MATCH>/ds/ and <save>/<event>/misc/<date>/ds/
(folders.py), and pit tests come from <save>/<event>/PitTests/.
A copy that was put in a date folder is moved next to its robot log once that is downloaded.
Only copies: the originals stay (the Driver Station manages them). A file modified in the last
`in_use_seconds` is still being written and is left for later.

Pit test next to a match log (`copy_pit_tests`): the newest pit test run saved in the hour
before an FMS match log started (<save>/PitTests/<stamp>/) is copied to <match folder>/pit/<stamp>/.
Nothing ties a pit test to a match, but the last one before it is most likely the check for it.
Match logs only (event + match in the name), not practice. Copies only; PitTests keeps everything.
"""

from __future__ import annotations

import os
import re
import shutil
import time
from dataclasses import dataclass
from datetime import datetime, timedelta, timezone
from pathlib import Path

from hotwire import folders

DEFAULT_DIR = r"C:\Users\Public\Documents\FIRSTDriverStation\Logs"
DS_RE = re.compile(r"^FIRST_DS_(\d{8})_(\d{6})\.wpilog$")
ROBOT_RE = re.compile(r"^(?:FRC|WPILIB)_(\d{8})_(\d{6})(?:_[A-Za-z0-9]+_[A-Za-z]+\d+)?\.wpilog$")
MATCH_WINDOW_S = 30
MATCH_LOG_RE = re.compile(r"^(?:FRC|WPILIB)_(\d{8})_(\d{6})_[A-Za-z0-9]+_[A-Za-z]+\d+\.wpilog$")
PIT_WINDOW_S = 3600  # pit tests from this long before a match log's start go into its folder
PIT_STAMP = "%Y-%m-%d_%H-%M-%S"  # PitTests/<stamp>, laptop local time (pit_tab.save_run)


@dataclass
class DsCopy:
    src: Path
    dest: Path
    action: str  # "copied" | "moved"


def name_time(name: str) -> datetime | None:
    """The (UTC) time in a DS or robot log name."""
    m = DS_RE.match(name) or ROBOT_RE.match(name)
    if not m:
        return None
    try:
        return datetime.strptime(m.group(1) + m.group(2), "%Y%m%d%H%M%S")
    except ValueError:
        return None


def robot_logs(save_folder: str | Path, device: str, event: str = "") -> list[tuple[datetime, Path]]:
    """(time, folder) of every robot .wpilog already saved for this device (or in the event folder)."""
    base = folders.base(save_folder, device, event)
    out = []
    if base.is_dir():
        for p in base.rglob("*.wpilog"):
            t = name_time(p.name)
            if t is not None and ROBOT_RE.match(p.name):
                out.append((t, p.parent))
    return out


def destination(
    save_folder: str | Path, device: str, name: str, robot: list[tuple[datetime, Path]], event: str = ""
) -> Path:
    t = name_time(name)
    if t is not None:
        near = [(abs((rt - t).total_seconds()), folder) for rt, folder in robot]
        near = [x for x in near if x[0] <= MATCH_WINDOW_S]
        if near:
            return min(near, key=lambda x: x[0])[1] / "ds" / name
    day = t.strftime("%Y-%m-%d") if t else datetime.now().strftime("%Y-%m-%d")
    return folders.day_dir(save_folder, device, day, event) / "ds" / name


def copy_new(
    ds_dir: str | Path,
    save_folder: str | Path,
    device: str,
    in_use_seconds: int = 60,
    days: int = 14,
    now: float | None = None,
    event: str = "",
) -> list[DsCopy]:
    """Copies DS logs from the last `days` days that aren't saved yet. Returns what it did."""
    src_dir = Path(ds_dir)
    if not src_dir.is_dir() or not str(save_folder).strip():
        return []
    now = time.time() if now is None else now
    oldest = datetime.fromtimestamp(now, timezone.utc).replace(tzinfo=None) - timedelta(days=days)
    robot = robot_logs(save_folder, device, event)
    done: list[DsCopy] = []
    for src in sorted(src_dir.glob("FIRST_DS_*.wpilog")):
        t = name_time(src.name)
        if t is None or t < oldest:
            continue
        try:
            st = src.stat()
        except OSError:
            continue
        if now - st.st_mtime < in_use_seconds:
            continue  # the DS is still writing it
        dest = destination(save_folder, device, src.name, robot, event)
        if dest.exists() and dest.stat().st_size == st.st_size:
            continue
        fallback = destination(save_folder, device, src.name, [], event)
        dest.parent.mkdir(parents=True, exist_ok=True)
        if fallback != dest and fallback.exists() and fallback.stat().st_size == st.st_size:
            os.replace(fallback, dest)  # its robot log arrived: move the copy next to it
            done.append(DsCopy(src, dest, "moved"))
            continue
        part = dest.with_name(dest.name + ".part")
        shutil.copy2(src, part)
        os.replace(part, dest)
        done.append(DsCopy(src, dest, "copied"))
    return done


def pit_time(folder: Path) -> datetime | None:
    """The (UTC) time of a PitTests/<stamp> folder (the stamp is laptop local time)."""
    try:
        return datetime.strptime(folder.name, PIT_STAMP).astimezone(timezone.utc).replace(tzinfo=None)
    except ValueError:
        return None


def copy_pit_tests(
    save_folder: str | Path, device: str, window_s: float = PIT_WINDOW_S, event: str = ""
) -> list[DsCopy]:
    """For each FMS match log: copies the newest pit test run saved within `window_s` before the
    log's start into <match folder>/pit/<stamp>/ (skipped if already there). Returns what it copied."""
    if not str(save_folder).strip():
        return []
    pit_root = folders.pit_root(save_folder, event)
    base = folders.base(save_folder, device, event)
    if not pit_root.is_dir() or not base.is_dir():
        return []
    runs = [(t, d) for d in pit_root.iterdir() if d.is_dir() and (t := pit_time(d)) is not None]
    if not runs:
        return []
    done: list[DsCopy] = []
    for log in base.rglob("*.wpilog"):
        if not MATCH_LOG_RE.match(log.name):
            continue
        t = name_time(log.name)
        if t is None:
            continue
        before = [(rt, run) for rt, run in runs if 0 <= (t - rt).total_seconds() <= window_s]
        if not before:
            continue
        run = max(before, key=lambda x: x[0])[1]
        dest = log.parent / "pit" / run.name
        if dest.exists():
            continue
        part = dest.with_name(dest.name + ".part")
        if part.exists():
            shutil.rmtree(part)
        shutil.copytree(run, part)
        os.replace(part, dest)
        done.append(DsCopy(run, dest, "copied"))
    return done
