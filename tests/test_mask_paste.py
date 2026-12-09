"""MASK and PASTE: the solder mask and paste files against the board's pads.

The synthetic board (tests/synth.py) has mask openings at every pad and paste on R1 only. Each mutation writes one
fault into the mask or paste files; the clean board must pass. The second half checks how a pad's opening is worked
out (margins, their inheritance, shapes), on boards written here, against openings of the size KiCad 10.0.4 plots
for them (checked against kicad-cli output in a scratch run; see docs/public-boards.md).
"""
import json

import pytest

from pcb_guardrails.cli import main
from pcb_guardrails.gerber import discover
from pcb_guardrails.maskpaste import compare_tech, load_tech, probe
from synth import _gerber, _xy, make_board


def _run(tmp_path, mutate=(), extra=()):
    b = make_board(tmp_path, set(mutate))
    out = tmp_path / "r.json"
    code = main(["netcheck", str(b["gerbers"]), "--netlist", str(b["netlist"]), "--pcb", str(b["pcb"]),
                 "--json", str(out), *extra])
    return code, json.loads(out.read_text())


def _probs(res, kind):
    return sorted((e["problem"], e["pad"], e["layer"]) for e in res[kind])


def test_clean_board_passes_with_every_layer_compared(tmp_path, capsys):
    code, res = _run(tmp_path)
    assert code == 0 and res["mask"] == [] and res["paste"] == []
    assert res["tech_compared"] == ["F.Mask", "B.Mask", "F.Paste", "B.Paste"]
    assert "/ MASK 0 / PASTE 0 /" in capsys.readouterr().out


def test_missing_opening(tmp_path):
    code, res = _run(tmp_path, {"mask_no_opening"})
    assert code == 1 and _probs(res, "mask") == [("covered", "R1.1", "F.Mask")]
    assert res["mask"][0]["open"] == 0 and res["mask"][0]["xy_kicad"] == [9.0, -10.0]


def test_shifted_mask_layer(tmp_path):
    code, res = _run(tmp_path, {"mask_shift"})   # 0.3 mm: 70 % of the 1 mm square pads stays open
    assert code == 1
    assert {p for _, p, layer in _probs(res, "mask") if layer == "F.Mask"} == {"R1.1", "R1.2", "U1.1", "R2.1", "R2.2"}
    assert all(e["layer"] == "F.Mask" for e in res["mask"])
    assert all(e["open"] == pytest.approx(0.7, abs=0.005) for e in res["mask"] if e["pad"].startswith(("R1", "U1")))


def test_top_and_bottom_mask_swapped(tmp_path):
    code, res = _run(tmp_path, {"mask_swapped"})
    assert code == 1 and _probs(res, "mask") == [("covered", p, "F.Mask") for p in ("R1.1", "R1.2", "U1.1")]


def test_missing_mask_file(tmp_path, capsys):
    code, res = _run(tmp_path, {"no_bottom_mask"})
    assert code == 1
    assert res["mask"] == [{"problem": "no file", "pad": None, "layer": "B.Mask", "pads": 2, "other": "F.Mask"}]
    assert "MASK no B.Mask file: 2 pads of the board need openings there (F.Mask is in the folder)" in capsys.readouterr().out


def test_missing_paste(tmp_path):
    code, res = _run(tmp_path, {"paste_missing"})
    assert code == 1 and _probs(res, "paste") == [("missing", "R1.2", "F.Paste")] and res["mask"] == []


def test_paste_where_the_board_has_none(tmp_path):
    code, res = _run(tmp_path, {"paste_extra"})
    assert code == 1 and _probs(res, "paste") == [("extra", "U1.1", "F.Paste")]


def test_mask_file_used_as_paste(tmp_path):
    code, res = _run(tmp_path, {"paste_is_mask"})
    assert code == 1 and _probs(res, "paste") == [("extra", p, "F.Paste") for p in ("R2.1", "R2.2", "U1.1")]


def test_positive_mask_file_is_not_compared(tmp_path, capsys):
    code, res = _run(tmp_path, {"mask_positive"})
    assert code == 0 and res["tech_compared"] == ["F.Paste", "B.Paste"]
    assert "F.Mask not compared: board-F_Mask.gts states FilePolarity Positive" in res["tech_notes"]
    assert "/ MASK not compared / PASTE 0 /" in capsys.readouterr().out


