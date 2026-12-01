"""Camera checks for the pit test (UI-free): are all cameras alive and healthy?

While a pit test records, the Pit Test tab also records HOTVision's camera health topics and the
Jetson's heartbeat / events (NT, read-only), and opens each camera's overlay stream for a few
seconds to see that pictures really arrive. This module turns that into one result per camera
plus one for HOTVision / the Jetson, in the same form as the motor checks (CheckResult), so they
show in the results tree and in report.txt / report.json.

Per camera (`/HOTVision/<cam>/...`):
    connected        `connected` stays true the whole time (fails if it's ever false or missing)
    capture fps      lowest `capture_fps` >= `min_fps`
    restarts         `status/restarts` doesn't go up (HOTVision restarted the camera)
    frame age        `status/frame_age_s` <= `max_frame_age_s` (frames stalled)
    stream           frames arrive at >= STREAM_MIN_FPS (fail); frozen, black or washed out picture (warn)
HOTVision / Jetson:
    heartbeat        `heartbeat/seq` keeps going up (HOTVision is running)
    USB disconnects  `events/usb_disconnects` doesn't go up
    throttled        `heartbeat/throttled` never true (warn)
    events           HOTVision events during the recording (info, listed in the note)
The `status/` and heartbeat topics come from HOTVision's jetson-heartbeat branch: without them,
those lines are skipped (or shown as info), the rest still works.

pit_checks.yaml (optional; without it, every camera HOTVision publishes is checked):

    cameras:
      expect: [FRONT, LEFT, BACK_LEFT, BACK_RIGHT]  # a missing camera fails
      min_fps: 30          # lowest capture fps allowed
      max_frame_age_s: 1.0
      stream: true         # also open each camera's stream for a few seconds
    # cameras: false       # no camera checks
"""

from __future__ import annotations

from dataclasses import dataclass, field

NT_ROOT = "/HOTVision"
NOT_PIPELINES = {"status"}  # camera subtables that aren't pipelines
CAM_KEYS = ["connected", "capture_fps", "status/connected", "status/fps", "status/frame_age_s", "status/restarts"]
JETSON_KEYS = [
    "heartbeat/seq",
    "heartbeat/throttled",
    "heartbeat/vin_min_v",
    "events/usb_disconnects",
    "events/event_count",
    "events/last_event",
]
CAMERA_KEYS = {"expect", "min_fps", "max_frame_age_s", "stream"}
DISCOVER_S = 1.0  # after recording starts, wait this long for HOTVision's topics to be announced
STREAM_S = 4.0  # each camera's stream is watched this long
STREAM_MIN_FPS = 5.0
JETSON_NAME = "HOTVision (Jetson)"


@dataclass
class CameraCheckCfg:
    enabled: bool = True
    expect: list[str] = field(default_factory=list)
    min_fps: float = 30.0
    max_frame_age_s: float = 1.0
    stream: bool = True


def parse(raw, errors: list[str]) -> CameraCheckCfg:
    """The `cameras:` section of pit_checks.yaml (None = defaults, false = off)."""
    if raw is None or raw is True:
        return CameraCheckCfg()
    if raw is False:
        return CameraCheckCfg(enabled=False)
    if not isinstance(raw, dict):
        errors.append("'cameras' must be a mapping (expect, min_fps, max_frame_age_s, stream) or false")
        return CameraCheckCfg()
    cfg = CameraCheckCfg()
    bad = set(map(str, raw)) - CAMERA_KEYS
    if bad:
        errors.append(f"cameras: unknown key(s) {sorted(bad)}")
    exp = raw.get("expect")
    if exp is not None:
        if isinstance(exp, (list, tuple)):
            cfg.expect = [str(c).strip() for c in exp if str(c).strip()]
        else:
            errors.append("cameras: expect must be a list of camera names, e.g. [FRONT, LEFT]")
    for key in ("min_fps", "max_frame_age_s"):
        if key in raw:
            try:
                setattr(cfg, key, float(raw[key]))
            except (TypeError, ValueError):
                errors.append(f"cameras: {key} must be a number")
    if "stream" in raw:
        cfg.stream = bool(raw["stream"])
    return cfg


# ------------------------------------------------------------ topics
def cameras_in_topics(names) -> dict[str, list[str]]:
    """{camera: [pipelines]} from NT topic names. Only cameras with a 'connected' topic count:
    HOTVision also publishes a merged 'BACK' entry that has no camera or stream."""
    cams: dict[str, list[str]] = {}
    real: set[str] = set()
    for name in names:
        parts = name.split("/")
        if len(parts) >= 4 and "/" + parts[1] == NT_ROOT:
            cam = parts[2]
            if cam in ("heartbeat", "events"):
                continue
            pipes = cams.setdefault(cam, [])
            if len(parts) == 4 and parts[3] == "connected":
                real.add(cam)
            if len(parts) >= 5 and parts[3] not in NOT_PIPELINES and parts[3] not in pipes:
                pipes.append(parts[3])
    return {c: p for c, p in cams.items() if c in real}


