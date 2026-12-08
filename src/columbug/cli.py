# MIT License. Copyright (c) 2026 Woq. See LICENSE.
"""The columbug command line (SPEC §3)."""

from __future__ import annotations

import argparse
import math
import sys
from pathlib import Path

from columbug import __version__
from columbug.config import FAULTS, discover, load
from columbug.errors import UsageError, did_you_mean

EXIT_OK, EXIT_FAIL, EXIT_ERROR, EXIT_USAGE = 0, 1, 2, 3


HELP = """columbug run PATH...      Run test files. Checks what your MCP server did to files and data.
columbug check PATH...    Check test files for mistakes. Starts no server and calls no model.
columbug init -- CMD...   Start your server, list its tools, and write starter tests.
columbug demo             Run a small buggy server and show what columbug finds.
"""

EXIT_CODES = """exit codes:
  0  every test that ran passed (skipped tests don't count against it)
  1  at least one test failed
  2  a test hit an error and nothing failed
  3  bad usage or a bad test file, or nothing ran
"""


class _Parser(argparse.ArgumentParser):
    def error(self, message):  # argparse's own errors are usage errors: exit 3
        raise UsageError(message)


def _repeat(s: str) -> int:
    try:
        n = int(s)
    except ValueError:
        raise UsageError("--repeat must be 1 or more.") from None
    if n < 1:
        raise UsageError("--repeat must be 1 or more.")
    return n


def _money(s: str) -> float:
    try:
        x = float(s)
    except ValueError:
        raise UsageError("--max-usd must be a number of dollars, for example --max-usd 1.00") from None
    if math.isnan(x) or math.isinf(x) or x < 0:
        raise UsageError("--max-usd must be a number of dollars, 0 or more, for example --max-usd 1.00")
    return x


def parser() -> argparse.ArgumentParser:
    p = _Parser(prog="columbug", description="See what your MCP server actually did to files and data, under real models "
                                             "and misbehaving hosts.", epilog=EXIT_CODES,
                formatter_class=argparse.RawDescriptionHelpFormatter)
    p.add_argument("--version", action="version", version=f"columbug {__version__}")
    sub = p.add_subparsers(dest="cmd", required=True, parser_class=_Parser)
    r = sub.add_parser("run", help="Run test files. Checks what your MCP server did to files and data.", epilog=EXIT_CODES,
                       formatter_class=argparse.RawDescriptionHelpFormatter)
    r.add_argument("paths", nargs="+", metavar="PATH", help="a test file, or a folder searched for *.columbug.yaml")
    r.add_argument("--driver", choices=("scripted", "model"), default="scripted",
                   help="scripted (the default) sends the script; model lets a real model drive the tools")
    r.add_argument("--repeat", type=_repeat, help="run every test N times (overrides repeat:)")
    r.add_argument("--faults", metavar="all|none|LIST",
                   help="simulated host faults to run next to baseline (overrides faults:); a comma-separated list")
    r.add_argument("--junit", metavar="OUT.xml", help="write a JUnit report for CI")
    r.add_argument("--json", metavar="OUT.json", help="write the full results as JSON")
    r.add_argument("--timeline", metavar="DIR", help="write one JSONL timeline per run into DIR")
    r.add_argument("--max-usd", type=_money, metavar="X", help="spending cap in dollars; required with --driver model")
    r.add_argument("--quiet", action="store_true", help="print only FAIL and ERROR blocks, the notes count and the totals")
    c = sub.add_parser("check", help="Check test files for mistakes. Starts no server and calls no model.")
    c.add_argument("paths", nargs="+", metavar="PATH")
    i = sub.add_parser("init", help="Start your server, list its tools, and write starter tests.")
    i.add_argument("--out", default="columbug-tests", metavar="DIR")
    i.add_argument("command", nargs=argparse.REMAINDER, metavar="-- CMD ARGS")
    sub.add_parser("demo", help="Run a small buggy server and show what columbug finds.")
    return p


def parse_faults(s: str | None) -> list[str] | None:
    if s is None:
        return None
    s = s.strip()
    if s == "all":
        return list(FAULTS)
    if s == "none":
        return []
    out = []
    for f in [x.strip() for x in s.split(",") if x.strip()]:
        if f not in FAULTS:
            raise UsageError(f'unknown fault "{f}".{did_you_mean(f, FAULTS)} Faults: {", ".join(FAULTS)}.')
        out.append(f)
    return out


