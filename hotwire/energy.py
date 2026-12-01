"""Match energy (UI-free): how much battery each part of the robot used in a robot log.

The robot logs one amp-hour counter per part (2027_Biocore `first.lib.EnergyMeter`:
`Energy/<name>` = Ah used since robot code started, log file only; `Energy/Total` = all of
them). Every `/Energy/*` entry in a log is used, so a new meter on the robot shows up here
without changes. From each counter and the battery voltage:

    current  I(t) = d(Ah)/dt * 3600          (amps)
    power    P(t) = I(t) * V_battery(t)       (watts)
    energy   E    = sum(V * dAh * 3600)       (joules)

Only **enabled** time counts (the DS control word in the log: `DS:controlWord`), split into
auto and teleop; without a control word, the whole log counts. Battery: lowest / average
voltage while enabled and the time spent below the warning and low thresholds.

Idea and screen layout from 1678's PowerSlice (energy kJ, energy %, draw Ah per subsystem,
plot over time); 1678's battery checker (time below a warning / emergency voltage).
"""

from __future__ import annotations

import json
import re
from dataclasses import asdict, dataclass, field
from datetime import datetime, timedelta, timezone
from pathlib import Path

import numpy as np

from hotwire.pitcheck.wpilog import read_wpilog

ENERGY_PREFIX = "/Energy/"
TOTAL_NAMES = ("Total",)
BATTERY_TOPICS = [  # first one found in the log wins
    "/HOT/Robot/BatteryVolts",
    "/Robot/BatteryVolts",
    "/HOT/Robot/BatteryVoltage",
    "/SystemStats/BatteryVoltage",
    "/PowerDistribution/Voltage",
]
CONTROL_WORD = "/DS:controlWord"
DT = 0.05  # resample step, seconds
SMOOTH_S = 0.25  # power/current are smoothed over this much (counters are logged in small steps)
WARN_V, LOW_V = 11.0, 10.0  # time below these while enabled is reported
CACHE_SUFFIX = ".energy.json"
CACHE_VERSION = 1


# ------------------------------------------------------------ robot state from the log
def decode_control_word(raw: bytes) -> tuple[bool, int]:
    """2027 struct:ControlWord (uint64 little endian): opModeHash:56, robotMode:2, enabled:1, eStop:1,
    fmsAttached:1, dsAttached:1. Returns (enabled, mode) with mode 1 = auto, 2 = teleop, 3 = utility."""
    if len(raw) < 8:
        return False, 0
    w = int.from_bytes(raw[:8], "little")
    return bool(w >> 58 & 1), int(w >> 56 & 3)


MODE_NAMES = {1: "auto", 2: "teleop", 3: "utility"}


def enabled_spans(cw: list[tuple[float, bytes]], t_end: float) -> list[tuple[float, float, str]]:
    """[(start, end, mode)] for the times the robot was enabled."""
    spans, start, mode = [], None, ""
    for t, raw in cw:
        en, m = decode_control_word(raw)
        name = MODE_NAMES.get(m, "teleop")
        if en and start is None:
            start, mode = t, name
        elif en and name != mode:  # mode change while enabled
            spans.append((start, t, mode))
            start, mode = t, name
        elif not en and start is not None:
            spans.append((start, t, mode))
            start = None
    if start is not None:
        spans.append((start, t_end, mode))
    return [s for s in spans if s[1] > s[0]]


# ------------------------------------------------------------ results
@dataclass
class PartEnergy:
    name: str
    ah: float = 0.0  # amp-hours used while enabled
    kj: float = 0.0  # energy, kJ
    share: float = 0.0  # of the total, 0..1
    avg_w: float = 0.0  # average power while enabled
    peak_w: float = 0.0  # highest power (smoothed over SMOOTH_S)
    auto_kj: float = 0.0
    teleop_kj: float = 0.0


@dataclass
class EnergyReport:
    log: str
    name: str  # file name
    event: str = ""
    match: str = ""
    enabled_s: float = 0.0
    auto_s: float = 0.0
    teleop_s: float = 0.0
    used_control_word: bool = False
    parts: list[PartEnergy] = field(default_factory=list)  # biggest first; "Total" last when logged
    total_ah: float = 0.0
    total_kj: float = 0.0
    v_min: float | None = None
    v_avg: float | None = None
    below_warn_s: float = 0.0
    below_low_s: float = 0.0
    note: str = ""

    def to_json(self) -> dict:
        d = asdict(self)
        d["cache_version"] = CACHE_VERSION
        return d

    @staticmethod
    def from_json(d: dict) -> "EnergyReport":
        d = dict(d)
        d.pop("cache_version", None)
        d["parts"] = [PartEnergy(**p) for p in d.get("parts", [])]
        return EnergyReport(**d)


