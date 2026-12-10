"""Drill files as other CAD tools write them: coordinates left out (Altium), routs with arcs (LibrePCB, XNC 3.13-3.14),
Allegro's files with no M48 and its nc_param.txt, repeat codes, and --drill-format for files that state no number
format (DipTrace). Every file here is synthetic."""
import math

import pytest
from shapely.geometry import Point

from pcb_guardrails.cli import main
from pcb_guardrails.freeze import kind_of
from pcb_guardrails.gerber import (DrillFormat, UnsupportedInput, discover, drill_format_option, parse_drill,
                                   read_nc_param)
from synth import make_board

PLATED = "; #@! TF.FileFunction,Plated,1,2,PTH\n"


def drl(tmp_path, header, body, name="d.drl", plated=PLATED):
    p = tmp_path / name
    p.write_text("M48\n" + plated + header + "%\nG90\nG05\n" + body + "M30\n")
    return p


def xys(holes):
    return [tuple(round(v, 4) for v in h.xy) for h in holes]


# ----------------------------------------------------------------------------- coordinates left out
def test_a_coordinate_left_out_keeps_its_value(tmp_path):
    """Altium writes only the coordinate that changed (Y0041); KiCad's GerbView and gerbonara read it so."""
    holes = parse_drill(drl(tmp_path, "METRIC\nT1C0.5\n", "T1\nX1.0Y2.0\nY3.0\nX4.0\n"))
    assert xys(holes) == [(1.0, 2.0), (1.0, 3.0), (4.0, 3.0)]


def test_altium_integer_coordinate_left_out(tmp_path):
    holes = parse_drill(drl(tmp_path, ";FILE_FORMAT=2:5\nINCH,LZ\nT1C0.02\n", "T1\nX01Y02\nY03\n"))
    assert xys(holes) == [(25.4, 50.8), (25.4, 76.2)]


@pytest.mark.parametrize("body, match", [
    ("T1\nY3.0\n", "before any position"),
    ("T1\nX1.0Y1.0\nX2.0G85X3.0Y1.0\n", "leaves out a coordinate"),
    ("X1.0Y1.0\n", "no tool selected"),
    ("T1\nT9\nX1.0Y1.0\n", "T9 is used but not defined"),
])
def test_coordinates_that_cannot_be_placed_stop(tmp_path, body, match):
    with pytest.raises(UnsupportedInput, match=match):
        parse_drill(drl(tmp_path, "METRIC\nT1C0.5\n", body))


# ----------------------------------------------------------------------------- routs and arcs
def test_a_rout_is_one_hole(tmp_path):
    (h,) = parse_drill(drl(tmp_path, "METRIC\nT1C1.0\n", "T1\nG00X0.0Y0.0\nM15\nG01X5.0Y0.0\nG01X5.0Y5.0\nM16\nG05\n"))
    assert h.xy == (0.0, 0.0) and h.geom.contains(Point(5.0, 2.5)) and not h.geom.contains(Point(2.5, 2.5))


@pytest.mark.parametrize("g, on, off", [
    ("G03", (math.sqrt(0.5), math.sqrt(0.5)), (1 - math.sqrt(0.5), 1 - math.sqrt(0.5))),
    ("G02", (1 - math.sqrt(0.5), 1 - math.sqrt(0.5)), (math.sqrt(0.5), math.sqrt(0.5))),
])
def test_arc_by_radius(tmp_path, g, on, off):
    """XNC 3.13-3.14: G02 clockwise, G03 counter-clockwise, A the radius, at most 180 degrees. From (1, 0) to (0, 1)
    with radius 1, counter-clockwise goes round (0, 0), clockwise round (1, 1)."""
    (h,) = parse_drill(drl(tmp_path, "METRIC\nT1C0.1\n", f"T1\nG00X1.0Y0.0\nM15\n{g}X0.0Y1.0A1.0\nM16\n"))
    assert h.geom.contains(Point(*on)) and h.geom.distance(Point(*off)) > 0.3


