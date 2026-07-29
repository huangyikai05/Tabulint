"""Synthetic benchmark workbooks generated from fixed parameters.

Every cell value, formula, and style comes from arithmetic on the case
parameters. No random source is used, no clock value enters a cell, and no
generated workbook is committed to the repository.
"""

from __future__ import annotations

import hashlib
from collections.abc import Callable, Iterator
from dataclasses import dataclass
from datetime import datetime
from pathlib import Path
from zipfile import ZipFile

from openpyxl import Workbook
from openpyxl.styles import Font, PatternFill
from openpyxl.utils import get_column_letter

# Pinned so no clock value reaches the generated document properties. openpyxl
# stores core properties as naive values, so no timezone is attached.
FIXED_TIMESTAMP = datetime(2026, 1, 1, 0, 0, 0)

# openpyxl rewrites ``dcterms:modified`` from the local clock inside this part
# when it saves, so the structural digest cannot include it.
VOLATILE_MEMBERS = frozenset({"docProps/core.xml"})

HEADER_FONT = Font(bold=True)
BASE_FILL = PatternFill("solid", fgColor="D9EAF7")
CHANGED_FILL = PatternFill("solid", fgColor="FFF2CC")


@dataclass(frozen=True, slots=True)
class Profile:
    """Fixed generation parameters for one benchmark size."""

    name: str
    sheets: int
    rows: int
    columns: int
    chain_length: int
    changed_cells: int


PROFILES: dict[str, Profile] = {
    "smoke": Profile("smoke", sheets=2, rows=24, columns=6, chain_length=16, changed_cells=6),
    "medium": Profile("medium", sheets=4, rows=400, columns=12, chain_length=240, changed_cells=48),
    "large": Profile("large", sheets=6, rows=1500, columns=16, chain_length=1200, changed_cells=96),
}


@dataclass(frozen=True, slots=True)
class BenchmarkCase:
    """One before/after workbook pair and the parameters that produced it."""

    name: str
    description: str
    parameters: dict[str, int]
    build_before: Callable[[], Workbook]
    build_after: Callable[[], Workbook]


def _new_workbook() -> Workbook:
    workbook = Workbook()
    workbook.remove(workbook.active)
    workbook.properties.created = FIXED_TIMESTAMP
    workbook.properties.modified = FIXED_TIMESTAMP
    return workbook


def _value(sheet_index: int, row_index: int, column_index: int) -> int:
    """Return the fixed value for one grid position."""

    return sheet_index * 1_000_000 + row_index * 1_000 + column_index


def _header(columns: int) -> list[str]:
    return [f"Col{index + 1:02d}" for index in range(columns)]


