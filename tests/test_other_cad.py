"""Gerber and drill files from CAD tools other than KiCad.

KiCad writes only %FS, %MO, %AM, %AD, %LP and X2 attributes, states its units in every file and never uses
G70 / G71 or M71 / M72. Other tools may write commands KiCad never does. Whatever the reader does not take into
account must stop the check (exit 2): an image command skipped (polarity, offset, scale, mirror) or a unit assumed
can turn a broken board into a clean one.
"""
from pathlib import Path

import pytest

from pcb_guardrails.cli import main
from pcb_guardrails.gerber import UnsupportedInput, parse_drill, parse_gerber
from synth import _gerber as _x2, _path, _xy

FLASH = "%ADD10C,1*%\nD10*\nX1000000Y2000000D03*\n"


def _gerber(tmp_path, head="%FSLAX46Y46*%\n%MOMM*%\n", body=FLASH, name="l.gbr"):
    g = tmp_path / name
    g.write_text(head + "%TF.FileFunction,Copper,L1,Top*%\n" + body + "M02*\n")
    return g


@pytest.mark.parametrize("cmd", ["%IPNEG*%", "%OFA1B0*%", "%SFA2B2*%", "%MIA1B0*%", "%ASAYBX*%", "%IR90*%",
                                 "%XY*%", "%LPX*%"])
def test_an_image_command_not_read_cannot_pass(tmp_path, cmd):
    with pytest.raises(UnsupportedInput):
        parse_gerber(_gerber(tmp_path, head="%FSLAX46Y46*%\n%MOMM*%\n" + cmd + "\n"))


@pytest.mark.parametrize("head, match", [
    ("%MOMM*%\n", "format statement"),                      # no %FS%: the digits are unknown
    ("%FSLAX46Y46*%\n", "unit"),                            # no %MO%: mm or inch unknown
    ("%FSLAX46Y45*%\n%MOMM*%\n", "different digit formats"),
    ("%FSLAX46Y46*%\n%MOMM*%\n%FSLAX45Y45*%\n", "second format statement"),
    ("%FSLAX46Y46*%\n%MOMM*%\n%MOIN*%\n", "unit changes"),
    ("%FSLAX46Y46*%\n%MOMM*%\nG70*\n", "unit changes"),     # G70: inch
    ("%FSLAX46Y46*%\n%MOMM*%\n%ADD11C,1Y2*%\n", "aperture definition"),
])
def test_unit_and_format_are_never_assumed(tmp_path, head, match):
    with pytest.raises(UnsupportedInput, match=match):
        parse_gerber(_gerber(tmp_path, head=head))


@pytest.mark.parametrize("unit", ["%MOIN*%\n", "G70*\n"])
def test_inch_from_mo_or_g70(tmp_path, unit):
    (obj,) = parse_gerber(_gerber(tmp_path, head="%FSLAX46Y46*%\n" + unit)).objects
    assert obj.centroid.x == pytest.approx(25.4) and obj.centroid.y == pytest.approx(50.8)
    assert obj.bounds[2] - obj.bounds[0] == pytest.approx(25.4, rel=1e-3)


def test_g71_with_momm_is_mm(tmp_path):
    (obj,) = parse_gerber(_gerber(tmp_path, head="%FSLAX46Y46*%\n%MOMM*%\nG71*\n")).objects
    assert obj.centroid.x == pytest.approx(1.0)


@pytest.mark.parametrize("extra, code", [("", 0), ("%IPNEG*%\n", 2)])
def test_folder_with_an_unread_image_command_is_not_checked(tmp_path, extra, code):
    """Through the command line: the same folder is measured (exit 0), and with a negative image it is exit 2."""
    d = tmp_path / "g"
    d.mkdir()
    (d / "b-Edge_Cuts.gm1").write_text(_x2("Profile,NP", _path([(0, 0), (30, 0), (30, 20), (0, 20), (0, 0)], ap="D14")))
    (d / "b-F_Cu.gtl").write_text(_x2("Copper,L1,Top", "D12*\n" + _xy(5, 5, 3), extra_header=extra))
    (d / "b-B_Cu.gbl").write_text(_x2("Copper,L2,Bot", "D12*\n" + _xy(5, 5, 3)))
    assert main(["fill", str(d)]) == code