def test_no_mask_or_paste_files(tmp_path, capsys):
    code, res = _run(tmp_path, {"no_tech"})
    assert code == 0 and res["tech_compared"] == []
    text = capsys.readouterr().out
    assert "/ MASK not compared / PASTE not compared /" in text
    assert "NOTE solder mask not compared: no solder mask files in the folder" in text
    assert "NOTE paste not compared: no paste files in the folder" in text


def test_agent_report(tmp_path, capsys):
    b = make_board(tmp_path, {"mask_no_opening", "paste_extra"})
    code = main(["netcheck", str(b["gerbers"]), "--netlist", str(b["netlist"]), "--pcb", str(b["pcb"]), "--format", "agent"])
    out = capsys.readouterr().out
    assert code == 1
    assert "[MASK] pad «R1.1» is covered by solder mask in the files, but the board gives it an opening" in out
    assert "[PASTE] pad «U1.1» has paste in the files, but the board gives it none" in out
    assert "(MASK)" in out and "(PASTE)" in out


def test_ipc356_mode_says_not_compared(tmp_path, capsys):
    from synth import make_d356
    b = make_board(tmp_path, {"mask_no_opening"})
    d = make_d356(tmp_path / "board.d356")
    code = main(["netcheck", str(b["gerbers"]), "--ipc356", str(d), "--ipc356-offset", "5,-3"])
    text = capsys.readouterr().out
    assert "MASK not compared / PASTE not compared" in text
    assert "mask and paste files not compared with the board's pads (MASK and PASTE need --netlist and --pcb)" in text
    assert code == 0


def test_layers_lists_mask_and_paste(tmp_path, capsys):
    b = make_board(tmp_path)
    main(["layers", str(b["gerbers"])])
    out = capsys.readouterr().out
    assert "mask:    F.Mask=board-F_Mask.gts, B.Mask=board-B_Mask.gbs" in out
    assert "paste:   F.Paste=board-F_Paste.gtp, B.Paste=board-B_Paste.gbp" in out


# ----------------------------------------------------------------------------- how openings are worked out
HEAD = '(kicad_pcb (version {ver}) (generator "pcb-guardrails-test")\n{setup}'


def _board(tmp_path, pads: str, fp_extra: str = "", ver: int = 20250907, setup: str = "", angle: float = 0, side: str = "F",
           rules: str | None = None):
    pcb = tmp_path / "b.kicad_pcb"
    pcb.write_text(HEAD.format(ver=ver, setup=f" (setup {setup})\n" if setup else "")
                   + f' (footprint "T:X" (layer "{side}.Cu") (at 10 -10 {angle}) {fp_extra}\n'
                   '  (property "Reference" "X1" (at 0 0 0) (layer "F.SilkS"))\n' + pads + "))\n")
    if rules is not None:
        pcb.with_suffix(".kicad_dru").write_text(rules)
    return pcb


def _files(tmp_path, mask: str = "", paste: str = "", side: str = "F"):
    g = tmp_path / "g"
    g.mkdir(exist_ok=True)
    t = "Top" if side == "F" else "Bot"
    aps = ("%ADD20R,0.800000X0.400000*%\n%ADD21R,1.000000X0.600000*%\n%ADD22R,0.600000X0.200000*%\n"
           "%ADD23R,1.600000X0.800000*%\n%ADD24R,1.600000X0.600000*%\n%ADD25C,0.300000*%\n")
    (g / f"b-{side}_Mask.gbr").write_text(_gerber(f"Soldermask,{t}", mask, "%TF.FilePolarity,Negative*%\n" + aps))
    (g / f"b-{side}_Paste.gbr").write_text(_gerber(f"Paste,{t}", paste, "%TF.FilePolarity,Positive*%\n" + aps))
    return discover(g)


def _mask(tmp_path, pcb, aperture: str):
    r = compare_tech(_files(tmp_path, mask=f"{aperture}*\n" + _xy(10, 10, 3)), load_tech(pcb))
    return [(e["problem"], e["pad"]) for e in r.mask]


RECT = '(pad "1" smd rect (at 0 0) (size 1 0.6) (layers "F.Cu" "F.Mask") {})'


