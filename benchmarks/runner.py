"""Measure the canonical Tabulint review path over generated workbooks.

The runner records timing, workbook dimensions, configured limits, environment
metadata, and bounded-stop reasons. It never asserts a performance threshold and
never reports a comparison against another tool or another machine.
"""

from __future__ import annotations

import os
import platform
import statistics
import subprocess
import time
import tracemalloc
from collections.abc import Sequence
from dataclasses import dataclass
from datetime import UTC, datetime
from importlib.metadata import PackageNotFoundError
from importlib.metadata import version as package_version
from pathlib import Path
from typing import Any

from benchmarks.workbooks import (
    PROFILES,
    VOLATILE_MEMBERS,
    BenchmarkCase,
    Profile,
    cases,
    content_digest,
    save,
)
from tabulint import __version__
from tabulint.exceptions import TabulintError
from tabulint.models import ReviewResult, TabulintConfig
from tabulint.parser.workbook import WorkbookParser
from tabulint.reports.json_report import render_json
from tabulint.services.review_service import ReviewService

SCHEMA_VERSION = 1
REPO_ROOT = Path(__file__).resolve().parents[1]

_TRAVERSAL_FLAGS = (
    "graph_build_truncated",
    "before_graph_build_truncated",
    "traversal_depth_limit_reached",
    "traversal_node_limit_reached",
)

STATUS_COMPLETED = "completed"
STATUS_BOUNDED_STOP = "bounded_stop"
STATUS_SKIPPED_TIME_BUDGET = "skipped_time_budget"


@dataclass(frozen=True, slots=True)
class RunOptions:
    """Everything the runner needs, resolved from the command line."""

    profile: str
    case_names: tuple[str, ...] = ()
    repeat: int = 1
    measure_memory: bool = False
    max_seconds: float | None = None


def _git_output(arguments: Sequence[str]) -> str | None:
    """Return stripped Git output, or ``None`` when Git cannot answer."""

    try:
        completed = subprocess.run(
            ["git", "-C", str(REPO_ROOT), *arguments],
            capture_output=True,
            check=False,
            text=True,
            timeout=10,
        )
    except (OSError, subprocess.SubprocessError):
        return None
    if completed.returncode != 0:
        return None
    return completed.stdout.strip()


def _git_state() -> tuple[str | None, bool | None]:
    """Return the checked-out revision and whether its working tree is modified.

    A measurement taken on a modified working tree cannot be reproduced from the
    recorded revision, so the state is recorded rather than assumed clean.
    """

    top_level = _git_output(["rev-parse", "--show-toplevel"])
    if top_level is None:
        return None, None
    try:
        if Path(top_level).resolve(strict=False) != REPO_ROOT.resolve(strict=False):
            return None, None
    except OSError:
        return None, None

    revision = _git_output(["rev-parse", "HEAD"])
    if not revision:
        return None, None
    status = _git_output(["status", "--porcelain"])
    return revision, None if status is None else bool(status)


def _installed_version(distribution_name: str) -> str | None:
    try:
        return package_version(distribution_name)
    except PackageNotFoundError:
        return None


def environment_metadata() -> dict[str, Any]:
    """Return the run environment. No user name, host name, or path is recorded."""

    revision, modified = _git_state()
    return {
        "tabulint_version": __version__,
        "tabulint_revision": revision,
        "tabulint_working_tree_modified": modified,
        "openpyxl_version": _installed_version("openpyxl"),
        "python_version": platform.python_version(),
        "python_implementation": platform.python_implementation(),
        "system": platform.system(),
        "release": platform.release(),
        "machine": platform.machine(),
        "processor": platform.processor(),
        "cpu_count": os.cpu_count(),
    }


def configured_limits(parser: WorkbookParser, config: TabulintConfig) -> dict[str, Any]:
    """Return the parser and dependency bounds the measured runs used."""

    return {
        "parser": {
            "max_file_size": parser.max_file_size,
            "max_uncompressed_size": parser.max_uncompressed_size,
            "max_archive_entries": parser.max_archive_entries,
            "max_cells": parser.max_cells,
            "max_merged_cells": parser.max_merged_cells,
        },
        "dependency": {
            "max_dependency_depth": config.max_dependency_depth,
            "max_dependency_nodes": config.max_dependency_nodes,
        },
    }


def _bounded_stop(result: ReviewResult) -> dict[str, Any]:
    flags = {
        flag: any(bool(impact.evidence.get(flag)) for impact in result.dependency_impacts)
        for flag in _TRAVERSAL_FLAGS
    }
    truncated = sum(impact.truncated for impact in result.dependency_impacts)
    return {
        "stopped": truncated > 0,
        "reasons": sorted(name for name, reached in flags.items() if reached),
        "truncated_dependency_impacts": truncated,
        "dependency_impacts": len(result.dependency_impacts),
        "unsupported_formula_analysis": sum(
            not change.supported_analysis for change in result.formula_changes
        ),
        **flags,
    }


def _findings(result: ReviewResult) -> dict[str, Any]:
    summary = result.summary
    return {
        "risk_score": summary.risk_score,
        "risk_level": summary.risk_level.value,
        "changed_cells": summary.changed_cells,
        "changed_formulas": summary.changed_formulas,
        "formula_overwrites": summary.formula_overwrites,
        "structure_changes": len(result.structure_changes),
        "dependency_impacts": len(result.dependency_impacts),
        "rules_failed": summary.rules_failed,
        "rules_warnings": summary.rules_warnings,
    }


