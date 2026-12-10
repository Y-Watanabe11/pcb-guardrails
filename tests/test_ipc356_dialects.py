"""IPC-D-356 as CAD tools other than KiCad write it (units, records, fields), and the check that the file lists every
pad and via of the fab files. Records are made up, in the column layouts of the files listed in docs/other-cad.md."""
import json

import pytest
from shapely.geometry import Point

from pcb_guardrails.cli import main
from pcb_guardrails.gerber import UnsupportedInput, discover
from pcb_guardrails.ipc356 import listed_points, read_ipc356, to_netcheck, unlisted, unlisted_message
from pcb_guardrails.netcheck import build_copper
from synth import d356_line, make_board, make_d356


def rec(op, net, ref, pin, fields):
    """Columns 1-32 of a record (pin None: no "-" in column 27), then ``fields`` from column 33."""
    return f"{op}{net:<14}   {ref:<6}{' ' if pin is None else '-'}{pin or '':<4} {fields}"


def read(tmp_path, *lines, units="CUST 0"):
    p = tmp_path / "f.ipc"
    p.write_text("\n".join([f"P  UNITS {units}", *lines, "999"]) + "\n")
    return read_ipc356(p)


def netcheck(tmp_path, capsys, mutate=(), args=("--ipc356-offset", "5,-3"), **kw):
    b = make_board(tmp_path, set(mutate))
    ipc = make_d356(tmp_path / "board.ipc", **kw)
    code = main(["netcheck", str(b["gerbers"]), "--ipc356", str(ipc), "--json", str(tmp_path / "r.json"), *args])
    text = capsys.readouterr()
    out = tmp_path / "r.json"
    return code, (json.loads(out.read_text()) if out.exists() else None), text.out + text.err


# ----------------------------------------------------------------------------- units
@pytest.mark.parametrize("units", ["CUST 0", "CUST", "CUST 1"])
def test_units_other_tools_write(tmp_path, capsys, units):
    """CUST 1: micrometres (LibrePCB, Allegro, Altium). CUST with no number: 0.0001 inch (Altium)."""
    code, r, out = netcheck(tmp_path, capsys, args=(), units=units)
    assert code == 0 and r["ok"] and "3 of 3 plated holes" in out and "shifted by (5.000, -3.000) mm" in out


def test_cust_1_is_micrometres(tmp_path):
    d = read(tmp_path, rec(317, "GND", "VIA", None, "D0300PA00X+020000Y-001500X0600Y0600R000 S0"), units="CUST 1")
    assert d.records[0].xy == pytest.approx((20.0, -1.5)) and d.records[0].plated


def test_units_said_twice_must_agree(tmp_path):
    p = tmp_path / "u.ipc"
    p.write_text("P  UNITS CUST 0\nP  UNITS CUST 1\n" + d356_line(327, "A", "R1", "1", (1, 1), None, 1) + "\n999\n")
    with pytest.raises(UnsupportedInput, match="units given twice"):
        read_ipc356(p)


# ----------------------------------------------------------------------------- fields and records
def test_plated_flag_on_a_surface_pad(tmp_path):
    """Altium writes P or U in column 38 of surface pads too, with no drill size: no hole."""
    d = read(tmp_path, rec(327, "SIGA", "U7", "B3", "     PA01X 004000Y 002000X0171          S0"),
             rec(327, "SIGB", "U7", "B4", "     UA02X 004500Y 002000X0171          S0"), units="CUST")
    assert [(r.plated, r.access, r.net) for r in d.records] == [(None, 1, "SIGA"), (None, 2, "SIGB")]
    assert d.records[1].xy == pytest.approx((4500 * 0.00254, 2000 * 0.00254))


@pytest.mark.parametrize("alias, written", [("1", "1"), ("m0000", "m0000")])
def test_long_net_names_by_alias(tmp_path, alias, written):
    """Altium: P NNAME1 <name>, records on "1". Allegro: P NNAMEm0000 <name>, records on "m0000"."""
    d = read(tmp_path, f"P  NNAME{alias:<6}VERY_LONG_NET_NAME_OF_A_BUS_7",
             rec(327, written, "U1", "1", "      A01X+001000Y+001000X0300Y0300R000 S1"))
    assert d.records[0].net == "VERY_LONG_NET_NAME_OF_A_BUS_7"


def test_adjacency_and_outline_records_are_skipped(tmp_path):
    d = read(tmp_path, rec(327, "SIGA", "R1", "1", "      A01X+001000Y+001000X0300Y0300R000 S1"),
             "379SIGA SIGB SIGC", "079 SIGD SIGE", "079 SIGF",
             "389BOARD_EDGE         X0Y0 X10000Y0 X10000Y8000", "089 X0Y8000 X0Y0", units="CUST")
    assert len(d.records) == 1 and d.skipped == {379: 1, 389: 1}
    _, _, _, notes, _ = to_netcheck(d, (0, 0), 2)
    assert any("1 record 379 (nets next to each other) not read" in n for n in notes)
    assert any("1 record 389 (the board outline) not read" in n for n in notes)


