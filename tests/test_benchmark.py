"""The fault-injection benchmark (benchmarks/faults.py): each edit does what its name says, and on the synthetic
boards the faults a check is built for are all caught."""
import random
import sys
from pathlib import Path

import pytest
from shapely.ops import unary_union

sys.path.insert(0, str(Path(__file__).parent.parent / "benchmarks"))

import faults  # noqa: E402
from pcb_guardrails.gerber import hole_extent, parse_drill, parse_gerber  # noqa: E402
from synth import _gerber, make_board, make_plane_board  # noqa: E402

ARC = "G75*\nD10*\nX1000000Y0D02*\nG03X0Y1000000I-1000000J0D01*\nG01*\n"


def _layer(tmp_path, body, name="l.gbr"):
    p = tmp_path / name
    p.write_text(_gerber("Copper,L1,Top", body))
    return p


def _bounds(path):
    return unary_union(parse_gerber(path).objects).bounds


def test_shift_moves_coordinates_not_arc_offsets(tmp_path):
    src = _layer(tmp_path, ARC + "D11*\nX5000000Y5000000D03*\n")
    moved = tmp_path / "m.gbr"
    moved.write_text(faults.shift_gerber(src.read_text(), 0.5, -0.2))
    assert _bounds(moved) == pytest.approx([b + d for b, d in zip(_bounds(src), (0.5, -0.2, 0.5, -0.2))], abs=1e-6)
    assert "I-1000000J0" in moved.read_text()   # relative arc offsets unchanged
    assert "%ADD11R,1.000000X1.000000*%" in moved.read_text()   # aperture definitions untouched


def test_drop_regions_keeps_strokes(tmp_path):
    region = "G36*\nX0Y0D02*\nX5000000Y0D01*\nX5000000Y5000000D01*\nX0Y0D01*\nG37*\n"
    src = _layer(tmp_path, region + "D10*\nX10000000Y0D02*\nX12000000Y0D01*\n")
    out = tmp_path / "o.gbr"
    out.write_text(faults.drop_regions(src.read_text()))
    assert len(parse_gerber(src).objects) == 2 and len(parse_gerber(out).objects) == 1


def test_empty_layer_has_no_copper(tmp_path):
    src = _layer(tmp_path, ARC + "D11*\nX5000000Y5000000D03*\n")
    out = tmp_path / "o.gbr"
    out.write_text(faults.empty_gerber(src.read_text()))
    assert parse_gerber(out).objects == []


def test_added_stroke_joins_the_two_points(tmp_path):
    src = _layer(tmp_path, "D11*\nX0Y0D03*\nX5000000Y0D03*\n")
    out = tmp_path / "o.gbr"
    out.write_text(faults.add_stroke(src.read_text(), (0, 0), (5, 0), 0.1))
    assert len(unary_union(parse_gerber(src).objects).geoms) == 2
    assert unary_union(parse_gerber(out).objects).geom_type == "Polygon"


def test_flash_is_dropped_only_where_it_is(tmp_path):
    text = _layer(tmp_path, "D11*\nX0Y0D03*\nX5000000Y0D03*\n").read_text()
    assert faults.drop_flash_at(text, (2.5, 0)) is None
    out = tmp_path / "o.gbr"
    out.write_text(faults.drop_flash_at(text, (5, 0)))
    (obj,) = parse_gerber(out).objects
    assert obj.centroid.x == pytest.approx(0)


def test_drill_edits(tmp_path):
    b = make_board(tmp_path)
    text = (b["gerbers"] / "board.drl").read_text()
    hits = faults.drill_hits(text)
    assert [(h.plated, h.via) for h in hits] == [(True, True), (True, False), (True, False)]
    out = tmp_path / "s.drl"
    out.write_text(faults.shift_excellon(text, 0.2, 0))
    assert [h.xy[0] for h in parse_drill(out)] == pytest.approx([h.xy[0] + 0.2 for h in parse_drill(b["gerbers"] / "board.drl")])