def _changed_positions(
    sheets: int,
    rows: int,
    columns: int,
    count: int,
) -> Iterator[tuple[int, int, int]]:
    """Yield evenly spaced grid positions for the changed cells of a case."""

    total = sheets * rows * columns
    wanted = max(0, min(count, total))
    if wanted == 0:
        return
    step = max(1, total // wanted)
    for index in range(wanted):
        sheet_index, remainder = divmod(index * step % total, rows * columns)
        row_index, column_index = divmod(remainder, columns)
        yield sheet_index, row_index, column_index


def _changed_grid(profile: Profile, *, mutate: bool) -> set[tuple[int, int, int]]:
    """Return the grid positions a mutated workbook changes."""

    if not mutate:
        return set()
    return set(
        _changed_positions(profile.sheets, profile.rows, profile.columns, profile.changed_cells)
    )


def _dense_values(profile: Profile, *, mutate: bool) -> Workbook:
    changed = _changed_grid(profile, mutate=mutate)
    workbook = _new_workbook()
    for sheet_index in range(profile.sheets):
        sheet = workbook.create_sheet(f"Data{sheet_index + 1:02d}")
        sheet.append(_header(profile.columns))
        for cell in sheet[1]:
            cell.font = HEADER_FONT
        for row_index in range(profile.rows):
            sheet.append(
                [
                    _value(sheet_index, row_index, column_index)
                    + int((sheet_index, row_index, column_index) in changed)
                    for column_index in range(profile.columns)
                ]
            )
    return workbook


def _copied_formulas(profile: Profile, *, mutate: bool) -> Workbook:
    workbook = _new_workbook()
    inputs = workbook.create_sheet("Inputs")
    inputs.append(_header(profile.columns))
    for row_index in range(profile.rows):
        inputs.append([_value(0, row_index, index) for index in range(profile.columns)])

    calc = workbook.create_sheet("Calc")
    calc.append(["Row total", "Scaled"])
    last_column = get_column_letter(profile.columns)
    reduced_column = get_column_letter(max(1, profile.columns - 1))
    stride = _formula_stride(profile)
    for row_index in range(profile.rows):
        excel_row = row_index + 2
        remainder = row_index % stride if mutate else -1
        if remainder == 0:
            # A copied formula replaced by a fixed value.
            total: str | int = _value(0, row_index, 0)
        elif remainder == 1:
            # A copied formula whose summed range no longer covers every input.
            total = f"=SUM(Inputs!A{excel_row}:{reduced_column}{excel_row})"
        else:
            total = f"=SUM(Inputs!A{excel_row}:{last_column}{excel_row})"
        calc.append([total, f"=A{excel_row}*2"])
    return workbook


def _formula_stride(profile: Profile) -> int:
    """Return the fixed row stride between changed formulas."""

    return max(4, profile.rows // max(profile.changed_cells, 1))


def _cross_sheet(profile: Profile, *, mutate: bool) -> Workbook:
    workbook = _new_workbook()
    base = workbook.create_sheet("Base")
    base.append(_header(profile.columns))
    changed_rows = {
        row_index
        for _, row_index, _ in _changed_positions(1, profile.rows, 1, profile.changed_cells)
    }
    for row_index in range(profile.rows):
        offset = int(mutate and row_index in changed_rows)
        base.append(
            [_value(0, row_index, index) + offset for index in range(profile.columns)]
        )

    previous = base.title
    for level in range(1, max(2, profile.sheets)):
        sheet = workbook.create_sheet(f"Level{level:02d}")
        sheet.append(["Carried", "Delta"])
        for row_index in range(profile.rows):
            excel_row = row_index + 2
            carried = f"='{previous}'!A{excel_row}+'{previous}'!B{excel_row}"
            if mutate and row_index == 1:
                # One changed formula per level keeps the cross-sheet traversal work bounded.
                carried = f"='{previous}'!A{excel_row}*2"
            sheet.append([carried, f"=A{excel_row}-'{previous}'!A{excel_row}"])
        previous = sheet.title
    return workbook


def _style_changes(profile: Profile, *, mutate: bool) -> Workbook:
    changed = _changed_grid(profile, mutate=mutate)
    workbook = _new_workbook()
    for sheet_index in range(profile.sheets):
        sheet = workbook.create_sheet(f"Styled{sheet_index + 1:02d}")
        sheet.append(_header(profile.columns))
        for cell in sheet[1]:
            cell.font = HEADER_FONT
            cell.fill = BASE_FILL
        for row_index in range(profile.rows):
            for column_index in range(profile.columns):
                cell = sheet.cell(
                    row=row_index + 2,
                    column=column_index + 1,
                    value=_value(sheet_index, row_index, column_index),
                )
                if (sheet_index, row_index, column_index) in changed:
                    cell.number_format = "0.00%"
                    cell.fill = CHANGED_FILL
                else:
                    cell.number_format = "#,##0"
    return workbook


def _bounded_traversal(profile: Profile, *, mutate: bool) -> Workbook:
    workbook = _new_workbook()
    sheet = workbook.create_sheet("Chain")
    sheet["B1"] = _value(0, 0, 1)
    sheet["A1"] = "=B1*2" if mutate else "=B1*1"
    for step in range(2, profile.chain_length + 1):
        sheet[f"A{step}"] = f"=A{step - 1}+1"
    return workbook


def cases(profile: Profile) -> list[BenchmarkCase]:
    """Return every benchmark case for ``profile`` in a stable order."""

    grid = {
        "sheets": profile.sheets,
        "rows": profile.rows,
        "columns": profile.columns,
        "changed_cells": profile.changed_cells,
        "generated_cells": profile.sheets * (profile.rows + 1) * profile.columns,
    }
    formula_rows = profile.rows
    stride = _formula_stride(profile)
    levels = max(2, profile.sheets) - 1
    return [
        BenchmarkCase(
            name="dense_values",
            description="Dense numeric grids with scattered value changes.",
            parameters=dict(grid),
            build_before=lambda: _dense_values(profile, mutate=False),
            build_after=lambda: _dense_values(profile, mutate=True),
        ),
        BenchmarkCase(
            name="copied_formulas",
            description="Copied row formulas with fixed-value overwrites and reduced ranges.",
            parameters={
                "sheets": 2,
                "rows": profile.rows,
                "columns": profile.columns,
                "formula_cells": formula_rows * 2,
                "changed_formula_stride": stride,
                "generated_cells": (profile.rows + 1) * profile.columns
                + (formula_rows + 1) * 2,
            },
            build_before=lambda: _copied_formulas(profile, mutate=False),
            build_after=lambda: _copied_formulas(profile, mutate=True),
        ),
        BenchmarkCase(
            name="cross_sheet",
            description="Chained cross-sheet formulas over a shared numeric base sheet.",
            parameters={
                "sheets": levels + 1,
                "rows": profile.rows,
                "columns": profile.columns,
                "levels": levels,
                "formula_cells": levels * profile.rows * 2,
                "changed_cells": profile.changed_cells,
                "generated_cells": (profile.rows + 1) * profile.columns
                + levels * (profile.rows + 1) * 2,
            },
            build_before=lambda: _cross_sheet(profile, mutate=False),
            build_after=lambda: _cross_sheet(profile, mutate=True),
        ),
        BenchmarkCase(
            name="style_changes",
            description="Number-format and fill changes without any value change.",
            parameters=dict(grid),
            build_before=lambda: _style_changes(profile, mutate=False),
            build_after=lambda: _style_changes(profile, mutate=True),
        ),
        BenchmarkCase(
            name="bounded_traversal",
            description="A single formula chain deeper than the default dependency depth limit.",
            parameters={
                "sheets": 1,
                "chain_length": profile.chain_length,
                "formula_cells": profile.chain_length,
                "generated_cells": profile.chain_length + 1,
            },
            build_before=lambda: _bounded_traversal(profile, mutate=False),
            build_after=lambda: _bounded_traversal(profile, mutate=True),
        ),
    ]


def save(workbook: Workbook, path: Path) -> Path:
    """Write ``workbook`` to ``path`` and close it."""

    path.parent.mkdir(parents=True, exist_ok=True)
    workbook.save(path)
    workbook.close()
    return path


def content_digest(path: Path) -> str:
    """Return a digest over the archive member names and their contents.

    Raw ``.xlsx`` bytes are not reproducible. ZIP entry timestamps come from the
    local clock, and openpyxl stamps ``dcterms:modified`` into
    ``docProps/core.xml`` at save time. Both are save-time metadata rather than
    workbook structure, so the entry timestamps are ignored and the member listed
    in :data:`VOLATILE_MEMBERS` is excluded. Equality of this digest is the
    structural determinism signal the benchmark records.
    """

    digest = hashlib.sha256()
    with ZipFile(path) as archive:
        for name in sorted(archive.namelist()):
            if name in VOLATILE_MEMBERS:
                continue
            digest.update(name.encode("utf-8"))
            digest.update(b"\x00")
            digest.update(archive.read(name))
    return digest.hexdigest()
