"""Camera image tuning: search, scoring, picture limits, pending file, v4l2 ranges."""

from __future__ import annotations

import sys
from pathlib import Path

from hotwire import camtune as ct

sys.path.insert(0, str(Path(__file__).parents[1] / "tools"))
from fake_robot import FAKE_BEST, FAKE_RANGES, fake_capture_fps, fake_level, fake_tags  # noqa: E402

V4L2 = """
User Controls

                     brightness 0x00980900 (int)    : min=-64 max=64 step=1 default=0 value=0
                       contrast 0x00980901 (int)    : min=0 max=95 step=1 default=32 value=32
                          gamma 0x00980910 (int)    : min=64 max=300 step=1 default=100 value=170
      white_balance_automatic 0x0098090c (bool)   : default=1 value=0

Camera Controls

                  auto_exposure 0x009a0901 (menu)   : min=0 max=3 default=3 value=1 (Manual Mode)
         exposure_time_absolute 0x009a0902 (int)    : min=1 max=5000 step=1 default=157 value=60 flags=inactive
"""


def test_parse_v4l2_controls():
    r = ct.parse_v4l2_controls(V4L2)
    assert r["brightness"] == (-64.0, 64.0, 1.0)
    assert r["gamma"] == (64.0, 300.0, 1.0)
    assert r["exposure_time_absolute"] == (1.0, 5000.0, 1.0)
    assert "auto_exposure" not in r and "white_balance_automatic" not in r  # menus / bools aren't tuned


def test_exposure_cap_from_framerate():
    assert ct.exposure_cap(120) == 10000 / 120  # one frame at 120 fps, in 100 us units
    run = ct.TuneRun({"exposure_time_absolute": 150, "gamma": 120, "contrast": 10, "brightness": 20},
                     {"exposure_time_absolute": (1, 5000, 1)}, framerate=120)
    assert run.ranges["exposure_time_absolute"][1] <= 84


def picture(s: dict) -> tuple[float, float, float, float]:
    """Same model as the fake HOTVision stream: brightness from exposure x gain + brightness, contrast from contrast."""
    level = max(0, min(255, fake_level(s)))
    con = max(0, min(120, 8 + 1.5 * s["contrast"]))
    blown = 0.5 if level + con >= 250 else 0.0
    crushed = 0.5 if level - con <= 5 else 0.0
    return level, blown, crushed, 2 * con


def simulate(cam="BACK_RIGHT", start=None):
    start = start or {"exposure_time_absolute": 150.0, "gamma": 120.0, "contrast": 10.0, "brightness": 20.0}
    ranges = {k: (lo, hi, 1.0) for k, (lo, hi) in FAKE_RANGES.items()}
    run = ct.TuneRun(start, ranges, framerate=120)
    trials = 0
    while (t := run.next_trial()) is not None:
        trials += 1
        c = ct.Collector()
        for _ in range(8):
            c.add_tags(fake_tags(t))
            c.add_fps(fake_capture_fps(cam, t))
        c.add_image(*picture(t))
        m = c.result()
        run.report(ct.score(m, 120), m)
    return run, trials


def test_gain_is_tuned_when_the_camera_has_it():
    # the Thriftiest's gain works since its 2026-12 firmware (16-128); start with too much gain
    start = {"exposure_time_absolute": 60.0, "gain": 90.0, "gamma": 170.0, "contrast": 32.0, "brightness": 0.0}
    run, trials = simulate(start=start)
    assert "gain" in run.ranges and run.ranges["gain"][:2] == (16, 128)
    assert "gain" not in run.no_effect
    assert run.best["gain"] < 75, run.best  # moved toward 40 (one step of the search is +-20 % of the range)
    assert run.after_measure.tags > run.before_measure.tags + 0.5
    assert trials <= 24  # one more setting: about 4 more steps


def test_gain_that_changes_nothing_is_left_alone():
    start = {"exposure_time_absolute": 60.0, "gain": 40.0, "gamma": 120.0, "contrast": 10.0, "brightness": 20.0}
    run = ct.TuneRun(start, {k: (lo, hi, 1.0) for k, (lo, hi) in FAKE_RANGES.items()}, framerate=120)
    while (t := run.next_trial()) is not None:
        t = {**t, "gain": 40.0}  # the camera ignores gain
        c = ct.Collector()
        for _ in range(8):
            c.add_tags(fake_tags(t))
            c.add_fps(fake_capture_fps("BACK_RIGHT", t))
        c.add_image(*picture(t))
        m = c.result()
        run.report(ct.score(m, 120), m)
    assert "gain" in run.no_effect and run.best["gain"] == 40.0