# ----------------------------------------------------------------------------- Excellon
def _drill(tmp_path, header, body="T1\nX1.0Y2.0\n"):
    p = tmp_path / "d.drl"
    p.write_text("M48\n; #@! TF.FileFunction,Plated,1,2,PTH\n" + header + "%\nG90\nG05\n" + body + "M30\n")
    return p


@pytest.mark.parametrize("header, match", [
    ("T1C0.5\n", "before the unit"),                         # no INCH / METRIC: mm assumed before
    ("METRIC\nM72\nT1C0.5\n", "unit changes"),
    ("ICI,ON\nMETRIC\nT1C0.5\n", "ICI,ON"),                   # incremental coordinates
    ("FMAT,1\nMETRIC\nT1C0.5\n", "FMAT,1"),
])
def test_drill_unit_and_mode_are_never_assumed(tmp_path, header, match):
    with pytest.raises(UnsupportedInput, match=match):
        parse_drill(_drill(tmp_path, header))


@pytest.mark.parametrize("header", ["M72\nT1C0.02\n", "INCH\nT1C0.02\n", "INCH\nM72\nT1C0.02\n"])
def test_drill_inch_from_m72_or_inch(tmp_path, header):
    (h,) = parse_drill(_drill(tmp_path, header))
    assert h.diameter == pytest.approx(0.508) and h.xy == pytest.approx((25.4, 50.8))


def test_drill_metric_from_m71(tmp_path):
    (h,) = parse_drill(_drill(tmp_path, "M71\nICI,OFF\nT1C0.5\n"))
    assert h.diameter == pytest.approx(0.5) and h.xy == pytest.approx((1.0, 2.0))


@pytest.mark.parametrize("header, body", [
    (";FILE_FORMAT=2:5\nINCH,LZ\nT1C0.0200\n", "T1\nX01Y02\n"),           # Altium: trailing zeros suppressed
    (";FILE_FORMAT=2:5\nINCH,TZ\nT1C0.0200\n", "T1\nX100000Y200000\n"),   # leading zeros suppressed
    (";FILE_FORMAT=2:5\nINCH\nT1C0.0200\n", "T1\nX0100000Y0200000\n"),    # no zero mode: every digit written
])
def test_altium_file_format_comment(tmp_path, header, body):
    """Altium states the digit format only in ;FILE_FORMAT=integer:decimal (KiCad's GerbView reads it so)."""
    (h,) = parse_drill(_drill(tmp_path, header, body))
    assert h.diameter == pytest.approx(0.508) and h.xy == pytest.approx((25.4, 50.8))


@pytest.mark.parametrize("header, match", [
    (";FILE_FORMAT=2:5\nINCH,LZ,00.0000\nT1C0.02\n", None),               # 2:5 against 2:4 stated after: stop
    ("INCH,LZ,00.0000\n;FILE_FORMAT=2:5\nT1C0.02\n", "disagrees"),        # and in the other order
    (";FILE_FORMAT=2:5\nINCH\nT1C0.02\n", "zero-suppression"),            # a number shorter than 7 digits
])
def test_altium_file_format_that_cannot_be_read_stops(tmp_path, header, match):
    with pytest.raises(UnsupportedInput, match=match):
        parse_drill(_drill(tmp_path, header, "T1\nX01Y02\n"))


# ----------------------------------------------------------------------------- deprecated Gerber commands (spec 8)
def _area(tmp_path, head="%FSLAX46Y46*%\n%MOMM*%\n", body=FLASH):
    return sum(o.area for o in parse_gerber(_gerber(tmp_path, head=head, body=body)).objects)


