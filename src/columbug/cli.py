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


class _Parser(argparse.ArgumentParser):
    def error(self, message):  # argparse's own errors are usage errors: exit 3
        raise UsageError(message)


def _repeat(s: str) -> int:
    try:
        n = int(s)
    except ValueError:
        raise argparse.ArgumentTypeError("--repeat must be a whole number, 1 or more") from None
    if n < 1:
        raise argparse.ArgumentTypeError("--repeat must be a whole number, 1 or more")
    return n


def _money(s: str) -> float:
    try:
        x = float(s)
    except ValueError:
        raise argparse.ArgumentTypeError("--max-usd must be a number of dollars, e.g. 0.50") from None
    if math.isnan(x) or math.isinf(x) or x < 0:
        raise argparse.ArgumentTypeError("--max-usd must be a number of dollars, 0 or more")
    return x


def parser() -> argparse.ArgumentParser:
    p = _Parser(prog="columbug", description="See what your MCP server actually did to files and data, under real models "
                                             "and misbehaving hosts.")
    p.add_argument("--version", action="version", version=f"columbug {__version__}")
    sub = p.add_subparsers(dest="cmd", required=True, parser_class=_Parser)
    r = sub.add_parser("run", help="run test files")
    r.add_argument("paths", nargs="+", metavar="PATH")
    r.add_argument("--driver", choices=("scripted", "model"), default="scripted")
    r.add_argument("--repeat", type=_repeat)
    r.add_argument("--faults", metavar="all|none|LIST")
    r.add_argument("--junit", metavar="OUT.xml")
    r.add_argument("--json", metavar="OUT.json")
    r.add_argument("--timeline", metavar="DIR")
    r.add_argument("--max-usd", type=_money, metavar="X")
    r.add_argument("--quiet", action="store_true")
    c = sub.add_parser("check", help="validate test files; starts no server, calls no model")
    c.add_argument("paths", nargs="+", metavar="PATH")
    i = sub.add_parser("init", help="start the server, list tools, write starter tests")
    i.add_argument("--out", default="columbug-tests", metavar="DIR")
    i.add_argument("command", nargs=argparse.REMAINDER, metavar="-- CMD ARGS")
    sub.add_parser("demo", help="run the bundled buggy server and show a red result")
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
            raise UsageError(f"unknown fault '{f}'{did_you_mean(f, FAULTS)}. Faults: {', '.join(FAULTS)}, or all / none")
        out.append(f)
    return out


def load_all(paths: list[str]):
    files = discover(paths)
    if not files:
        raise UsageError(f"no tests found in {', '.join(paths)} (looking for *.columbug.yaml)")
    specs = [load(f) for f in files]
    names: dict[str, Path] = {}
    for s in specs:
        if s.name in names:
            raise UsageError(f"two tests are named '{s.name}': {names[s.name]} and {s.path}. Names must be unique")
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
        raise UsageError("set --max-usd for model runs (a spending cap in dollars, e.g. --max-usd 0.50)")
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
            if tr.skipped:
                reasons.append(f"  {tr.spec.name}: {tr.skipped}")
            else:
                for v in tr.variants:
                    reasons.append(f"  {tr.spec.name} / {v.name}: {v.skip_reason}")
        sys.stdout.write(report.text_report(results, args.driver, args.quiet, spend, st))
        raise UsageError(f"nothing ran: {len(results)} test{'s' if len(results) != 1 else ''} skipped\n" + "\n".join(reasons))
    sys.stdout.write(report.text_report(results, args.driver, args.quiet, spend, st))
    from columbug.model import pricing_table

    if args.json:
        report.write_file(args.json, report.json_report(results, args.driver, spend, pricing_table()))
    if args.junit:
        report.write_file(args.junit, report.junit_report(results))
    verdicts = {tr.verdict for tr in results}
    if "FAIL" in verdicts:
        return EXIT_FAIL
    if "ERROR" in verdicts:
        return EXIT_ERROR
    return EXIT_OK


def cmd_init(args) -> int:
    from columbug.init_cmd import run_init

    cmd = list(args.command)
    if cmd and cmd[0] == "--":
        cmd = cmd[1:]
    if not cmd:
        raise UsageError("give the command that starts your server after --, e.g. columbug init -- node dist/index.js")
    return run_init(cmd, Path(args.out))


def cmd_demo(args) -> int:
    from columbug.demo import run_demo

    return run_demo()


def main(argv: list[str] | None = None) -> int:
    argv = sys.argv[1:] if argv is None else argv
    try:
        args = parser().parse_args(argv)
        return {"run": cmd_run, "check": cmd_check, "init": cmd_init, "demo": cmd_demo}[args.cmd](args)
    except UsageError as e:
        sys.stderr.write(f"columbug: {e}\n")
        return EXIT_USAGE
    except KeyboardInterrupt:
        sys.stderr.write("columbug: interrupted\n")
        return 130


if __name__ == "__main__":
    sys.exit(main())
