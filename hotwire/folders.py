"""Where HOTWire saves things (UI-free).

Normal (no event folder):
    <save>/<device>/<FMS EVENT>/<MATCH>/   FMS match logs (+ the match's .hoot, ds/, pit/)
    <save>/<device>/<date>/                everything else (practice logs, other .hoot files, DS logs)
    <save>/PitTests/<stamp>/               pit test runs
    <save>/<device>/snapshots/, camera_settings/

Event folder on (Logs tab, settings.event_on + event_name): everything from then on goes under
<save>/<event>/, without the device level:
    <save>/<event>/<MATCH>/                FMS match logs (+ the match's .hoot, ds/, pit/)
    <save>/<event>/misc/<date>/            everything else
    <save>/<event>/PitTests/<stamp>/
    <save>/<event>/snapshots/, camera_settings/
"""

from __future__ import annotations

import re
from pathlib import Path

MISC = "misc"
PIT_TESTS = "PitTests"


def safe_name(name: str) -> str:
    """A folder name Windows accepts (no <>:"/\\|?*, no trailing dots or spaces)."""
    return re.sub(r'[<>:"/\\|?*\x00-\x1f]', "_", name or "").strip().rstrip(". ")


def base(save: str | Path, device: str, event: str = "") -> Path:
    """The event folder, else <save>/<device>."""
    return Path(save) / safe_name(event) if safe_name(event) else Path(save) / device


def match_dir(save: str | Path, device: str, fms_event: str, match: str, event: str = "") -> Path:
    if safe_name(event):
        return base(save, device, event) / match
    return base(save, device) / fms_event / match


def day_dir(save: str | Path, device: str, day: str, event: str = "") -> Path:
    if safe_name(event):
        return base(save, device, event) / MISC / day
    return base(save, device) / day


def pit_root(save: str | Path, event: str = "") -> Path:
    return (Path(save) / safe_name(event) if safe_name(event) else Path(save)) / PIT_TESTS


def event_folders(save: str | Path, device_names: list[str]) -> list[str]:
    """Folders in the save folder that can be event folders (not a device's, not PitTests)."""
    root = Path(save)
    if not root.is_dir():
        return []
    skip = {d.lower() for d in device_names} | {PIT_TESTS.lower()}
    return sorted(
        (p.name for p in root.iterdir() if p.is_dir() and p.name.lower() not in skip and not p.name.startswith(".")),
        key=str.lower,
    )