@dataclass
class EnergySeries:
    """For the plot: time (s from the first enable), per part: cumulative kJ, power W, current A."""

    t: np.ndarray
    kj: dict[str, np.ndarray]
    watts: dict[str, np.ndarray]
    amps: dict[str, np.ndarray]
    volts: np.ndarray | None
    spans: list[tuple[float, float, str]]  # enabled spans, same time base


# ------------------------------------------------------------ analysis
_NAME_RE = re.compile(r"_(?P<event>[A-Za-z0-9]+)_(?P<match>[A-Za-z]*\d+)\.wpilog$")


def _held(times: np.ndarray, vals: np.ndarray, grid: np.ndarray) -> np.ndarray:
    idx = np.searchsorted(times, grid, side="right") - 1
    out = vals[np.clip(idx, 0, None)].astype(float)
    out[idx < 0] = vals[0] if len(vals) else np.nan
    return out


def analyze(path: str | Path) -> tuple[EnergyReport, EnergySeries | None]:
    path = Path(path)
    rec, _types = read_wpilog(path, BATTERY_TOPICS, raw_topics=[CONTROL_WORD], wanted_prefixes=[ENERGY_PREFIX])
    rep = EnergyReport(log=str(path), name=path.name)
    m = _NAME_RE.search(path.name)
    if m and path.name.startswith(("FRC_", "WPILIB_")) and not m.group("event").isdigit():
        rep.event, rep.match = m.group("event"), m.group("match")
    meters = {k[len(ENERGY_PREFIX):]: v for k, v in rec.items() if k.startswith(ENERGY_PREFIX) and v}
    if not meters:
        rep.note = "No Energy/... entries in this log (the robot code must log them: EnergyMeter)."
        return rep, None
    t_end = max(s[-1][0] for s in rec.values() if s and not isinstance(s[-1][1], bytes))
    t_start = min(s[0][0] for k, s in meters.items())
    cw = rec.get(CONTROL_WORD, [])
    spans = enabled_spans(cw, t_end) if cw else []
    rep.used_control_word = bool(cw)
    if not spans:
        if cw:
            rep.note = "The robot was never enabled in this log."
            return rep, None
        spans = [(t_start, t_end, "teleop")]  # no control word: the whole log
        rep.note = "No DS control word in this log: the whole log counts."

    grid = np.arange(spans[0][0], spans[-1][1] + DT / 2, DT)
    enabled = np.zeros(len(grid), dtype=bool)
    mode = np.full(len(grid), "", dtype=object)
    for a, b, md in spans:
        sel = (grid >= a) & (grid < b)
        enabled[sel] = True
        mode[sel] = md
    vtopic = next((t for t in BATTERY_TOPICS if rec.get(t)), None)
    volts = None
    if vtopic:
        vt = np.array([p[0] for p in rec[vtopic]])
        vv = np.array([p[1] for p in rec[vtopic]], dtype=float)
        volts = _held(vt, vv, grid)

    k = max(1, int(round(SMOOTH_S / DT)))
    kernel = np.ones(k) / k
    dt_en = DT * enabled[1:]  # time step counted only where enabled
    kj, watts, amps, parts = {}, {}, {}, []
    for name, series in meters.items():
        st = np.array([p[0] for p in series])
        sv = np.array([p[1] for p in series], dtype=float)
        ah = _held(st, sv, grid)
        d_ah = np.diff(ah, prepend=ah[0])
        d_ah[~enabled] = 0.0  # disabled time doesn't count
        d_ah[0] = 0.0
        v = volts if volts is not None else np.full(len(grid), 12.0)
        cur = np.convolve(d_ah * 3600 / DT, kernel, mode="same")
        pw = cur * v
        e_j = np.cumsum(d_ah * 3600 * v)
        kj[name], watts[name], amps[name] = e_j / 1000, pw, cur
        p = PartEnergy(name=name, ah=float(d_ah.sum()), kj=float(e_j[-1] / 1000))
        en_time = float(dt_en.sum()) or DT
        p.avg_w = p.kj * 1000 / en_time
        p.peak_w = float(np.max(pw[enabled])) if enabled.any() else 0.0
        p.auto_kj = float((d_ah * 3600 * v)[mode == "auto"].sum() / 1000)
        p.teleop_kj = float((d_ah * 3600 * v)[mode != "auto"].sum() / 1000)
        parts.append(p)

    total = next((p for p in parts if p.name in TOTAL_NAMES), None)
    named = [p for p in parts if p.name not in TOTAL_NAMES]
    if total is not None:
        rep.total_ah, rep.total_kj = total.ah, total.kj
        rest_kj = total.kj - sum(p.kj for p in named)
        if named and rest_kj > 0.02 * max(total.kj, 1e-9):  # meters don't cover everything
            other = PartEnergy(
                name="Other (not metered)",
                ah=total.ah - sum(p.ah for p in named),
                kj=rest_kj,
                auto_kj=total.auto_kj - sum(p.auto_kj for p in named),
                teleop_kj=total.teleop_kj - sum(p.teleop_kj for p in named),
            )
            other.avg_w = total.avg_w - sum(p.avg_w for p in named)
            named.append(other)
    else:
        rep.total_ah, rep.total_kj = sum(p.ah for p in named), sum(p.kj for p in named)
    for p in named + ([total] if total else []):
        p.share = p.kj / rep.total_kj if rep.total_kj > 0 else 0.0
    named.sort(key=lambda p: -p.kj)
    rep.parts = named + ([total] if total else [])

    rep.enabled_s = float(enabled.sum() * DT)
    rep.auto_s = float(((mode == "auto") & enabled).sum() * DT)
    rep.teleop_s = rep.enabled_s - rep.auto_s
    if volts is not None and enabled.any():
        ve = volts[enabled]
        rep.v_min, rep.v_avg = float(np.min(ve)), float(np.mean(ve))
        rep.below_warn_s = float((ve < WARN_V).sum() * DT)
        rep.below_low_s = float((ve < LOW_V).sum() * DT)

    t0 = spans[0][0]
    series = EnergySeries(
        t=grid - t0,
        kj=kj,
        watts=watts,
        amps=amps,
        volts=volts,
        spans=[(a - t0, b - t0, md) for a, b, md in spans],
    )
    return rep, series