def test_drill_tool_edits(tmp_path):
    b = make_board(tmp_path)
    text = (b["gerbers"] / "board.drl").read_text()
    tools = faults.drill_tools(text)
    assert {t: (v["d_mm"], v["plated"]) for t, v in tools.items()} == {1: (0.3, True), 2: (0.8, True)}
    out = tmp_path / "o.drl"
    out.write_text(faults.resize_tool(text, 2, 0.1))
    assert sorted(round(h.diameter, 4) for h in parse_drill(out)) == [0.3, 0.9, 0.9]
    out.write_text(faults.flip_plating(text, 1))
    assert [h.plated for h in parse_drill(out)] == [False, True, True]
    out.write_text(faults.add_hit(text, 1, (3.5, -2.25)))
    assert [h.xy for h in parse_drill(out)][-1] == pytest.approx((3.5, -2.25))


def test_slot_is_turned_about_its_centre(tmp_path):
    text = "M48\n; #@! TF.FileFunction,NonPlated,1,2,NPTH\nMETRIC\nT1C0.800\n%\nG90\nT1\nX5.0Y4.6G85X5.0Y5.4\nM30\n"
    (line,) = faults.slots(text)
    out = tmp_path / "o.drl"
    out.write_text(faults.turn_slot(text, line))
    (h,) = parse_drill(out)
    c, length, width, direction = hole_extent(h.geom)
    assert c == pytest.approx((5, 5)) and length == pytest.approx(1.6) and direction % 180 == pytest.approx(0, abs=1e-6)


def test_mask_and_paste_edits(tmp_path):
    b = make_board(tmp_path)
    g = b["gerbers"]
    fmask, bpaste = (g / "board-F_Mask.gts").read_text(), (g / "board-B_Paste.gbp").read_text()
    assert faults.has_image(fmask) and not faults.has_image(bpaste)
    assert "TF.FileFunction,Soldermask,Bot*" in faults.other_side(fmask)
    assert faults.other_side(faults.other_side(fmask)) == fmask
    assert faults.same_image(fmask, faults.other_side(fmask))       # attributes aside, the same image
    assert not faults.same_image(fmask, (g / "board-B_Mask.gbs").read_text())
    as_paste = faults.mask_as_paste(fmask)
    assert "TF.FileFunction,Paste,Top*" in as_paste and "TF.FilePolarity,Positive*" in as_paste
    out = tmp_path / "o.gbr"
    out.write_text(faults.add_flash(bpaste, (25, 10), 0.8))
    (obj,) = parse_gerber(out).objects
    assert obj.centroid.coords[0] == pytest.approx((25, 10)) and obj.area == pytest.approx(3.14159 * 0.16, rel=0.01)


