"""The robot's pit test status (UI-free): what the Pit Test opmode publishes next to its step name.

The 2027 robot code (2027_Biocore_Base TODO: hold-to-run pit test) publishes, under the step
topic's table (default /HOT/Pit/):

    Steps      string[]  every step, once: ["1/6 Intake stow", "2/6 Intake deploy and roll in", ...]
    Step       string    the current step: "2/6 Intake deploy and roll in"
    StepIndex  int       1-based, 0 before the first step
    StepCount  int
    State      string    idle | running | paused | step done | timed out | finished | aborted
    Held       boolean   both triggers (the dead-man) held right now

Holding both triggers runs the steps in order; letting go pauses (motors stop) and holding again
restarts that step from the beginning, so the analysis grades a step's LAST full attempt
(analyze.step_attempt). A step that never ends by itself ends as "timed out"; disabling the
robot partway is "aborted". HOTWire only reads these topics.

Older robot code publishes only Step (with " (running)" / " (stopped)" at the end); then there is
no State and HOTWire works as before (checks start on the step name).
"""

from __future__ import annotations

import re
from dataclasses import dataclass, field

IDLE, RUNNING, PAUSED, STEP_DONE, TIMED_OUT, FINISHED, ABORTED = (
    "idle", "running", "paused", "step done", "timed out", "finished", "aborted",
)  # fmt: skip
STATES = (IDLE, RUNNING, PAUSED, STEP_DONE, TIMED_OUT, FINISHED, ABORTED)
STOP_DELAY_S = 1.0  # after finished / aborted, keep recording this long (NT data arrives in batches)
STEP_NUM_RE = re.compile(r"^\s*(\d+)\s*/\s*(\d+)")


def table_of(step_topic: str) -> str:
    return step_topic.rsplit("/", 1)[0] if "/" in step_topic.strip("/") else ""


def topics(step_topic: str) -> dict[str, str]:
    """{key: topic} for the status topics next to the step topic."""
    t = table_of(step_topic)
    return {
        "step": step_topic,
        "steps": f"{t}/Steps",
        "state": f"{t}/State",
        "held": f"{t}/Held",
        "index": f"{t}/StepIndex",
        "count": f"{t}/StepCount",
    }


def state_topic(step_topic: str) -> str:
    return topics(step_topic)["state"]


def step_number(text: str) -> tuple[int, int] | None:
    """(3, 6) from "3/6 Intake ..." or "3/6"."""
    m = STEP_NUM_RE.match(text or "")
    return (int(m.group(1)), int(m.group(2))) if m else None


def strip_suffix(step: str) -> str:
    """Old robot code adds " (running)" / " (stopped)"."""
    return re.sub(r"\s*\((running|stopped)\)\s*$", "", step or "")


@dataclass
class PitStatus:
    step: str = ""
    state: str = ""  # "" = the robot doesn't publish State (older robot code)
    held: bool | None = None
    index: int = 0
    count: int = 0
    steps: list[str] = field(default_factory=list)

    @classmethod
    def from_values(cls, get) -> "PitStatus":
        """get(key) -> the NT value for a key of topics() (None if not published)."""
        step = get("step")
        state = get("state")
        held = get("held")
        steps = get("steps")
        index, count = get("index"), get("count")
        return cls(
            step=strip_suffix(step) if isinstance(step, str) else "",
            state=state.strip().lower() if isinstance(state, str) else "",
            held=bool(held) if isinstance(held, bool) else None,
            index=int(index) if isinstance(index, (int, float)) and not isinstance(index, bool) else 0,
            count=int(count) if isinstance(count, (int, float)) and not isinstance(count, bool) else 0,
            steps=[s for s in steps if isinstance(s, str)] if isinstance(steps, (list, tuple)) else [],
        )

    def step_label(self) -> str:
        if self.step:
            return self.step
        if self.index and self.count:
            return f"{self.index}/{self.count}"
        return ""

    def banner(self) -> tuple[str, str]:
        """(text, status for the color: pass/warn/fail/running/info)."""
        s = self.step_label()
        n = self.count or len(self.steps)
        if self.state == RUNNING:
            held = " · triggers held" if self.held else ""
            return f"▶  Step {s}    RUNNING{held}", "running"
        if self.state == PAUSED:
            return f"⏸  Step {s}    PAUSED: hold both triggers to restart this step", "warn"
        if self.state == STEP_DONE:
            return f"✓  Step {s}    done", "pass"
        if self.state == TIMED_OUT:
            return f"✖  Step {s}    TIMED OUT: the robot moved on to the next step", "fail"
        if self.state == FINISHED:
            return (f"✓  All {n} steps done" if n else "✓  All steps done"), "pass"
        if self.state == ABORTED:
            return (f"✖  Aborted at step {s} (robot disabled)" if s else "✖  Aborted (robot disabled)"), "fail"
        if self.state == IDLE:
            return "Robot ready: Utility → Pit Test, enable, then hold both triggers", "info"
        if self.state:
            return f"Robot pit test: {self.state}" + (f" · {s}" if s else ""), "info"
        # older robot code: only the step name
        return (f"Robot pit step:  {self.step}" if self.step else ""), "info"


def auto_action(prev_state: str, st: PitStatus, recording: bool) -> str | None:
    """'start' / 'stop' / None: recording starts when the robot starts its first step and stops
    when it finishes or is aborted (only with robot code that publishes State)."""
    if not st.state:
        return None
    if not recording and st.state == RUNNING and prev_state != RUNNING and st.index <= 1:
        return "start"
    if recording and st.state in (FINISHED, ABORTED) and prev_state != st.state:
        return "stop"
    return None


def steps_mismatch(robot_steps: list[str], start_steps: list[str]) -> str:
    """A hint when the checks file's "k/N" steps don't match the robot's step list."""
    if not robot_steps:
        return ""
    totals = {n[1] for s in start_steps if (n := step_number(s))}
    if totals and len(robot_steps) not in totals:
        want = ", ".join(str(t) for t in sorted(totals))
        return (
            f"⚠ The robot has {len(robot_steps)} pit steps, but this checks file expects {want}. "
            "Wrong checks file, or the robot's steps changed?"
        )
    missing = [s for s in start_steps if s and not any(r.startswith(s) for r in robot_steps)]
    if missing:
        return f"⚠ The robot has no step {', '.join(missing[:3])} (checks file and robot steps don't match)."
    return ""
