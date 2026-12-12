"""Tuning across spots (hotwire/camspots.py): candidates, shortfall ranking, choice, report; pose measures."""

from __future__ import annotations

import json
import math
import struct

from hotwire import camspots as cs
from hotwire import camtune as ct

OWN = {"exposure_time_absolute": 60.0, "gain": 40.0, "gamma": 170.0, "contrast": 32.0, "brightness": 0.0}


def _info(name, settings=OWN, fr=120.0):
    return ct.CameraInfo(name=name, framerate=fr, settings=dict(settings))


def test_candidates_fixed_list_around_current():
    c = cs.candidates(OWN, {}, 120.0)
    assert 12 <= len(c) <= 20, len(c)
    assert OWN not in c  # slot 0 is the own settings, not repeated
    exps = {t["exposure_time_absolute"] for t in c}
    assert ct.FLICKER_SAFE_EXPOSURE in exps and 30.0 in exps and 45.0 in exps
    assert {t["gain"] for t in c} == {28.0, 40.0, 56.0}
    assert any(t["gamma"] != 170.0 for t in c) and any(t["contrast"] != 32.0 for t in c)
    # never longer than one frame
    assert max(exps) <= 10000 / 120.0 + 1e-6
    assert len({tuple(sorted(t.items())) for t in c}) == len(c)  # no duplicates


def _sess(cams=("A", "B"), same=False, n=3):
    return cs.SpotSession({c: _info(c) for c in cams}, {}, n, same=same, device="Jetson")


def _measure(tags, problem=False):
    m = ct.Measure(tags=tags, tag_samples=5, fps=119.0, mean=110.0, blown=0.0, crushed=0.0, contrast=80.0)
    if problem:
        m.blown = 0.5
    return m


def _run_spot(sess, index, score_of):
    """score_of(cam, slot) -> (tags, problem)."""
    it = sess.spot_iter(index)
    slot = 0
    while (trial := it.next_trial()) is not None:
        ms, sc = {}, {}
        for cam in trial:
            tags, prob = score_of(cam, min(slot, len(sess.slots[cam]) - 1))
            ms[cam] = _measure(tags, prob)
            sc[cam] = ct.score(ms[cam], 120.0)
        it.report(ms, sc)
        slot += 1
    assert it.finished and index in sess.spots
    assert set(sess.spots[index].again) == set(sess.cams)  # own settings measured again at the end


def test_worst_spot_ranking_and_choice(tmp_path):
    sess = _sess(cams=("A",))
    n = sess.n_slots()
    # slot 1 is the best at spot 1 but terrible at spot 2; slot 2 is good everywhere; own is mediocre
    table = {
        1: {0: 2.0, 1: 4.0, 2: 3.6},
        2: {0: 2.0, 1: 0.5, 2: 3.5},
        3: {0: 2.0, 1: 3.8, 2: 3.4},
    }
    for spot in (1, 2, 3):
        _run_spot(sess, spot, lambda cam, slot, spot=spot: (table[spot].get(slot, 1.0), False))
    assert sess.complete
    rows = sess.rows("A")
    assert len(rows) == n
    assert rows[2].worst < rows[1].worst  # slot 1's worst spot (2) is far worse
    ch = sess.choose()["A"]
    assert ch.changed and ch.slot == 2, ch
    assert ch.settings == sess.slots["A"][2]
    # average ranking also picks slot 2 here (slot 1's spot 2 drags its average down)
    sess.rank = "average"
    assert sess.choose()["A"].slot == 2
    # the report: every camera at every spot, every slot
    html_path = sess.write_report(tmp_path / "r", final=True)
    text = html_path.read_text(encoding="utf-8")
    assert "Spot 3" in text and "try 2" in text and "own settings again" in text
    data = json.loads((tmp_path / "r" / "report.json").read_text())
    assert set(data["spots"]) == {"1", "2", "3"} and len(data["spots"]["1"]["cameras"]["A"]) == n
    csv_rows = (tmp_path / "r" / "report.csv").read_text().splitlines()
    assert len(csv_rows) == 1 + 3 * (n + 1)  # header + every slot + "own again", per spot