def test_negative_mask_margin_shrinks_the_opening(tmp_path):
    pcb = _board(tmp_path, RECT.format("(solder_mask_margin -0.1)"))
    assert _mask(tmp_path, pcb, "D20") == []                    # 0.8 x 0.4: the opening KiCad plots
    assert _mask(tmp_path, pcb, "D22") == [("covered", "X1.1")]  # 0.6 x 0.2: smaller than the board asks


def test_mask_margin_comes_from_footprint_then_board(tmp_path):
    pcb = _board(tmp_path, RECT.format(""), fp_extra="(solder_mask_margin -0.1)", setup="(pad_to_mask_clearance 0.2)")
    assert _mask(tmp_path, pcb, "D20") == []
    pcb = _board(tmp_path, RECT.format(""), setup="(pad_to_mask_clearance -0.1)")
    assert _mask(tmp_path, pcb, "D20") == []
    pcb = _board(tmp_path, RECT.format(""))                        # nothing set: margin 0, the opening is the pad
    assert _mask(tmp_path, pcb, "D20") == [("covered", "X1.1")]
    assert _mask(tmp_path, pcb, "D21") == []


def test_zero_margin_means_unset_only_in_old_files(tmp_path):
    pads = RECT.format("(solder_mask_margin 0)")
    old = _board(tmp_path, pads, fp_extra="(solder_mask_margin -0.1)", ver=20240108)
    assert _mask(tmp_path, old, "D20") == []                       # 0 = not set: the footprint's -0.1 applies
    new = _board(tmp_path, pads, fp_extra="(solder_mask_margin -0.1)", ver=20240202)
    assert _mask(tmp_path, new, "D20") == [("covered", "X1.1")]    # 0 is 0: the opening is the whole pad


def test_margin_too_negative_leaves_no_opening(tmp_path):
    pcb = _board(tmp_path, RECT.format("(solder_mask_margin -1)"))  # KiCad clamps it to -0.3: nothing is plotted
    assert _mask(tmp_path, pcb, "D25") == []
    r = compare_tech(_files(tmp_path, mask="D25*\n" + _xy(15, 10, 3)), load_tech(pcb))   # no opening anywhere near
    assert r.mask == []
    assert probe(load_tech(pcb).pads[0], -0.3, -0.3) is None
    custom = ('(pad "1" smd custom (at 0 0) (size 0.5 0.5) (layers "F.Cu" "F.Mask") (options (anchor circle)) '
              '(primitives) (solder_mask_margin -1))')
    pcb = _board(tmp_path, custom)
    assert probe(load_tech(pcb).pads[0], -1, -1) is None


def test_paste_margin_and_ratio_per_axis(tmp_path):
    pads = '(pad "1" smd rect (at 0 0) (size 2 1) (layers "F.Cu" "F.Paste") (solder_paste_margin_ratio -0.1))'
    pcb = _board(tmp_path, pads, fp_extra="(solder_paste_margin 0.0)")   # ratio: -0.2 along x, -0.1 along y

    def paste(ap):
        r = compare_tech(_files(tmp_path, paste=f"{ap}*\n" + _xy(10, 10, 3)), load_tech(pcb))
        return [(e["problem"], e["covered"]) for e in r.paste]
    assert paste("D23") == []                                    # 1.6 x 0.8
    assert paste("D24") == [("partial", pytest.approx(0.6 / 0.79, abs=0.002))]   # 1.6 x 0.6: too narrow


def test_rotated_footprint_on_the_back(tmp_path):
    pads = '(pad "1" smd rect (at 1 0 90) (size 1 0.6) (layers "B.Cu" "B.Mask") (solder_mask_margin -0.1))'
    pcb = _board(tmp_path, pads, angle=90, side="B")
    # footprint at (10, -10) turned 90 degrees: the pad sits 1 mm above it, at (10, -11) in KiCad's frame (y down),
    # (10, 11) in the Gerber frame, its long side along y
    tall = "%ADD26R,0.400000X0.800000*%\nD26*\n" + _xy(10, 11, 3)
    r = compare_tech(_files(tmp_path, mask=tall, side="B"), load_tech(pcb))
    assert r.mask == [] and r.compared == ["B.Mask", "B.Paste"]
    wide = "D20*\n" + _xy(10, 11, 3)
    r = compare_tech(_files(tmp_path, mask=wide, side="B"), load_tech(pcb))
    assert [e["pad"] for e in r.mask] == ["X1.1"]