def test_search_finds_the_shop_settings():
    run, trials = simulate()
    assert run.finished and trials <= run.total, (trials, run.total)  # repeats are skipped
    assert trials <= 20  # about 25 s at ~1.3 s per step
    best = run.best
    assert abs(best["exposure_time_absolute"] - FAKE_BEST["exposure_time_absolute"]) <= 20, best
    assert abs(best["gamma"] - FAKE_BEST["gamma"]) <= 50, best
    assert abs(best["contrast"] - FAKE_BEST["contrast"]) <= 15, best
    assert run.after_measure.tags > run.before_measure.tags + 1.5
    assert run.after_score > run.before_score
    assert run.before == {"exposure_time_absolute": 150.0, "gamma": 120.0, "contrast": 10.0, "brightness": 20.0}


def test_already_good_settings_stay_good():
    run, _ = simulate(start=dict(FAKE_BEST))
    assert run.after_measure.tags >= run.before_measure.tags - 0.3
    assert ct.picture_problem(run.after_measure) == ""


def run_model(start, tags_fn, picture_fn, fps=120.0):
    ranges = {k: (lo, hi, 1.0) for k, (lo, hi) in FAKE_RANGES.items()}
    run = ct.TuneRun(start, ranges, framerate=120)
    trials = 0
    while (t := run.next_trial()) is not None:
        trials += 1
        c = ct.Collector()
        for _ in range(8):
            c.add_tags(tags_fn(t))
            c.add_fps(fps)
        c.add_image(*picture_fn(t))
        m = c.result()
        run.report(ct.score(m, 120), m)
    return run, trials


def test_nothing_clearly_better_keeps_the_old_settings():
    """Tags don't change with any setting (already saturated): the old settings stay, even if a
    tie-breaker (picture brightness) slightly prefers something else."""
    start = {"exposure_time_absolute": 60.0, "gamma": 170.0, "contrast": 32.0, "brightness": 20.0}
    run, _ = run_model(start, lambda s: 4.0, picture)
    assert run.kept_before and run.best == start


def test_a_setting_that_does_nothing_is_skipped():
    """The Thriftiest ignored exposure on 2026-11-28: the picture and tags don't follow it."""
    start = {"exposure_time_absolute": 60.0, "gamma": 120.0, "contrast": 10.0, "brightness": 20.0}

    def no_exposure(s):
        return picture({**s, "exposure_time_absolute": 60.0})

    run, trials = run_model(start, lambda s: fake_tags({**s, "exposure_time_absolute": 60.0}), no_exposure)
    assert run.no_effect == ["exposure_time_absolute"]
    assert run.best["exposure_time_absolute"] == 60.0  # left as it was
    assert run.best["contrast"] > 10.0  # the other settings were still tuned
    assert trials < run.total


def test_pulsing_from_light_flicker():
    """Short exposures under 60 Hz lights pulse frame to frame (LEFT at exposure 18, 2026-11-28)."""
    steady = [120, 121, 119, 120, 122, 120, 119, 121]
    pulsing = [80, 150, 95, 160, 70, 140, 90, 155]
    assert ct.pulsing(steady) < 0.02
    assert ct.pulsing(pulsing) > 0.2
    good = ct.Measure(tags=3.0, fps=100, mean=120, blown=0, crushed=0, contrast=120, pulse=0.01)
    pulsy = ct.Measure(tags=3.5, fps=100, mean=120, blown=0, crushed=0, contrast=120, pulse=0.25)
    mild = ct.Measure(tags=3.0, fps=100, mean=120, blown=0, crushed=0, contrast=120, pulse=0.06)
    assert ct.picture_problem(pulsy) == "pulsing" and ct.picture_problem(mild) == ""
    assert ct.score(good, 100) > ct.score(pulsy, 100)  # more tags, but pulsing: thrown out
    assert ct.score(good, 100) > ct.score(mild, 100)  # some pulsing costs a little