def test_benchmark_on_the_synthetic_boards(tmp_path):
    b = make_board(tmp_path / "two")
    board = faults.Board("two", b["gerbers"], b["netlist"], b["pcb"])
    r = faults.run_board(board, samples=3, seed=1)
    assert "skipped" not in r and all(c["exit"] == 0 for c in r["baseline"].values())
    got = {}
    for m in r["mutants"]:
        got.setdefault(m["fault"], set()).add(m["verdict"])
    # the faults these checks are built for: always caught
    for fault in ("layer empty", "layer shifted 0.05 mm", "layer shifted 0.1 mm", "layer shifted 0.5 mm",
                  "drill in the wrong unit", "via hole missing",
                  "component hole missing", "short between neighbouring pads", "pad flash missing",
                  "drill size +0.1 mm", "hole plating swapped", "extra hole",
                  "mask file missing", "mask layer shifted 0.05 mm", "mask layer shifted 0.5 mm", "mask top and bottom swapped",
                  "mask opening missing", "paste file missing", "paste layer shifted 0.05 mm", "paste layer shifted 0.2 mm",
                  "paste aperture missing",
                  "paste on a pad without paste", "mask file used as paste"):
        assert got[fault] == {"FAIL"}, fault
    # small shifts change neither connectivity nor coverage: only SHIFT sees them
    small = [m for m in r["mutants"] if m["fault"] in ("layer shifted 0.05 mm", "paste layer shifted 0.05 mm")]
    assert small and all(m["checks"]["netcheck"]["found"] == ["shifts"] for m in small)
    for fault in ("layer file missing", "drill files missing"):
        assert got[fault] <= {"FAIL", "NOT CHECKED"}, fault
    # no mask or paste file at all: not compared (a NOTE), so the fault passes netcheck
    assert got["mask files missing (both sides)"] == got["paste files missing (both sides)"] == {"MISSED"}
    assert "paste top and bottom swapped" not in got   # the bottom paste file draws nothing

    # the same seed gives the same mutants
    again = faults.run_board(faults.Board("two", b["gerbers"], b["netlist"], b["pcb"]), samples=3, seed=1)
    assert [m["detail"] for m in again["mutants"]] == [m["detail"] for m in r["mutants"]]

    plane = faults.run_board(faults.Board("plane", make_plane_board(tmp_path / "p", filled=True)), samples=3, seed=1)
    assert plane["plane_min"] == {"In1.Cu": pytest.approx(0.459, abs=1e-3)}
    pours = [m for m in plane["mutants"] if m["fault"] == "pours missing"]
    assert [m["verdict"] for m in pours] == ["FAIL"] and pours[0]["checks"]["fill"]["found"] == ["In1.Cu"]


def test_mask_and_paste_mutants_change_the_board(tmp_path):
    """No swap of two equal images, no paste added where the footprint draws paste anyway."""
    b = make_board(tmp_path)
    g = b["gerbers"]
    (g / "board-B_Mask.gbs").write_text(faults.other_side((g / "board-F_Mask.gts").read_text()))   # same openings
    pcb = b["pcb"].read_text()
    i = pcb.index('(footprint "Test:TP"')   # U1 (copper, no paste): its footprint now draws paste on F.Paste
    pcb = pcb[:i] + pcb[i:].replace("(pad ", '(fp_rect (start -1 -1) (end 1 1) (layer "F.Paste")) (pad ', 1)
    b["pcb"].write_text(pcb)
    ms = faults.mutants(faults.Board("two", g, b["netlist"], b["pcb"]), 50, random.Random("1:two"))
    assert "mask top and bottom swapped" not in {m.fault for m in ms}
    added = [m.detail for m in ms if m.fault == "paste on a pad without paste"]
    assert sorted(added) == ["R2.1 on B.Paste", "R2.1 on F.Paste", "R2.2 on B.Paste", "R2.2 on F.Paste"]


def test_clean_board_that_fails_is_skipped(tmp_path):
    b = make_board(tmp_path, {"open_A"})
    r = faults.run_board(faults.Board("bad", b["gerbers"], b["netlist"], b["pcb"]), samples=1, seed=1)
    assert "does not pass" in r["skipped"] and r["mutants"] == []


def test_seeded_samples_differ_by_board(tmp_path):
    b = make_board(tmp_path)
    one = faults.mutants(faults.Board("a", b["gerbers"], b["netlist"], b["pcb"]), 1, random.Random("1:a"))
    assert one and all(m.edits for m in one)


POS = ('Ref,Val,Package,PosX,PosY,Rot,Side\n"R1","10k","R_SMD",10.000000,10.000000,0.000000,top\n'
       '"R2","1k","R_THT",20.000000,10.000000,0.000000,top\n"U1","TP","TP",25.000000,10.000000,0.000000,top\n')
BOM = ('"Refs","Value","Footprint","Qty","DNP"\n"R1","10k","Test:R_SMD","1",""\n"R2","1k","Test:R_THT","1",""\n'
       '"U1","TP","Test:TP","1","DNP"\n')


