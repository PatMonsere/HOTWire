"""Camera image tuning (UI-free): find good exposure / gain / gamma / contrast / brightness.

Everything runs from the laptop through HOTVision's existing API, the same way
the BACK_RIGHT camera was tuned by hand in the shop (2026-11-24):

    GET  /api/cameras                     current settings, framerate, device path
    POST /api/cameras/<name>/settings     change settings live (HOTVision also saves them)

Each try is scored from the robot's NetworkTables (apriltag num_tags, capture_fps,
ambiguity, how steady robot_pose2d is, and decision_margin / reproj_error_px when
HOTVision publishes them) plus the picture itself (brightness, blown highlights, crushed shadows,
contrast) from HOTWire's MJPEG reader. Tags come first; the picture measures are
limits (a washed-out or very dark picture loses even if it decodes tags) and
tie-breakers.

Because HOTVision saves every change on the Jetson, the camera's settings from
before tuning are written to a "pending" file on the laptop first. Keep deletes
it, Undo sends the old settings back. If HOTWire quits or crashes before Keep or
Undo, it puts the old settings back on the next start (it asks first).
"""

from __future__ import annotations

import json
import math
import re
import struct
import threading
import time
from dataclasses import asdict, dataclass, field
from pathlib import Path

# Settings tuned, in this order (each changes the picture less than the one before).
# Exposure first (short = less motion blur; 83 can't pulse under mains lights), then gain makes up
# the brightness. Gain works on the Arducams (0-100) and, since its 2026-12 firmware, on the
# Thriftiest (16-128; checked on the robot 2026-12-09: gain 16 / 40 / 80 / 128 gave picture
# brightness 82 / 163 / 214 / 237 at exposure 83). A camera whose gain changes nothing is skipped
# (no_effect).
TUNE_KEYS = ["exposure_time_absolute", "gain", "gamma", "contrast", "brightness"]
LABELS = {
    "exposure_time_absolute": "Exposure",
    "gain": "Gain",
    "gamma": "Gamma",
    "contrast": "Contrast",
    "brightness": "Brightness",
}
# Measured on the robot (BACK_RIGHT, Thriftiest, 2026-11-28): a change already shows in the first
# frame after HOTVision answers the POST (the POST itself takes ~0.6 s); the tag count is steady
# over 0.2 s windows (AprilTag detector at 45-75 fps). Picture brightness swings ~+-18 % on a
# ~0.75 s cycle, so the picture measures get noisier below ~0.5 s (they're only limits/tie-breakers).
SETTLE_S = 0.1  # after HOTVision confirms a change, wait this long before measuring (stream lag margin)
MEASURE_S = 0.5  # then measure this long (20-35 AprilTag detector frames)

# Picture limits (0..255 gray, fractions of the picture)
BLOWN_MAX = 0.10  # more than 10 % nearly white = washed out (tag whites merge)
CRUSHED_MAX = 0.40  # more than 40 % nearly black = too dark
MEAN_LO, MEAN_HI = 25.0, 200.0
PULSE_MAX = 0.10  # brightness swinging more than 10 % frame to frame = pulsing (thrown out like washed out)
PULSE_COST = 40.0  # score lost per unit of pulse below that (0.05 = -2 = about 0.2 tags per frame)
FLICKER_SAFE_EXPOSURE = 83.0  # 8.33 ms = one 120 Hz light flicker cycle (60 Hz mains): no pulsing


# ------------------------------------------------------------ ranges (v4l2-ctl -l)
Range = tuple[float, float, float]  # (min, max, step)

_CTRL_RE = re.compile(r"^\s*(\w+)\s+0x[0-9a-f]+\s+\((\w+)\)\s*:\s*(.*)$")


