"""DRILL: the drill files must have exactly the board's holes (position, size, slot length and direction, plating).

The synthetic board (tests/synth.py) plus two holes without copper:
    J1  an unnumbered plated pad with an oval drill 1.6 x 0.8, turned to 90 degrees, at (5, 5): a vertical slot
    H1  an unplated mounting hole 3.2 mm at (5, 15)
"""
import json

import pytest

from pcb_guardrails.cli import main
from synth import make_board, make_d356

EXTRA_PADS = (' (footprint "Test:Slot" (layer "F.Cu") (at 5 -5)\n'
              '  (property "Reference" "J1" (at 0 0 0) (layer "F.SilkS"))\n'
              '  (pad "" thru_hole oval (at 0 0 90) (size 2.4 1.6) (drill oval 1.6 0.8) (layers "*.Cu" "*.Mask")))\n'
              ' (footprint "Test:MountingHole" (layer "F.Cu") (at 5 -15)\n'
              '  (property "Reference" "H1" (at 0 0 0) (layer "F.SilkS"))\n'
              '  (pad "" np_thru_hole circle (at 0 0) (size 3.2 3.2) (drill 3.2) (layers "*.Cu" "*.Mask")))\n')
TOOLS = ("; #@! TA.AperFunction,Plated,PTH,ComponentDrill\nT3C0.800\n"
         "; #@! TA.AperFunction,NonPlated,NPTH,ComponentDrill\nT4C3.200\n")
SLOT_G85 = "X5.0Y4.6G85X5.0Y5.4\n"
SLOT_ROUTED = "G00X5.0Y4.6\nM15\nG01X5.0Y5.4\nM16\nG05\n"


def board(tmp_path, slot=SLOT_G85, hole="X5.0Y15.0\n", drill=lambda t: t, pcb=lambda t: t, mutate=()):
    b = make_board(tmp_path, set(mutate) | {"no_tech"})   # the extra pads have no openings in the mask files
    p = b["pcb"]
    p.write_text(pcb(p.read_text()[:-2] + EXTRA_PADS + ")\n"))
    d = b["gerbers"] / "board.drl"
    text = d.read_text().replace("%\nG90", TOOLS + "%\nG90").replace("M30", f"T3\n{slot}T4\n{hole}M30")
    d.write_text(drill(text))
    return b


def run(b, tmp_path):
    out = tmp_path / "r.json"
    code = main(["netcheck", str(b["gerbers"]), "--netlist", str(b["netlist"]), "--pcb", str(b["pcb"]), "--json", str(out)])
    return code, json.loads(out.read_text())


@pytest.mark.parametrize("slot", [SLOT_G85, SLOT_ROUTED])
def test_board_with_slots_and_unplated_holes_passes(tmp_path, slot):
    code, r = run(board(tmp_path, slot), tmp_path)
    assert code == 0 and r["drill_mismatch"] == [] and r["drills_compared"]


def test_tool_size_within_the_file_rounding_passes(tmp_path):
    """0.3004 mm for a 0.3 mm via: an inch file's four decimals round by up to 1.3 um."""
    code, r = run(board(tmp_path, drill=lambda t: t.replace("T1C0.300", "T1C0.3004")), tmp_path)
    assert code == 0 and r["drill_mismatch"] == []


@pytest.mark.parametrize("old, new, whats", [
    ("T1C0.300", "T1C0.306", ["via"]),               # just over the 5 um tolerance
    ("T2C0.800", "T2C0.900", ["R2.1", "R2.2"]),
    ("T4C3.200", "T4C3.000", ["H1 (pad without number)"]),
    ("T3C0.800", "T3C0.700", ["J1 (pad without number)"]),   # slot narrower
])
def test_wrong_tool_size_fails(tmp_path, old, new, whats):
    code, r = run(board(tmp_path, drill=lambda t: t.replace(old, new)), tmp_path)
    assert code == 1 and [(d["problem"], d["what"]) for d in r["drill_mismatch"]] == [("size", w) for w in whats]


def test_slot_too_short_fails(tmp_path):
    code, r = run(board(tmp_path, "X5.0Y4.8G85X5.0Y5.2\n"), tmp_path)
    (d,) = r["drill_mismatch"]
    assert code == 1 and d["problem"] == "size" and d["design"] == "1.600 x 0.800 mm slot, plated"
    assert d["file"] == "1.200 x 0.800 mm slot, plated"


def test_slot_turned_fails(tmp_path):
    """Same size, same centre, horizontal instead of vertical."""
    code, r = run(board(tmp_path, "X4.6Y5.0G85X5.4Y5.0\n"), tmp_path)
    (d,) = r["drill_mismatch"]
    assert code == 1 and d["problem"] == "size" and "turned to 0 degrees instead of 90" in d["file"]


def test_mounting_hole_missing_fails(tmp_path):
    """An unplated hole carries no copper, so no connectivity check can see it go."""
    code, r = run(board(tmp_path, hole=""), tmp_path)
    assert code == 1 and [(d["problem"], d["what"]) for d in r["drill_mismatch"]] == [("missing", "H1 (pad without number)")]
    assert not (r["opens"] or r["shorts"] or r["no_copper"])


def test_plating_swapped_fails(tmp_path):
    code, r = run(board(tmp_path, drill=lambda t: t.replace("NonPlated,NPTH,ComponentDrill\nT4", "Plated,PTH,ComponentDrill\nT4")),
                  tmp_path)
    (d,) = r["drill_mismatch"]
    assert code == 1 and d["problem"] == "plating" and d["file"] == "3.200 mm, plated"


def test_extra_hole_fails(tmp_path):
    code, r = run(board(tmp_path, hole="X5.0Y15.0\nX27.0Y17.0\n"), tmp_path)
    (d,) = r["drill_mismatch"]
    assert code == 1 and d["problem"] == "extra" and d["xy_kicad"] == [27.0, -17.0]


def test_drill_offset_moves_copper_not_the_hole(tmp_path):
    """KiCad's (drill d (offset x y)) shifts the pad's copper; the hole stays at the pad position (KiCad 10.0.4)."""
    b = board(tmp_path, pcb=lambda t: t.replace("(drill 0.8)", "(drill 0.8 (offset 0.3 0))"))
    for f in b["gerbers"].glob("*_Cu.g?l"):   # plotted as KiCad does: R2's pad copper 0.3 mm along x, at the offset
        f.write_text(f.read_text().replace("X19000000Y10000000D03", "X19300000Y10000000D03")
                     .replace("X21000000Y10000000D03", "X21300000Y10000000D03"))
    code, r = run(b, tmp_path)
    assert code == 0 and r["drill_mismatch"] == [] and r["shifts"] == []


def test_ipc356_mode_says_drill_was_not_compared(tmp_path, capsys):
    b = make_board(tmp_path)
    ipc = make_d356(tmp_path / "board.ipc")
    out = tmp_path / "r.json"
    code = main(["netcheck", str(b["gerbers"]), "--ipc356", str(ipc), "--json", str(out)])
    text = capsys.readouterr().out
    assert code == 0 and not json.loads(out.read_text())["drills_compared"]
    assert "DRILL not compared" in text and "drill files not compared with the board's holes" in text