def test_librepcb_slot_of_arcs_and_a_line(tmp_path):
    """LibrePCB 0.1.2 NPTH rout: G00, M15, G03 / G02 with A, G01, M16 (one slot)."""
    body = "T1\nG00X-22.308026Y16.641974\nM15\nG03X-21.0Y18.438026A1.571104\nG01X-20.0Y20.0\nG02X-19.0Y23.0A2.236068\nM16\n"
    (h,) = parse_drill(drl(tmp_path, "METRIC\nT1C1.6\n", body, plated="; #@! TF.FileFunction,NonPlated,1,2,NPTH\n"))
    assert not h.plated and h.geom.contains(Point(-19.0, 23.0)) and h.geom.contains(Point(-22.308, 16.642))


@pytest.mark.parametrize("body, match", [
    ("T1\nG00X0.0Y0.0\nM15\nG03X3.0Y0.0A1.0\nM16\n", "radius is shorter"),
    ("T1\nG00X0.0Y0.0\nM15\nG03X0.0Y0.0A1.0\nM16\n", "ends where it starts"),
    ("T1\nG00X0.0Y0.0\nG03X1.0Y1.0A1.0\n", "tool up"),
    ("T1\nX1.0Y1.0A1.0\n", "not supported"),
    ("T1\nG00X0.0Y0.0\nM15\nG03X1.0Y1.0\nM16\n", "not supported"),            # an arc with no radius
    ("T1\nM15\nG01X1.0Y0.0\nM16\n", "no G00 rout start"),
    ("T1\nG00X0.0Y0.0\nM15\nG01X1.0Y0.0\n", "ends while the tool is down"),
    ("T1\nG00X0.0Y0.0\nM15\nT2\nG01X1.0Y0.0\nM16\n", "tool change"),
    ("T1\nG00X0.0Y0.0\nM15\nG00X1.0Y0.0\nM16\n", "while the tool is down"),
])
def test_routs_that_cannot_be_read_stop(tmp_path, body, match):
    with pytest.raises(UnsupportedInput, match=match):
        parse_drill(drl(tmp_path, "METRIC\nT1C0.5\nT2C0.6\n", body))


# ----------------------------------------------------------------------------- repeat codes
def test_repeat_adds_holes_by_a_step(tmp_path):
    """R<n>X<dx>Y<dy>: the last hole n more times, each a step further (KiCad's GerbView)."""
    holes = parse_drill(drl(tmp_path, "METRIC\nT1C0.5\n", "T1\nX1.0Y1.0\nR03X0.5\nR01Y-1.0\n"))
    assert xys(holes) == [(1.0, 1.0), (1.5, 1.0), (2.0, 1.0), (2.5, 1.0), (2.5, 0.0)]


@pytest.mark.parametrize("body", ["T1\nR02X0.5\n", "T1\nG00X0.0Y0.0\nR02X0.5\n", "T1\nX1.0Y1.0\nT2\nR02X0.5\n"])
def test_repeat_with_no_hole_before_it_stops(tmp_path, body):
    with pytest.raises(UnsupportedInput, match="no hole comes before it"):
        parse_drill(drl(tmp_path, "METRIC\nT1C0.5\nT2C0.6\n", body))


# ----------------------------------------------------------------------------- Allegro
ALLEGRO_HEAD = (";LEADER: 12 \n;HEADER: \n;CODE  : ASCII \n;FILE  : x-1-2.drl for  ... layers TOP and BOTTOM\n"
                ";DESIGN: x.brd\n")
NC_PARAM = ("INTEGER-PLACES         2\nDECIMAL-PLACES         5\nX-OFFSET               0.000000\n"
            "Y-OFFSET               0.000000\nCOORDINATES            ABSOLUTE\nOUTPUT-UNITS           METRIC\n"
            "SUPPRESS-LEAD-ZEROES   NO\nSUPPRESS-TRAIL-ZEROES  NO\nTOOL-SELECT            NO\n")
