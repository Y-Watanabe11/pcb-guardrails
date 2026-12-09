"""assembly: the BOM and the position file an assembler works from, against the schematic (netlist) and the board.

All boards here are synthetic. The file layouts follow files written by kicad-cli 10.0.4 (`pcb export pos`, `sch export
bom`) and JLCPCB's help pages for its BOM and pick-and-place files."""
import json

import pytest

from pcb_guardrails.assembly import expand_refs, read_bom, read_cpl, run_assembly
from pcb_guardrails.cli import main
from pcb_guardrails.gerber import UnsupportedInput

# ref, footprint id, value, x, y (board frame, y down), angle, side, board attributes, schematic flags
PARTS = [
    ("R1", "Lib:R_0603", "10k", 10.0, 20.0, 0.0, "top", "smd", ()),
    ("R2", "Lib:R_0603", "100k", 15.0, 20.0, 90.0, "top", "smd", ()),
    ("C1", "Lib:C_0603", "100n", 12.0, 30.0, -90.0, "bottom", "smd", ()),
    ("J1", "Lib:Conn_1x02", "Conn", 30.0, 25.0, 180.0, "top", "through_hole", ()),
    ("R3", "Lib:R_0603", "0R", 20.0, 22.5, 0.0, "top", "smd dnp", ("dnp",)),
    ("TP1", "Lib:TP", "TestPoint", 25.0, 35.0, 0.0, "top", "smd exclude_from_pos_files exclude_from_bom",
     ("exclude_from_bom",)),
    ("J2", "Lib:Conn_1x03", "Conn3", 35.0, 15.0, 270.0, "top", "through_hole exclude_from_pos_files", ()),  # by hand
]
LOGOS = [("REF**", "Lib:Logo", "", 1.0, 1.0, 0.0, "top", "board_only", None),
         ("REF**", "Lib:Logo", "", 2.0, 2.0, 0.0, "top", "board_only", None)]
AUX = (5.0, 40.0)


def board_text(parts=PARTS + LOGOS, aux=AUX):
    fps = []
    for ref, fpid, value, x, y, rot, side, attrs, _ in parts:
        layer = "B.Cu" if side == "bottom" else "F.Cu"
        fps.append(f'(footprint "{fpid}" (layer "{layer}") (at {x:g} {y:g} {rot:g}) '
                   f'(property "Reference" "{ref}" (at 0 0 0) (layer "F.SilkS")) '
                   f'(property "Value" "{value}" (at 0 1 0) (layer "F.Fab")) (attr {attrs}))')
    setup = f"(setup (aux_axis_origin {aux[0]:g} {aux[1]:g}))" if aux else "(setup)"
    return f'(kicad_pcb (version 20240108) (generator "test") {setup}\n' + "\n".join(fps) + ")\n"


def netlist_text(parts=PARTS):
    comps = []
    for ref, fpid, value, *_, flags in parts:
        if flags is None:
            continue
        props = "".join(f'<property name="{f}"/>' for f in flags)
        comps.append(f'<comp ref="{ref}"><value>{value}</value><footprint>{fpid}</footprint>{props}</comp>')
    return f'<?xml version="1.0"?><export version="E"><components>{"".join(comps)}</components><nets/></export>'


def placed(parts=PARTS + LOGOS):
    """What KiCad writes into a position file: every footprint not excluded from position files (DNP included)."""
    return [p for p in parts if "exclude_from_pos_files" not in p[7]]


def pos_rows(unit="mm", origin=(0.0, 0.0), negx=False, parts=None, edit=None):
    s = 25.4 if unit == "in" else 1.0
    rows = []
    for ref, fpid, value, x, y, rot, side, *_ in placed() if parts is None else parts:
        px, py = x - origin[0], -(y - origin[1])
        if negx and side == "bottom":
            px = -px
        row = {"ref": ref, "val": value, "pkg": fpid.split(":")[1], "x": px / s, "y": py / s, "rot": rot, "side": side}
        if edit:
            row = edit(row)
        if row:
            rows.append(row)
    return rows


def kicad_csv(rows):
    out = ["Ref,Val,Package,PosX,PosY,Rot,Side"]
    out += [f'"{r["ref"]}","{r["val"]}","{r["pkg"]}",{r["x"]:.6f},{r["y"]:.6f},{r["rot"]:.6f},{r["side"]}' for r in rows]
    return "\n".join(out) + "\n"