@pytest.mark.parametrize("cmd", ["%IPPOS*%", "%ASAXBY*%", "%IR0*%", "%MIA0B0*%", "%MIB0*%", "%MI*%", "%OFA0B0*%",
                                 "%OFA0.0000B0.0000*%", "%SFA1B1*%", "%SFA1.0B1.0*%", "%INTop Copper*%",
                                 "%LNVia_anti-pads*%", "%IR0*IPPOS*OFA0B0*MIA0B0*SFA1B1*%"])
def test_image_command_that_confirms_the_default_is_skipped(tmp_path, cmd):
    """Spec 8.1: skip AS / IP / IR / MI / OF / SF when they confirm the default (an error on any other use); IN and
    LN are comments. EAGLE 9 writes %IPPOS% and %IN..%, Allegro the combined block, pcb-rnd %LN%."""
    assert _area(tmp_path, head="%FSLAX46Y46*%\n%MOMM*%\n" + cmd + "\n") == pytest.approx(_area(tmp_path))


L_SHAPE = "%ADD10C,1*%\nD10*\nX0Y0D02*\nX10000000Y0D01*\nX10000000Y10000000*\n"


def test_coordinates_after_d01_are_draws(tmp_path):
    """Spec 8.3: after a D01, coordinates without an operation code are D01 (two strokes of an L, not one)."""
    one = _area(tmp_path, body="%ADD10C,1*%\nD10*\nX0Y0D02*\nX10000000Y0D01*\n")
    assert _area(tmp_path, body=L_SHAPE) == pytest.approx(2 * one)   # objects are summed, not merged


@pytest.mark.parametrize("before", ["X0Y0D02*\n", "X0Y0D03*\n", "X0Y0D01*\nD10*\n"])
def test_coordinates_without_operation_after_d02_d03_or_selection_stop(tmp_path, before):
    """Spec 8.3: after D02, D03 or an aperture selection such a file "is invalid"."""
    with pytest.raises(UnsupportedInput, match="without an operation code"):
        parse_gerber(_gerber(tmp_path, body="%ADD10C,1*%\nD10*\n" + before + "X10000000Y0*\n"))


ARC = "%ADD10C,0.1*%\nD10*\nX1000000Y0D02*\nG03X-1000000Y0I-1000000J0D01*\n"


@pytest.mark.parametrize("mode, ok", [("G74*\nG75*\n", True), ("G75*\n", True), ("G74*\n", False)])
def test_only_an_arc_drawn_in_single_quadrant_mode_stops(tmp_path, mode, ok):
    """Spec 8.1.10: G74 itself usually has no effect; give an error only when a G74 arc is created."""
    g = _gerber(tmp_path, body=mode + ARC)
    if ok:
        assert parse_gerber(g).objects
    else:
        with pytest.raises(UnsupportedInput, match="single-quadrant"):
            parse_gerber(g)


def test_g54_g55_m01_have_no_effect_and_m02_ends_the_file(tmp_path):
    body = "%ADD10C,1*%\nG54D10*\nM01*\nG55X1000000Y2000000D03*\n"
    assert _area(tmp_path, body=body) == pytest.approx(_area(tmp_path))
    with pytest.raises(UnsupportedInput, match="after the end"):   # one file, one image (spec 7.1)
        parse_gerber(_gerber(tmp_path, body=FLASH + "M02*\nX0Y0D03*\n"))


@pytest.mark.parametrize("fs, xy, mm", [
    ("%FSAX25Y25*%", "X0100000Y0200000", (1.0, 2.0)),    # Altium 24: neither L nor T, every digit written
    ("%FSTAX23Y23*%", "X15Y02", (15.0, 2.0)),            # trailing zeros omitted: "15" -> 15000 -> 15.000
])
def test_coordinate_formats_other_than_leading_zero_omission(tmp_path, fs, xy, mm):
    (o,) = parse_gerber(_gerber(tmp_path, head=fs + "\n%MOMM*%\n", body=f"%ADD10C,1*%\nD10*\n{xy}D03*\n")).objects
    assert (o.centroid.x, o.centroid.y) == pytest.approx(mm)