def parse_v4l2_controls(text: str) -> dict[str, Range]:
    """{control: (min, max, step)} from `v4l2-ctl -d <dev> -l` output."""
    out: dict[str, Range] = {}
    for line in text.splitlines():
        m = _CTRL_RE.match(line)
        if not m or m.group(2) not in ("int", "int64"):
            continue
        kv = dict(re.findall(r"(\w+)=(-?\d+)", m.group(3)))
        if "min" in kv and "max" in kv:
            out[m.group(1)] = (float(kv["min"]), float(kv["max"]), float(kv.get("step", 1)) or 1.0)
    return out


def fallback_range(key: str, current: float) -> Range:
    """Used when the camera's real ranges can't be read (SSH failed)."""
    if key == "exposure_time_absolute":
        return (1.0, max(current * 3, 200.0), 1.0)
    if key == "brightness":
        return (current - 64, current + 64, 1.0)
    span = max(abs(current), 50.0)
    return (max(0.0, current - span * 0.6), current + span * 0.6, 1.0)


def exposure_cap(framerate: float | None) -> float | None:
    """Longest exposure that still fits one frame (v4l2 exposure_time_absolute is in 100 us units).
    Longer exposures lower the capture fps and blur when the robot moves."""
    if not framerate or framerate <= 0:
        return None
    return 10000.0 / framerate


# ------------------------------------------------------------ measuring
@dataclass
class Measure:
    tags: float = 0.0  # mean detected tags per frame
    tag_samples: int = 0
    fps: float | None = None  # capture fps (NT)
    ambiguity: float | None = None
    mean: float | None = None  # picture brightness 0..255
    blown: float | None = None  # fraction nearly white
    crushed: float | None = None  # fraction nearly black
    contrast: float | None = None  # 95th - 5th percentile, 0..255
    pulse: float | None = None  # frame-to-frame brightness swing (std / mean): light flicker
    # pose steadiness (robot standing still): std of the camera's robot_pose2d over the window
    pos_jitter: float | None = None  # m (x and y together)
    head_jitter: float | None = None  # degrees
    pose: tuple[float, float, float] | None = None  # mean robot pose seen by this camera (x m, y m, heading deg)
    margin: float | None = None  # mean AprilTag decision margin (HOTVision 0.7+, higher = clearer tags)
    margin_min: float | None = None  # lowest decision margin in the window
    reproj: float | None = None  # pose reprojection error, px RMS (HOTVision 0.7+, lower = better)

    def to_dict(self) -> dict:
        return asdict(self)


class Collector:
    """Gathers samples during one measuring window. add_* may be called from other threads."""

    def __init__(self):
        self._lock = threading.Lock()
        self.reset()

    def reset(self) -> None:
        with self._lock:
            self.tags: list[float] = []
            self.amb: list[float] = []
            self.fps: list[float] = []
            self.img: list[tuple[float, float, float, float]] = []
            self.frames: list[float] = []
            self.poses: list[tuple[float, float, float]] = []
            self.margins: list[tuple[float, float]] = []
            self.reprojs: list[float] = []

    def add_tags(self, v) -> None:
        with self._lock:
            self.tags.append(float(v))

    def add_ambiguity(self, v) -> None:
        with self._lock:
            self.amb.append(float(v))

    def add_fps(self, v) -> None:
        with self._lock:
            self.fps.append(float(v))

    def add_image(self, mean: float, blown: float, crushed: float, contrast: float) -> None:
        with self._lock:
            self.img.append((mean, blown, crushed, contrast))

    def add_pose(self, x: float, y: float, rot: float) -> None:
        """One robot_pose2d update (x, y in m, rotation in rad)."""
        with self._lock:
            self.poses.append((float(x), float(y), float(rot)))

    def add_margin(self, mean: float, low: float | None = None) -> None:
        with self._lock:
            self.margins.append((float(mean), float(mean if low is None else low)))

    def add_reproj(self, v) -> None:
        with self._lock:
            self.reprojs.append(float(v))

    def set_frames(self, brightness: list[float]) -> None:
        """Every frame's brightness during the window (for pulsing)."""
        with self._lock:
            self.frames = list(brightness)

    def result(self) -> Measure:
        def avg(xs):
            return sum(xs) / len(xs) if xs else None

        with self._lock:
            m = Measure(
                tags=avg(self.tags) or 0.0,
                tag_samples=len(self.tags),
                fps=avg(self.fps),
                ambiguity=avg(self.amb),
            )
            if self.img:
                m.mean, m.blown, m.crushed, m.contrast = (avg([s[i] for s in self.img]) for i in range(4))
            m.pulse = pulsing(self.frames)
            m.pos_jitter, m.head_jitter, m.pose = pose_jitter(self.poses)
            if self.margins:
                m.margin = avg([a for a, _ in self.margins])
                m.margin_min = min(b for _, b in self.margins)
            m.reproj = avg(self.reprojs)
        return m


