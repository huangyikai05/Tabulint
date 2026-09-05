"""Functional smoke coverage for the deterministic large-workbook benchmark.

These tests assert that the benchmark runs, records the documented result
fields, and reports bounded stops. They deliberately assert no timing threshold:
wall-clock numbers differ between machines and must never become a merge gate.
"""

from __future__ import annotations

import json
import subprocess
from importlib.metadata import version as package_version
from pathlib import Path

import pytest

from benchmarks import runner
from benchmarks.__main__ import main
from benchmarks.runner import SCHEMA_VERSION, RunOptions, run_benchmark
from benchmarks.workbooks import PROFILES, cases

CASE_NAMES = {case.name for case in cases(PROFILES["smoke"])}


def _run(directory: Path, **overrides: object) -> dict[str, object]:
    options = RunOptions(profile="smoke", **overrides)  # type: ignore[arg-type]
    return run_benchmark(options, directory)


def _git(repository: Path, *arguments: str) -> str:
    completed = subprocess.run(
        ["git", *arguments],
        cwd=repository,
        capture_output=True,
        check=False,
        text=True,
        timeout=10,
    )
    assert completed.returncode == 0, completed.stdout + completed.stderr
    return completed.stdout.strip()


def _commit_file(repository: Path, name: str) -> str:
    path = repository / name
    path.write_text("tracked\n", encoding="utf-8")
    _git(repository, "add", name)
    _git(repository, "commit", "-m", f"add {name}")
    return _git(repository, "rev-parse", "HEAD")


def test_smoke_profile_records_environment_limits_and_case_results(tmp_path: Path) -> None:
    document = _run(tmp_path)

    assert document["schema_version"] == SCHEMA_VERSION
    assert document["profile"] == "smoke"
    assert document["time_budget_exhausted"] is False

    environment = document["environment"]
    assert isinstance(environment, dict)
    assert set(environment) >= {
        "tabulint_version",
        "tabulint_revision",
        "tabulint_working_tree_modified",
        "openpyxl_version",
        "python_version",
        "python_implementation",
        "system",
        "machine",
        "cpu_count",
    }
    assert environment["openpyxl_version"] == package_version("openpyxl")

    limits = document["limits"]
    assert isinstance(limits, dict)
    assert limits["parser"]["max_cells"] > 0
    assert limits["dependency"]["max_dependency_depth"] > 0

    records = document["cases"]
    assert isinstance(records, list)
    assert [record["name"] for record in records] == [
        case.name for case in cases(PROFILES["smoke"])
    ]
    for record in records:
        assert record["status"] in {"completed", "bounded_stop"}
        assert record["parameters"]
        assert record["workbooks"]["before"]["size_bytes"] > 0
        assert record["workbooks"]["after"]["content_sha256"]
        assert record["report_bytes"]["json"] > 0
        assert record["findings"]["risk_level"] in {"LOW", "MEDIUM", "HIGH", "CRITICAL"}
        assert record["generation_seconds"] >= 0
        timing = record["review_timing"]
        assert len(timing["samples_seconds"]) == 1
        assert timing["min_seconds"] >= 0
        assert timing["median_seconds"] >= 0


def test_result_document_never_records_a_local_path_or_account_name(tmp_path: Path) -> None:
    document = _run(tmp_path, case_names=("dense_values",))

    serialized = json.dumps(document)
    assert str(tmp_path) not in serialized
    for record in document["cases"]:  # type: ignore[union-attr]
        assert set(record["workbooks"]["before"]) == {"name", "size_bytes", "content_sha256"}