@pytest.mark.parametrize("fs, xy", [("%FSAX25Y25*%", "X100000Y0200000"), ("%FSLIX25Y25*%", "X100000Y200000"),
                                    ("%FSLAN2X25Y25*%", "X100000Y200000"), ("%FSDAX25Y25*%", "X100000Y200000")])
def test_coordinate_format_that_cannot_be_read_stops(tmp_path, fs, xy):
    """Without L or T a coordinate shorter than the format is ambiguous; incremental (I), N2 and D are not read."""
    with pytest.raises(UnsupportedInput):
        parse_gerber(_gerber(tmp_path, head=fs + "\n%MOMM*%\n", body=f"%ADD10C,1*%\nD10*\n{xy}D03*\n"))


def _macro(tmp_path, prim):
    return parse_gerber(_gerber(tmp_path, body=f"%AMM*\n{prim}*%\n%ADD10M*%\nD10*\nX0Y0D03*\n")).objects


def test_macro_primitive_2_is_primitive_20(tmp_path):
    (a,) = _macro(tmp_path, "2,1,0.5,0,0,4,0,0")
    (b,) = _macro(tmp_path, "20,1,0.5,0,0,4,0,0")
    assert a.symmetric_difference(b).area == pytest.approx(0, abs=1e-9) and a.area == pytest.approx(2.0)


def test_macro_primitive_22_lower_left_line(tmp_path):
    (a,) = _macro(tmp_path, "22,1,6.8,1.2,1,2,0")
    assert a.bounds == pytest.approx((1, 2, 7.8, 3.2))


def test_macro_primitive_7_thermal(tmp_path):
    """Spec 4.5.1.8: a ring (outer 2, inner 1) cut by two gaps (0.2) on the axes; no exposure parameter."""
    from shapely.geometry import Point
    (flash,) = _macro(tmp_path, "7,0,0,2,1,0.2,0")
    parts = list(flash.geoms)
    assert len(parts) == 4
    area = flash.area
    ring = 3.14159 * (1 - 0.25)
    assert ring - 4 * 0.2 * 0.5 - 0.01 < area < ring - 4 * 0.2 * 0.5 + 0.01
    assert not any(p.contains(Point(0.75, 0)) for p in parts) and any(p.contains(Point(0.53, 0.53)) for p in parts)


def test_macro_primitive_6_moire_stops(tmp_path):
    with pytest.raises(UnsupportedInput, match="primitive 6"):
        _macro(tmp_path, "6,0,0,5,0.5,0.5,2,0.1,6,0")


@pytest.mark.parametrize("to, area, width", [("X10000000Y0", 11 * 0.5, 0.5), ("X0Y10000000", 10.5 * 1, 1.0)])
def test_draw_with_a_rectangular_aperture(tmp_path, to, area, width):
    """Spec 8.2.3: the rectangle is not rotated with the line; the stroke covers it at every point of the line."""
    g = parse_gerber(_gerber(tmp_path, body=f"%ADD10R,1X0.5*%\nD10*\nX0Y0D02*\n{to}D01*\n"))
    assert sum(o.area for o in g.objects) == pytest.approx(area) and g.stroke_widths == {width: 1}


def test_diagonal_draw_with_a_rectangular_aperture(tmp_path):
    """At 45 degrees the stroke is the hull of the square at both ends: wider than the square."""
    g = parse_gerber(_gerber(tmp_path, body="%ADD10R,1X1*%\nD10*\nX0Y0D02*\nX10000000Y10000000D01*\n"))
    (o,) = g.objects
    assert o.area == pytest.approx(1 + 10 * 2 ** 0.5 * 2 ** 0.5) and list(g.stroke_widths) == [pytest.approx(1.4142, abs=1e-4)]