FMT = DrillFormat((2, 5), "keep", 1.0, "nc_param.txt")


def holesize(n, d, plated="PLATED", unit="MM", qty=1, t=False):
    return f";{f'T{n:02d}' if t else '   '} Holesize {n}. = {d:.6f} Tolerance = +0.080000/-0.080000 {plated} {unit} Quantity = {qty}\n"


def allegro(tmp_path, tools, body, name="x-1-2.drl"):
    p = tmp_path / name
    p.write_text(ALLEGRO_HEAD + "".join(tools) + "%\nG90\n" + body + "M30\n")
    return p


def test_allegro_file_with_no_m48(tmp_path):
    """No M48 and no tool selects (TOOL-SELECT NO): the holes come in Holesize order, M00 between tools; plating and
    the count of each tool from its Holesize line; the number format from nc_param.txt."""
    p = allegro(tmp_path, [holesize(1, 0.3, qty=3), holesize(2, 3.2, "NON_PLATED")],
                "X0100000Y0100000\nR02X0050000\nM00\nX0500000Y0500000\n")
    holes = parse_drill(p, None, FMT)
    assert xys(holes) == [(1.0, 1.0), (1.5, 1.0), (2.0, 1.0), (5.0, 5.0)]
    assert [(round(h.diameter, 3), h.plated) for h in holes] == [(0.3, True)] * 3 + [(3.2, False)]
    assert kind_of(p, p.read_bytes()) == "drill"


@pytest.mark.parametrize("tools, body, fmt, match", [
    ([holesize(1, 0.3, qty=2)], "X0100000Y0100000\n", FMT, "Quantity = 2, but 1 holes"),
    ([holesize(1, 0.3, "OPTIONAL")], "X0100000Y0100000\n", FMT, "cannot tell whether tool T1 is plated"),
    ([holesize(1, 0.3)], "X0100000Y0100000\n", None, "before the unit is stated"),
    ([holesize(1, 0.3)], "X0100000Y010000\n", FMT, "not 7 digits long"),
    ([holesize(1, 0.3)], "T01\nX0100000Y0100000\n", FMT, "T codes as well"),
    ([holesize(1, 0.3), holesize(1, 0.4)], "X0100000Y0100000\n", FMT, "given twice"),
])
def test_allegro_file_that_cannot_be_read_stops(tmp_path, tools, body, fmt, match):
    with pytest.raises(UnsupportedInput, match=match):
        parse_drill(allegro(tmp_path, tools, body), None, fmt)


def test_allegro_holesize_with_tool_numbers(tmp_path):
    """;T01 Holesize ... MILS: plating for the tool defined by T01C, whose size must agree."""
    head = "M48\nINCH,TZ\nT01C.012\nT02C.09\n" + holesize(1, 12, unit="MILS", qty=2, t=True) \
        + holesize(2, 90, "NON_PLATED", unit="MILS", t=True)
    p = tmp_path / "oc-1-4.drl"
    p.write_text(head + "%\nG90\nT01\nX100000Y200000\nX150000Y200000\nT02\nX300000Y300000\nM30\n")
    holes = parse_drill(p, None, DrillFormat((2, 5), None, None, "--drill-format oc-1-4.drl=2:5"))
    assert xys(holes) == [(25.4, 50.8), (38.1, 50.8), (76.2, 76.2)] and [h.plated for h in holes] == [True, True, False]
    p.write_text(head.replace("T02C.09", "T02C.08") + "%\nG90\nT02\nX300000Y300000\nM30\n")
    with pytest.raises(UnsupportedInput, match="its Holesize line says"):
        parse_drill(p, None, DrillFormat((2, 5)))
    p.write_text(head.replace("T02C.09", ";TYPE=PLATED\nT02C.09") + "%\nG90\nT02\nX300000Y300000\nM30\n")
    with pytest.raises(UnsupportedInput, match="both plated and non-plated"):
        parse_drill(p, None, DrillFormat((2, 5)))
    p.write_text(head.replace(";T02 Holesize 2.", ";T03 Holesize 2.") + "%\nG90\nT02\nX300000Y300000\nM30\n")
    with pytest.raises(UnsupportedInput, match="two tool numbers"):
        parse_drill(p, None, DrillFormat((2, 5)))


