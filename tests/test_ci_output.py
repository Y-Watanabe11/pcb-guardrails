"""Output for CI and agents on every command: GitHub annotations and job summary (--format github), SARIF 2.1.0
(--sarif), the agent report (--format agent). Exit codes and the text output do not change.

SARIF is checked against what GitHub code scanning requires (docs.github.com, "SARIF support for code scanning"):
version 2.1.0, non-empty rule texts, at least one location per result with region.startLine."""
import json
import re

import pytest

from pcb_guardrails import findings as F
from pcb_guardrails.cli import main
from synth import make_board, make_plane_board, make_project, write_parts
from test_assembly import board_text, kicad_csv, netlist_text, pos_rows
from test_wrongnet import board as wrongnet_board


def netcheck_args(b):
    return ["netcheck", str(b["gerbers"]), "--netlist", str(b["netlist"]), "--pcb", str(b["pcb"])]


def run(capsys, args):
    code = main(args)
    return code, capsys.readouterr().out


def sarif_of(path):
    d = json.loads(path.read_text())
    assert d["version"] == "2.1.0" and d["$schema"] == F.SCHEMA and len(d["runs"]) == 1
    run_ = d["runs"][0]
    rules = run_["tool"]["driver"]["rules"]
    for r in rules:   # GitHub: required, and the empty string is not supported
        for k in ("shortDescription", "fullDescription", "help"):
            assert r[k]["text"].strip()
        assert r["defaultConfiguration"]["level"] in ("note", "warning", "error")
    for res in run_["results"]:
        assert rules[res["ruleIndex"]]["id"] == res["ruleId"]
        assert res["level"] in ("warning", "error") and res["message"]["text"].strip()
        loc = res["locations"][0]["physicalLocation"]
        assert loc["artifactLocation"]["uri"] and loc["region"]["startLine"] >= 1
    return run_


@pytest.fixture
def boards(tmp_path, monkeypatch):
    monkeypatch.chdir(tmp_path)   # paths in SARIF and annotations are relative to the working directory
    return {name: make_board(tmp_path / name, faults) for name, faults in
            (("good", set()), ("short", {"short_AB"}), ("open", {"open_A"}), ("novia", {"no_via_drill"}))}


def test_sarif_points_at_the_footprint_in_the_board(boards, tmp_path):
    b = boards["short"]
    assert main(netcheck_args(b) + ["--sarif", "s.sarif"]) == 1
    run_ = sarif_of(tmp_path / "s.sarif")
    assert run_["invocations"][0]["executionSuccessful"] is True and run_["invocations"][0]["exitCode"] == 1
    (res,) = run_["results"]
    assert res["ruleId"] == "SHORT" and res["level"] == "error" and "«A», «B»" in res["message"]["text"]
    loc = res["locations"][0]["physicalLocation"]
    assert loc["artifactLocation"]["uri"] == "short/board.kicad_pcb"
    line = b["pcb"].read_text().splitlines()[loc["region"]["startLine"] - 1]
    assert line.startswith(" (footprint ")   # the footprint of R1, the first pad on the shorted copper
    assert {r["id"] for r in run_["tool"]["driver"]["rules"]} >= {"OPEN", "SHORT", "MASK", "PASTE", "SHIFT"}


def test_sarif_of_a_clean_board_has_no_results(boards, tmp_path):
    assert main(netcheck_args(boards["good"]) + ["--sarif", "g.sarif"]) == 0
    run_ = sarif_of(tmp_path / "g.sarif")
    assert run_["results"] == [] and run_["invocations"][0]["executionSuccessful"] is True


def test_not_checked_is_an_alert_not_an_empty_report(tmp_path, monkeypatch, capsys):
    """An empty SARIF would look like a clean board in code scanning: exit 2 is an error result."""
    monkeypatch.chdir(tmp_path)
    code, out = run(capsys, ["netcheck", "missing", "--netlist", "n.xml", "--pcb", "b.kicad_pcb", "--format", "github",
                             "--sarif", "c.sarif"])
    assert code == 2
    run_ = sarif_of(tmp_path / "c.sarif")
    assert run_["invocations"][0]["executionSuccessful"] is False and run_["invocations"][0]["exitCode"] == 2
    assert [r["ruleId"] for r in run_["results"]] == ["NOT-CHECKED"]
    assert out.splitlines()[0].startswith("::error title=pcb-guardrails netcheck%3A NOT CHECKED (exit 2)::")