def kicad_ascii(rows, unit="mm"):
    out = ["### Footprint positions - created on 2026-12-09T00:00:00 ###", "### Printed by KiCad version 10.0.4",
           f"## Unit = {unit}, Angle = deg.", "## Side : All",
           "# Ref     Val       Package                PosX       PosY       Rot  Side"]
    out += [f'{r["ref"]:<9} {r["val"]:<9} {r["pkg"]:<20} {r["x"]:10.4f} {r["y"]:10.4f} {r["rot"]:9.4f}  {r["side"]}'
            for r in rows]
    return "\n".join(out) + "\n## End\n"


def jlc_csv(rows):
    out = ["Designator,Mid X,Mid Y,Layer,Rotation"]
    out += [f'{r["ref"]},{r["x"]:.4f}mm,{r["y"]:.4f}mm,{r["side"].capitalize()},{r["rot"] % 360:g}' for r in rows]
    return "\n".join(out) + "\n"


def bom_parts():
    return [p for p in PARTS if "exclude_from_bom" not in p[8]]


def kicad_bom(rows=None):
    """KiCad's default BOM: one row per reference, DNP column filled for DNP parts."""
    if rows is None:
        rows = [([p[0]], p[2], p[1], "DNP" if "dnp" in p[8] else "") for p in bom_parts()]
    out = ['"Refs","Value","Footprint","Qty","DNP"']
    out += [f'"{",".join(refs)}","{v}","{fp}","{len(refs)}","{d}"' for refs, v, fp, d in rows]
    return "\n".join(out) + "\n"


def jlc_bom(rows):
    out = ["Comment,Designator,Footprint"] + [f'{v},"{",".join(refs)}",{pkg}' for refs, v, pkg in rows]
    return "\n".join(out) + "\n"


@pytest.fixture
def d(tmp_path):
    (tmp_path / "b.kicad_pcb").write_text(board_text())
    (tmp_path / "n.xml").write_text(netlist_text())
    return tmp_path


def check(d, cpl=None, bom=None, **kw):
    paths = {}
    for name, text in (("cpl", cpl), ("bom", bom)):
        if text is not None:
            ext = kw.pop(f"{name}_ext", ".csv")
            paths[name] = d / f"{name}{ext}"
            paths[name].write_text(text, encoding="utf-8")
    return run_assembly(d / "n.xml", d / "b.kicad_pcb", paths.get("cpl"), paths.get("bom"), **kw)


def kinds(r):
    return sorted((p["problem"], p["ref"]) for p in r.problems)


# ----------------------------------------------------------------------------- files KiCad writes pass
@pytest.mark.parametrize("make, unit, origin, negx, ext", [
    (kicad_csv, "mm", (0.0, 0.0), False, ".csv"),
    (kicad_csv, "mm", AUX, False, ".csv"),           # --use-drill-file-origin
    (kicad_csv, "mm", (0.0, 0.0), True, ".csv"),     # --bottom-negate-x
    (kicad_csv, "mm", AUX, True, ".csv"),
    (lambda rows: kicad_ascii(rows, "mm"), "mm", (0.0, 0.0), False, ".pos"),
    (lambda rows: kicad_ascii(rows, "in"), "in", AUX, False, ".pos"),
    (jlc_csv, "mm", (0.0, 0.0), False, ".csv"),
])
def test_position_files_as_written_pass(d, make, unit, origin, negx, ext):
    r = check(d, make(pos_rows(unit, origin, negx)), kicad_bom(), cpl_ext=ext)
    assert r.problems == [], r.problems
    assert [(w["problem"], w["ref"]) for w in r.warnings] == [("CPL-DNP", "R3")]
    f = r.cpl["frame"]
    assert f["origin"] == ("drill / place origin" if origin == AUX else "page origin")
    assert f["bottom_x_negated"] is negx
    assert f["unit"] == unit
    assert r.cpl["rows_on_their_parts"] == 5      # R1 R2 C1 J1 R3; the two REF** logos share a reference


def test_kicad_csv_in_inches_fails_unless_inches_are_meant(d):
    """kicad-cli writes inches by default, and a CSV does not say so."""
    text = kicad_csv(pos_rows("in"))
    r = check(d, text)
    assert kinds(r) == [("CPL-UNITS", None)]
    assert r.cpl["frame"]["unit"] == "in"
    assert check(d, text, units="in").problems == []


def test_a_forced_wrong_unit_is_not_checked(d):
    with pytest.raises(UnsupportedInput, match="no origin and unit"):
        check(d, kicad_csv(pos_rows("in")), units="mm")


def test_units_in_the_header(d):
    text = kicad_csv(pos_rows("in")).replace("PosX,PosY", "PosX(in),PosY(in)", 1)
    assert check(d, text).problems == []