def test_arc_with_a_rectangular_aperture_stops(tmp_path):
    with pytest.raises(UnsupportedInput, match="non-circular"):
        parse_gerber(_gerber(tmp_path, body="%ADD10R,1X0.5*%\nD10*\nX1000000Y0D02*\nG03X-1000000Y0I-1000000J0D01*\n"))


# ----------------------------------------------------------------------------- which file is which layer
from pcb_guardrails.gerber import discover   # noqa: E402
from synth import make_board                  # noqa: E402


def _plain(body="", lpo=None, polarity=None):
    """A Gerber file without X2 attributes; ``lpo``: Altium's G04 Layer_Physical_Order comment; ``polarity``: the
    X2 FilePolarity in Altium's comment form."""
    head = f"G04 Layer_Physical_Order={lpo}*\n" if lpo else ""
    head += f"G04 #@! TF.FilePolarity,{polarity}*\n" if polarity else ""
    return head + "%FSLAX46Y46*%\n%MOMM*%\n%ADD10C,0.250000*%\n%ADD14C,0.100000*%\n" + body + "M02*\n"


EDGE = _path([(0, 0), (30, 0), (30, 20), (0, 20), (0, 0)], ap="D14")
DRILL = "M48\n; #@! TF.FileFunction,Plated,1,{n},PTH\nMETRIC\nT1C0.3\n%\nG90\nG05\nT1\nX5.0Y5.0\nM30\n"


def _folder(tmp_path, files, layers=4):
    d = tmp_path / "g"
    d.mkdir(exist_ok=True)
    for n, t in files.items():
        (d / n).write_text(t)
    (d / "b.drl").write_text(DRILL.format(n=layers))
    return d


def _stack(d, *layer):
    return [(n, side, p.name) for n, side, p in discover(d, list(layer)).copper]


ALTIUM_4 = {"b.GTL": _plain(lpo=1), "b.GP1": _plain(lpo=2, polarity="Positive"),
            "b.GP2": _plain(lpo=3, polarity="Positive"), "b.GBL": _plain(lpo=4),
            "b.GM1": _plain(EDGE), "b.GM9": _plain()}


def test_altium_planes_placed_by_layer_physical_order(tmp_path):
    """Altium writes G04 Layer_Physical_Order=n in each copper file (in the three Altium designs looked at, the order
    of its .EXTREP report). 0.4.1 did not know .GPn and read this board as two layers."""
    d = _folder(tmp_path, ALTIUM_4)
    assert _stack(d) == [(1, "Top", "b.GTL"), (2, "Inr", "b.GP1"), (3, "Inr", "b.GP2"), (4, "Bot", "b.GBL")]
    assert ("b.GM9" in [p.name for p, _ in discover(d).unread])   # the stack is complete: GM9 is not copper
    assert main(["layers", str(d)]) == 0


def test_plane_without_its_place_in_the_stack_is_not_checked(tmp_path):
    d = _folder(tmp_path, {k: v.replace("G04 Layer_Physical_Order", "G04 x") for k, v in ALTIUM_4.items()})
    with pytest.raises(UnsupportedInput, match="internal plane"):
        discover(d)
    assert main(["layers", str(d)]) == 2
    planes = ["b.GP1=Copper,L2,Inr", "b.GP2=Copper,L3,Inr"]
    with pytest.raises(UnsupportedInput, match="could be copper layers: b.GM9"):   # GBL by extension: not complete
        discover(d, planes)
    assert _stack(d, *planes, "*.gm9=Other,title sheet") == [(1, "Top", "b.GTL"), (2, "Inr", "b.GP1"),
                                                             (3, "Inr", "b.GP2"), (4, "Bot", "b.GBL")]
    assert main(["layers", str(d), "--layer", planes[0], "--layer", planes[1], "--layer", "*.GM9=Other,x"]) == 0