def test_environment_ignores_parent_git_repository_revision(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    parent = tmp_path / "parent"
    checkout = parent / "Tabulint"
    checkout.mkdir(parents=True)
    _git(parent, "init", "-b", "main")
    _git(parent, "config", "user.name", "Tabulint tests")
    _git(parent, "config", "user.email", "tabulint@example.invalid")
    _commit_file(parent, "outside.txt")

    monkeypatch.setattr(runner, "REPO_ROOT", checkout)

    environment = runner.environment_metadata()
    assert environment["tabulint_revision"] is None
    assert environment["tabulint_working_tree_modified"] is None


def test_environment_records_git_revision_when_checkout_is_repository_root(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    checkout = tmp_path / "Tabulint"
    checkout.mkdir()
    _git(checkout, "init", "-b", "main")
    _git(checkout, "config", "user.name", "Tabulint tests")
    _git(checkout, "config", "user.email", "tabulint@example.invalid")
    revision = _commit_file(checkout, "inside.txt")

    monkeypatch.setattr(runner, "REPO_ROOT", checkout)

    environment = runner.environment_metadata()
    assert environment["tabulint_revision"] == revision
    assert environment["tabulint_working_tree_modified"] is False


def test_bounded_traversal_case_reports_the_depth_limit(tmp_path: Path) -> None:
    document = _run(tmp_path, case_names=("bounded_traversal",))

    record = document["cases"][0]  # type: ignore[index]
    bounded = record["bounded_stop"]
    assert record["status"] == "bounded_stop"
    assert bounded["stopped"] is True
    assert "traversal_depth_limit_reached" in bounded["reasons"]
    assert bounded["truncated_dependency_impacts"] >= 1


@pytest.mark.parametrize("case_name", sorted(CASE_NAMES))
def test_repeated_runs_generate_equivalent_workbooks_and_findings_for_each_case(
    tmp_path: Path,
    case_name: str,
) -> None:
    first = _run(tmp_path / "first", case_names=(case_name,))
    second = _run(tmp_path / "second", case_names=(case_name,))

    left = first["cases"][0]  # type: ignore[index]
    right = second["cases"][0]  # type: ignore[index]
    assert left["workbooks"]["before"]["content_sha256"] == (
        right["workbooks"]["before"]["content_sha256"]
    )
    assert left["workbooks"]["after"]["content_sha256"] == (
        right["workbooks"]["after"]["content_sha256"]
    )
    # ``report_bytes`` is intentionally not compared: the rendered JSON report
    # embeds the review timestamp and the absolute input paths, so its length
    # shifts with the directory a run used.
    assert left["findings"] == right["findings"]


def test_memory_measurement_is_opt_in(tmp_path: Path) -> None:
    without = _run(tmp_path / "without", case_names=("bounded_traversal",))
    with_memory = _run(
        tmp_path / "with", case_names=("bounded_traversal",), measure_memory=True
    )

    disabled = without["cases"][0]["memory"]  # type: ignore[index]
    enabled = with_memory["cases"][0]["memory"]  # type: ignore[index]
    assert disabled["measured"] is False
    assert disabled["python_allocation_peak_bytes"] is None
    assert enabled["measured"] is True
    assert enabled["python_allocation_peak_bytes"] > 0


def test_exhausted_time_budget_is_reported_rather_than_raised(tmp_path: Path) -> None:
    document = _run(tmp_path, max_seconds=0.0)

    assert document["time_budget_exhausted"] is True
    assert all(
        record["status"] == "skipped_time_budget"
        for record in document["cases"]  # type: ignore[union-attr]
    )


def test_unknown_profile_and_case_names_are_rejected(tmp_path: Path) -> None:
    with pytest.raises(ValueError, match="Unknown profile"):
        run_benchmark(RunOptions(profile="enormous"), tmp_path)
    with pytest.raises(ValueError, match="Unknown benchmark case"):
        run_benchmark(RunOptions(profile="smoke", case_names=("missing",)), tmp_path)
    with pytest.raises(ValueError, match="repeat must be at least 1"):
        run_benchmark(RunOptions(profile="smoke", repeat=0), tmp_path)


def test_command_line_writes_results_and_states_the_measurement_limit(
    tmp_path: Path,
    capsys: pytest.CaptureFixture[str],
) -> None:
    output = tmp_path / "results" / "smoke.json"

    exit_code = main(
        [
            "--profile",
            "smoke",
            "--case",
            "bounded_traversal",
            "--output",
            str(output),
        ]
    )

    assert exit_code == 0
    document = json.loads(output.read_text(encoding="utf-8"))
    assert document["schema_version"] == SCHEMA_VERSION
    assert [record["name"] for record in document["cases"]] == ["bounded_traversal"]
    printed = capsys.readouterr().out
    assert "not a throughput claim" in printed


def test_command_line_reports_an_input_error_without_writing_results(
    tmp_path: Path,
    capsys: pytest.CaptureFixture[str],
) -> None:
    output = tmp_path / "results.json"

    exit_code = main(["--profile", "smoke", "--case", "missing", "--output", str(output)])

    assert exit_code == 2
    assert not output.exists()
    assert "Unknown benchmark case" in capsys.readouterr().err


def test_keep_workbooks_writes_generated_files_outside_the_repository(tmp_path: Path) -> None:
    workbooks = tmp_path / "workbooks"
    output = tmp_path / "smoke.json"

    exit_code = main(
        [
            "--profile",
            "smoke",
            "--case",
            "bounded_traversal",
            "--output",
            str(output),
            "--keep-workbooks",
            str(workbooks),
        ]
    )

    assert exit_code == 0
    generated = sorted(path.name for path in workbooks.rglob("*.xlsx"))
    assert generated == ["after.xlsx", "before.xlsx"]


def test_every_documented_case_name_is_available() -> None:
    assert sorted(CASE_NAMES) == [
        "bounded_traversal",
        "copied_formulas",
        "cross_sheet",
        "dense_values",
        "style_changes",
    ]