def test_continuation_records_that_repeat_their_record(tmp_path):
    """Allegro 017 after a 317 (the other side, then the hole); Altium 099 after a 327 (a test point mark)."""
    d = read(tmp_path,
             rec(317, "N/C", "J9", "S1", "      A01X+012000Y+015000X0709Y         S3"),
             rec("017", "N/C", "J9", "S1", "      A04X+012000Y+015000X0709Y1614     S3"),
             rec("017", "N/C", "", "", "D0512PA00X+012000Y+015000"),
             rec(327, "SIGA", "Z1", "1", "     PA02X 003000Y 007000X0000          S3"),
             "099SIGA              P                T02X 003000Y 007000")
    assert [(r.op, r.ref, r.pin) for r in d.records] == [(317, "J9", "S1"), (327, "Z1", "1")]


@pytest.mark.parametrize("lines, match", [
    ([rec(317, "SIGA", "J9", "1", "D0400PA00X+012000Y+015000"), rec("017", "SIGB", "J9", "1", "A04X+012000Y+015000")],
     "names net 'SIGB'"),
    ([rec(317, "SIGA", "J9", "1", "D0400PA00X+012000Y+015000"), rec("017", "SIGA", "J9", "1", "A04X+012000Y+016000")],
     "at another position"),
    ([rec("017", "SIGA", "J9", "1", "A04X+012000Y+015000")], "with no record before it"),
    ([rec(317, "SIGA", "J9", "1", "D0400PA00X+012000Y+015000"), "P  CODE 00",
      rec("017", "SIGA", "J9", "1", "A04X+012000Y+015000")], "with no record before it"),   # a P line ends a record
])
def test_continuation_that_says_something_else_stops(tmp_path, lines, match):
    with pytest.raises(UnsupportedInput, match=match):
        read(tmp_path, *lines)


@pytest.mark.parametrize("line, code", [
    (rec(307, "SIGA", "VIA", None, "D0300PA01X+010000Y+010000          S2L01L02"), "307"),   # LibrePCB blind via
    (rec(378, "SIGA", "", None, "A01X+010000Y+010000X0200"), "378"),                       # a conductor
])
def test_records_not_read_stop(tmp_path, line, code):
    with pytest.raises(UnsupportedInput, match=f"record type {code} is not supported"):
        read(tmp_path, rec(327, "SIGA", "R1", "1", "      A01X+001000Y+001000X0300Y0300R000 S1"), line,
             rec("027", "", "VIA", None, "      A01X+010000Y+010000X0600Y0600R000"))


# ----------------------------------------------------------------------------- does the file list every pad?
def test_complete_file_says_so(tmp_path, capsys):
    code, r, out = netcheck(tmp_path, capsys, args=())
    assert code == 0 and "has a record of the IPC-D-356 on it" in out
    assert r["unlisted"]["unlisted_flashes"] == [] and r["unlisted"]["unlisted_holes"] == []


@pytest.mark.parametrize("drop, flashes, holes, at", [
    ({"R1.1"}, 1, 0, "F.Cu (9.000, 10.000)"),
    ({"U1.1"}, 1, 0, "F.Cu (25.000, 10.000)"),
    ({"via"}, 2, 1, "(15.000, 14.000)"),
    ({"R2.1", "R2.2"}, 4, 2, "(19.000, 10.000)"),
])
def test_file_that_leaves_out_pads_cannot_pass(tmp_path, capsys, drop, flashes, holes, at):
    """A test point report, or a file exported before the board changed: the pads it leaves out are not checked."""
    code, _, out = netcheck(tmp_path, capsys, drop=drop)
    assert code == 2 and f"{flashes} of the " in out and at in out
    assert ("plated holes of the drill files have none" in out) == bool(holes)
    assert "export the IPC-D-356 netlist with every pad and via" in out


@pytest.mark.parametrize("op", [317, 367])
def test_unplated_hole_is_not_a_pad(tmp_path, capsys, op):
    """A non-plated hole needs no copper: Altium writes one as 317 with U (Mojo's mounting holes), KiCad as 367."""
    hole = [d356_line(op, "N/C", "MH1", "MH", (2 - 5, 18 + 3), (2.4, "U"), 0)]
    code, r, out = netcheck(tmp_path, capsys, extra=hole)
    assert code == 0 and r["ok"] and not r["no_copper"]


def test_surface_pad_does_not_list_the_other_side(tmp_path, capsys):
    top_only = [d356_line(327, "/A", "R2", "1", (19 - 5, 10 + 3), None, 1),
                d356_line(327, "/B", "R2", "2", (21 - 5, 10 + 3), None, 1)]
    code, _, out = netcheck(tmp_path, capsys, drop={"R2.1", "R2.2"}, extra=top_only)
    assert code == 2 and "B.Cu (19.000, 10.000)" in out and "F.Cu (19.000" not in out
    assert "plated holes of the drill files have none" not in out   # each hole lies in a listed (top) pad