POSE_MIN_SAMPLES = 5


def decode_pose2d(raw) -> tuple[float, float, float] | None:
    """WPILib struct:Pose2d (x, y, rotation in rad: 3 little-endian doubles) -> (x, y, rot)."""
    if not isinstance(raw, (bytes, bytearray)) or len(raw) < 24:
        return None
    x, y, r = struct.unpack("<3d", bytes(raw[:24]))
    return (x, y, r) if all(math.isfinite(v) for v in (x, y, r)) else None


def pose_jitter(poses: list[tuple[float, float, float]]):
    """(position std m, heading std deg, mean pose (x, y, deg)) of a robot standing still, or Nones."""
    if len(poses) < POSE_MIN_SAMPLES:
        return None, None, None
    n = len(poses)
    mx = sum(p[0] for p in poses) / n
    my = sum(p[1] for p in poses) / n
    pos = (sum((p[0] - mx) ** 2 + (p[1] - my) ** 2 for p in poses) / n) ** 0.5
    r0 = poses[0][2]  # headings relative to the first one, wrapped (so 179 and -179 deg are close)
    d = [math.remainder(p[2] - r0, 2 * math.pi) for p in poses]
    md = sum(d) / n
    head = math.degrees((sum((v - md) ** 2 for v in d) / n) ** 0.5)
    return pos, head, (mx, my, math.degrees(math.remainder(r0 + md, 2 * math.pi)))


def pulsing(frames: list[float]) -> float | None:
    """How much the picture's brightness swings from frame to frame (std / mean). Lights flicker at
    120 Hz on 60 Hz mains; an exposure shorter than one flicker cycle (8.33 ms) catches each frame
    at a different point of it, and the picture pulses (2026-11-28: LEFT at exposure 18)."""
    if len(frames) < 6:
        return None
    mean = sum(frames) / len(frames)
    if mean < 5:
        return None
    var = sum((b - mean) ** 2 for b in frames) / len(frames)
    return var**0.5 / mean


def picture_problem(m: Measure) -> str:
    """'' if the picture is usable, else why not (washed out / too dark)."""
    if m.mean is None:
        return ""
    if m.mean > MEAN_HI or (m.blown or 0) > BLOWN_MAX:
        return "washed out"
    if m.mean < MEAN_LO or (m.crushed or 0) > CRUSHED_MAX:
        return "too dark"
    if (m.pulse or 0) > PULSE_MAX:
        return "pulsing"
    return ""


MIN_GAIN = 2.0  # score: the new settings must beat "before" by 0.2 tags per frame (or fix a bad picture)
KEY_MIN_GAIN = 0.5  # score: one setting only moves when that's clearly better than its current value


def no_effect(ms: list[Measure]) -> bool:
    """True when trying very different values of one setting changed neither the picture, the
    capture fps nor the tags (2026-11-28: the Thriftiest ignores exposure)."""
    if len(ms) < 3 or any(m.mean is None for m in ms):
        return False  # can't tell without the picture

    def spread(vals):
        vals = [v for v in vals if v is not None]
        return max(vals) - min(vals) if len(vals) >= 2 else 0.0

    return (
        spread([m.mean for m in ms]) < 6.0
        and spread([m.contrast for m in ms]) < 6.0
        and spread([m.blown for m in ms]) < 0.05
        and spread([m.crushed for m in ms]) < 0.05
        and spread([m.fps for m in ms]) < 3.0
        and spread([m.tags for m in ms]) < 0.2
        and spread([m.pulse for m in ms]) < 0.03
    )


