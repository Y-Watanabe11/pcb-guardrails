"""SHIFT: a copper, mask or paste layer whose pad and via flashes sit off the board's pads by one offset.

The first half checks the vote on points written here; the second runs netcheck on the synthetic board
(tests/synth.py) with one layer file moved by a few hundredths of a millimetre, too little for any other check.
"""
import json
import re

import pytest

from pcb_guardrails.cli import main
from pcb_guardrails.gerber import parse_gerber
from pcb_guardrails.maskpaste import TechPad
from pcb_guardrails.registration import SHIFT_TOL_MM, board_points, find_shifts, layer_offset
from synth import _gerber, _xy, make_board, make_d356

# 0.5 mm pitch row of ten pads (a fine-pitch connector) and four lone pads
ROW = [(10 + 0.5 * i, 10.0) for i in range(10)]
LONE = [(2.0, 2.0), (20.0, 3.0), (5.0, 18.0), (25.0, 15.0)]
POINTS = ROW + LONE


def _moved(pts, dx, dy):
    return [(x + dx, y + dy) for x, y in pts]


class _Via:
    def __init__(self, xy):
        self.xy = xy


BOARD = [_Via(p) for p in POINTS]   # the board's points, given as vias (on every copper and mask layer)


def _pad(what, xy, layers):
    return TechPad(what, what.split(".")[0], frozenset(layers), True, (xy[0], -xy[1], 0.0), "rect", (1.0, 1.0))


def test_flashes_on_their_pads_agree_on_no_offset():
    dx, dy, agree = layer_offset(POINTS, POINTS)
    assert abs(dx) < 1e-9 and abs(dy) < 1e-9 and agree == len(POINTS)


@pytest.mark.parametrize("dx, dy", [(0.05, 0.0), (0.0, -0.1), (0.2, 0.2), (0.011, 0.0), (-0.3, 0.0), (0.45, 0.0),
                                    (0.0, 0.9)])
def test_the_shared_offset_is_measured(dx, dy):
    """Up to SEARCH_MM, also across the 0.5 mm pitch of the row: 0.45 mm is not read as -0.05 mm."""
    gx, gy, agree = layer_offset(_moved(POINTS, dx, dy), POINTS)
    assert (round(gx, 6), round(gy, 6), agree) == (dx, dy, len(POINTS))


def test_offsets_are_judged_against_the_tolerance():
    res = find_shifts({"F.Cu": _moved(POINTS, 0.009, 0.0), "B.Cu": _moved(POINTS, 0.011, 0.0)}, [], BOARD)
    assert [s["layer"] for s in res.shifts] == ["B.Cu"] and res.compared == ["F.Cu", "B.Cu"]
    s = res.shifts[0]
    assert s["offset_kicad"] == [0.011, 0.0] and s["mm"] == 0.011 and s["flashes"] == s["agree"] == len(POINTS)


def test_shift_in_y_is_reported_in_kicad_axes():
    s = find_shifts({"F.Cu": _moved(POINTS, 0.0, 0.05)}, [], BOARD)
    assert s.shifts[0]["offset_kicad"] == [0.0, -0.05]   # Gerber y up, KiCad y down


def test_a_few_moved_flashes_do_not_move_the_layer():
    """Three of fourteen flashes off (a part moved after plotting): the layer itself is in place."""
    fl = POINTS[:11] + _moved(POINTS[11:], 0.3, 0.0)
    res = find_shifts({"F.Cu": fl}, [], BOARD)
    assert res.shifts == [] and res.compared == ["F.Cu"]


def test_layers_that_cannot_be_judged_are_notes():
    res = find_shifts({"F.Cu": POINTS[:1],                      # one flash
                       "B.Cu": _moved(POINTS, 0.0, 1.5),         # farther than SEARCH_MM from every pad
                       "In1.Cu": [(40.0 + i, 40.0) for i in range(8)]}, [], BOARD)   # nothing of the board near
    assert res.shifts == [] and res.compared == []
    assert [n.split(" not compared")[0] for n in res.notes] == ["position of F.Cu", "position of B.Cu",
                                                                "position of In1.Cu"]
    assert "1 pad or via flashes" in res.notes[0] and "at best 0 of its 14 flashes" in res.notes[1]
    assert "at best 0 of its 8 flashes" in res.notes[2]


def test_a_shift_beyond_the_search_along_a_row_is_still_a_shift():
    """1.5 mm along the 0.5 mm pitch row: nine of the fourteen flashes land on a pad two pitches back, so the layer
    fails as shifted, but by 1.0 mm: beyond SEARCH_MM the amount can be short by whole pitches."""
    res = find_shifts({"B.Cu": _moved(POINTS, 1.5, 0.0)}, [], BOARD)
    assert [(s["offset_kicad"], s["agree"]) for s in res.shifts] == [([1.0, 0.0], 9)]


