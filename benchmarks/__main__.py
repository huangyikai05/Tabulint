"""Command-line entry point for the Tabulint large-workbook benchmark.

Run the CI-sized smoke profile:

    python -m benchmarks --profile smoke

Run a larger profile locally and keep the result document:

    python -m benchmarks --profile large --repeat 3 --output build/benchmarks/large.json
"""

from __future__ import annotations

import argparse
import json
import sys
import tempfile
from collections.abc import Sequence
from pathlib import Path
from typing import Any

from benchmarks.runner import REPO_ROOT, RunOptions, run_benchmark
from benchmarks.workbooks import PROFILES

DEFAULT_OUTPUT_DIR = REPO_ROOT / "build" / "benchmarks"


def _build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(
        prog="python -m benchmarks",
        description=(
            "Generate deterministic synthetic workbooks, measure the Tabulint review "
            "path, and write machine-readable results."
        ),
    )
    parser.add_argument(
        "--profile",
        choices=sorted(PROFILES),
        default="smoke",
        help="Fixed generation parameters to use (default: smoke).",
    )
    parser.add_argument(
        "--case",
        action="append",
        default=[],
        dest="cases",
        metavar="NAME",
        help="Run only this case. Repeat the flag to select several.",
    )
    parser.add_argument(
        "--repeat",
        type=int,
        default=1,
        help="Number of measured review runs per case (default: 1).",
    )
    parser.add_argument(
        "--measure-memory",
        action="store_true",
        help="Add one tracemalloc pass per case to record peak Python allocations.",
    )
    parser.add_argument(
        "--max-seconds",
        type=float,
        default=None,
        help="Stop starting new cases after this many seconds and record a bounded stop.",
    )
    parser.add_argument(
        "--output",
        type=Path,
        default=None,
        help="Result file to write (default: build/benchmarks/<profile>.json).",
    )
    parser.add_argument(
        "--keep-workbooks",
        type=Path,
        default=None,
        metavar="DIR",
        help=(
            "Write generated workbooks to DIR instead of a temporary directory. "
            "Generated workbooks must never be committed."
        ),
    )
    return parser


def _summary_lines(document: dict[str, Any]) -> list[str]:
    lines = [
        f"profile: {document['profile']}",
        f"tabulint: {document['environment']['tabulint_version']}",
        f"python: {document['environment']['python_version']} "
        f"on {document['environment']['system']} {document['environment']['machine']}",
        "",
        f"{'case':<20} {'status':<22} {'review min (s)':>14}  bounded stop",
    ]
    for case in document["cases"]:
        timing = case.get("review_timing")
        measured = f"{timing['min_seconds']:.3f}" if timing else "-"
        reasons = ", ".join(case.get("bounded_stop", {}).get("reasons", [])) or "-"
        lines.append(f"{case['name']:<20} {case['status']:<22} {measured:>14}  {reasons}")
    lines.append("")
    lines.append(f"total seconds: {document['total_seconds']:.3f}")
    lines.append(
        "Timings describe this machine and this run only. They are not a throughput claim."
    )
    return lines


def run(arguments: argparse.Namespace) -> int:
    options = RunOptions(
        profile=arguments.profile,
        case_names=tuple(arguments.cases),
        repeat=arguments.repeat,
        measure_memory=arguments.measure_memory,
        max_seconds=arguments.max_seconds,
    )
    output = arguments.output or DEFAULT_OUTPUT_DIR / f"{arguments.profile}.json"
    workbook_dir: Path | None = arguments.keep_workbooks

    if workbook_dir is not None:
        workbook_dir.mkdir(parents=True, exist_ok=True)
        document = run_benchmark(options, workbook_dir)
    else:
        with tempfile.TemporaryDirectory(prefix="tabulint-benchmark-") as temporary:
            document = run_benchmark(options, Path(temporary))

    output.parent.mkdir(parents=True, exist_ok=True)
    output.write_text(
        json.dumps(document, indent=2, sort_keys=False) + "\n",
        encoding="utf-8",
        newline="\n",
    )
    print("\n".join(_summary_lines(document)))
    print(f"Benchmark results: {output}")
    return 0


def main(argv: Sequence[str] | None = None) -> int:
    arguments = _build_parser().parse_args(argv)
    try:
        return run(arguments)
    except ValueError as exc:
        print(f"Benchmark input error: {exc}", file=sys.stderr)
        return 2
    except OSError as exc:
        print(f"Benchmark could not write its output: {exc}", file=sys.stderr)
        return 2


if __name__ == "__main__":
    raise SystemExit(main())
