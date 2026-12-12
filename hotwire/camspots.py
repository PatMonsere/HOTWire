"""Camera tuning across several spots on the field (UI-free).

The students drive the robot to a number of spots (3-6) and press "Measure spot k".
At every spot each camera is measured with the SAME fixed list of settings
("slots"): slot 0 is the camera's own settings, the others vary exposure and gain
most, plus a little gamma and contrast. After the last spot each camera gets the
slot whose worst spot is best:

    shortfall(slot, spot) = (best score at that spot - slot's score) / best score at that spot

so 0 % = the best this camera did there, 30 % = 30 % worse than the best there.
A slot's "worst" is its largest shortfall over the spots, "average" the mean.
Rank by worst (default; ties by average) or by average. A spot where the camera
saw no tags with any setting doesn't count for it; a washed-out, too dark or
pulsing picture counts as 100 % short. The camera only changes when the chosen
slot beats its own settings by SPOT_MIN_GAIN (5 percentage points).

"Same settings on all cameras": every slot is sent to every camera; per spot the
shortfall is the mean over the cameras that saw tags there.

Between spots every camera is back on its own settings (each spot ends by putting
them back and measuring them again, which also shows how noisy the measures are).

The report (report.html / report.csv / report.json) shows, for every camera at every
spot, every slot's settings, measures and score, and the ranking.
"""

from __future__ import annotations

import csv
import html
import json
import statistics
import time
from dataclasses import dataclass, field
from datetime import datetime
from pathlib import Path

from hotwire import camtune as ct

SPOT_MIN_GAIN = 0.05  # the chosen settings must beat the camera's own by 5 percentage points
NO_TAGS = 0.1  # fewer tags per frame than this with every setting: the spot doesn't count for that camera
RANKS = {"worst": "Worst spot", "average": "Average"}


# ------------------------------------------------------------ candidate settings
def candidates(before: dict[str, float], ranges: dict[str, ct.Range], framerate: float | None) -> list[dict]:
    """The fixed list of settings tried at every spot (not including `before` itself).

    Exposure x gain around the current values (exposure 50 %, 75 %, 100 %, 150 % and the
    flicker-safe 83; gain 70 %, 100 %, 140 %), then gamma and contrast a little up and down."""
    before = {k: float(v) for k, v in before.items() if k in ct.TUNE_KEYS}
    rng: dict[str, ct.Range] = {}
    for k, v in before.items():
        r = ranges.get(k) or ct.fallback_range(k, v)
        if k == "exposure_time_absolute" and (cap := ct.exposure_cap(framerate)):
            r = (r[0], max(r[0], min(r[1], cap)), r[2])
        rng[k] = r
    exp_key, gain_key = "exposure_time_absolute", "gain"
    exps = [None]
    if exp_key in before:
        e = before[exp_key]
        exps = [e * 0.5, e * 0.75, e, e * 1.5, ct.FLICKER_SAFE_EXPOSURE]
    gains = [None]
    if gain_key in before:
        g = before[gain_key]
        gains = [g * 0.7, g, g * 1.4]
    out: list[dict] = []
    seen = {tuple(sorted(before.items()))}

    def add(changes: dict):
        t = dict(before)
        for k, v in changes.items():
            if v is not None and k in rng:
                t[k] = ct._snap(v, rng[k])
        key = tuple(sorted(t.items()))
        if key not in seen:
            seen.add(key)
            out.append(t)

    for e in exps:
        for g in gains:
            add({exp_key: e, gain_key: g})
    for k in ("gamma", "contrast"):
        if k in before:
            lo, hi, _ = rng[k]
            d = 0.15 * (hi - lo)
            add({k: before[k] - d})
            add({k: before[k] + d})
    return out


# ------------------------------------------------------------ results
@dataclass
class Trial:
    settings: dict[str, float]
    measure: ct.Measure
    score: float