# ------------------------------------------------------------ cached summaries (match list)
def cache_path(log: Path) -> Path:
    return log.with_name(log.name + CACHE_SUFFIX)


def summary(log: str | Path) -> EnergyReport:
    """The report for a log, from its cache file next to it when that's newer than the log."""
    log = Path(log)
    c = cache_path(log)
    try:
        if c.exists() and c.stat().st_mtime >= log.stat().st_mtime:
            d = json.loads(c.read_text(encoding="utf-8"))
            if d.get("cache_version") == CACHE_VERSION:
                return EnergyReport.from_json(d)
    except (OSError, ValueError, TypeError):
        pass
    rep, _ = analyze(log)
    try:
        c.write_text(json.dumps(rep.to_json(), indent=1), encoding="utf-8")
    except OSError:
        pass
    return rep


_TIME_RE = re.compile(r"(?:WPILIB|FRC)_(\d{8})_(\d{6})")

# Log list ranges for the Energy tab: (label, key). Days are local calendar days.
RANGES = [
    ("Today", "today"),
    ("Last 2 days", "2d"),
    ("Last 7 days", "7d"),
    ("Last 10 logs", "10"),
    ("Last 25 logs", "25"),
    ("All", "all"),
]


def log_time(p: Path) -> datetime:
    """When the log started (local time): the UTC time in a WPILIB_/FRC_ name, else the
    file's modified time (also when the name has a pre-2000 date: robot clock not set)."""
    m = _TIME_RE.match(p.name)
    if m:
        try:
            t = datetime.strptime(m.group(1) + m.group(2), "%Y%m%d%H%M%S").replace(tzinfo=timezone.utc)
            if t.year >= 2000:
                return t.astimezone()
        except ValueError:
            pass
    try:
        return datetime.fromtimestamp(p.stat().st_mtime).astimezone()
    except OSError:
        return datetime.fromtimestamp(0).astimezone()


def find_logs(save_folder: str | Path, limit: int = 500) -> list[Path]:
    """Robot .wpilog files in the save folder (newest first by log time), not the Driver Station's own logs."""
    root = Path(save_folder)
    if not root.exists():
        return []
    logs = [
        p
        for p in root.rglob("*.wpilog")
        if not p.name.startswith("FIRST_DS_") and "PitTests" not in p.parts and p.parent.name != "ds"
    ]
    logs.sort(key=log_time, reverse=True)
    return logs[:limit]


def pick_logs(logs: list[Path], rng: str, now: datetime | None = None) -> list[Path]:
    """The logs (newest first) in a RANGES key: today / 2d / 7d (local days), a count, or all."""
    if rng == "all":
        return list(logs)
    if rng.isdigit():
        return logs[: int(rng)]
    days = {"today": 1, "2d": 2, "7d": 7}.get(rng, 1)
    now = now or datetime.now().astimezone()
    since = now.replace(hour=0, minute=0, second=0, microsecond=0) - timedelta(days=days - 1)
    return [p for p in logs if log_time(p) >= since]