def test_custom_rules_reduce_the_check_to_the_centre(tmp_path):
    rules = '(version 1)\n(rule m (constraint solder_mask_expansion (opt -0.2mm)))\n'
    pcb = _board(tmp_path, RECT.format(""), rules=rules)
    d = load_tech(pcb)
    assert d.pads[0].mask_margin is None and "b.kicad_dru sets mask margins" in d.notes[0]
    assert _mask(tmp_path, pcb, "D22") == []                       # an opening at the centre is all that is known
    r = compare_tech(_files(tmp_path, mask="D22*\n" + _xy(12, 10, 3)), d)
    assert [e["pad"] for e in r.mask] == ["X1.1"]


@pytest.mark.parametrize("shape,extra", [
    ("trapezoid", "(rect_delta 0.2 0)"),
    ("custom", '(options (anchor circle)) (primitives (gr_bogus (start 0 0)))'),   # unsupported primitive
])
def test_unmodelled_shapes_are_probed_at_the_centre(tmp_path, shape, extra):
    pads = f'(pad "1" smd {shape} (at 0 0) (size 1 0.6) (layers "F.Cu" "F.Mask") {extra})'
    pcb = _board(tmp_path, pads)
    assert load_tech(pcb).pads[0].centre_only
    assert _mask(tmp_path, pcb, "D25") == []
    r = compare_tech(_files(tmp_path, mask="D25*\n" + _xy(11, 10, 3)), load_tech(pcb))
    assert [e["pad"] for e in r.mask] == ["X1.1"]


def test_paste_of_the_footprint_itself_is_not_extra(tmp_path):
    """A windowpane exposed pad: the copper pad has no paste; the footprint draws the paste itself."""
    ep = '(pad "9" smd rect (at 0 0) (size 1 0.6) (layers "F.Cu" "F.Mask"))\n'
    with_poly = ep + '  (fp_poly (pts (xy -0.3 -0.2) (xy 0.3 -0.2) (xy 0.3 0.2) (xy -0.3 0.2)) (layer "F.Paste") (width 0))'
    with_pad = ep + '  (pad "" smd rect (at 0 0) (size 0.6 0.4) (layers "F.Paste"))'
    paste = "D20*\n" + _xy(10, 10, 3)
    for pads in (with_poly, with_pad):
        r = compare_tech(_files(tmp_path, mask="D21*\n" + _xy(10, 10, 3), paste=paste), load_tech(_board(tmp_path, pads)))
        assert r.paste == [] and r.mask == []
    r = compare_tech(_files(tmp_path, mask="D21*\n" + _xy(10, 10, 3), paste=paste), load_tech(_board(tmp_path, ep)))
    assert [(e["problem"], e["pad"]) for e in r.paste] == [("extra", "X1.9")]


def test_drill_offset_moves_the_opening_with_the_copper(tmp_path):
    pads = '(pad "1" thru_hole circle (at 0 0) (size 1.6 1.6) (drill 0.8 (offset 0.3 0)) (layers "*.Cu" "*.Mask"))'
    pcb = _board(tmp_path, pads)
    circle = "%ADD27C,1.600000*%\nD27*\n"
    r = compare_tech(_files(tmp_path, mask=circle + _xy(10.3, 10, 3)), load_tech(pcb))
    assert [e["problem"] for e in r.mask] == ["no file"]   # only the top mask is written here: B.Mask is missing
    r = compare_tech(_files(tmp_path, mask=circle + _xy(10, 10, 3)), load_tech(pcb))   # at the hole, not the copper
    assert [(e["problem"], e["pad"]) for e in r.mask] == [("no file", None), ("covered", "X1.1")]


def test_custom_pad_includes_its_primitives(tmp_path):
    pads = ('(pad "1" smd custom (at 0 0) (size 0.5 0.5) (layers "F.Cu" "F.Mask") (options (anchor circle)) '
            '(primitives (gr_poly (pts (xy -0.6 -0.3) (xy 0.6 -0.3) (xy 0.6 0.3) (xy -0.6 0.3)) (width 0) (fill yes))))')
    pcb = _board(tmp_path, pads)
    wide = "%ADD27R,1.200000X0.600000*%\nD27*\n" + _xy(10, 10, 3)
    assert compare_tech(_files(tmp_path, mask=wide), load_tech(pcb)).mask == []
    assert _mask(tmp_path, pcb, "D21") == [("covered", "X1.1")]   # 1.0 x 0.6: the primitive reaches 1.2