@pytest.mark.parametrize("change, match", [
    ({"b.GP2": _plain(polarity="Positive")}, "not in b.GP2"),      # not in every copper file
    ({"b.GTL": _plain(lpo=2), "b.GP1": _plain(lpo=1)}, "does not fit its extension"),
    ({"b.GBL": _plain(lpo=3), "b.GP2": _plain(lpo=4)}, "does not fit its extension"),
    ({"b.GP2": _plain(lpo=2, polarity="Positive")}, "not contiguous"),
])
def test_layer_physical_order_that_does_not_add_up_stops(tmp_path, change, match):
    with pytest.raises(UnsupportedInput, match=match):
        discover(_folder(tmp_path, {**ALTIUM_4, **change}))


def test_horizon_inner_layers(tmp_path):
    """Horizon EDA names inner copper layer n .g<n>l (gerber_output_settings.cpp); 0.4.1 dropped them."""
    d = _folder(tmp_path, {"u.gtl": _plain(), "u.g2l": _plain(), "u.g3l": _plain(), "u.gbl": _plain(),
                           "u.gko": _plain(EDGE)})
    assert _stack(d) == [(1, "Top", "u.gtl"), (2, "Inr", "u.g2l"), (3, "Inr", "u.g3l"), (4, "Bot", "u.gbl")]


def test_a_file_that_could_be_copper_stops_unless_the_stack_is_complete(tmp_path):
    d = _folder(tmp_path, {"e.GTL": _plain(), "e.GBL": _plain(), "e.GKO": _plain(EDGE), "e.GDL": _plain()}, 2)
    with pytest.raises(UnsupportedInput, match="could be copper layers: e.GDL"):
        discover(d)
    assert main(["layers", str(d)]) == 2
    assert main(["layers", str(d), "--layer", "e.GDL=Other,document"]) == 0
    b = make_board(tmp_path / "x2")["gerbers"]          # X2: Copper,L2,Bot says the stack has two layers
    (b / "notes.gbr").write_text(_plain())
    f = discover(b)
    assert [p.name for p in f.unknown] == [] and "notes.gbr" in [p.name for p, _ in f.unread]
    (b / "readme.txt").write_text("not a Gerber file\n")
    assert main(["layers", str(b)]) == 0


def test_two_possible_outlines_stop(tmp_path):
    """Altium: .GKO is the Keep-Out layer and .GM1 often the outline (a sample's .EXTREP); 0.4.1 took the .GKO."""
    d = _folder(tmp_path, {"a.GTL": _plain(), "a.GBL": _plain(), "a.GKO": _plain(EDGE), "a.GM1": _plain(EDGE)}, 2)
    with pytest.raises(UnsupportedInput, match="two possible board outlines"):
        discover(d)
    f = discover(d, ["*.gm1=Profile,NP"])
    assert f.profile.name == "a.GM1" and "a.GKO" in [p.name for p, _ in f.unread]


@pytest.mark.parametrize("opt, match", [
    ("b.GP1=Coper,L2,Inr", "not a .FileFunction value"),
    ("b.GP1=Copper,L2", "not a .FileFunction value"),
    ("b.GP1=Other", "not a .FileFunction value"),
    ("b.GP1", "expected FILE=FUNCTION"),
    ("b.GTL=Copper,L2,Top", "top layer is L1"),
    ("b.GP1=Copper,L1,Inr", "top layer is L1"),
    ("nothing.gbr=Other,x", "matches no file"),
    ("b.drl=Copper,L2,Inr", "Excellon drill file"),
])
def test_layer_option_that_cannot_be_right_stops(tmp_path, opt, match):
    d = _folder(tmp_path, ALTIUM_4)
    with pytest.raises(UnsupportedInput, match=match):
        discover(d, [opt])
    assert main(["layers", str(d), "--layer", opt]) == 2