@dataclass
class Spot:
    index: int  # 1..n
    time: float
    trials: dict[str, list[Trial | None]] = field(default_factory=dict)  # cam -> per slot
    again: dict[str, Trial] = field(default_factory=dict)  # own settings measured again at the end

    def pose(self) -> tuple[float, float, float] | None:
        """Where the robot was: the median of the cameras' own-settings poses (else of every try's)."""
        ps = [t[0].measure.pose for t in self.trials.values() if t and t[0] is not None and t[0].measure.pose]
        if not ps:
            ps = [x.measure.pose for t in self.trials.values() for x in t if x is not None and x.measure.pose]
        if not ps:
            return None
        return tuple(statistics.median(p[i] for p in ps) for i in range(3))  # type: ignore[return-value]


def shortfalls(trials: list[Trial | None]) -> list[float | None] | None:
    """Per slot: how much worse than the best slot at this spot (0..1). None = the spot doesn't count
    (no tags with any setting)."""
    ok = [t for t in trials if t is not None]
    if not ok or max(t.measure.tags for t in ok) < NO_TAGS:
        return None
    usable = [t.score for t in ok if not ct.picture_problem(t.measure)]
    if not usable:
        return [None if t is None else 1.0 for t in trials]
    best = max(usable)
    den = max(best, 1.0)
    return [
        None if t is None else 1.0 if ct.picture_problem(t.measure) else min(1.0, max(0.0, (best - t.score) / den))
        for t in trials
    ]


@dataclass
class Row:
    """One slot's ranking for one camera (or the group)."""

    slot: int
    per_spot: dict[int, float | None]  # spot -> shortfall (None = didn't count)
    worst: float | None
    avg: float | None

    def key(self, rank: str):
        big = 9.0
        w = big if self.worst is None else self.worst
        a = big if self.avg is None else self.avg
        return (w, a) if rank == "worst" else (a, w)


@dataclass
class Choice:
    cam: str
    slot: int
    settings: dict[str, float]
    changed: bool
    row: Row | None
    own: Row | None
    reason: str


def _row(slot: int, per_spot: dict[int, float | None]) -> Row:
    vals = [v for v in per_spot.values() if v is not None]
    return Row(slot, per_spot, max(vals) if vals else None, sum(vals) / len(vals) if vals else None)


def pct(v: float | None) -> str:
    return "-" if v is None else f"{v * 100:.0f} %"


