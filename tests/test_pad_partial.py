"""PAD-PARTIAL on long, narrow, rotated pads: the probe follows the pad's shape and angle.

R1.1: a 0.3 x 1.5 mm rect pad turned to 90 degrees on the board, at (10,10); a 0.25 mm track ends on its centre.
R2.1: a plain 1 x 1 mm pad at (20,10), joined to R1.1 by the track.
"""
import json

import pytest

from pcb_guardrails.cli import main
from synth import _gerber, _path, _xy


def _board(tmp_path, flash: str | None, shape="rect", extra=""):
    g = tmp_path / "gerbers"
    g.mkdir()
    pads = "D11*\n" + _xy(20, 10, 3)
    if flash:
        pads = f"%ADD20{flash}*%\nD20*\n" + _xy(10, 10, 3) + pads
    (g / "b-F_Cu.gtl").write_text(_gerber("Copper,L1,Top", pads + _path([(10, 10), (20, 10)])))
    (g / "b-B_Cu.gbl").write_text(_gerber("Copper,L2,Bot", ""))
    pcb = tmp_path / "b.kicad_pcb"
    pcb.write_text(
        '(kicad_pcb (version 20240108) (generator "pcb-guardrails-test")\n (net 0 "")\n (net 1 "/A")\n'
        ' (footprint "Test:P" (layer "F.Cu") (at 10 -10 90)\n  (property "Reference" "R1" (at 0 0 0) (layer "F.SilkS"))\n'
        f'  (pad "1" smd {shape} (at 0 0 90) (size 0.3 1.5) {extra} (layers "F.Cu" "F.Mask") (net 1 "/A")))\n'
        ' (footprint "Test:TP" (layer "F.Cu") (at 20 -10)\n  (property "Reference" "R2" (at 0 0 0) (layer "F.SilkS"))\n'
        '  (pad "1" smd rect (at 0 0) (size 1 1) (layers "F.Cu" "F.Mask") (net 1 "/A"))))\n')
    net = tmp_path / "b.net.xml"
    net.write_text('<?xml version="1.0"?><export version="E"><components><comp ref="R1"/><comp ref="R2"/></components>'
                   '<nets><net code="1" name="/A"><node ref="R1" pin="1"/><node ref="R2" pin="1"/></net></nets></export>\n')
    out = tmp_path / "r.json"
    code = main(["netcheck", str(g), "--netlist", str(net), "--pcb", str(pcb), "--allow-no-drill", "--json", str(out)])
    return code, json.loads(out.read_text())


@pytest.mark.parametrize("flash, shape, extra", [
    ("R,1.500000X0.300000", "rect", ""),                                    # turned 90 degrees: 1.5 wide in x
    ("O,1.500000X0.300000", "oval", ""),
    ("R,1.500000X0.300000", "roundrect", "(roundrect_rratio 0.25)"),
])
def test_rotated_narrow_pad_with_its_flash_is_covered(tmp_path, flash, shape, extra):
    code, r = _board(tmp_path, flash, shape, extra)
    assert code == 0 and r["pad_partial"] == []


def test_rotated_narrow_pad_without_its_flash_is_partial(tmp_path):
    """The track (0.25 mm) covers the pad's 0.075 mm centre circle, but not most of its 1.5 mm length."""
    code, r = _board(tmp_path, None)
    assert code == 1 and not r["no_copper"]
    (p,) = r["pad_partial"]
    assert p["pad"] == "R1.1" and p["covered"] < 0.7


def test_flash_in_the_wrong_orientation_is_partial(tmp_path):
    """A flash not turned with the pad (0.3 wide in x instead of 1.5) covers only part of it."""
    code, r = _board(tmp_path, "R,0.300000X1.500000")
    assert code == 1 and r["pad_partial"][0]["pad"] == "R1.1"