def test_rows_without_a_reference(d):
    """Footprints with an empty reference: KiCad writes "" in a CSV and blank columns in the ASCII form."""
    rows = pos_rows() + [{"ref": "", "val": "", "pkg": "abc-uuid", "x": 50.0, "y": -50.0, "rot": 0.0, "side": "top"}]
    assert check(d, kicad_csv(rows)).problems == []
    assert check(d, kicad_ascii(rows), cpl_ext=".pos").problems == []


def test_missing_because_only_the_board_says_dnp(d, tmp_path):
    (d / "b.kicad_pcb").write_text(board_text().replace("(attr smd)", "(attr smd dnp)", 1))   # R1
    r = check(d, kicad_csv(pos_rows(edit=lambda row: None if row["ref"] in ("R1", "R3") else row)))
    assert kinds(r) == [("CPL-MISSING", "R1")] and "board marks it DNP" in r.problems[0]["text"]


def test_units_in_the_cells(d):
    rows = pos_rows()
    text = "Designator,Mid X,Mid Y,Layer,Rotation\n" + "".join(
        f'{r["ref"]},{r["x"] / 0.0254:.2f}mil,{r["y"] / 0.0254:.2f}mil,{r["side"]},{r["rot"]:g}\n' for r in rows)
    r = check(d, text)
    assert r.problems == [] and r.cpl["rows_on_their_parts"] == 5


def test_dnp_parts_left_out_pass(d):
    """--exclude-dnp: the DNP part is not in the file, and nothing is missing."""
    r = check(d, kicad_csv(pos_rows(edit=lambda row: None if row["ref"] == "R3" else row)))
    assert r.problems == [] and r.warnings == []


# ----------------------------------------------------------------------------- position file faults
def test_missing_part(d):
    r = check(d, kicad_csv(pos_rows(edit=lambda row: None if row["ref"] == "R2" else row)))
    assert kinds(r) == [("CPL-MISSING", "R2")]


def test_missing_through_hole_part_and_smd_only(d):
    text = kicad_csv(pos_rows(edit=lambda row: None if row["ref"] == "J1" else row))
    r = check(d, text)
    assert kinds(r) == [("CPL-MISSING", "J1")] and "--smd-only" in r.problems[0]["text"]
    assert check(d, text, smd_only=True).problems == []


def test_extra_and_duplicate_rows(d):
    rows = pos_rows()
    rows.append(dict(rows[0], ref="R99"))
    rows.append(dict(rows[0]))                     # R1 twice
    r = check(d, kicad_csv(rows))
    assert kinds(r) == [("CPL-DUP", "R1"), ("CPL-EXTRA", "R99")]


def test_board_only_footprints_sharing_a_reference_are_not_duplicates(d):
    r = check(d, kicad_csv(pos_rows()))
    assert not any(p["problem"] == "CPL-DUP" for p in r.problems)


@pytest.mark.parametrize("dx, dy, fails", [(0.5, 0.0, True), (0.0, -0.02, True), (0.005, 0.005, False)])
def test_moved_part(d, dx, dy, fails):
    r = check(d, kicad_csv(pos_rows(edit=lambda row: dict(row, x=row["x"] + dx, y=row["y"] + dy)
                                    if row["ref"] == "R1" else row)))
    assert kinds(r) == ([("CPL-POS", "R1")] if fails else [])


def test_moved_bottom_part_with_negated_x(d):
    """C1 is on the bottom: with --bottom-negate-x a move along the file's X is still found. (C1 is the only bottom part,
    so once it is moved nothing tells whether X was negated; either reading leaves C1 off its footprint.)"""
    r = check(d, kicad_csv(pos_rows(negx=True, edit=lambda row: dict(row, x=row["x"] + 1) if row["ref"] == "C1" else row)))
    assert kinds(r) == [("CPL-POS", "C1")]


@pytest.mark.parametrize("drot, fails", [(90, True), (180, True), (-0.5, True), (360, False), (-360, False),
                                         (-0.005, False), (359.995, False)])
def test_rotated_part(d, drot, fails):
    r = check(d, kicad_csv(pos_rows(edit=lambda row: dict(row, rot=row["rot"] + drot) if row["ref"] == "C1" else row)))
    assert kinds(r) == ([("CPL-ROT", "C1")] if fails else [])