class SpotSession:
    """Multi-spot tuning: the slots, the spots measured so far, the ranking and the report."""

    def __init__(
        self,
        cams: dict[str, ct.CameraInfo],
        ranges: dict[str, dict[str, ct.Range]],
        n_spots: int,
        same: bool = False,
        rank: str = "worst",
        device: str = "",
    ):
        self.cams = sorted(cams)
        self.n_spots = n_spots
        self.same = same and len(cams) > 1
        self.rank = rank if rank in RANKS else "worst"
        self.device = device
        self.started = time.time()
        self.stamp = datetime.now().strftime("%Y-%m-%d_%H-%M-%S")
        self.own = {c: dict(cams[c].settings) for c in self.cams}
        self.framerates = {c: cams[c].framerate for c in self.cams}
        if self.same:
            start = ct.common_start(list(self.own.values()))
            rng = ct.common_ranges([ranges.get(c) or {} for c in self.cams])
            fr = min((f for f in self.framerates.values() if f), default=None)
            shared = candidates(start, rng, fr)
            if start not in shared:
                shared.insert(0, start)
            self.slots = {c: [self.own[c]] + [dict(t) for t in shared] for c in self.cams}
        else:
            self.slots = {
                c: [self.own[c]] + candidates(self.own[c], ranges.get(c) or {}, self.framerates[c]) for c in self.cams
            }
        self.spots: dict[int, Spot] = {}

    # -- spots
    def next_spot(self) -> int:
        for i in range(1, self.n_spots + 1):
            if i not in self.spots:
                return i
        return self.n_spots + 1

    @property
    def complete(self) -> bool:
        return len(self.spots) >= self.n_spots

    def n_slots(self) -> int:
        return max(len(v) for v in self.slots.values())

    def spot_iter(self, index: int) -> SpotIter:
        return SpotIter(self, index)

    # -- ranking
    def rows(self, cam: str) -> list[Row]:
        per_slot: list[dict[int, float | None]] = [dict() for _ in self.slots[cam]]
        for i, sp in sorted(self.spots.items()):
            sf = shortfalls(sp.trials.get(cam, []))
            for s in range(len(per_slot)):
                per_slot[s][i] = None if sf is None or s >= len(sf) else sf[s]
        return [_row(s, d) for s, d in enumerate(per_slot)]

    def group_rows(self) -> list[Row]:
        """Same settings: per spot, the mean shortfall over the cameras that saw tags there.
        Slot 0 is each camera's own settings (the baseline)."""
        n = self.n_slots()
        per_slot: list[dict[int, float | None]] = [dict() for _ in range(n)]
        for i, sp in sorted(self.spots.items()):
            sfs = [shortfalls(sp.trials.get(c, [])) for c in self.cams]
            for s in range(n):
                vals = [sf[s] for sf in sfs if sf is not None and s < len(sf) and sf[s] is not None]
                per_slot[s][i] = sum(vals) / len(vals) if vals else None
        return [_row(s, d) for s, d in enumerate(per_slot)]

    def _better(self, row: Row, own: Row) -> bool:
        a, b = (row.worst, own.worst) if self.rank == "worst" else (row.avg, own.avg)
        return a is not None and b is not None and a <= b - SPOT_MIN_GAIN

    def choose(self) -> dict[str, Choice]:
        out: dict[str, Choice] = {}
        if self.same:
            rows = self.group_rows()
            own = rows[0]
            cands = [r for r in rows[1:] if r.worst is not None]
            best = min(cands, key=lambda r: r.key(self.rank)) if cands else None
            changed = best is not None and self._better(best, own)
            if best is None:
                why = "no camera saw tags at any spot"
            elif changed:
                why = f"{RANKS[self.rank].lower()} shortfall {pct(self._metric(best))} (own settings {pct(self._metric(own))})"
            else:
                why = f"not clearly better than each camera's own settings ({pct(self._metric(best))} vs {pct(self._metric(own))})"
            for c in self.cams:
                slot = best.slot if changed and best else 0
                out[c] = Choice(c, slot, dict(self.slots[c][slot]), changed, best, own, why)
            return out
        for c in self.cams:
            rows = self.rows(c)
            own = rows[0]
            cands = [r for r in rows if r.worst is not None]
            if not cands:
                out[c] = Choice(c, 0, dict(self.own[c]), False, None, own, "saw no tags at any spot: kept its settings")
                continue
            best = min(cands, key=lambda r: r.key(self.rank))
            changed = best.slot != 0 and self._better(best, own)
            if changed:
                why = f"{RANKS[self.rank].lower()} shortfall {pct(self._metric(best))} (own settings {pct(self._metric(own))})"
            elif best.slot == 0:
                why = "its own settings were the best"
            else:
                why = f"not clearly better than its own settings ({pct(self._metric(best))} vs {pct(self._metric(own))})"
            slot = best.slot if changed else 0
            out[c] = Choice(c, slot, dict(self.slots[c][slot]), changed, best, own, why)
        return out

    def _metric(self, r: Row | None) -> float | None:
        if r is None:
            return None
        return r.worst if self.rank == "worst" else r.avg

    # -- files
    def profile(self, choices: dict[str, Choice]) -> dict:
        """Field profile (camera_settings/<event>_field.json): Restore from file accepts it."""
        return {
            "device": self.device,
            "time": datetime.now().isoformat(timespec="seconds"),
            "kind": "field profile",
            "spots": len(self.spots),
            "rank": self.rank,
            "same_settings": self.same,
            "cameras": {c: ch.settings for c, ch in sorted(choices.items())},
        }

    def to_dict(self, choices: dict[str, Choice] | None = None) -> dict:
        choices = choices if choices is not None else self.choose()

        def trial(t: Trial | None):
            if t is None:
                return None
            return {"settings": t.settings, "score": round(t.score, 3), "measure": t.measure.to_dict(),
                    "picture": ct.picture_problem(t.measure)}

        def row(r: Row | None):
            if r is None:
                return None
            return {"slot": r.slot, "worst": r.worst, "average": r.avg, "per_spot": {str(k): v for k, v in r.per_spot.items()}}

        return {
            "device": self.device,
            "started": datetime.fromtimestamp(self.started).isoformat(timespec="seconds"),
            "spots_planned": self.n_spots,
            "rank": self.rank,
            "same_settings": self.same,
            "spots": {
                str(i): {
                    "time": datetime.fromtimestamp(sp.time).isoformat(timespec="seconds"),
                    "pose": sp.pose(),
                    "cameras": {c: [trial(t) for t in ts] for c, ts in sp.trials.items()},
                    "again": {c: trial(t) for c, t in sp.again.items()},
                }
                for i, sp in sorted(self.spots.items())
            },
            "slots": self.slots,
            "ranking": {c: [row(r) for r in self.rows(c)] for c in self.cams},
            "group_ranking": [row(r) for r in self.group_rows()] if self.same else None,
            "choices": {
                c: {"slot": ch.slot, "changed": ch.changed, "settings": ch.settings, "reason": ch.reason}
                for c, ch in choices.items()
            },
        }

    def write_report(self, folder: Path, choices: dict[str, Choice] | None = None, final: bool = False) -> Path:
        """report.json, report.csv and report.html in `folder`; returns the html path."""
        folder.mkdir(parents=True, exist_ok=True)
        choices = choices if choices is not None else self.choose()
        (folder / "report.json").write_text(json.dumps(self.to_dict(choices), indent=1, default=str), encoding="utf-8")
        self._write_csv(folder / "report.csv")
        p = folder / "report.html"
        p.write_text(report_html(self, choices, final), encoding="utf-8")
        return p

    def _write_csv(self, path: Path) -> None:
        mkeys = list(ct.Measure().to_dict())
        with path.open("w", newline="", encoding="utf-8") as f:
            w = csv.writer(f)
            w.writerow(["camera", "spot", "slot", *ct.TUNE_KEYS, "score", "shortfall", "picture", *mkeys])
            for i, sp in sorted(self.spots.items()):
                for c in self.cams:
                    ts = sp.trials.get(c, [])
                    sf = shortfalls(ts) or []
                    rows = [(str(s), t, sf[s] if s < len(sf) else None) for s, t in enumerate(ts)]
                    if c in sp.again:
                        rows.append(("own again", sp.again[c], None))
                    for slot, t, short in rows:
                        if t is None:
                            continue
                        md = t.measure.to_dict()
                        w.writerow(
                            [c, i, slot, *[t.settings.get(k, "") for k in ct.TUNE_KEYS], round(t.score, 3),
                             "" if short is None else round(short, 4), ct.picture_problem(t.measure),
                             *["" if md[k] is None else md[k] for k in mkeys]]
                        )


