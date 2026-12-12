"""Motor fault checks for the pit test (UI-free): is any motor faulted or missing?

A faulted motor that just sits there while its partner does the work passes every mechanism
check (the mechanism still gets to its target). So the robot publishes each motor's faults
live, all the time (2027_Biocore_Base `first.lib.subsystems.DeviceFaults`, read-only for us):

    /HOT/Motors/<name>/Faults        string[]  active fault names, e.g. ["RotorFault1"]; [] = none
    /HOT/Motors/<name>/StickyFaults  string[]  faults seen since they were last cleared
    /HOT/Motors/<name>/Connected     boolean   the device answers on CAN

<name> may contain slashes ("Intake/Pivot", "Drive/FrontLeft/Steer"). Every motor is found by
itself (any topic under /HOT/Motors/ that ends in /Faults), so a new motor needs no HOTWire change.
The fault names are CTRE's (Phoenix 6 getFault_<Name>), so they match Tuner X.

One CheckResult "Motor faults" with one line per motor:
    active fault or not connected during the run  fail
    sticky fault                                  warn ("since the last clear")
    an expected motor that isn't published        fail

pit_checks.yaml (optional; without it every motor the robot publishes is checked):

    motors:
      expect: [Intake/Pivot, Shooter/Flywheel]  # a missing motor fails
    # motors: false                             # no motor fault checks

Strings in a recording: string[] values are stored joined with ", " (recorder.py), so
"" means no faults.
"""

from __future__ import annotations

import time
from dataclasses import dataclass, field

ROOT = "/HOT/Motors"
KEYS = ("Faults", "StickyFaults", "Connected")
MOTOR_KEYS = {"expect"}
DISCOVER_S = 1.0  # after recording starts, wait this long for the motors' topics to be announced
NAME = "Motor faults"


@dataclass
class MotorCheckCfg:
    enabled: bool = True
    expect: list[str] = field(default_factory=list)


def parse(raw, errors: list[str]) -> MotorCheckCfg:
    """The `motors:` section of pit_checks.yaml (None = defaults, false = off)."""
    if raw is None or raw is True:
        return MotorCheckCfg()
    if raw is False:
        return MotorCheckCfg(enabled=False)
    if not isinstance(raw, dict):
        errors.append("'motors' must be a mapping (expect) or false")
        return MotorCheckCfg()
    cfg = MotorCheckCfg()
    bad = set(map(str, raw)) - MOTOR_KEYS
    if bad:
        errors.append(f"motors: unknown key(s) {sorted(bad)}")
    exp = raw.get("expect")
    if exp is not None:
        if isinstance(exp, (list, tuple)):
            cfg.expect = [str(m).strip().strip("/") for m in exp if str(m).strip()]
        else:
            errors.append("motors: expect must be a list of motor names, e.g. [Intake/Pivot]")
    return cfg


# ------------------------------------------------------------ topics
def motors_in_topics(names) -> list[str]:
    """Motor names from NT topic names: anything under /HOT/Motors/ that has a Faults topic."""
    out = set()
    pre, suf = ROOT + "/", "/Faults"
    for n in names:
        if n.startswith(pre) and n.endswith(suf) and len(n) > len(pre) + len(suf):
            out.add(n[len(pre) : -len(suf)])
    return sorted(out)


def topics_for(motors: list[str]) -> list[str]:
    return [f"{ROOT}/{m}/{k}" for m in motors for k in KEYS]


def motors_in_recording(rec: dict) -> list[str]:
    """Motors with data in a recording (for re-analyzing a saved recording.csv)."""
    return [m for m in motors_in_topics(rec) if rec.get(f"{ROOT}/{m}/Faults")]


def names(value) -> list[str]:
    """Fault names from a recorded value: a list (live) or "A, B" (joined / from recording.csv)."""
    if isinstance(value, (list, tuple)):
        return [str(v) for v in value if str(v)]
    if isinstance(value, str):
        return [s.strip() for s in value.split(",") if s.strip()]
    return []


def live_status(topic_names, get) -> tuple[int, list[str]]:
    """For the header badge: (number of motors, problems like "Shooter/Flywheel2: RotorFault1").
    topic_names: the NT topics known now; get(topic) -> current value."""
    motors = motors_in_topics(topic_names)
    problems = []
    for m in motors:
        if get(f"{ROOT}/{m}/Connected") is False:
            problems.append(f"{m}: not connected")
        elif active := names(get(f"{ROOT}/{m}/Faults")):
            problems.append(f"{m}: {', '.join(active)}")
    return len(motors), problems


