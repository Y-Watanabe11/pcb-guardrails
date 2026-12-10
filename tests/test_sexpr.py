"""The fast S-expression reader gives sexpdata's tree, node types included, and leaves anything else to sexpdata."""
import math

import pytest
import sexpdata

from pcb_guardrails import kicad
from pcb_guardrails.gerber import UnsupportedInput


def _same(a, b):
    if type(a) is not type(b):
        return False
    if isinstance(a, list):
        return len(a) == len(b) and all(_same(x, y) for x, y in zip(a, b))
    if isinstance(a, float) and math.isnan(a):
        return math.isnan(b)
    return a == b


PLAIN = [
    '(kicad_pcb (version 20240108) (generator "pcbnew") (general (thickness 1.6)))',
    '(a 1 -2 +3 1_000 0.5 -0.0 1e-05 .5 5. 1E3 inf nan infinity 0x10 007)',
    "(a b'c d''e f-g F.Cu *.Cu \"\" \"x y\" \"q\\\"q\" \"back\\\\slash\" \"\\n\\t\\r\\b\\f\" \"\\z\" \"\\\\\\\\\")",
    '(a"b"c)(d)',
    '(net 1 "/µ-ø Ω") ( ( ) )',
    '(a\x0bb\x0cc\rd\te)',
    '(a\xa0b)',   # not whitespace to sexpdata: part of the atom
    '(a\n  (b\n    "multi\nline")\n)\n\n',
    'atom',
    '"just a string"',
]


@pytest.mark.parametrize("text", PLAIN)
def test_plain_text_gives_the_tree_of_sexpdata(text):
    kicad._parse_plain(text)   # read without falling back
    assert _same(kicad._parse(text, True), sexpdata.parse(text))
    if len(sexpdata.parse(text)) == 1:
        assert _same(kicad._parse(text, False), sexpdata.loads(text))


LEFT_TO_SEXPDATA = [
    "(a ; comment\n b)",
    "(a [b c])",
    "(a 'b)",
    "(a nil)",
    "(a t)",
    "(a b\\ c)",
    "(a \\(b)",
]


@pytest.mark.parametrize("text", LEFT_TO_SEXPDATA)
def test_other_syntax_is_left_to_sexpdata(text):
    with pytest.raises(kicad._NotPlain):
        kicad._parse_plain(text)
    assert _same(kicad._parse(text, True), sexpdata.parse(text))
    assert _same(kicad._parse(text, False), sexpdata.loads(text))


@pytest.mark.parametrize("text", ["(a (b)", "(a))", ")", "(a) (b)", '(a "b)'])
def test_broken_text_fails_as_in_sexpdata(tmp_path, text):
    with pytest.raises(Exception) as ref:
        sexpdata.loads(text)
    with pytest.raises(Exception) as got:
        kicad._parse(text, False)
    assert type(got.value) is type(ref.value)
    p = tmp_path / "x.kicad_pcb"
    p.write_text(text)
    with pytest.raises(UnsupportedInput):
        kicad.read_sexpr(p)


def test_same_text_is_read_once_inside_shared_reads_and_a_changed_file_again(tmp_path):
    p = tmp_path / "x.kicad_pcb"
    p.write_text("(a 1)")
    with kicad.shared_reads():
        first = kicad.read_sexpr(p)
        assert kicad.read_sexpr(p) is first
        p.write_text("(a 2)")
        assert kicad.read_sexpr(p) == [sexpdata.Symbol("a"), 2]
    assert kicad._PARSED is None   # nothing kept after it


def test_outside_shared_reads_nothing_is_kept(tmp_path):
    p = tmp_path / "x.kicad_pcb"
    p.write_text("(a 1)")
    assert kicad.read_sexpr(p) is not kicad.read_sexpr(p)
    assert kicad._PARSED is None