def stream_pipeline(pipes: list[str]) -> str | None:
    """The overlay stream to watch: apriltag if there is one (rule 5: never /raw)."""
    if not pipes:
        return None
    return "apriltag" if "apriltag" in pipes else pipes[0]


def topics_for(cams: list[str]) -> list[str]:
    return [f"{NT_ROOT}/{c}/{k}" for c in cams for k in CAM_KEYS] + [f"{NT_ROOT}/{k}" for k in JETSON_KEYS]


def cameras_in_recording(rec: dict) -> list[str]:
    """Cameras with data in a recording (for re-analyzing a saved recording.csv)."""
    return sorted(c for c in cameras_in_topics(rec) if rec.get(f"{NT_ROOT}/{c}/connected"))


# ------------------------------------------------------------ stream results
@dataclass
class StreamResult:
    pipeline: str = ""
    frames: int = 0
    fps: float = 0.0
    brightness: float = 0.0
    dark: bool = False
    washed: bool = False
    frozen: bool = False
    error: str = ""
    seconds: float = 0.0
    done: bool = False

    @staticmethod
    def from_stats(pipeline: str, st, seconds: float) -> StreamResult:
        """From a streams.StreamStats after watching the stream for `seconds`."""
        fps = st.frames / seconds if seconds > 0 else 0.0
        return StreamResult(
            pipeline, st.frames, round(fps, 1), round(st.brightness, 1), st.dark, st.washed, st.frozen,
            st.error if not st.frames else "", round(seconds, 1), True,
        )


# ------------------------------------------------------------ analysis
def _in(ser, t0: float, t1: float):
    """Samples from t0 to t1, plus the value held at t0."""
    held = [p for p in ser if p[0] <= t0]
    inside = [p for p in ser if t0 < p[0] <= t1]
    return ([held[-1]] if held else []) + inside


def _nums(ser) -> list[float]:
    return [float(v) for _, v in ser if isinstance(v, (int, float))]


def _result(name: str, metrics, t0, t1, final: bool, note: str = "", plot: dict | None = None):
    from hotwire.pitcheck.analyze import CheckResult, worst  # here: config imports this module
    from hotwire.pitcheck.config import Check

    statuses = [m.status for m in metrics]
    if final:
        status = worst(statuses)
        status = "warn" if status == "pending" else status
    else:
        status = "fail" if "fail" in statuses else "running"
    return CheckResult(Check(name, None, max(t1 - t0, 0.0), plot or {}), status, t0, t1, list(metrics), note)


def analyze_cameras(
    cfg: CameraCheckCfg,
    rec: dict,
    cams: list[str] | None,
    streams: dict[str, StreamResult] | None,
    t0: float,
    t1: float,
    final: bool,
) -> list:
    """One CheckResult per camera, plus one for HOTVision / the Jetson.

    cams: the cameras to check (None = still looking for them, live only).
    streams: stream results per camera (None = no stream check, e.g. a saved recording).
    t0, t1: the part of the recording to judge (server time, s)."""
    from hotwire.pitcheck.analyze import Metric

    if not cfg.enabled:
        return []
    if cams is None:
        if final:
            m = Metric(f"{NT_ROOT}/", "cameras", None, "", "warn", "recording stopped before the cameras were checked")
            return [_result("Cameras", [m], t0, t1, True, m.detail)]
        return [_result("Cameras", [], t0, t1, False, "looking for cameras on NetworkTables…")]
    out = []
    if not cams:
        m = Metric(f"{NT_ROOT}/", "cameras", 0, ">= 1", "fail", "no cameras on NetworkTables: is HOTVision running?")
        return [_result("Cameras", [m], t0, t1, final, m.detail)]

    for cam in cams:
        base = f"{NT_ROOT}/{cam}"
        ms: list = []
        note = ""
        con_t = f"{base}/connected"
        con = _in(rec.get(con_t, []) or rec.get(f"{base}/status/connected", []), t0, t1)
        if not con:
            ms.append(Metric(con_t, "connected", None, "always", "fail", "not on NetworkTables (camera missing?)"))
            note = "camera not found"
        else:
            lost = [t for t, v in con if not v]
            ok = not lost
            ms.append(
                Metric(con_t, "connected", 1.0 if ok else 0.0, "always", "pass" if ok else "fail",
                       "" if ok else f"disconnected at {lost[0] - t0:.1f} s")
            )
            if lost:
                note = "camera disconnected"
        fps = _nums(_in(rec.get(f"{base}/capture_fps", []), t0, t1))
        if fps:
            low = min(fps)
            ms.append(
                Metric(f"{base}/capture_fps", "capture fps", low, f">= {cfg.min_fps:g}",
                       "pass" if low >= cfg.min_fps else "fail", "lowest during the test")
            )
        restarts = _nums(_in(rec.get(f"{base}/status/restarts", []), t0, t1))
        if restarts:
            rise = restarts[-1] - restarts[0]
            ms.append(
                Metric(f"{base}/status/restarts", "restarts", rise, "0", "pass" if rise <= 0 else "fail",
                       "HOTVision restarted the camera" if rise > 0 else "")
            )
        age = _nums(_in(rec.get(f"{base}/status/frame_age_s", []), t0, t1))
        if age:
            worst_age = max(age)
            ms.append(
                Metric(f"{base}/status/frame_age_s", "frame age s", worst_age, f"<= {cfg.max_frame_age_s:g}",
                       "pass" if worst_age <= cfg.max_frame_age_s else "fail",
                       "frames stopped for a while" if worst_age > cfg.max_frame_age_s else "")
            )
        if cfg.stream and streams is not None:
            ms.append(_stream_metric(base, streams.get(cam), final))
        if not note:
            bad = [m for m in ms if m.status == "fail"]
            note = (bad[0].detail or f"{bad[0].kind} failed") if bad else ""
        plot = {f"{base}/capture_fps": {"min": cfg.min_fps}} if fps else {}
        out.append(_result(f"Camera {cam}", ms, t0, t1, final, note, plot))

    out.append(_jetson(rec, t0, t1, final))
    return out