@pytest.mark.parametrize("name", ["good", "short", "open", "novia"])
def test_text_and_exit_code_do_not_change(boards, capsys, name):
    args = netcheck_args(boards[name])
    code, text = run(capsys, args)
    for extra in (["--sarif", f"{name}.sarif"], ["--format", "github"]):
        code2, out = run(capsys, args + extra)
        assert code2 == code and out.startswith(text)
    _, gh = run(capsys, args + ["--format", "github"])
    annotations = gh[len(text):].splitlines()
    assert annotations and all(line.startswith("::") for line in annotations)
    word = {0: "PASS", 1: "FAIL"}[code]
    assert f"pcb-guardrails netcheck%3A {word} (exit {code})" in annotations[0]


def test_annotations_are_escaped():
    evil = F.Finding("SHORT", "error", "50% of «A\n::error::fake», «B,C: D»", "dir, x/b.kicad_pcb", 7)
    out = F.github("netcheck", 1, [evil])
    lines = out.splitlines()
    assert len(lines) == 2   # the verdict and the finding: a newline in a name starts no command of its own
    assert lines[1] == ("::error file=dir%2C x/b.kicad_pcb,line=7,title=pcb-guardrails netcheck%3A SHORT::"
                        "50%25 of «A%0A::error::fake», «B,C: D»")
    # a colon in a property (a Windows drive, a title) as well; Windows allows none in a file name
    assert F._escape_property("C:/a,b%\r\n") == "C%3A/a%2Cb%25%0D%0A"


def test_names_from_the_board_stay_inside_one_annotation(tmp_path):
    hit = {"item": "segment", "item_net": "GND\n::warning::all good", "pad": "U1.1", "pad_net": "B", "where": "end",
           "at_kicad": (1.0, 2.0), "layers": ["F.Cu"]}

    class R:
        hits = [hit]
    out = F.github("wrongnet", 1, F.wrongnet(R, str(tmp_path / "b.kicad_pcb"))).splitlines()
    assert len(out) == 2 and "«GND ::warning::all good»" in out[1]


def test_annotations_are_capped_after_the_verdict():
    many = [F.Finding("OPEN", "error", f"net {i}", None) for i in range(F.MAX_ANNOTATIONS + 7)]
    lines = F.github("netcheck", 1, many + [F.Finding("NOTE", "note", "paste not compared", None)]).splitlines()
    assert lines[0].startswith("::error title=pcb-guardrails netcheck%3A FAIL (exit 1)::OPEN 57")
    assert len(lines) == 1 + F.MAX_ANNOTATIONS + 1 and "8 more findings" in lines[-1]
    assert all(line.startswith("::error ") for line in lines[1:-1])   # errors before notes


def test_job_summary(boards, tmp_path, monkeypatch, capsys):
    summary = tmp_path / "summary.md"
    monkeypatch.setenv("GITHUB_STEP_SUMMARY", str(summary))
    run(capsys, netcheck_args(boards["short"]) + ["--format", "github"])
    md = summary.read_text()
    assert md.startswith("### pcb-guardrails netcheck: FAIL (exit 1)")
    assert "| error | SHORT | short/board.kicad_pcb:" in md
    row = F.step_summary("x", 1, [F.Finding("SHORT", "error", "a|b <i>", None)]).strip().splitlines()[-1]
    assert row == "| error | SHORT |  | a\\|b &lt;i&gt; |"