def test_rotation_offsets(d):
    """The assembler's own rotations, given by the human: by reference or by footprint name."""
    text = kicad_csv(pos_rows(edit=lambda row: dict(row, rot=row["rot"] + 90) if row["pkg"] == "R_0603" else row))
    assert kinds(check(d, text)) == [("CPL-ROT", "R1"), ("CPL-ROT", "R2")]   # R3 is DNP: not compared
    offs = d / "rot.csv"
    offs.write_text("Footprint,Offset\nR_0603,90\n")
    assert check(d, text, rotation_offsets=offs).problems == []
    offs.write_text("Ref,Offset\nR1,90\n")
    assert kinds(check(d, text, rotation_offsets=offs)) == [("CPL-ROT", "R2")]
    offs.write_text("Footprint,Offset\nLib:R_0603,-90\n")         # the wrong direction
    assert kinds(check(d, text, rotation_offsets=offs)) == [("CPL-ROT", "R1"), ("CPL-ROT", "R2")]


def test_side_flipped(d):
    r = check(d, kicad_csv(pos_rows(edit=lambda row: dict(row, side="top") if row["ref"] == "C1" else row)))
    assert kinds(r) == [("CPL-SIDE", "C1")]


def test_whole_file_moved(d):
    """Another origin, or the board moved after the export: every part off by the same amount."""
    text = kicad_csv(pos_rows(edit=lambda row: dict(row, x=row["x"] + 3, y=row["y"] - 2)))
    r = check(d, text)
    assert kinds(r) == [("CPL-OFFSET", None)] and r.problems[0]["offset"] == [3.0, -2.0]
    assert check(d, text, offset=(3.0, -2.0)).problems == []
    assert kinds(check(d, text, offset=(3.0, 2.0))) == [("CPL-OFFSET", None)]


def test_whole_file_moved_and_one_part_moved_again(d):
    text = kicad_csv(pos_rows(edit=lambda row: dict(row, x=row["x"] + 3 + (1 if row["ref"] == "R2" else 0))))
    assert kinds(check(d, text)) == [("CPL-OFFSET", None), ("CPL-POS", "R2")]


def test_a_file_for_another_board_is_not_checked(d):
    text = kicad_csv(pos_rows(edit=lambda row: dict(row, x=row["x"] * 1.7, y=row["y"] * 0.3 + len(row["ref"]))))
    with pytest.raises(UnsupportedInput, match="is it for this board"):
        check(d, text)


@pytest.mark.parametrize("text, ext, match", [
    ("Name,X,Y\nR1,1,2\n", ".csv", "no header"),
    ("Ref,PosX,PosY,Rot,Side\nR1,abc,2,0,top\n", ".csv", "not a coordinate"),
    ("Ref,PosX,PosY,Rot,Side\nR1,1,2,0,middle\n", ".csv", "neither top nor bottom"),
    ("anything", ".xlsx", "spreadsheet"),
    ("## Side : All\n# Ref Val Package PosX PosY Rot Side\nR1 10k R 1 2 0 top\n", ".pos", "Unit"),
])
def test_unreadable_position_files(d, text, ext, match):
    p = d / f"bad{ext}"
    p.write_text(text)
    with pytest.raises(UnsupportedInput, match=match):
        read_cpl(p)


# ----------------------------------------------------------------------------- BOM
def test_bom_ranges_and_separators():
    assert expand_refs("C1,C3-C5 R2;R7") == ["C1", "C3", "C4", "C5", "R2", "R7"]
    assert expand_refs("C501-503") == ["C501", "C502", "C503"]
    assert expand_refs("U1-A") == ["U1-A"]


def test_grouped_kicad_bom_passes(d):
    """Grouped by value, footprint and DNP, with KiCad's ranges."""
    rows = [(["R1"], "10k", "Lib:R_0603", ""), (["R2"], "100k", "Lib:R_0603", ""), (["C1"], "100n", "Lib:C_0603", ""),
            (["J1"], "Conn", "Lib:Conn_1x02", ""), (["J2"], "Conn3", "Lib:Conn_1x03", ""),
            (["R3"], "0R", "Lib:R_0603", "未実装(DNP)")]
    assert check(d, bom=kicad_bom(rows)).problems == []


def test_bom_without_dnp_parts_passes(d):
    """--exclude-dnp: the DNP part is not listed at all."""
    rows = [([p[0]], p[2], p[1], "") for p in bom_parts() if "dnp" not in p[8]]
    assert check(d, bom=kicad_bom(rows)).problems == []


def test_jlc_bom(d):
    rows = [(["R1"], "10k", "0603"), (["R2"], "100k", "0603"), (["C1"], "100n", "0603"), (["J1"], "Conn", "TH"),
            (["J2"], "Conn3", "TH")]
    r = check(d, bom=jlc_bom(rows))
    assert r.problems == [] and any("not library:name" in n for n in r.notes)
    r = check(d, bom=jlc_bom(rows + [(["R3"], "0R", "0603")]))
    assert kinds(r) == [("BOM-DNP", "R3")] and "no DNP column" in r.problems[0]["text"]