def test_nc_param(tmp_path):
    p = tmp_path / "nc_param.txt"
    p.write_text(NC_PARAM)
    assert read_nc_param(p) == FMT
    p.write_text(NC_PARAM.replace("METRIC", "ENGLISH").replace("LEAD-ZEROES   NO", "LEAD-ZEROES   YES"))
    assert read_nc_param(p) == DrillFormat((2, 5), "lead", 25.4, "nc_param.txt")


@pytest.mark.parametrize("old, new, match", [
    ("X-OFFSET               0.000000", "X-OFFSET               1.000000", "offset"),
    ("ABSOLUTE", "INCREMENTAL", "INCREMENTAL"),
    ("TRAIL-ZEROES  NO", "TRAIL-ZEROES  YES\nSUPPRESS-LEAD-ZEROES YES", "both leading and trailing"),
    ("DECIMAL-PLACES         5\n", "", "DECIMAL-PLACES"),
    ("METRIC", "MILS", "OUTPUT-UNITS"),
])
def test_nc_param_that_cannot_be_read_stops(tmp_path, old, new, match):
    p = tmp_path / "nc_param.txt"
    p.write_text(NC_PARAM.replace(old, new))
    with pytest.raises(UnsupportedInput, match=match):
        read_nc_param(p)


def test_discover_reads_nc_param_for_allegro_drill_files(tmp_path):
    allegro(tmp_path, [holesize(1, 0.3)], "X0100000Y0100000\n")
    (tmp_path / "nc_param.txt").write_text(NC_PARAM)
    f = discover(tmp_path, strict=False)
    p = tmp_path / "x-1-2.drl"
    assert f.drills == [p] and f.formats[p] == FMT and "number format from nc_param.txt" in f.source[p]
    assert not any(q.name == "nc_param.txt" for q, _ in f.unread)


def test_nc_param_with_no_allegro_drill_file_is_not_used(tmp_path):
    drl(tmp_path, "METRIC\nT1C0.5\n", "T1\nX1.0Y1.0\n")
    (tmp_path / "nc_param.txt").write_text(NC_PARAM)
    f = discover(tmp_path, strict=False)
    assert not f.formats and any(q.name == "nc_param.txt" for q, _ in f.unread)


def test_allegro_route_file_stops(tmp_path):
    """Allegro's .rou: its slots' bit sizes are only in a separate tool file. Missing slots must not go unnoticed."""
    (tmp_path / "x.rou").write_text(ALLEGRO_HEAD.replace("x-1-2.drl", "x.rou") + "%\nG90\nT02\nG00X0604990Y0720570\n"
                                    "M15\nG01X0604990Y0940570\nM16\nM30\n")
    assert any("x.rou: Allegro NC route data" in p for p in discover(tmp_path, strict=False).problems)


# ----------------------------------------------------------------------------- the number format
@pytest.mark.parametrize("opt, pat, fmt", [
    ("Through.drl=2:4", "Through.drl", DrillFormat((2, 4), None, None, "--drill-format Through.drl=2:4")),
    ("*.drl=2:5,TZ", "*.drl", DrillFormat((2, 5), "lead", None, "--drill-format *.drl=2:5,TZ")),
    ("*.drl=2:5,LZ", "*.drl", DrillFormat((2, 5), "trail", None, "--drill-format *.drl=2:5,LZ")),
])
def test_drill_format_option(opt, pat, fmt):
    assert drill_format_option(opt) == (pat, fmt)