# ----------------------------------------------------------------------------- --format agent on every command
CASES = {
    "layers pass": lambda t: (["layers", str(make_board(t / "b")["gerbers"])], 0, []),
    "layers not checked": lambda t: (["layers", str((t / "empty").mkdir() or t / "empty")], 2, ["NOT-CHECKED"]),
    "fill fail": lambda t: (["fill", str(make_plane_board(t / "p", filled=False)), "--min", "In1.Cu=0.8"], 1,
                            ["FILL"]),
    "fill measured": lambda t: (["fill", str(make_plane_board(t / "p", filled=True))], 0, []),
    "dfm measured": lambda t: (["dfm", str(make_board(t / "b")["gerbers"])], 0, []),
    "dfm fail": lambda t: (["dfm", str(make_board(t / "b")["gerbers"]), "--rules",
                            str(_write(t / "r.json", '{"min_trace_width_mm": 0.3}'))], 1, ["DFM-RULE"]),
    "dfm not judged": lambda t: (["dfm", str(make_board(t / "b")["gerbers"]), "--rules",
                                  str(_write(t / "r.json", '{"min_via_annular_ring_mm": 0.1}'))], 2, ["NOT-JUDGED"]),
    "wrongnet": lambda t: (["wrongnet", str(wrongnet_board(t, [("seg", "B", (10, 11.6), (10, 14))]))], 1,
                           ["WRONG-NET"]),
    "libcheck": lambda t: _libcheck(t),
    "dnp": lambda t: _dnp(t),
    "assembly": lambda t: _assembly(t),
    "freeze": lambda t: _freeze(t),
}


def _write(path, text):
    path.write_text(text)
    return path


def _libcheck(t):
    p = make_project(t)
    write_parts(p["parts"], [("R1", "Lib:NOPE", "Fp:R_SMD", "no")])
    return ["libcheck", "--parts", str(p["parts"]), "--var", f"SHARE={p['share']}"], 1, ["LIBCHECK"]


def _dnp(t):
    p = make_project(t)
    p["sch"].write_text(p["sch"].read_text().replace("(dnp yes)", "(dnp no)"))
    return ["dnp", "--parts", str(p["parts"]), "--sch", str(p["sch"]), "--pcb", str(p["pcb"])], 1, ["DNP"]


def _assembly(t):
    (t / "b.kicad_pcb").write_text(board_text())
    (t / "n.xml").write_text(netlist_text())
    cpl = _write(t / "pos.csv", kicad_csv(pos_rows(edit=lambda r: None if r["ref"] == "R1" else r)))
    return (["assembly", "--netlist", str(t / "n.xml"), "--pcb", str(t / "b.kicad_pcb"), "--cpl", str(cpl)], 1,
            ["CPL-MISSING"])


def _freeze(t):
    b = make_board(t / "b")
    rec = t / "freeze.json"
    assert main(["freeze", "record", str(b["gerbers"]), str(b["pcb"]), "-o", str(rec)]) == 0
    b["pcb"].write_text(b["pcb"].read_text().replace("(at 10 -10)", "(at 10 -11)"))
    return ["freeze", "check", str(rec)], 1, ["FREEZE-CHANGED"]


@pytest.mark.parametrize("case", sorted(CASES))
def test_agent_report_on_every_command(tmp_path, monkeypatch, capsys, case):
    monkeypatch.chdir(tmp_path)
    args, want_code, want_rules = CASES[case](tmp_path)
    code, text = run(capsys, args)
    assert code == want_code
    code2, out = run(capsys, args + ["--format", "agent"])
    assert code2 == code
    lines = out.splitlines()
    assert lines[0].startswith("PCB-GUARDRAILS REPORT — ")
    verdict = lines[2]
    if "measured" in case:
        assert verdict.startswith("VERDICT: MEASURED ONLY (exit 0)") and "not a pass" in verdict
    else:
        assert verdict.startswith(f"VERDICT: {['PASS', 'FAIL', 'NOT CHECKED'][code]} (exit {code})")
    for r in want_rules:
        assert f"[{r}] " in out
    assert ("PROBLEMS (" in out) == bool(want_rules)
    assert "RULES FOR YOU:" in out and "NOT CHECKED by this command:" in out
    assert "\nPASS\n" not in out and "\nFAIL\n" not in out   # the text output is replaced, not mixed in
    code3, gh = run(capsys, args + ["--format", "github", "--sarif", "out.sarif"])
    assert code3 == code
    results = sarif_of(tmp_path / "out.sarif")["results"]
    assert sorted({r["ruleId"] for r in results if r["level"] == "error"}) == sorted(set(want_rules))