def _stream_metric(base: str, s: StreamResult | None, final: bool):
    from hotwire.pitcheck.analyze import Metric

    topic = f"{base}/stream"
    if s is None:
        return Metric(topic, "stream fps", None, f">= {STREAM_MIN_FPS:g}", "warn" if final else "pending",
                      "stream not checked (recording too short?)" if final else "checking the stream…")
    if not s.done:
        return Metric(topic, "stream fps", None, f">= {STREAM_MIN_FPS:g}", "pending", "checking the stream…")
    where = f"/stream/{base.rsplit('/', 1)[1]}/{s.pipeline}"
    if s.frames == 0:
        why = s.error or f"no pictures in {s.seconds:g} s"
        return Metric(topic, "stream fps", 0.0, f">= {STREAM_MIN_FPS:g}", "fail", f"{why} ({where})")
    if s.fps < STREAM_MIN_FPS:
        return Metric(topic, "stream fps", s.fps, f">= {STREAM_MIN_FPS:g}", "fail", f"pictures too slow ({where})")
    if s.frozen:
        return Metric(topic, "stream fps", s.fps, "picture moves", "warn", f"picture didn't change for 3 s: frozen? ({where})")
    if s.dark or s.washed:
        what = "picture black (lens covered?)" if s.dark else "picture washed out"
        return Metric(topic, "stream fps", s.fps, "picture OK", "warn", f"{what}, brightness {s.brightness:.0f}")
    return Metric(topic, "stream fps", s.fps, f">= {STREAM_MIN_FPS:g}", "pass", f"brightness {s.brightness:.0f}")


def _jetson(rec: dict, t0: float, t1: float, final: bool):
    from hotwire.pitcheck.analyze import Metric

    ms: list = []
    seq_t = f"{NT_ROOT}/heartbeat/seq"
    seq = _nums(_in(rec.get(seq_t, []), t0, t1))
    if not seq:
        ms.append(Metric(seq_t, "heartbeat", None, "moving", "info", "not published (jetson-heartbeat branch not on the Jetson?)"))
    elif len(seq) < 2:
        ms.append(Metric(seq_t, "heartbeat", seq[0], "moving", "warn" if final else "pending", "only one heartbeat"))
    else:
        moving = seq[-1] > seq[0]
        ms.append(Metric(seq_t, "heartbeat", seq[-1] - seq[0], "moving", "pass" if moving else "fail",
                         "" if moving else "heartbeat stopped: HOTVision hung?"))
    usb_t = f"{NT_ROOT}/events/usb_disconnects"
    usb = _nums(_in(rec.get(usb_t, []), t0, t1))
    if usb:
        rise = usb[-1] - usb[0]
        ms.append(Metric(usb_t, "USB disconnects", rise, "0", "pass" if rise <= 0 else "fail",
                         f"{usb[-1]:.0f} since HOTVision started"))
    thr_t = f"{NT_ROOT}/heartbeat/throttled"
    thr = _nums(_in(rec.get(thr_t, []), t0, t1))
    if thr:
        hot = max(thr) > 0
        ms.append(Metric(thr_t, "throttled", max(thr), "never", "warn" if hot else "pass",
                         "the Jetson slowed down (heat or power)" if hot else ""))
    vin_t = f"{NT_ROOT}/heartbeat/vin_min_v"
    vin = _nums(_in(rec.get(vin_t, []), t0, t1))
    if vin:
        ms.append(Metric(vin_t, "lowest input V", min(vin), "", "info"))
    events = [v for t, v in rec.get(f"{NT_ROOT}/events/last_event", []) if t0 < t <= t1 and isinstance(v, str) and v]
    note = ""
    if events:
        ms.append(Metric(f"{NT_ROOT}/events/last_event", "events", float(len(events)), "", "info", events[-1]))
        note = f"{len(events)} HOTVision event(s), last: {events[-1]}"
    bad = [m for m in ms if m.status == "fail"]
    if bad:
        note = bad[0].detail or note
    plot = {usb_t: {}} if usb else {}
    return _result(JETSON_NAME, ms, t0, t1, final, note, plot)