def test_keeps_own_when_not_clearly_better_and_skips_tagless_spots():
    sess = _sess(cams=("A",), n=2)
    # spot 1: everything about the same; spot 2: no tags with any setting (doesn't count)
    _run_spot(sess, 1, lambda cam, slot: (3.0 if slot == 0 else 3.02, False))
    _run_spot(sess, 2, lambda cam, slot: (0.0, False))
    rows = sess.rows("A")
    assert rows[0].per_spot[2] is None
    ch = sess.choose()["A"]
    assert not ch.changed and ch.slot == 0 and ch.settings == OWN


def test_unusable_picture_is_100_percent_short():
    sess = _sess(cams=("A",), n=1)
    _run_spot(sess, 1, lambda cam, slot: (4.0, slot == 1))  # slot 1 decodes tags but is washed out
    assert sess.rows("A")[1].worst == 1.0
    assert sess.rows("A")[0].worst == 0.0


def test_same_settings_mean_over_cameras():
    sess = _sess(cams=("A", "B"), same=True, n=2)
    assert sess.slots["A"][1:] == sess.slots["B"][1:]  # shared slots
    # slot 3 is great on A, bad on B; slot 4 is good on both
    def score_of(cam, slot):
        if slot == 3:
            return (4.0 if cam == "A" else 1.0), False
        if slot == 4:
            return 3.8, False
        return 2.0, False

    _run_spot(sess, 1, score_of)
    _run_spot(sess, 2, score_of)
    ch = sess.choose()
    assert ch["A"].slot == ch["B"].slot == 4 and ch["A"].changed
    prof = sess.profile(ch)
    assert set(prof["cameras"]) == {"A", "B"} and prof["cameras"]["A"] == sess.slots["A"][4]


def test_pose_decode_and_jitter():
    raw = struct.pack("<3d", 1.5, -2.0, math.radians(90))
    assert ct.decode_pose2d(raw) == (1.5, -2.0, math.radians(90))
    assert ct.decode_pose2d(b"short") is None
    c = ct.Collector()
    for i in range(10):
        c.add_pose(1.0 + (0.01 if i % 2 else -0.01), 2.0, math.pi - 0.01 if i % 2 else -math.pi + 0.01)
    m = c.result()
    assert abs(m.pos_jitter - 0.01) < 1e-6
    assert m.head_jitter < 1.0  # wraps around +-180 deg: about 0.6 deg, not 180
    assert abs(abs(m.pose[2]) - 180) < 1.0
    still = ct.Measure(tags=2.0, pos_jitter=0.0, head_jitter=0.0)
    shaky = ct.Measure(tags=2.0, pos_jitter=0.05, head_jitter=3.0)
    assert ct.score(still, None) - ct.score(shaky, None) == ct.JITTER_COST_MAX
    # but jitter never outweighs a clearly better tag count
    assert ct.score(ct.Measure(tags=2.5, pos_jitter=0.05), None) > ct.score(ct.Measure(tags=2.0), None)


def test_margin_and_reproj_in_score():
    base = ct.Measure(tags=2.0)
    assert ct.score(ct.Measure(tags=2.0, margin=150.0), None) > ct.score(ct.Measure(tags=2.0, margin=50.0), None)
    assert ct.score(ct.Measure(tags=2.0, reproj=0.3), None) > ct.score(ct.Measure(tags=2.0, reproj=1.5), None)
    assert ct.score(ct.Measure(tags=2.0, margin=150.0, reproj=0.0), None) - ct.score(base, None) == 2.0
    c = ct.Collector()
    c.add_margin(100.0, 80.0)
    c.add_margin(120.0, 90.0)
    c.add_reproj(0.5)
    m = c.result()
    assert m.margin == 110.0 and m.margin_min == 80.0 and m.reproj == 0.5