def test_layer_option_against_the_files_own_attribute(tmp_path):
    g = make_board(tmp_path)["gerbers"]
    with pytest.raises(UnsupportedInput, match="the file says Copper,L1,Top, --layer says Copper,L2,Inr"):
        discover(g, ["board-F_Cu.gtl=Copper,L2,Inr"])
    assert discover(g, ["board-F_Cu.gtl=Copper,L1,Top,Signal"]).copper[0][2].name == "board-F_Cu.gtl"
    with pytest.raises(UnsupportedInput, match="two functions"):
        discover(g, ["board-F_Cu.gtl=Copper,L1,Top", "*.gtl=Other,x"])


# ----------------------------------------------------------------------------- drill plating
ALTIUM_DRILL = ("M48\n;Layer_Color=9474304\n;FILE_FORMAT=2:5\nINCH,LZ\n;TYPE=PLATED\nT1F00S00C0.01200\n"
                "T2F00S00C0.03937\n;TYPE=NON_PLATED\nT3F00S00C0.12500\n%\nT01\nX01Y01\nT02\nX02Y01\nT03\nX03Y01\nM30\n")


def test_altium_type_sections_give_the_plating(tmp_path):
    p = tmp_path / "a.TXT"
    p.write_text(ALTIUM_DRILL)
    assert [(round(h.diameter, 4), h.plated) for h in parse_drill(p)] == [(0.3048, True), (1.0, True), (3.175, False)]


def test_drill_without_plating_marks(tmp_path):
    p = tmp_path / "e.TXT"
    p.write_text(ALTIUM_DRILL.replace(";TYPE=PLATED\n", "").replace(";TYPE=NON_PLATED\n", ""))
    with pytest.raises(UnsupportedInput, match="--layer FILE=Plated"):
        parse_drill(p)
    assert {h.plated for h in parse_drill(p, ("NonPlated", "1", "2", "NPTH"))} == {False}


@pytest.mark.parametrize("function", [("Plated", "1", "2", "PTH"), ("NonPlated", "1", "2", "NPTH")])
def test_plating_said_twice_must_agree(tmp_path, function):
    p = tmp_path / "a.TXT"
    p.write_text(ALTIUM_DRILL)
    with pytest.raises(UnsupportedInput, match="marked .*plated in the file"):
        parse_drill(p, function)
    assert len(parse_drill(p, ("MixedPlating", "1", "2"))) == 3


def _altium_board(tmp_path, plane_short):
    """The synthetic board as Altium writes it: no X2, Layer_Physical_Order, ;TYPE=PLATED, two inner planes. With
    ``plane_short`` the first plane covers both pads of R2 (nets A and B), shorting them through the plated holes."""
    import re
    b = make_board(tmp_path)
    g = b["gerbers"]
    names = {"board-F_Cu.gtl": ("b.GTL", 1), "board-B_Cu.gbl": ("b.GBL", 4), "board-Edge_Cuts.gm1": ("b.GM1", None),
             "board-F_Mask.gts": ("b.GTS", None), "board-B_Mask.gbs": ("b.GBS", None),
             "board-F_Paste.gtp": ("b.GTP", None), "board-B_Paste.gbp": ("b.GBP", None)}
    for old, (new, lpo) in names.items():
        t = re.sub(r"%TF\.FileFunction,[^%]*%\n", "", (g / old).read_text())
        (g / old).unlink()
        (g / new).write_text((f"G04 Layer_Physical_Order={lpo}*\n" if lpo else "") + t)
    region = "G36*\n" + _xy(17.5, 8.5, 2) + _xy(22.5, 8.5, 1) + _xy(22.5, 11.5, 1) + _xy(17.5, 11.5, 1) + _xy(17.5, 8.5, 1) + "G37*\n"
    (g / "b.GP1").write_text(_plain(region if plane_short else "", lpo=2, polarity="Positive"))
    (g / "b.GP2").write_text(_plain("", lpo=3, polarity="Positive"))
    drl = (g / "board.drl").read_text()
    drl = re.sub(r"; #@! T[AF]\.[^\n]*\n", "", drl).replace("METRIC\n", "METRIC\n;TYPE=PLATED\n")
    (g / "board.drl").write_text(drl)
    return ["netcheck", str(g), "--netlist", str(b["netlist"]), "--pcb", str(b["pcb"])]