def test_tuning_moves_away_from_pulsing_and_tries_83():
    """Model of the shop lights: exposures shorter than one 120 Hz flicker cycle (83) pulse, the more
    the shorter. Tags are the same everywhere; tuning should end at a steady exposure."""
    start = {"exposure_time_absolute": 18.0, "gamma": 72.0, "contrast": 8.0, "brightness": -39.0}
    ranges = {"exposure_time_absolute": (1, 5000, 1.0), "gamma": (64, 300, 1.0), "contrast": (0, 95, 1.0), "brightness": (-64, 64, 1.0)}
    run = ct.TuneRun(start, ranges, framerate=100)
    tried = []
    while (t := run.next_trial()) is not None:
        tried.append(t["exposure_time_absolute"])
        e = t["exposure_time_absolute"]
        cycles = e / 83.33
        frac = abs(cycles - round(cycles)) if cycles >= 1 else 1 - cycles
        c = ct.Collector()
        for _ in range(8):
            c.add_tags(3.0)
            c.add_fps(100)
        c.add_image(min(200, 40 + e), 0, 0, 120)
        swing = 0.3 * frac  # how much the frames differ
        c.set_frames([120 * (1 + swing * (1 if i % 2 else -1)) for i in range(16)])
        m = c.result()
        run.report(ct.score(m, 100), m)
    assert 83.0 in tried
    assert ct.picture_problem(run.before_measure) == "pulsing"
    assert run.best["exposure_time_absolute"] >= 75, run.best  # moved away from the pulsing
    assert (run.after_measure.pulse or 0) < 0.05


def test_same_settings_helpers():
    a = {"exposure_time_absolute": 10.0, "gamma": 100.0, "contrast": 10.0, "brightness": 0.0}
    b = {"exposure_time_absolute": 60.0, "gamma": 170.0, "contrast": 32.0, "brightness": -10.0}
    c = {"exposure_time_absolute": 90.0, "gamma": 150.0, "contrast": 20.0, "brightness": 5.0}
    assert ct.common_start([a, b, c]) == {"exposure_time_absolute": 60.0, "gamma": 150.0, "contrast": 20.0, "brightness": 0.0}
    r = ct.common_ranges([{"gamma": (64, 300, 1)}, {"gamma": (100, 300, 1)}])
    assert r["gamma"] == (100, 300, 1)
    m = ct.mean_measure([ct.Measure(tags=2, mean=100), ct.Measure(tags=4, mean=None)])
    assert m.tags == 3 and m.mean == 100


def test_picture_limits_beat_tag_count():
    good = ct.Measure(tags=2.0, fps=119, mean=110, blown=0.01, crushed=0.05, contrast=150)
    washed = ct.Measure(tags=2.5, fps=119, mean=230, blown=0.4, crushed=0.0, contrast=40)
    dark = ct.Measure(tags=2.5, fps=119, mean=15, blown=0.0, crushed=0.7, contrast=20)
    assert ct.picture_problem(washed) == "washed out" and ct.picture_problem(dark) == "too dark"
    assert ct.score(good, 120) > ct.score(washed, 120)
    assert ct.score(good, 120) > ct.score(dark, 120)
    slow = ct.Measure(tags=2.2, fps=60, mean=110, blown=0, crushed=0, contrast=150)  # exposure too long
    assert ct.score(good, 120) > ct.score(slow, 120)


def test_pending_store(tmp_path):
    p = ct.PendingStore(tmp_path / "pending.json")
    assert p.cameras("Jetson") == {}
    p.add("Jetson", "FRONT", {"gamma": 100, "contrast": 10})
    p.add("Jetson", "FRONT", {"gamma": 999})  # a second change keeps the first "before"
    assert p.get("Jetson", "FRONT") == {"gamma": 100.0, "contrast": 10.0}
    p.add("Jetson", "LEFT", {"gamma": 5})
    assert set(p.cameras("Jetson")) == {"FRONT", "LEFT"}
    p.remove("Jetson", "FRONT")
    p.remove("Jetson", "LEFT")
    assert not (tmp_path / "pending.json").exists()  # nothing pending: no file


def test_parse_cameras():
    info = ct.parse_cameras(
        {"FRONT": {"index": "/dev/x", "framerate": 60, "settings": {"gamma": 170.0, "gain": 49.0, "contrast": 32}}}
    )
    assert info["FRONT"].framerate == 60.0 and info["FRONT"].index == "/dev/x"
    assert info["FRONT"].settings == {"gamma": 170.0, "gain": 49.0, "contrast": 32.0}  # only tuned keys