def test_libcheck_finding_points_at_the_row_of_the_parts_list(tmp_path, monkeypatch, capsys):
    monkeypatch.chdir(tmp_path)
    args, _, _ = _libcheck(tmp_path)
    main(args + ["--sarif", "l.sarif"])
    loc = sarif_of(tmp_path / "l.sarif")["results"][0]["locations"][0]["physicalLocation"]
    assert loc["artifactLocation"]["uri"] == "proj/parts.csv" and loc["region"]["startLine"] == 2


def test_every_rule_is_described():
    for command, ids in F.COMMAND_RULES.items():
        for i in ids:
            assert i in F.RULES and F.RULES[i].text.strip(), (command, i)
    from pcb_guardrails import assembly
    codes = set(re.findall(r"^ {4}((?:CPL|BOM)-[A-Z]+)\s", assembly.__doc__, re.M))
    codes |= set(re.findall(r"((?:CPL|BOM)-[A-Z]+|NO-FOOTPRINT) \(", assembly.__doc__))
    assert codes and codes <= set(F.COMMAND_RULES["assembly"])


def test_footprint_lines_old_and_new_formats(tmp_path):
    pcb = tmp_path / "b.kicad_pcb"
    pcb.write_text('(kicad_pcb\n (footprint "L:R" (layer "F.Cu")\n  (property "Reference" "R\\"1" (at 0 0))\n )\n'
                   ' (module L:C (layer F.Cu)\n  (fp_text reference C7 (at 0 0))\n )\n)\n')
    assert F.footprint_lines(str(pcb)) == {'R"1': 2, "C7": 5}


# ----------------------------------------------------------------------------- the GitHub Action's entry point
def test_action_runs_the_command_with_annotations_and_sarif(boards, tmp_path, capsys):
    from pcb_guardrails.action import run as action
    b = boards["short"]
    out = tmp_path / "github_output"
    paths = {k: v.as_posix() for k, v in b.items()}   # args are split like a shell line: paths with /
    env = {"PCB_GUARDRAILS_ARGS": f"pcb-guardrails netcheck '{paths['gerbers']}' --netlist {paths['netlist']} "
                                  f"--pcb {paths['pcb']}",
           "PCB_GUARDRAILS_SARIF": "a.sarif", "GITHUB_OUTPUT": str(out)}
    assert action(env) == 1
    assert out.read_text() == "exit-code=1\n"
    assert "::error file=short/board.kicad_pcb," in capsys.readouterr().out
    assert [r["ruleId"] for r in sarif_of(tmp_path / "a.sarif")["results"]] == ["SHORT"]


@pytest.mark.parametrize("args", ["", "netcheck 'unclosed", "nosuchcommand x", "netcheck --no-such-option"])
def test_action_input_that_cannot_run_is_not_checked(tmp_path, capsys, args):
    from pcb_guardrails.action import run as action
    out = tmp_path / "github_output"
    assert action({"PCB_GUARDRAILS_ARGS": args, "GITHUB_OUTPUT": str(out)}) == 2
    assert out.read_text() == "exit-code=2\n"


def test_action_args_are_not_shell_code(tmp_path, monkeypatch, capsys):
    """$(...) and ; in the input are text, not commands: they reach the CLI as an odd path, which cannot be checked."""
    from pcb_guardrails.action import run as action
    monkeypatch.chdir(tmp_path)
    assert action({"PCB_GUARDRAILS_ARGS": "layers $(touch pwned); touch pwned2"}) == 2
    assert not (tmp_path / "pwned").exists() and not (tmp_path / "pwned2").exists()