def test_a_minority_on_one_offset_is_not_enough():
    """Five flashes on their pads, nine with no pad of the board within reach: 5 of 14 is not a layer in place."""
    fl = POINTS[:5] + [(40.0 + i, 40.0) for i in range(9)]
    res = find_shifts({"F.Cu": fl}, [], BOARD)
    assert res.compared == [] and "at best 5 of its 14 flashes agree" in res.notes[0]


def test_an_offset_split_by_rounding_still_wins():
    """Fourteen flashes 0.045 mm off, half rounded each way across a vote cell's edge (7 + 7 votes), against nine
    flashes 0.3 mm off (9 votes in one cell): the larger group is the layer's offset."""
    a = [(3.0 * i, 0.0) for i in range(14)]
    b = [(3.0 * i, 50.0) for i in range(9)]
    fl = [(x + (0.0445 if i % 2 else 0.0455), y) for i, (x, y) in enumerate(a)] + _moved(b, 0.3, 0.0)
    dx, dy, agree = layer_offset(fl, a + b)
    assert agree == 14 and abs(dx - 0.045) < 0.001 and dy == 0.0


def test_a_tie_goes_to_the_shorter_offset():
    """Seven flashes on their pads and seven 0.3 mm off: half the layer is in place, so the layer is not called moved."""
    fl = POINTS[:7] + _moved(POINTS[7:], 0.0, 0.3)
    res = find_shifts({"F.Cu": fl}, [], BOARD)
    assert res.shifts == [] and res.compared == ["F.Cu"]


def test_a_fine_pitch_row_does_not_outvote_the_true_offset():
    """CM5_MINIMA_3's bottom paste: two hundred apertures of 0.4 mm pitch connectors, each also 0.4 mm from its
    neighbour's pad, and every aperture exactly on its own pad (offset 0, with float noise either side)."""
    rows = [(5.0, 5.0 + 0.4 * i) for i in range(100)] + [(20.0, 5.0 + 0.4 * i) for i in range(100)]
    pts = rows + LONE
    fl = [(x + (1e-12 if i % 2 else -1e-12), y - (1e-12 if i % 3 else -1e-12)) for i, (x, y) in enumerate(pts)]
    dx, dy, agree = layer_offset(fl, pts)
    assert abs(dx) < 1e-9 and abs(dy) < 1e-9 and agree == len(pts)


def test_a_layer_of_tented_vias_only_is_skipped_silently():
    """No pad on the bottom mask and no flash in it: the vias are tented (no openings), nothing to place."""
    res = find_shifts({"B.Mask": []}, [], BOARD)
    assert res.notes == res.compared == []
    res = find_shifts({"B.Mask": []}, [_pad("J1.1", (5, 5), {"B.Cu", "B.Mask"})], BOARD)
    assert "0 pad or via flashes" in res.notes[0]   # a pad needs an opening there: the file flashes none


def test_only_dark_flashes_are_kept_in_mm(tmp_path):
    body = "D11*\n" + _xy(1, 2, 3) + "%LPC*%\n" + _xy(5, 5, 3) + "%LPD*%\n" + _xy(3, 4, 3)
    f = tmp_path / "l.gbr"
    f.write_text(_gerber("Copper,L1,Top", body))
    assert parse_gerber(f).flashes == [(1.0, 2.0), (3.0, 4.0)]
    f.write_text(_gerber("Copper,L1,Top", body).replace("%MOMM*%", "%MOIN*%"))
    assert [(round(x, 6), round(y, 6)) for x, y in parse_gerber(f).flashes] == [(25.4, 50.8), (76.2, 101.6)]


def test_an_empty_layer_the_board_puts_nothing_on_is_skipped_silently():
    res = find_shifts({"B.Paste": []}, [], BOARD)   # paste: vias are not paste
    assert res.shifts == res.compared == res.notes == []


def test_board_points_per_layer():
    pads = [_pad("R1.1", (1, 1), {"F.Cu", "F.Mask", "F.Paste"}), _pad("J1.1", (5, 5), {"F.Cu", "B.Cu", "*.Cu", "F.Mask"})]
    vias = [_Via((9, 9))]
    assert board_points("F.Paste", pads, vias) == [(1, 1)]                     # paste: pads only, no vias
    assert board_points("F.Mask", pads, vias) == [(1, 1), (5, 5), (9, 9)]      # an untented via has an opening
    assert board_points("In1.Cu", pads, vias) == [(5, 5), (9, 9)]              # inner: through pads and vias
    assert board_points("B.Cu", pads, vias) == [(5, 5), (9, 9)]