def _workbook_metadata(path: Path) -> dict[str, Any]:
    return {
        "name": path.name,
        "size_bytes": path.stat().st_size,
        "content_sha256": content_digest(path),
    }


def _timing(samples: Sequence[float]) -> dict[str, Any]:
    return {
        "samples_seconds": [round(sample, 6) for sample in samples],
        "min_seconds": round(min(samples), 6),
        "median_seconds": round(statistics.median(samples), 6),
    }


def _peak_allocation_bytes(service: ReviewService, before: Path, after: Path) -> int:
    tracemalloc.start()
    try:
        service.review(before, after)
        _, peak = tracemalloc.get_traced_memory()
    finally:
        tracemalloc.stop()
    return peak


def _measure_case(
    case: BenchmarkCase,
    options: RunOptions,
    directory: Path,
) -> dict[str, Any]:
    record: dict[str, Any] = {
        "name": case.name,
        "description": case.description,
        "parameters": dict(case.parameters),
    }
    case_directory = directory / case.name
    started = time.perf_counter()
    before = save(case.build_before(), case_directory / "before.xlsx")
    after = save(case.build_after(), case_directory / "after.xlsx")
    record["generation_seconds"] = round(time.perf_counter() - started, 6)
    record["workbooks"] = {
        "before": _workbook_metadata(before),
        "after": _workbook_metadata(after),
    }

    service = ReviewService()
    samples: list[float] = []
    try:
        start = time.perf_counter()
        result = service.review(before, after)
        samples.append(time.perf_counter() - start)
        for _ in range(options.repeat - 1):
            start = time.perf_counter()
            service.review(before, after)
            samples.append(time.perf_counter() - start)
        peak_bytes = (
            _peak_allocation_bytes(service, before, after) if options.measure_memory else None
        )
    except TabulintError as exc:
        record["status"] = STATUS_BOUNDED_STOP
        record["bounded_stop"] = {
            "stopped": True,
            "reasons": ["parser_limit"],
            "message": str(exc),
        }
        return record

    record["review_timing"] = _timing(samples)
    record["memory"] = {
        "measured": options.measure_memory,
        "python_allocation_peak_bytes": peak_bytes,
        "note": (
            "tracemalloc counts Python allocations only; it is not resident set size."
        ),
    }
    record["report_bytes"] = {
        "json": len(render_json(result).encode("utf-8")),
        "note": (
            "The rendered report embeds the review timestamp and the input paths, "
            "so this length is approximate."
        ),
    }
    record["findings"] = _findings(result)
    bounded = _bounded_stop(result)
    record["bounded_stop"] = bounded
    record["status"] = STATUS_BOUNDED_STOP if bounded["stopped"] else STATUS_COMPLETED
    return record


def _selected_cases(profile: Profile, case_names: Sequence[str]) -> list[BenchmarkCase]:
    available = cases(profile)
    if not case_names:
        return available
    by_name = {case.name: case for case in available}
    unknown = sorted(set(case_names) - set(by_name))
    if unknown:
        known = ", ".join(sorted(by_name))
        raise ValueError(f"Unknown benchmark case(s): {', '.join(unknown)}. Available: {known}")
    return [by_name[name] for name in case_names]


def run_benchmark(options: RunOptions, directory: Path) -> dict[str, Any]:
    """Run the selected cases and return the machine-readable result document."""

    if options.repeat < 1:
        raise ValueError("repeat must be at least 1")
    if options.profile not in PROFILES:
        known = ", ".join(sorted(PROFILES))
        raise ValueError(f"Unknown profile {options.profile!r}. Available: {known}")

    profile = PROFILES[options.profile]
    selected = _selected_cases(profile, options.case_names)
    parser = WorkbookParser()
    config = ReviewService.load_config(None)

    started = time.perf_counter()
    records: list[dict[str, Any]] = []
    budget_exhausted = False
    for case in selected:
        elapsed = time.perf_counter() - started
        if options.max_seconds is not None and elapsed >= options.max_seconds:
            budget_exhausted = True
            records.append(
                {
                    "name": case.name,
                    "description": case.description,
                    "parameters": dict(case.parameters),
                    "status": STATUS_SKIPPED_TIME_BUDGET,
                }
            )
            continue
        records.append(_measure_case(case, options, directory))

    return {
        "schema_version": SCHEMA_VERSION,
        "profile": profile.name,
        "profile_parameters": {
            "sheets": profile.sheets,
            "rows": profile.rows,
            "columns": profile.columns,
            "chain_length": profile.chain_length,
            "changed_cells": profile.changed_cells,
        },
        "generated_at": datetime.now(UTC).isoformat(),
        "options": {
            "repeat": options.repeat,
            "measure_memory": options.measure_memory,
            "max_seconds": options.max_seconds,
        },
        "environment": environment_metadata(),
        "limits": configured_limits(parser, config),
        "determinism": {
            "content_sha256": (
                "sha256 over the sorted archive member names and their contents"
            ),
            "excluded_members": sorted(VOLATILE_MEMBERS),
            "note": (
                "Raw file bytes are not reproducible: ZIP entry timestamps and "
                "dcterms:modified are written from the local clock at save time."
            ),
        },
        "total_seconds": round(time.perf_counter() - started, 6),
        "time_budget_exhausted": budget_exhausted,
        "cases": records,
        "interpretation": [
            "Timings describe one machine and one run; they are not a throughput promise.",
            "Compare runs only when the environment block matches.",
            "A bounded stop is expected behavior, not a failure.",
        ],
    }