@pytest.mark.parametrize("opt", ["Through.drl=24", "=2:4", "Through.drl", "a.drl=2:4,XZ", "a.drl=2.4"])
def test_drill_format_option_that_is_not_understood(opt):
    with pytest.raises(UnsupportedInput, match="expected FILE=I:D"):
        drill_format_option(opt)


def test_given_format_must_agree_with_the_file(tmp_path):
    p = drl(tmp_path, ";FILE_FORMAT=2:5\nINCH,LZ\nT1C0.02\n", "T1\nX01Y02\n")
    assert xys(parse_drill(p, None, DrillFormat((2, 5)))) == [(25.4, 50.8)]
    with pytest.raises(UnsupportedInput, match="disagrees with the digit format"):
        parse_drill(p, None, DrillFormat((2, 4), None, None, "--drill-format d.drl=2:4"))
    with pytest.raises(UnsupportedInput, match="disagrees with the zero suppression"):
        parse_drill(p, None, DrillFormat((2, 5), "lead", None, "--drill-format d.drl=2:5,TZ"))


def test_keep_zeros_fits_either_suppression(tmp_path):
    """KiCad: "TZ is acceptable when all zeros are kept" (gendrill_excellon_writer.cpp); then every digit is there."""
    head = "; FORMAT={3:3/ absolute / metric / keep zeros}\nMETRIC,TZ\nT1C0.5\n"
    assert xys(parse_drill(drl(tmp_path, head, "T1\nX001000Y002000\n"))) == [(1.0, 2.0)]
    with pytest.raises(UnsupportedInput, match="not 6 digits long"):
        parse_drill(drl(tmp_path, head, "T1\nX1000Y2000\n"))
    with pytest.raises(UnsupportedInput, match="disagrees with the zero suppression"):
        parse_drill(drl(tmp_path, "; FORMAT={3:3/ absolute / metric / suppress leading zeros}\nMETRIC,LZ\nT1C0.5\n",
                        "T1\nX1000Y2000\n"))


def _integer_drill(b, digits=(3, 3)):
    """The synthetic board's drill file rewritten as DipTrace writes one: integer coordinates, no number format."""
    holes = parse_drill(b["gerbers"] / "board.drl")
    n, m = digits
    num = lambda v: ("-" if v < 0 else "") + f"{round(abs(v) * 10 ** m):0{n + m}d}"   # noqa: E731
    tools = sorted({round(h.diameter, 3) for h in holes})
    body = "".join(f"T{i + 1}\n" + "".join(f"X{num(h.xy[0])}Y{num(h.xy[1])}\n" for h in holes
                                          if round(h.diameter, 3) == d) for i, d in enumerate(tools))
    (b["gerbers"] / "board.drl").write_text("M48\nMETRIC\n;TYPE=PLATED\n" + "".join(
        f"T{i + 1}C{d:.3f}\n" for i, d in enumerate(tools)) + "%\n" + body + "M30\n")


@pytest.mark.parametrize("given, code, said", [
    ((), 2, "--drill-format FILE=I:D"),
    (("board.drl=3:3",), 0, "PASS"),
    (("board.drl=2:4",), 1, "FAIL"),                                   # the holes land off the pads
    (("board.drl=3:3", "*.gtl=3:3"), 2, "is not one"),
    (("board.drl=3:3", "nothing.drl=3:3"), 2, "matches no file"),
    (("board.drl=3:3", "board.drl=2:4"), 2, "two formats"),
])
def test_netcheck_with_drill_format(tmp_path, capsys, given, code, said):
    """A format stated nowhere stops the check; the right one passes; a wrong one puts the holes off the pads."""
    b = make_board(tmp_path)
    _integer_drill(b)
    args = ["netcheck", str(b["gerbers"]), "--netlist", str(b["netlist"]), "--pcb", str(b["pcb"])]
    assert main(args + [a for g in given for a in ("--drill-format", g)]) == code
    out = capsys.readouterr()
    assert said in out.out + out.err
