# Large-workbook benchmark

A local, reproducible way to watch how the deterministic review path behaves as synthetic
workbooks grow: how long a review takes, how large the JSON report becomes, and which parser or
dependency-graph bound is reached.

Every workbook is generated from fixed parameters at run time. Nothing binary is committed, no
random source is used, and no timing threshold is asserted anywhere.

## Run it

Run these commands from a source checkout after installing the development extras, as described
in [CONTRIBUTING.md](../CONTRIBUTING.md). The `benchmarks` package is for source-tree
development and is not included in the installed wheel, so `python -m benchmarks` is not a
wheel-installed command.

~~~bash
# CI-sized functional smoke, a fraction of a second per case
python -m benchmarks --profile smoke

# Default local run
python -m benchmarks --profile medium

# Opt-in larger run
python -m benchmarks --profile large --repeat 3
~~~

Results are written to `build/benchmarks/<profile>.json` unless `--output` says otherwise.
`build/` is already ignored by Git.

| Flag | Meaning |
| --- | --- |
| `--profile {smoke,medium,large}` | Fixed generation parameters. Default `smoke`. |
| `--case NAME` | Run one case. Repeat the flag to select several. |
| `--repeat N` | Measured review runs per case. Every sample is recorded. Default `1`. |
| `--measure-memory` | Add one `tracemalloc` pass per case. Off by default. |
| `--max-seconds S` | Stop starting new cases after `S` seconds and record a bounded stop. |
| `--output PATH` | Result file to write. |
| `--keep-workbooks DIR` | Keep the generated workbooks instead of using a temporary directory. |

Generated workbooks go to a temporary directory that is removed when the run ends. Use
`--keep-workbooks` to inspect them, and keep the directory outside the repository. A generated
benchmark workbook must never be committed.

## Cases

| Case | What it exercises |
| --- | --- |
| `dense_values` | Dense numeric grids with scattered value changes. |
| `copied_formulas` | Copied row formulas with fixed-value overwrites and reduced summed ranges. |
| `cross_sheet` | Chained cross-sheet formulas over a shared numeric base sheet. |
| `style_changes` | Number-format and fill changes with no value change. |
| `bounded_traversal` | A formula chain deeper than the default dependency-depth limit. |

Profile parameters live in `PROFILES` in `benchmarks/workbooks.py`. Changing a profile changes
the generated workbooks, so results from different profiles are not comparable.

## Result document

The result file is JSON with `schema_version` at the top. Its blocks are:

- `profile` and `profile_parameters`: the fixed generation parameters used.
- `environment`: Tabulint version, checked-out revision, whether that working tree was modified,
  openpyxl version, Python version and implementation, operating system, machine, processor
  string, and CPU count.
  No user name, host name, or file path is recorded. A run with
  `tabulint_working_tree_modified` set to `true` cannot be reproduced from the recorded revision
  alone.
- `limits`: the parser bounds (`max_file_size`, `max_uncompressed_size`, `max_archive_entries`,
  `max_cells`, `max_merged_cells`) and dependency bounds (`max_dependency_depth`,
  `max_dependency_nodes`) that the measured runs used.
- `determinism`: how `content_sha256` is computed and which archive member is excluded from it.
- `cases[]`: for each case, its `parameters`, `generation_seconds`, workbook `size_bytes` and
  `content_sha256`, `review_timing` (every sample plus minimum and median), `memory`,
  `report_bytes`, `findings`, `bounded_stop`, and `status`.
- `total_seconds` and `time_budget_exhausted`.

A case `status` is `completed`, `bounded_stop`, or `skipped_time_budget`. A case that a parser
bound stopped carries `bounded_stop` and the parser message but no timing or findings, and a case
that the time budget skipped carries only its name, description, parameters, and status.

## What these numbers do not say

- They describe one machine and one run. They are not a throughput promise and not a claim about
  any other environment.
- Two runs are comparable only when their `environment` blocks match.
- `report_bytes.json` includes the review timestamp and the absolute input paths, so its value is
  approximate.
- `memory.python_allocation_peak_bytes` comes from `tracemalloc`. It counts Python allocations
  only and is not resident set size. It is `null` unless `--measure-memory` is passed.
- No speedup, regression, or comparison against another tool is claimed or measured here.

## Determinism

Two runs of the same profile generate workbooks with the same structure and produce the same
findings. `content_sha256` is the machine-readable signal: it is a SHA-256 over the sorted
archive member names and their contents.

Raw `.xlsx` bytes are deliberately not compared. ZIP entry timestamps come from the local clock,
and openpyxl rewrites `dcterms:modified` inside `docProps/core.xml` when it saves. Both are
save-time metadata rather than workbook structure, so entry timestamps are ignored and
`docProps/core.xml` is excluded from the digest. `tests/test_benchmarks.py` asserts that two runs
of the same case agree on both digests and on the findings.

## Bounded stops

A bound being reached is expected behavior and is recorded, never hidden. The runner reports:

- `traversal_depth_limit_reached` and `traversal_node_limit_reached` from the impact traversal;
- `graph_build_truncated` and `before_graph_build_truncated` from dependency-graph construction;
- `parser_limit` with the parser message when a workbook exceeds a parser bound;
- `skipped_time_budget` for a case that `--max-seconds` prevented from starting.

Two of these are reproducible properties of the generated workbooks rather than of any machine.
The `bounded_traversal` case reaches the dependency-depth limit at every profile, because its
chain is longer than the default `max_dependency_depth` of 10. At the `large` profile the
`copied_formulas` and `cross_sheet` cases also reach the graph node limit, because they contain
more formula and referenced cells than the default `max_dependency_nodes` of 10,000.

## Continuous integration

`tests/test_benchmarks.py` runs the `smoke` profile as part of the normal `pytest` suite. It
checks that the benchmark runs, that the documented result fields are present, that the bounded
stop is reported, and that repeated runs agree. It asserts no timing threshold, so it cannot fail
because a CI runner was slow. Larger profiles are never run in continuous integration.