def load_all(paths: list[str]):
    files = discover(paths)
    if not files:
        raise UsageError(f"no tests found in {', '.join(paths)}. Test files end in .columbug.yaml.")
    from columbug.config import find_todos, todo_error

    todos: list[str] = []
    for f in files:
        todos += find_todos(f)
    if todos:
        raise todo_error(todos)
    specs = [load(f) for f in files]
    names: dict[str, Path] = {}
    for s in specs:
        if s.name in names:
            raise UsageError(f'two tests are named "{s.name}": {names[s.name]} and {s.path}. Names must be unique in a run.')
        names[s.name] = s.path
    return specs


def cmd_check(args) -> int:
    specs = load_all(args.paths)
    print(f"{len(specs)} test file{'s' if len(specs) != 1 else ''} OK")
    return EXIT_OK


def cmd_run(args) -> int:
    from columbug import report
    from columbug.engine import run_test

    faults = parse_faults(args.faults)
    if args.driver == "model" and args.max_usd is None:
        raise UsageError("set --max-usd: model runs need a spending cap, for example --max-usd 1.00")
    specs = load_all(args.paths)
    model_factory = None
    cost = None
    if args.driver == "model":
        from columbug.model import CostTracker, driver_factory

        cost = CostTracker(args.max_usd)
        model_factory = driver_factory(cost)
    timeline_dir = Path(args.timeline) if args.timeline else None

    def on_run(res):
        if timeline_dir is not None:
            spec = next(s for s in specs if s.name == res.test)
            report.write_timeline(timeline_dir, spec.slug, res)

    results = []
    for spec in specs:
        results.append(run_test(spec, args.driver, faults, args.repeat, model_factory, on_run))

    st = report.Style(report.use_color(sys.stdout))
    spend = cost.spent if cost is not None else None
    ran = [tr for tr in results if tr.ran]
    if not ran:
        reasons = []
        for tr in results:
            for why in ([tr.skipped] if tr.skipped else [v.skip_reason for v in tr.variants]):
                if why and why not in reasons:
                    reasons.append(why)
        n = len(results)
        raise UsageError(f"nothing ran: {n} test{'s were' if n != 1 else ' was'} skipped.\n" + "".join(f"  {r}\n" for r in reasons)
                         + "Run tests with a prompt using --driver model, or add a script.")
    sys.stdout.write(report.text_report(results, args.driver, args.quiet, spend, st, args.max_usd))
    from columbug.model import pricing_table, pricing_used

    if args.json:
        report.write_file(args.json, report.json_report(results, args.driver, spend,
                                                        pricing_used(specs) if args.driver == "model" else pricing_table()))
    if args.junit:
        report.write_file(args.junit, report.junit_report(results))
    return report.exit_code(results)


def cmd_init(args, argv: list[str]) -> int:
    from columbug.init_cmd import run_init

    if "--" not in argv:
        if args.command:
            raise UsageError("put `--` before your server command, for example: columbug init -- node dist/index.js")
        raise UsageError("give the command that starts your server after --, for example: columbug init -- node dist/index.js")
    cmd = argv[argv.index("--") + 1:]
    if not cmd:
        raise UsageError("give the command that starts your server after --, for example: columbug init -- node dist/index.js")
    return run_init(cmd, Path(args.out))


def cmd_demo(args) -> int:
    from columbug.demo import run_demo

    return run_demo()


def main(argv: list[str] | None = None) -> int:
    argv = sys.argv[1:] if argv is None else argv
    if not argv:
        sys.stderr.write(HELP + "Run columbug <command> --help for details.\n")
        return EXIT_USAGE
    try:
        args = parser().parse_args(argv)
        if args.cmd == "init":
            return cmd_init(args, argv)
        return {"run": cmd_run, "check": cmd_check, "demo": cmd_demo}[args.cmd](args)
    except UsageError as e:
        from columbug.textsafe import escape

        sys.stderr.write("".join(f"{escape(line)}\n" for line in f"columbug: {e}".split("\n")))
        return EXIT_USAGE
    except KeyboardInterrupt:
        sys.stderr.write("columbug: interrupted\n")
        return 130


if __name__ == "__main__":
    sys.exit(main())