def test_short_on_an_altium_plane_is_found(tmp_path):
    span = ["--layer", "board.drl=MixedPlating,1,4"]
    assert main(_altium_board(tmp_path / "ok", False) + span) == 0
    assert main(_altium_board(tmp_path / "short", True) + span) == 1
    assert main(_altium_board(tmp_path / "nospan", True)) == 2   # 4 layers, the drill file names no span


def test_fill_and_dfm_take_the_layer_option(tmp_path):
    args = _altium_board(tmp_path, False)
    g = args[1]
    (Path(g) / "b.GP1").write_text(_plain(polarity="Positive"))   # no Layer_Physical_Order: its place must be given
    (Path(g) / "b.GP2").write_text(_plain(polarity="Positive"))
    for f in ("b.GTL", "b.GBL"):
        (Path(g) / f).write_text((Path(g) / f).read_text().replace("G04 Layer_Physical_Order", "G04 x"))
    drl = Path(g) / "board.drl"   # no plating marks either: --layer gives it
    drl.write_text(drl.read_text().replace(";TYPE=PLATED\n", ""))
    layers = ["--layer", "b.GP1=Copper,L2,Inr", "--layer", "b.GP2=Copper,L3,Inr", "--layer", "board.drl=Plated,1,4,PTH"]
    assert main(["fill", g]) == 2 and main(["fill", g] + layers) == 0
    assert main(["dfm", g]) == 2 and main(["dfm", g] + layers) == 0


def test_agent_report_says_where_a_layer_function_comes_from(tmp_path, capsys):
    d = _folder(tmp_path, {"e.GTL": _plain(), "e.GBL": _plain(), "e.GKO": _plain(EDGE), "e.GDL": _plain()}, 2)
    assert main(["fill", str(d), "--format", "agent"]) == 2
    out = capsys.readouterr().out
    assert "e.GDL" in out and "never from the file name alone" in out


@pytest.mark.parametrize("plane, match", [
    (_plain(lpo=2), "does not state its polarity"),                 # Altium before X2 comments: a negative image
    (_plain(lpo=2, polarity="Negative"), "negative copper image"),
])
def test_negative_plane_is_not_read_as_copper(tmp_path, plane, match):
    """An Altium plane draws what is removed (anti-pads, the pull-back from the edge); read as positive, the plane's
    copper and any short on it would be missing."""
    with pytest.raises(UnsupportedInput, match=match):
        discover(_folder(tmp_path, {**ALTIUM_4, "b.GP1": plane}))
    x2 = make_board(tmp_path / "x2")["gerbers"]
    f = x2 / "board-B_Cu.gbl"
    f.write_text(f.read_text().replace("%TF.FileFunction", "%TF.FilePolarity,Negative*%\n%TF.FileFunction"))
    with pytest.raises(UnsupportedInput, match="negative copper image"):
        discover(x2)


def test_a_copper_function_the_file_states_badly_stops(tmp_path):
    """A malformed X2 copper function ends as exit 2, not a crash (an uncaught error would exit 1, a FAIL)."""
    g = make_board(tmp_path)["gerbers"]
    f = g / "board-B_Cu.gbl"
    f.write_text(f.read_text().replace("Copper,L2,Bot", "Copper,L2"))
    with pytest.raises(UnsupportedInput, match="Copper,L2"):
        discover(g)
    assert main(["layers", str(g)]) == 2


def test_altium_stack_without_its_bottom_file_stops(tmp_path):
    files = {k: v for k, v in ALTIUM_4.items() if k != "b.GBL"}
    with pytest.raises(UnsupportedInput, match="no bottom layer"):
        discover(_folder(tmp_path, files))