def _region(pts):
    return "G36*\n" + _xy(*pts[0], 2) + "".join(_xy(*p, 1) for p in pts[1:] + [pts[0]]) + "G37*\n"


def test_chamfered_corners(tmp_path):
    """KiCad names corners in its own frame (y down): top_left is the upper left corner as seen from the top."""
    pads = ('(pad "1" smd roundrect (at 0 0) (size 1 1) (layers "F.Cu" "F.Mask") (roundrect_rratio 0) '
            '(chamfer_ratio 0.25) (chamfer {}))')
    upper_left_cut = _region([(9.5, 10.25), (9.75, 10.5), (10.5, 10.5), (10.5, 9.5), (9.5, 9.5)])
    lower_left_cut = _region([(9.5, 10.5), (10.5, 10.5), (10.5, 9.5), (9.75, 9.5), (9.5, 9.75)])
    pcb = _board(tmp_path, pads.format("top_left"))
    assert compare_tech(_files(tmp_path, mask=upper_left_cut), load_tech(pcb)).mask == []
    assert [e["pad"] for e in compare_tech(_files(tmp_path, mask=lower_left_cut), load_tech(pcb)).mask] == ["X1.1"]


def test_rotation_direction(tmp_path):
    """KiCad turns pads counter-clockwise as seen from the top; in the Gerber frame (y up) that is counter-clockwise too."""
    import math
    pcb = _board(tmp_path, '(pad "1" smd rect (at 0 0 30) (size 1 0.6) (layers "F.Cu" "F.Mask"))')

    def turned(deg):
        t = math.radians(deg)
        return _region([(10 + x * math.cos(t) - y * math.sin(t), 10 + x * math.sin(t) + y * math.cos(t))
                        for x, y in ((-0.5, -0.3), (0.5, -0.3), (0.5, 0.3), (-0.5, 0.3))])
    assert compare_tech(_files(tmp_path, mask=turned(30)), load_tech(pcb)).mask == []
    assert [e["pad"] for e in compare_tech(_files(tmp_path, mask=turned(-30)), load_tech(pcb)).mask] == ["X1.1"]


def test_pads_without_copper_get_no_margin(tmp_path):
    """A paste-only pad is plotted at its own size, whatever margin its footprint or the board sets."""
    pads = '(pad "" smd rect (at 0 0) (size 1 0.6) (layers "F.Paste"))'
    pcb = _board(tmp_path, pads, fp_extra="(solder_paste_margin -0.1)")
    r = compare_tech(_files(tmp_path, paste="D21*\n" + _xy(10, 10, 3)), load_tech(pcb))
    assert r.paste == []
    r = compare_tech(_files(tmp_path, paste="D20*\n" + _xy(10, 10, 3)), load_tech(pcb))   # 0.8 x 0.4: shrunk anyway
    assert [(e["problem"], e["pad"]) for e in r.paste] == [("partial", "X1 (pad without number)")]


def test_paste_drawn_on_the_board_is_not_extra(tmp_path):
    """Paste the board draws itself (graphics or zones on a paste layer) near a pad without paste is not judged."""
    pads = '(pad "1" smd rect (at 0 0) (size 1 0.6) (layers "F.Cu" "F.Mask"))'
    paste = "D21*\n" + _xy(10, 10, 3)
    pcb = _board(tmp_path, pads)
    assert [(e["problem"], e["pad"]) for e in compare_tech(_files(tmp_path, paste=paste), load_tech(pcb)).paste] == \
        [("extra", "X1.1")]
    drawn = ' (gr_rect (start 9.5 -10.3) (end 10.5 -9.7) (stroke (width 0) (type solid)) (fill yes) (layer "F.Paste"))\n'
    pcb.write_text(pcb.read_text().replace(" (footprint", drawn + " (footprint", 1))
    assert load_tech(pcb).paste_items["F.Paste"]
    assert compare_tech(_files(tmp_path, paste=paste), load_tech(pcb)).paste == []