def default_rows():
    return [([p[0]], p[2], p[1], "DNP" if "dnp" in p[8] else "") for p in bom_parts()]


def edit_bom(fn):
    return kicad_bom([x for x in (fn(r) for r in default_rows()) if x])


@pytest.mark.parametrize("fn, expected", [
    (lambda r: None if r[0] == ["R2"] else r, [("BOM-MISSING", "R2")]),
    (lambda r: (r[0], r[1], r[2], "") if r[0] == ["R3"] else r, [("BOM-DNP", "R3")]),
    (lambda r: (r[0], r[1], r[2], "DNP") if r[0] == ["R1"] else r, [("BOM-MISSING", "R1")]),
    (lambda r: (r[0], "100k" if r[1] == "10k" else "10k" if r[1] == "100k" else r[1], r[2], r[3]),
     [("BOM-VALUE", "R1"), ("BOM-VALUE", "R2")]),
    (lambda r: (r[0], r[1], "Lib:C_0805", r[3]) if r[0] == ["C1"] else r, [("BOM-FOOTPRINT", "C1")]),
    (lambda r: (r[0], r[1], "Other_Lib:C_0603", r[3]) if r[0] == ["C1"] else r, []),   # another library nickname
    (lambda r: (r[0] + ["R99"], r[1], r[2], r[3]) if r[0] == ["R1"] else r, [("BOM-EXTRA", "R99")]),
    (lambda r: (r[0] + ["TP1"], r[1], r[2], r[3]) if r[0] == ["R1"] else r, [("BOM-EXTRA", "TP1")]),
    (lambda r: (r[0] + ["R1"], r[1], r[2], r[3]) if r[0] == ["R2"] else r, [("BOM-DUP", "R1")]),
])
def test_bom_faults(d, fn, expected):
    r = check(d, bom=edit_bom(fn))
    got = [k for k in kinds(r) if k[0] != "BOM-QTY"]
    assert got == sorted(expected)


def test_bom_quantity(d):
    text = kicad_bom().replace('"10k","Lib:R_0603","1"', '"10k","Lib:R_0603","2"')
    assert kinds(check(d, bom=text)) == [("BOM-QTY", "R1")]


def test_row_mixing_fitted_and_dnp_parts(d):
    """Grouped by value and footprint only, KiCad marks a row DNP when any of its parts is: R1 would not be fitted."""
    rows = [(["R1", "R3"], "10k", "Lib:R_0603", "DNP")] + [r for r in default_rows() if r[0][0] not in ("R1", "R3")]
    r = check(d, bom=kicad_bom(rows))
    assert ("BOM-MISSING", "R1") in kinds(r) and "group the BOM by DNP" in r.problems[0]["text"]


def test_ignore_values(d):
    rows = [(r[0], r[1] + " 1% 0603", r[2], r[3]) for r in default_rows()]
    assert {k for k, _ in kinds(check(d, bom=kicad_bom(rows)))} == {"BOM-VALUE"}
    assert check(d, bom=kicad_bom(rows), values=False).problems == []


def test_read_bom_dnp_words(tmp_path):
    p = tmp_path / "b.csv"
    p.write_text('Refs,Value,DNP\nR1,1k,no\nR2,1k,DNP\nR3,1k,\nR4,1k,0\n')
    assert [r.dnp for r in read_bom(p)[0]] == [False, True, False, False]


# ----------------------------------------------------------------------------- command line
def test_cli_exit_codes(d):
    (d / "pos.csv").write_text(kicad_csv(pos_rows()))
    (d / "bom.csv").write_text(kicad_bom())
    base = ["assembly", "--netlist", str(d / "n.xml"), "--pcb", str(d / "b.kicad_pcb")]
    out = d / "r.json"
    assert main(base + ["--cpl", str(d / "pos.csv"), "--bom", str(d / "bom.csv"), "--json", str(out)]) == 0
    assert json.loads(out.read_text())["ok"] is True
    (d / "pos.csv").write_text(kicad_csv(pos_rows(edit=lambda row: dict(row, x=row["x"] + 3))))
    assert main(base + ["--cpl", str(d / "pos.csv")]) == 1
    assert main(base + ["--cpl", str(d / "pos.csv"), "--cpl-offset=3,0"]) == 0
    (d / "pos.csv").write_text("Name,X\n")
    assert main(base + ["--cpl", str(d / "pos.csv")]) == 2
    assert main(base) == 2                                       # neither file given