def test_faults_found_stand_and_the_gap_is_a_warning(tmp_path, capsys):
    code, r, out = netcheck(tmp_path, capsys, {"open_A"}, args=("--ipc356-offset", "5,-3", "--sarif",
                                                                  str(tmp_path / "s.sarif")), drop={"U1.1"})
    assert code == 1 and r["opens"] and "WARN 1 of the" in out
    results = json.loads((tmp_path / "s.sarif").read_text())["runs"][0]["results"]
    assert {x["ruleId"] for x in results} >= {"OPEN", "IPC-UNLISTED"}
    assert "IPC-SAME-PAD" not in {x["ruleId"] for x in results}


def test_agent_report_names_the_gap(tmp_path, capsys):
    code, _, out = netcheck(tmp_path, capsys, args=("--ipc356-offset", "5,-3", "--format", "agent"), drop={"R1.1"})
    assert code == 2 and "export the IPC-D-356 netlist with every pad and via" in out


def test_kicad_mode_report_is_unchanged(tmp_path, capsys):
    b = make_board(tmp_path)
    out = tmp_path / "k.json"
    assert main(["netcheck", str(b["gerbers"]), "--netlist", str(b["netlist"]), "--pcb", str(b["pcb"]),
                 "--json", str(out)]) == 0
    assert "unlisted" not in json.loads(out.read_text())


def test_listed_points_sides(tmp_path):
    d = read(tmp_path, d356_line(327, "A", "R1", "1", (1, 1), None, 1), d356_line(327, "A", "R1", "2", (2, 1), None, 2),
             d356_line(327, "A", "R1", "3", (3, 1), None, 4), d356_line(317, "A", "J1", "1", (4, 1), (0.8, "P"), 0),
             "367                       -     D0354UA00X+050000Y+050000X0354Y         S3")
    assert [s for _, s in listed_points(d, (0, 0), 2)] == ["top", "bot", "bot", "all", "all"]
    assert [s for _, s in listed_points(d, (0, 0), 4)] == ["top", "inner", "bot", "all", "all"]
    assert listed_points(d, (1.0, -2.0), 2)[0][0] == pytest.approx((1 + 1.0, 1 - 2.0), abs=0.003)


def test_unlisted_holes_and_layers_without_flashes(tmp_path):
    b = make_board(tmp_path)
    cu = build_copper(discover(b["gerbers"]))
    surface = [(xy, "top") for xy in cu.flashes["F.Cu"]] + [(xy, "bot") for xy in cu.flashes["B.Cu"]]
    u = unlisted(cu, surface)
    # every flash has a record (surface ones): the holes of R2 and the via lie in listed pads
    assert u["unlisted_flashes"] == [] and u["unlisted_holes"] == [] and u["plated_holes"] == 3
    # no record on the pads with holes, and no record reaches the holes
    away = [(xy, s) for xy, s in surface if all(h.geom.distance(Point(xy)) > 0.1 for h in cu.holes if h.plated)]
    assert len(unlisted(cu, away)["unlisted_holes"]) == 3
    cu.flashes["B.Cu"], cu.flash_shapes["B.Cu"] = [], []
    u = unlisted(cu, surface)
    assert u["layers_without_flashes"] == ["B.Cu"]
    assert "B.Cu carries surface pads of the IPC-D-356 but no flashed pads" in unlisted_message(u)


def test_record_within_0_05_mm_of_its_flash(tmp_path):
    """KiCad puts a custom pad's record at its anchor, which may sit just outside the pad's shape."""
    b = make_board(tmp_path)
    cu = build_copper(discover(b["gerbers"]))
    i = cu.flashes["F.Cu"].index(next(xy for xy in cu.flashes["F.Cu"] if xy == pytest.approx((25.0, 10.0))))
    x1, _, x2, _ = cu.flash_shapes["F.Cu"][i].bounds
    others = [(xy, "all") for k, xy in enumerate(cu.flashes["F.Cu"]) if k != i] + \
             [(xy, "all") for xy in cu.flashes["B.Cu"]]
    near = unlisted(cu, others + [((x2 + 0.04, 10.0), "top")])
    far = unlisted(cu, others + [((x2 + 0.07, 10.0), "top")])
    assert near["unlisted_flashes"] == [] and far["unlisted_flashes"] == [{"layer": "F.Cu", "xy": [25.0, 10.0]}]


def test_message_lists_five_places(tmp_path):
    u = {"flashes": 10, "plated_holes": 0, "unlisted_holes": [], "layers_without_flashes": [],
         "unlisted_flashes": [{"layer": "F.Cu", "xy": [float(k), 0.0]} for k in range(7)]}
    m = unlisted_message(u)
    assert m.startswith("7 of the 10 pad and via flashes") and "(4.000, 0.000) ..." in m and "(5.000" not in m
    assert unlisted_message({**u, "unlisted_flashes": []}) is None