class SpotIter:
    """Drives one spot (same interface the Cameras tab uses for tuning): next_trial() -> {cam: settings}
    or None when done, then report({cam: Measure}, {cam: score}). Slot 0 = own settings; after the last
    slot, the own settings are put back and measured again."""

    def __init__(self, session: SpotSession, index: int):
        self.session = session
        self.index = index
        self.n = session.n_slots()
        self.i = 0
        self.spot = Spot(index, time.time(), {c: [None] * len(session.slots[c]) for c in session.cams})
        self.current: dict[str, dict] | None = None
        self.finished = False
        self.done_trials = 0
        self.total = self.n + 1

    def next_trial(self) -> dict[str, dict] | None:
        if self.finished:
            return None
        s = self.session
        if self.i < self.n:
            self.current = {c: dict(s.slots[c][self.i]) for c in s.cams if self.i < len(s.slots[c])}
        elif self.i == self.n:
            self.current = {c: dict(s.own[c]) for c in s.cams}
        else:
            self.finished = True
            return None
        return dict(self.current)

    def report(self, ms: dict[str, ct.Measure], scores: dict[str, float]) -> None:
        cur = self.current or {}
        for c, settings in cur.items():
            if c not in ms:
                continue
            t = Trial(settings, ms[c], scores[c])
            if self.i < self.n:
                self.spot.trials[c][self.i] = t
            else:
                self.spot.again[c] = t
        self.i += 1
        self.done_trials += 1
        if self.i > self.n:
            self.finished = True
            self.session.spots[self.index] = self.spot

    @property
    def progress(self) -> str:
        what = "own settings" if self.i == 0 else "own settings again" if self.i >= self.n else "settings"
        return f"spot {self.index} of {self.session.n_spots}: {what} ({min(self.i + 1, self.total)}/{self.total})"