# ------------------------------------------------------------ recording (live)
class MotorWatch:
    """While a pit test records: find the motors (topics-only subscription), then record their
    fault topics with a 2nd Recorder. stop() drops every subscription (rule 7)."""

    def __init__(self, nt, cfg: MotorCheckCfg):
        self.nt, self.cfg = nt, cfg
        self.motors: list[str] | None = None  # None = still looking
        self.rec = None
        self.t0 = 0.0
        self._disc_uid = None
        self._wall0 = 0.0

    def start(self, t0: float) -> None:
        self.t0 = t0
        self._wall0 = time.time()
        self._disc_uid = self.nt.subscribe([ROOT + "/"], prefix=True, topics_only=True)

    def tick(self) -> str:
        """Call while recording; returns a log line once the motors are found."""
        if self.motors is not None or time.time() - self._wall0 < DISCOVER_S:
            return ""
        from hotwire.pitcheck.recorder import Recorder

        found = motors_in_topics(t.name for t in self.nt.topics())
        self._unsubscribe()
        self.motors = sorted(set(found) | set(self.cfg.expect))
        if self.motors:
            self.rec = Recorder(self.nt, topics_for(self.motors))
            self.rec.start()
            self.t0 = self.rec.t_start_us / 1e6
        return f"Pit test: checking {len(found)} motor(s) for faults" if found else (
            "Pit test: the robot doesn't publish motor faults (HOT/Motors/<name>/Faults)"
        )

    def snapshot(self) -> dict:
        return self.rec.snapshot() if self.rec is not None else {}

    def _unsubscribe(self) -> None:
        if self._disc_uid is not None:
            self.nt.unsubscribe(self._disc_uid)
            self._disc_uid = None

    def stop(self) -> dict:
        """Stops everything; returns the motor recording."""
        self._unsubscribe()
        data = {}
        if self.rec is not None:
            self.rec.stop()
            data = self.rec.snapshot()
            self.rec = None
        return data


# ------------------------------------------------------------ analysis
def _in(ser, t0: float, t1: float):
    """Samples from t0 to t1, plus the value held at t0."""
    held = [p for p in ser if p[0] <= t0]
    inside = [p for p in ser if t0 < p[0] <= t1]
    return ([held[-1]] if held else []) + inside


def analyze_motors(cfg: MotorCheckCfg, rec: dict, motors: list[str] | None, t0: float, t1: float, final: bool) -> list:
    """One CheckResult "Motor faults" (empty list when turned off).

    motors: the motors to check (None = still looking for them, live only)."""
    from hotwire.pitcheck.analyze import Metric
    from hotwire.pitcheck.cameras import _result

    if not cfg.enabled:
        return []
    if motors is None:
        if final:
            m = Metric(f"{ROOT}/", "motors", None, "", "warn", "recording stopped before the motors were checked")
            return [_result(NAME, [m], t0, t1, True, m.detail)]
        return [_result(NAME, [], t0, t1, False, "looking for motors on NetworkTables…")]
    if not motors:
        m = Metric(f"{ROOT}/", "motors", None, "", "info",
                   "the robot doesn't publish motor faults (HOT/Motors/<name>/Faults): older robot code?")
        return [_result(NAME, [m], t0, t1, final, m.detail)]

    ms: list = []
    problems: list[str] = []
    for motor in motors:
        base = f"{ROOT}/{motor}"
        faults = _in(rec.get(f"{base}/Faults", []), t0, t1)
        con = _in(rec.get(f"{base}/Connected", []), t0, t1)
        sticky = _in(rec.get(f"{base}/StickyFaults", []), t0, t1)
        if not faults and not con:
            ms.append(Metric(f"{base}/Faults", motor, None, "no faults", "fail", "not on NetworkTables (motor missing?)"))
            problems.append(f"{motor}: not published")
            continue
        active: list[str] = []
        first_at = None
        for t, v in faults:
            for n in names(v):
                if n not in active:
                    active.append(n)
                    first_at = t if first_at is None else first_at
        lost = [t for t, v in con if isinstance(v, (int, float)) and not v]
        if lost:
            detail = f"not connected (CAN) at {max(lost[0] - t0, 0.0):.1f} s"
            ms.append(Metric(f"{base}/Connected", motor, 0.0, "connected", "fail", detail))
            problems.append(f"{motor}: not connected")
            continue
        if active:
            when = "the whole test" if first_at is not None and first_at <= t0 else f"from {first_at - t0:.1f} s"
            detail = f"{', '.join(active)} ({when})"
            ms.append(Metric(f"{base}/Faults", motor, float(len(active)), "no faults", "fail", detail))
            problems.append(f"{motor}: {', '.join(active)}")
            continue
        last_sticky = names(sticky[-1][1]) if sticky else []
        if last_sticky:
            ms.append(Metric(f"{base}/StickyFaults", motor, 0.0, "no faults", "warn",
                             f"sticky: {', '.join(last_sticky)} (happened since the faults were last cleared)"))
            continue
        ms.append(Metric(f"{base}/Faults", motor, 0.0, "no faults", "pass"))

    if problems:
        note = problems[0] + (f" (+{len(problems) - 1} more)" if len(problems) > 1 else "")
    else:
        warns = [m for m in ms if m.status == "warn"]
        note = f"{len(motors)} motors OK" + (f", {len(warns)} with sticky faults" if warns else "")
    return [_result(NAME, ms, t0, t1, final, note)]