# ----------------------------------------------------------------------------- netcheck on the synthetic board
def _move_file(path, dx_mm, dy_mm):
    """Every coordinate of a synthetic Gerber file (FSLAX46Y46, absolute, no arcs) moved by (dx, dy) mm."""
    def mv(m):
        return f"{m.group(1)}{int(m.group(2)) + round((dx_mm if m.group(1) == 'X' else dy_mm) * 1e6)}"
    path.write_text(re.sub(r"(?m)(?<![A-Z%])([XY])(-?\d+)(?=[YD])", mv, path.read_text()))


def _run(b, tmp_path, *extra):
    out = tmp_path / "r.json"
    code = main(["netcheck", str(b["gerbers"]), "--netlist", str(b["netlist"]), "--pcb", str(b["pcb"]),
                 "--json", str(out), *extra])
    return code, json.loads(out.read_text())


def test_clean_board_every_layer_in_place(tmp_path):
    code, r = _run(make_board(tmp_path), tmp_path)
    assert code == 0 and r["shifts"] == [] and r["shift_notes"] == []
    assert r["shift_compared"] == ["F.Cu", "B.Cu", "F.Mask", "B.Mask", "F.Paste"]   # B.Paste: empty, nothing to place


@pytest.mark.parametrize("glob, layer", [("*F_Cu*", "F.Cu"), ("*B_Cu*", "B.Cu"), ("*F_Mask*", "F.Mask"),
                                         ("*F_Paste*", "F.Paste")])
def test_a_layer_moved_by_005_mm_fails_shift(tmp_path, capsys, glob, layer):
    b = make_board(tmp_path)
    _move_file(next(b["gerbers"].glob(glob)), 0.05, 0.0)
    code, r = _run(b, tmp_path)
    out = capsys.readouterr().out
    assert code == 1 and [(s["layer"], s["offset_kicad"]) for s in r["shifts"]] == [(layer, [0.05, 0.0])]
    # too small for the other checks (MASK excepted: these openings are exactly the pad, margin 0)
    assert not (r["opens"] or r["shorts"] or r["no_copper"] or r["pad_partial"] or r["breakouts"] or r["paste"])
    assert bool(r["mask"]) == (layer == "F.Mask")
    assert "SHIFT 1 /" in out and f"SHIFT {layer}: " in out and "X +0.050 mm, Y +0.000 mm" in out


def test_every_layer_moved_alike_points_at_the_origin(tmp_path, capsys):
    b = make_board(tmp_path)
    for f in b["gerbers"].glob("*"):
        if f.suffix in (".gtl", ".gbl", ".gts", ".gbs", ".gtp"):
            _move_file(f, 0.0, 0.2)
    main(["netcheck", str(b["gerbers"]), "--netlist", str(b["netlist"]), "--pcb", str(b["pcb"]), "--format", "agent"])
    out = capsys.readouterr().out
    assert out.count("[SHIFT]") == 5 and "offset X +0.000 mm, Y -0.200 mm (KiCad's axes)" in out
    assert "every layer judged is moved by the same offset" in out


def test_agent_report_lists_shift_and_what_was_compared(tmp_path, capsys):
    b = make_board(tmp_path)
    _move_file(next(b["gerbers"].glob("*B_Cu*")), -0.03, 0.0)
    main(["netcheck", str(b["gerbers"]), "--netlist", str(b["netlist"]), "--pcb", str(b["pcb"]), "--format", "agent"])
    out = capsys.readouterr().out
    assert "VERDICT: FAIL" in out and "[SHIFT] the «B.Cu» layer is moved 0.030 mm off the board's pads" in out
    assert "3 of its 3 pad and via flashes share this offset" in out
    assert "every layer judged" not in out
    assert f"over {SHIFT_TOL_MM} mm: «F.Cu», «B.Cu», «F.Mask», «B.Mask», «F.Paste» (SHIFT)" in out


def test_ipc356_mode_says_shift_was_not_compared(tmp_path, capsys):
    b = make_board(tmp_path)
    out = tmp_path / "r.json"
    code = main(["netcheck", str(b["gerbers"]), "--ipc356", str(make_d356(tmp_path / "board.ipc")), "--json", str(out)])
    text = capsys.readouterr().out
    assert code == 0 and json.loads(out.read_text())["shift_compared"] == []
    assert "SHIFT not compared" in text and "SHIFT needs --netlist and --pcb" in text