# ------------------------------------------------------------ html report
def _fmt(v, nd=0, unit=""):
    if v is None:
        return "-"
    return f"{v:.{nd}f}{unit}"


def _color(short: float | None) -> str:
    """0 % green, 50 %+ red."""
    if short is None:
        return "#eee"
    return f"hsl({120 * (1 - min(short * 2, 1.0)):.0f},60%,78%)"


def report_html(sess: SpotSession, choices: dict[str, Choice], final: bool) -> str:
    e = html.escape
    keys = ct.TUNE_KEYS
    spots = sorted(sess.spots)
    out = [
        "<!DOCTYPE html><html><head><meta charset='utf-8'><title>Camera tuning across spots</title><style>",
        "body{font-family:Segoe UI,Arial,sans-serif;margin:20px;color:#222}"
        "table{border-collapse:collapse;margin:6px 0 18px}td,th{border:1px solid #bbb;padding:3px 7px;text-align:right}"
        "th{background:#e8eef5}td.l,th.l{text-align:left}tr.own td{font-style:italic}tr.chosen td{font-weight:700}"
        ".note{color:#555}details{margin:4px 0 10px}summary{cursor:pointer}",
        "</style></head><body>",
        f"<h1>Camera tuning across spots{'' if final else ' (so far)'}</h1>",
        f"<p>{e(sess.device)} · started {datetime.fromtimestamp(sess.started):%Y-%m-%d %H:%M} · "
        f"{len(spots)} of {sess.n_spots} spots measured · ranked by <b>{e(RANKS[sess.rank].lower())}</b>"
        f"{' · <b>same settings on all cameras</b>' if sess.same else ''}</p>",
        "<p class='note'>Shortfall = how much lower a setting scored than the best setting at that spot (0 % = the best there). "
        "Worst = its largest shortfall over the spots, Average = the mean. A spot where the camera saw no tags with any "
        "setting doesn't count (grey). A washed-out, too dark or pulsing picture counts as 100 %. "
        f"A camera only changes when the chosen setting beats its own by {SPOT_MIN_GAIN * 100:.0f} points. "
        "Score: 10 per tag per frame, minus lost fps, ambiguity, pose jitter, reprojection error and picture problems, "
        "plus a little for decision margin and contrast.</p>",
        "<h2>Spots</h2><table><tr><th>Spot</th><th>Time</th><th>Robot x (m)</th><th>y (m)</th><th>heading (°)</th></tr>",
    ]
    for i in spots:
        sp = sess.spots[i]
        p = sp.pose()
        out.append(
            f"<tr><td>{i}</td><td>{datetime.fromtimestamp(sp.time):%H:%M:%S}</td>"
            + ("".join(f"<td>{v:.2f}</td>" for v in p[:2]) + f"<td>{p[2]:.0f}</td>" if p else "<td colspan=3>no pose</td>")
            + "</tr>"
        )
    out.append("</table>")

    def slot_table(cam: str | None, rows: list[Row], choice: Choice | None, settings_of) -> None:
        out.append("<table><tr><th class='l'>Setting</th>" + "".join(f"<th>{e(ct.LABELS[k])}</th>" for k in keys))
        out.append("".join(f"<th>Spot {i}</th>" for i in spots) + "<th>Worst</th><th>Average</th></tr>")
        for r in rows:
            cls = "chosen" if choice and choice.slot == r.slot else "own" if r.slot == 0 else ""
            name = ("own settings" if r.slot == 0 else f"try {r.slot}") + (" ★" if cls == "chosen" else "")
            st = settings_of(r.slot)
            cells = []
            for i in spots:
                short = r.per_spot.get(i)
                extra = ""
                if cam is not None:
                    t = (sess.spots[i].trials.get(cam) or [None] * (r.slot + 1))
                    t = t[r.slot] if r.slot < len(t) else None
                    if t is not None:
                        prob = ct.picture_problem(t.measure)
                        extra = f"<br><small>{t.score:.1f} · {t.measure.tags:.1f} tags{' · ' + prob if prob else ''}</small>"
                cells.append(f"<td style='background:{_color(short)}'>{pct(short)}{extra}</td>")
            out.append(
                f"<tr class='{cls}'><td class='l'>{e(name)}</td>"
                + "".join(f"<td>{'' if st is None or k not in st else f'{st[k]:g}'}</td>" for k in keys)
                + "".join(cells)
                + f"<td>{pct(r.worst)}</td><td>{pct(r.avg)}</td></tr>"
            )
        out.append("</table>")

    if sess.same:
        out.append("<h2>All cameras (same settings)</h2>")
        ch = next(iter(choices.values()), None)
        if ch is not None:
            out.append(f"<p><b>{'Change to ' + ('try ' + str(ch.slot)) if ch.changed else 'Keep each camera on its own settings'}</b>: {e(ch.reason)}</p>")
        first = sess.cams[0]
        slot_table(None, sess.group_rows(), ch, lambda s: None if s == 0 else sess.slots[first][s])

    for cam in sess.cams:
        ch = choices.get(cam)
        out.append(f"<h2>{e(cam)}</h2>")
        if ch is not None:
            verdict = f"change to try {ch.slot}" if ch.changed else "keep its own settings"
            out.append(f"<p><b>{e(verdict)}</b>: {e(ch.reason)}</p>")
        slot_table(cam, sess.rows(cam), None if sess.same else ch, lambda s, cam=cam: sess.slots[cam][s])
        for i in spots:
            sp = sess.spots[i]
            ts = sp.trials.get(cam, [])
            sf = shortfalls(ts)
            again = sp.again.get(cam)
            note = "" if sf is not None else " (saw no tags with any setting: doesn't count)"
            out.append(f"<details><summary>{e(cam)} at spot {i}: every measure{e(note)}</summary>")
            out.append(
                "<table><tr><th class='l'>Setting</th><th>Score</th><th>Short</th><th>Tags</th><th>fps</th>"
                "<th>Ambig.</th><th>Pose jitter (cm)</th><th>Heading jitter (°)</th><th>Margin</th><th>Min margin</th>"
                "<th>Reproj (px)</th><th>Bright</th><th>Contrast</th><th>Blown</th><th>Crushed</th><th>Pulse</th>"
                "<th class='l'>Picture</th></tr>"
            )
            rows = [(("own settings" if s == 0 else f"try {s}"), t, None if sf is None else sf[s]) for s, t in enumerate(ts)]
            if again is not None:
                rows.append(("own settings again (end of spot)", again, None))
            for name, t, short in rows:
                if t is None:
                    continue
                m = t.measure
                out.append(
                    f"<tr><td class='l'>{e(name)}</td><td>{t.score:.1f}</td><td>{pct(short)}</td><td>{m.tags:.2f}</td>"
                    f"<td>{_fmt(m.fps)}</td><td>{_fmt(m.ambiguity, 2)}</td>"
                    f"<td>{_fmt(None if m.pos_jitter is None else m.pos_jitter * 100, 1)}</td><td>{_fmt(m.head_jitter, 1)}</td>"
                    f"<td>{_fmt(m.margin)}</td><td>{_fmt(m.margin_min)}</td><td>{_fmt(m.reproj, 2)}</td>"
                    f"<td>{_fmt(m.mean)}</td><td>{_fmt(m.contrast)}</td>"
                    f"<td>{_fmt(None if m.blown is None else m.blown * 100, 1, ' %')}</td>"
                    f"<td>{_fmt(None if m.crushed is None else m.crushed * 100, 1, ' %')}</td>"
                    f"<td>{_fmt(None if m.pulse is None else m.pulse * 100, 1, ' %')}</td>"
                    f"<td class='l'>{e(ct.picture_problem(m) or 'OK')}</td></tr>"
                )
            out.append("</table></details>")
    out.append("</body></html>")
    return "\n".join(out)