def mean_measure(ms: list[Measure]) -> Measure:
    """Average of several cameras' measures (for 'same settings on all cameras')."""

    def avg(vals):
        vals = [v for v in vals if v is not None]
        return sum(vals) / len(vals) if vals else None

    return Measure(
        tags=avg([m.tags for m in ms]) or 0.0,
        tag_samples=sum(m.tag_samples for m in ms),
        fps=avg([m.fps for m in ms]),
        ambiguity=avg([m.ambiguity for m in ms]),
        mean=avg([m.mean for m in ms]),
        blown=avg([m.blown for m in ms]),
        crushed=avg([m.crushed for m in ms]),
        contrast=avg([m.contrast for m in ms]),
        pulse=avg([m.pulse for m in ms]),
        pos_jitter=avg([m.pos_jitter for m in ms]),
        head_jitter=avg([m.head_jitter for m in ms]),
        margin=avg([m.margin for m in ms]),
        margin_min=min((m.margin_min for m in ms if m.margin_min is not None), default=None),
        reproj=avg([m.reproj for m in ms]),
    )


def common_start(befores: list[dict[str, float]]) -> dict[str, float]:
    """One starting point for tuning several cameras to the same settings: the median of each setting."""
    out = {}
    for k in TUNE_KEYS:
        vals = sorted(b[k] for b in befores if k in b)
        if vals:
            out[k] = float(vals[len(vals) // 2])
    return out


def common_ranges(ranges: list[dict[str, Range]]) -> dict[str, Range]:
    """The values every camera accepts (overlap of their ranges)."""
    out: dict[str, Range] = {}
    for k in TUNE_KEYS:
        rs = [r[k] for r in ranges if k in r]
        if rs:
            lo, hi = max(r[0] for r in rs), min(r[1] for r in rs)
            if hi > lo:
                out[k] = (lo, hi, max(r[2] for r in rs))
    return out


# Pose quality (only between settings that decode about the same tags: each part is worth at most
# 0.2-0.3 tags per frame). The robot stands still while tuning, so any pose movement is noise.
JITTER_COST_MAX = 3.0  # 5 cm position std or 6 deg heading std costs the most (0.3 tags per frame)
MARGIN_GOOD = 150.0  # decision margin worth the full bonus (HOTVision drops tags below 35)
REPROJ_BAD_PX = 2.0  # reprojection error (px RMS) that costs the most


def jitter_cost(m: Measure) -> float:
    if m.pos_jitter is None:
        return 0.0
    return min(JITTER_COST_MAX, 60.0 * m.pos_jitter + 0.5 * (m.head_jitter or 0.0))


def score(m: Measure, target_fps: float | None) -> float:
    """Higher is better. Tags first; losing capture fps or a bad picture costs a lot."""
    s = 10.0 * m.tags
    if target_fps and m.fps is not None:
        s -= 40.0 * max(0.0, 0.9 - m.fps / target_fps)  # below 90 % of the configured fps
    if m.ambiguity is not None:
        s -= 2.0 * min(m.ambiguity, 1.0)
    s -= jitter_cost(m)
    if m.margin is not None:
        s += 2.0 * min(m.margin, MARGIN_GOOD) / MARGIN_GOOD
    if m.reproj is not None:
        s -= 2.0 * min(m.reproj / REPROJ_BAD_PX, 1.0)
    if picture_problem(m):
        s -= 100.0  # thrown out, whatever it decodes
    if m.pulse is not None:
        s -= PULSE_COST * min(m.pulse, PULSE_MAX)  # some pulsing costs a little, even when it's not thrown out
    if m.mean is not None:
        s += 2.0 * (m.contrast or 0) / 255.0 - 2.0 * abs(m.mean - 110.0) / 255.0  # tie-breakers
    return s


# ------------------------------------------------------------ search
def _snap(v: float, rng: Range) -> float:
    lo, hi, step = rng
    v = min(max(v, lo), hi)
    v = lo + round((v - lo) / step) * step
    return float(round(v, 3))


class TuneRun:
    """Step-by-step search for one camera.

    Loop: t = next_trial(); if t is None: done. Otherwise apply t (all tuned settings),
    wait SETTLE_S, measure MEASURE_S, then report(score, measure).
    The first trial is the camera's current settings (the "before" measurement);
    the last one re-applies the best settings (the "after" measurement).
    """

    def __init__(self, before: dict[str, float], ranges: dict[str, Range], framerate: float | None = None):
        self.before = {k: float(before[k]) for k in TUNE_KEYS if k in before}
        self.ranges: dict[str, Range] = {}
        for k in self.before:
            rng = ranges.get(k) or fallback_range(k, self.before[k])
            if k == "exposure_time_absolute" and (cap := exposure_cap(framerate)):
                rng = (rng[0], max(rng[0], min(rng[1], cap)), rng[2])
            self.ranges[k] = rng
        self.framerate = framerate
        self.total = 2 + sum(self._planned(k) for k in self.before)
        self.done_trials = 0
        self.key = ""  # setting being tuned now (for the progress text)
        self.best: dict[str, float] = dict(self.before)
        self.before_measure: Measure | None = None
        self.after_measure: Measure | None = None
        self.before_score: float | None = None
        self.after_score: float | None = None
        self.kept_before = False  # True: nothing beat "before" clearly, so the old settings stay
        self.no_effect: list[str] = []  # settings that changed nothing on this camera (skipped)
        self._gen = self._search()
        self._pending: dict | None = None
        self._started = False
        self.finished = False

    @staticmethod
    def _planned(key: str) -> int:
        return 7 if key == "exposure_time_absolute" else 2 if key == "brightness" else 4

    # -- driver API
    def next_trial(self) -> dict[str, float] | None:
        if self.finished:
            return None
        try:
            self._pending = next(self._gen) if not self._started else self._pending
        except StopIteration:
            self.finished = True
            return None
        self._started = True
        return dict(self._pending)

    def report(self, sc: float, m: Measure) -> None:
        self.done_trials += 1
        self._last = (sc, m)
        try:
            self._pending = self._gen.send((sc, m))
        except StopIteration:
            self.finished = True
            self._pending = None

    @property
    def progress(self) -> str:
        what = LABELS.get(self.key, self.key) if self.key else "measuring"
        return f"{what} ({min(self.done_trials + 1, self.total)}/{self.total})"

    # -- the search (a generator: yields settings, receives (score, measure))
    def _search(self):
        cur = dict(self.before)
        sc, m = yield dict(cur)
        self.before_score, self.before_measure = sc, m
        best_sc = sc
        for key in TUNE_KEYS:
            if key not in cur:
                continue
            self.key = key
            rng = self.ranges[key]
            lo, hi, _ = rng
            results: dict[float, float] = {cur[key]: best_sc}
            measures: dict[float, Measure] = {cur[key]: m}

            def trial(v):
                v = _snap(v, rng)
                if v in results:
                    return v, None
                return v, {**cur, key: v}

            # coarse
            if key == "exposure_time_absolute":
                b = max(hi, 1.0)
                a = max(lo, 1.0, b / 20)  # 1/20 of the longest is already very dark
                coarse = [a * (b / a) ** (i / 3) for i in range(4)] if b > a else [a]
                if lo <= FLICKER_SAFE_EXPOSURE <= hi:
                    coarse.append(FLICKER_SAFE_EXPOSURE)  # always try the one exposure that can't pulse
            else:
                d = 0.2 * (hi - lo)
                coarse = [cur[key] - d, cur[key] + d] if key != "brightness" else [cur[key] - d / 2, cur[key] + d / 2]
            for v in coarse:
                v, t = trial(v)
                if t is not None:
                    s, mv = yield t
                    results[v], measures[v] = s, mv
            # a setting that changes nothing (the Thriftiest ignores exposure): leave it alone
            if no_effect(list(measures.values())):
                self.no_effect.append(key)
                continue
            # refine around the best: halfway to its neighbours
            if key != "brightness":
                vals = sorted(results)
                bv = max(results, key=results.get)
                i = vals.index(bv)
                for j in (i - 1, i + 1):
                    if 0 <= j < len(vals):
                        v, t = trial((bv + vals[j]) / 2)
                        if t is not None:
                            s, mv = yield t
                            results[v], measures[v] = s, mv
            # only move away from the current value when it's clearly better (noise isn't a reason)
            bv = max(results, key=results.get)
            if results[bv] >= results[cur[key]] + KEY_MIN_GAIN:
                cur[key] = bv
                best_sc, m = results[bv], measures[bv]
        self.key = ""
        # keep the old settings unless the new ones decode clearly more tags (or fix a bad picture)
        if cur != self.before and best_sc < self.before_score + MIN_GAIN:
            cur = dict(self.before)
        self.kept_before = cur == self.before
        self.best = dict(cur)
        # final: apply the best settings and measure them (the "after")
        sc, m = yield dict(cur)
        self.after_score, self.after_measure = sc, m


# ------------------------------------------------------------ pending (crash safety)
class PendingStore:
    """{device: {camera: {"before": {...}, "time": epoch}}} saved on the laptop until Keep/Undo."""

    def __init__(self, path: Path):
        self.path = Path(path)

    def load(self) -> dict:
        try:
            d = json.loads(self.path.read_text(encoding="utf-8"))
            return d if isinstance(d, dict) else {}
        except (OSError, ValueError):
            return {}

    def _save(self, d: dict) -> None:
        d = {dev: cams for dev, cams in d.items() if cams}
        if not d:
            self.path.unlink(missing_ok=True)
            return
        tmp = self.path.with_suffix(".tmp")
        tmp.write_text(json.dumps(d, indent=1), encoding="utf-8")
        tmp.replace(self.path)

    def add(self, device: str, camera: str, before: dict[str, float]) -> None:
        """Remember the settings from before the first change (a second change keeps the first 'before')."""
        d = self.load()
        cams = d.setdefault(device, {})
        if camera not in cams:
            cams[camera] = {"before": {k: float(v) for k, v in before.items()}, "time": time.time()}
            self._save(d)

    def get(self, device: str, camera: str) -> dict[str, float] | None:
        e = self.load().get(device, {}).get(camera)
        return dict(e["before"]) if e else None

    def remove(self, device: str, camera: str) -> None:
        d = self.load()
        if d.get(device, {}).pop(camera, None) is not None:
            self._save(d)

    def cameras(self, device: str) -> dict[str, dict]:
        return {c: dict(e["before"]) for c, e in self.load().get(device, {}).items()}


def tuned_settings(settings: dict) -> dict[str, float]:
    """Just the tuned keys, as floats."""
    out = {}
    for k in TUNE_KEYS:
        v = settings.get(k)
        if isinstance(v, (int, float)) and not isinstance(v, bool) and math.isfinite(v):
            out[k] = float(v)
    return out


@dataclass
class CameraInfo:
    name: str
    index: str = ""  # device path on the Jetson
    framerate: float | None = None
    settings: dict[str, float] = field(default_factory=dict)


def parse_cameras(api: dict) -> dict[str, CameraInfo]:
    """HOTVision GET /api/cameras -> {name: CameraInfo}."""
    out = {}
    for name, c in (api or {}).items():
        if not isinstance(c, dict):
            continue
        fr = c.get("framerate")
        out[name] = CameraInfo(
            name=name,
            index=str(c.get("index") or ""),
            framerate=float(fr) if isinstance(fr, (int, float)) and fr > 0 else None,
            settings=tuned_settings(c.get("settings") or {}),
        )
    return out