def _with_assembly(b, tmp_path):
    """The synthetic board's position file and BOM as kicad-cli writes them (CSV, mm); values in the netlist, U1 DNP."""
    net = b["netlist"].read_text()
    for ref, val, fp, dnp in (("R1", "10k", "Test:R_SMD", ""), ("R2", "1k", "Test:R_THT", ""),
                              ("U1", "TP", "Test:TP", '<property name="dnp"/>')):
        net = net.replace(f'<comp ref="{ref}"/>', f'<comp ref="{ref}"><value>{val}</value><footprint>{fp}</footprint>{dnp}</comp>')
    b["netlist"].write_text(net)
    (tmp_path / "pos.csv").write_text(POS)
    (tmp_path / "bom.csv").write_text(BOM)
    return tmp_path / "pos.csv", tmp_path / "bom.csv"


def test_assembly_file_edits():
    for i, cells in faults.csv_rows(POS)[1:]:
        assert faults.put_row(POS, i, cells, False) == POS          # KiCad's quoting kept
    for i, cells in faults.csv_rows(BOM):
        assert faults.put_row(BOM, i, cells, True) == BOM
    assert faults.put_row(BOM, 2, None, True) == BOM.replace('"R2","1k","Test:R_THT","1",""\n', "")
    inch = faults.pos_in_inches(POS)
    assert '"R1","10k","R_SMD",0.393701,0.393701,0.000000,top' in inch and inch.startswith("Ref,Val,")


def test_assembly_mutants(tmp_path):
    b = make_board(tmp_path / "two")
    cpl, bom = _with_assembly(b, tmp_path)
    board = faults.Board("two", b["gerbers"], b["netlist"], b["pcb"], cpl, bom)
    r = faults.run_board(board, samples=3, seed=1)
    assert "skipped" not in r and r["baseline"]["assembly"] == {"exit": 0, "found": []}
    got = {}
    for m in r["mutants"]:
        got.setdefault(m["fault"], []).append(m)
    expected = {"CPL row missing": "CPL-MISSING", "CPL part rotated 90 degrees": "CPL-ROT",
                "CPL part on the other side": "CPL-SIDE", "CPL written in inches (no unit stated)": "CPL-UNITS",
                "BOM row missing": "BOM-MISSING", "BOM fitted part marked DNP": "BOM-MISSING",
                "BOM DNP part fitted": "BOM-DNP", "BOM values swapped": "BOM-VALUE",
                "BOM footprint changed": "BOM-FOOTPRINT"}
    expected.update({f"CPL part moved {s} mm": "CPL-POS" for s in faults.SHIFTS_MM})
    for fault, kind in expected.items():
        assert got[fault] and all(m["verdict"] == "FAIL" and m["checks"]["assembly"]["found"] == [kind]
                                  for m in got[fault]), fault
    assert {m["detail"] for m in got["CPL row missing"]} == {"R1", "R2"}      # U1 is DNP: leaving it out is no fault
    assert [m["detail"] for m in got["BOM DNP part fitted"]] == ["U1"]
    assert "CPL part rotated 180 degrees" not in got                          # no part with three pads
    # the Gerber faults are judged as before: the assembly files are unchanged there and pass
    assert all(m["checks"]["assembly"] == {"exit": 0, "found": []} for m in r["mutants"]
               if not m["fault"].startswith(("CPL", "BOM")))
    # drawn last: the earlier mutants are the same with or without the assembly files
    plain = faults.mutants(faults.Board("two", b["gerbers"], b["netlist"], b["pcb"]), 3, random.Random("1:two"))
    both = faults.mutants(board, 3, random.Random("1:two"))
    assert [(m.fault, m.detail) for m in both[:len(plain)]] == [(m.fault, m.detail) for m in plain]
    assert all(m.fault.startswith(("CPL", "BOM")) for m in both[len(plain):])
