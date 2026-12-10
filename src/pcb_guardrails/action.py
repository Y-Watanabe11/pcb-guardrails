"""Entry point of the GitHub Action (``action.yml``): one pcb-guardrails command with annotations, a job summary and,
when asked, SARIF.

The command line comes in the environment, not through the shell: the action's ``args`` input is split here like a
POSIX shell would split it (quotes kept together, no variables, no globbing), so nothing in it runs as shell code.
Write paths with ``/``; a backslash is an escape character here, as in a shell.
"""
from __future__ import annotations

import os
import shlex
import sys

from .cli import CANNOT, main


def run(environ=None) -> int:
    env = os.environ if environ is None else environ
    try:
        args = shlex.split(env.get("PCB_GUARDRAILS_ARGS", ""))
    except ValueError as e:   # an unclosed quote
        print(f"CANNOT CHECK: the action's args input could not be read: {e}", file=sys.stderr)
        args, code = None, CANNOT
    if args is not None:
        if args[:1] == ["pcb-guardrails"]:
            args = args[1:]
        if not args:
            print("CANNOT CHECK: the action's args input is empty (e.g. args: netcheck fab --netlist board.net.xml "
                  "--pcb board.kicad_pcb)", file=sys.stderr)
            code = CANNOT
        else:
            args += ["--format", "github"]
            if env.get("PCB_GUARDRAILS_SARIF"):
                args += ["--sarif", env["PCB_GUARDRAILS_SARIF"]]
            try:
                code = main(args)
            except SystemExit as e:   # argparse: unknown command or option
                code = e.code if isinstance(e.code, int) else CANNOT
    out = env.get("GITHUB_OUTPUT")
    if out:
        with open(out, "a", encoding="utf-8") as fh:
            fh.write(f"exit-code={code}\n")
    return code


if __name__ == "__main__":
    sys.exit(run())
