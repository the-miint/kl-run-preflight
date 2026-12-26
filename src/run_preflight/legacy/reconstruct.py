"""Reconstruct an omnibus CSV from the database using the view registry.

The legacy_samplesheet_view table maps each (format, section) to a SQL view
and a section_format.  This module queries those views and writes the
appropriate CSV output for each section format:

  - header_kv:    [SectionName] followed by key,value rows
  - values_only:  [SectionName] followed by one bare value per row
  - tabular:      [SectionName] followed by a header row + data rows
"""

from __future__ import annotations

import csv
import io
import warnings

from . import LegacyExtraColumnWarning
from ..constants import (
    CHECK_CONTAINS_KATHAROSEQ,
    CHECK_CONTAINS_REPLICATES,
    CHECK_STATES_BARCODES_ARE_RC,
    CHECK_HAS_EXTRACTED_SAMPLE_MASS,
    CHECK_HAS_EXTRACTED_SAMPLE_SURFACE_AREA,
    CHECK_HAS_EXTRACTED_SAMPLE_VOLUME,
    CHECK_HAS_SEQUENCED_GDNA_MASS,
    COL_LANE,
    COL_ORIG_NAME,
    COL_RUN_IDX,
    COL_SAMPLE_ID,
    COL_SAMPLE_NAME,
    DB_COL_PREPPED_SAMPLE_IDX,
    ERR_CATEGORY_MISSING_ORIG_NAME,
    FORMAT_HEADER_KV,
    FORMAT_TABULAR,
    FORMAT_VALUES_ONLY,
    LABEL_NO_INPUT_SAMPLE_NAME,
    SECTION_DATA,
)
from ..db import (
    get_format_file_shape,
    get_format_sections,
    get_optional_column_groups,
    get_run_legacy_format,
    introspect_view,
    raise_violations,
)
from .formatting import bcl_scrub_name, format_value


# ---------------------------------------------------------------------------
# CSV post-processing
# ---------------------------------------------------------------------------


def _pad_to_max_width(csv_text: str) -> str:
    """Pad every row in the CSV to have the same number of columns.

    Original omnibus files pad all rows to the width of the widest
    section, using trailing commas for empty cells.

    Args:
        csv_text: The raw CSV output string.

    Returns:
        str: The CSV string with every row padded to the maximum column
        count found in the file.
    """
    line_ends = "\n\r"
    lines = csv_text.splitlines(keepends=True)
    max_cols = 0
    for line in lines:
        # Count columns by counting commas in non-empty lines.
        stripped = line.rstrip(line_ends)
        if stripped:
            num_cols = stripped.count(",") + 1
            if num_cols > max_cols:
                max_cols = num_cols

    padded = []
    for line in lines:
        stripped = line.rstrip(line_ends)
        num_cols = stripped.count(",") + 1 if stripped else 1
        padding = "," * (max_cols - num_cols)
        padded.append(stripped + padding + "\n")

    return "".join(padded)


def _query_view(
    cur,
    view_name: str,
    col_names: list[str],
    has_run_idx: bool,
    run_idx: int,
    order_by: list[str] | None = None,
):
    """Query a view for the given run and return all matching rows.

    Args:
        cur: An open SQLite cursor.
        view_name: Name of the SQL view to query.
        col_names: Column names to select (should exclude run_idx).
        has_run_idx: Whether the view contains a run_idx column.
        run_idx: The processing_run.run_idx to filter on.
        order_by: Column names to sort by; each must be present in
            col_names. When omitted, row order is left to the engine.

    Returns:
        list[tuple]: All matching rows, each as a tuple of values in the
        same order as col_names.
    """
    select_cols = ", ".join(f'"{c}"' for c in col_names)

    # Build an optional ORDER BY so tabular output is deterministic
    order_clause = ""
    if order_by:
        order_cols = ", ".join(f'"{c}"' for c in order_by)
        order_clause = f" ORDER BY {order_cols}"

    if has_run_idx:
        cur.execute(
            f'SELECT {select_cols} FROM "{view_name}" WHERE run_idx = ?{order_clause}',
            (run_idx,),
        )
    else:
        # Fallback: return everything (shouldn't happen in practice).
        cur.execute(f'SELECT {select_cols} FROM "{view_name}"{order_clause}')

    returned_rows = cur.fetchall()
    return returned_rows


# ---------------------------------------------------------------------------
# Section writers (pure formatters — no DB access)
# ---------------------------------------------------------------------------


class _RawRowWriter:
    """A csv.writer-compatible row writer that joins fields with the delimiter
    verbatim — no quoting or escaping.

    A flat prep template (tab-delimited, no ``[Section]`` labels) is not CSV: its
    fields carry literal quotes and commas that a parser reads raw. csv's
    QUOTE_MINIMAL would re-quote any field containing a quote on write, so those
    sheets round-trip their rows through this writer instead. Fields never contain
    the delimiter or a newline (one row per line), so a raw join is exact.
    """

    def __init__(self, out, delimiter: str):
        self._out = out
        self._delimiter = delimiter

    def writerow(self, row) -> None:
        self._out.write(self._delimiter.join("" if v is None else str(v) for v in row))
        self._out.write("\n")


def _write_header_kv(writer, section_name, col_names, row):
    """Write a key-value section like [Header] or [Settings].

    Each column in the view becomes one key,value row in the CSV output.

    Args:
        writer: A csv.writer instance to write rows to.
        section_name: The section label (written as [SectionName]).
        col_names: Column names (excluding run_idx).
        row: A single data tuple matching col_names, or None.
    """
    if not row:
        return

    # Map column names to values from the single returned row.
    values = dict(zip(col_names, row))

    writer.writerow([f"[{section_name}]"])
    for col in col_names:
        raw = values.get(col)
        # Skip keys whose DB value is NULL (e.g. settings not present
        # for this instrument_type). Empty strings are kept.
        if raw is None:
            continue
        writer.writerow([col, format_value(raw, col)])
    writer.writerow([])


def _write_values_only(writer, section_name, row):
    """Write a values-only section like [Reads].

    Each value in the single row becomes one bare-value row in the CSV.

    Args:
        writer: A csv.writer instance to write rows to.
        section_name: The section label (written as [SectionName]).
        row: A single data tuple, or None.
    """
    writer.writerow([f"[{section_name}]"])
    if row:
        # Emit each column value as its own CSV row (e.g. "151\n151\n").
        for val in row:
            writer.writerow([format_value(val, "")])
    writer.writerow([])


def _write_tabular(writer, section_name, col_names, rows):
    """Write a tabular section like [Data] or [Bioinformatics].

    Emits a header row followed by one data row per result.
    Sample_ID columns are derived via bcl_scrub_name(Sample_Name).

    Args:
        writer: A csv.writer instance to write rows to.
        section_name: The section label, written as [SectionName]; None for a
            format that carries no label lines, whose section is then the
            whole file and needs no trailing separator either.
        col_names: Column names to emit as the header row.
        rows: List of data tuples matching col_names.
    """
    if section_name is not None:
        writer.writerow([f"[{section_name}]"])
    writer.writerow(col_names)

    # Pre-compute column indices for Sample_ID / Sample_Name so we can
    # derive Sample_ID from Sample_Name via bcl_scrub_name.
    sample_id_idx = (
        col_names.index(COL_SAMPLE_ID) if COL_SAMPLE_ID in col_names else None
    )
    sample_name_idx = (
        col_names.index(COL_SAMPLE_NAME) if COL_SAMPLE_NAME in col_names else None
    )

    for row in rows:
        formatted = []
        for i, (val, col) in enumerate(zip(row, col_names)):
            if i == sample_id_idx and sample_name_idx is not None:
                # Sample_ID is always the scrubbed version of Sample_Name.
                formatted.append(bcl_scrub_name(str(row[sample_name_idx])))
            else:
                formatted.append(format_value(val, col))
        writer.writerow(formatted)
    if section_name is not None:
        writer.writerow([])


# ---------------------------------------------------------------------------
# Optional column detection
# ---------------------------------------------------------------------------

# Per-capability views: each returns run_idx iff at least one sample has
# a non-null value in the corresponding absquant metric column.
_CAPABILITY_VIEWS: dict[str, str] = {
    CHECK_HAS_EXTRACTED_SAMPLE_MASS: "run_capability_absquant_mass",
    CHECK_HAS_EXTRACTED_SAMPLE_VOLUME: "run_capability_absquant_volume",
    CHECK_HAS_EXTRACTED_SAMPLE_SURFACE_AREA: "run_capability_absquant_surface_area",
}


def _capability_check(view: str):
    """Build a check_function lambda that probes a per-capability view."""
    sql = f'SELECT 1 FROM "{view}" WHERE run_idx = ? LIMIT 1'
    return lambda cur, run_idx: _db_has_rows(cur, sql, (run_idx,))


# Map check_function names → callables that inspect the DB for a given run.
# Each returns True if the optional column group should be included.
_CHECK_FUNCTIONS = {
    CHECK_CONTAINS_REPLICATES: lambda cur, run_idx: _db_has_rows(
        cur,
        "SELECT 1 FROM replicated_samples WHERE run_idx = ? LIMIT 1",
        (run_idx,),
    ),
    CHECK_CONTAINS_KATHAROSEQ: lambda cur, run_idx: _db_has_rows(
        cur,
        "SELECT 1 FROM katharoseq_sample LIMIT 1",
        (),
    ),
    CHECK_STATES_BARCODES_ARE_RC: lambda cur, run_idx: _db_has_rows(
        cur,
        "SELECT 1 FROM amplicon_run WHERE run_idx = ? AND barcodes_are_rc_stated",
        (run_idx,),
    ),
    CHECK_HAS_SEQUENCED_GDNA_MASS: lambda cur, run_idx: _db_has_rows(
        cur,
        "SELECT 1 FROM metagenomic_absquant_sample ma "
        "JOIN prepped_sample prs "
        "ON ma.prepped_sample_idx = prs.prepped_sample_idx "
        "JOIN compression_sample cs "
        "ON prs.compression_sample_idx = cs.compression_sample_idx "
        "WHERE cs.run_idx = ? "
        "AND ma.sequenced_sample_gdna_mass_ng IS NOT NULL LIMIT 1",
        (run_idx,),
    ),
    **{name: _capability_check(view) for name, view in _CAPABILITY_VIEWS.items()},
}


def _db_has_rows(cur, sql: str, params: tuple) -> bool:
    """Return True if the given SQL query produces at least one row.

    Args:
        cur: An open SQLite cursor.
        sql: The SQL query to execute.
        params: Bind parameters for the query.

    Returns:
        bool: True if the query returned at least one row, False otherwise.
    """
    cur.execute(sql, params)
    return cur.fetchone() is not None


def _get_active_columns(
    cur,
    legacy_format_idx: int,
    section_name: str,
    all_cols: list[str],
    run_idx: int,
) -> list[str]:
    """Return the subset of all_cols that should appear in the output.

    Starts with all columns, then removes any optional-group columns whose
    check function returns False for this run.

    Args:
        cur: An open SQLite cursor.
        legacy_format_idx: The legacy format to look up optional column
            groups for.
        section_name: The section whose optional groups to evaluate.
        all_cols: The full list of column names defined by the view.
        run_idx: The processing_run.run_idx used to evaluate check functions.

    Returns:
        list[str]: The filtered column list with inactive optional columns
        removed.
    """
    optional_groups = get_optional_column_groups(cur, legacy_format_idx, section_name)
    if not optional_groups:
        # No optional columns defined — use everything.
        return all_cols

    # Collect column names to exclude.
    exclude: set[str] = set()
    for _group_name, col_names_csv, check_fn_name in optional_groups:
        checker = _CHECK_FUNCTIONS.get(check_fn_name)
        if checker is None or not checker(cur, run_idx):
            # Check function missing or returned False — exclude these columns.
            exclude.update(c.strip() for c in col_names_csv.split(","))

    return [c for c in all_cols if c not in exclude]


# ---------------------------------------------------------------------------
# Extra column merging
# ---------------------------------------------------------------------------


def _require_orig_names(
    active_cols: list[str],
    rows: list[tuple],
    row_keys: list[int] | None,
) -> None:
    """Raise if *active_cols* include orig_name and any one is missing or blank.

    Each offending row is named by its prepped_sample_idx: *row_keys* when the
    view carries the reserved key, else the row's Sample_ID, which holds it.
    """
    if COL_ORIG_NAME not in active_cols:
        return

    # Pair each row with its prepped_sample_idx
    orig_name_pos = active_cols.index(COL_ORIG_NAME)
    if row_keys is None:
        sample_id_pos = active_cols.index(COL_SAMPLE_ID)
        row_keys = [row[sample_id_pos] for row in rows]

    # Report each prepped sample once, though a multi-lane sheet repeats it
    blank_keys = [
        key for key, row in zip(row_keys, rows) if row[orig_name_pos] in (None, "")
    ]
    offenders = [(key, LABEL_NO_INPUT_SAMPLE_NAME) for key in dict.fromkeys(blank_keys)]
    raise_violations(
        ERR_CATEGORY_MISSING_ORIG_NAME, offenders, DB_COL_PREPPED_SAMPLE_IDX
    )


def _merge_extra_columns(
    cur,
    run_idx: int,
    active_cols: list[str],
    rows: list[tuple],
    row_keys: list[int] | None = None,
) -> tuple[list[str], list[tuple]]:
    """Append extra columns from legacy_extra_column to the Data section.

    Queries legacy_extra_column for all samples in the run, determines the
    distinct extra column names, appends them alphabetically after the
    known columns, and merges the extra values into each row.

    Args:
        cur: An open SQLite cursor.
        run_idx: The processing_run.run_idx to query extra columns for.
        active_cols: The current list of active column names.
        rows: The current list of data tuples matching active_cols.

    Returns:
        tuple[list[str], list[tuple]]: Updated (columns, rows) with extra
        columns appended.
    """
    # Pull every extra-column row for this run in one query; derive both the
    # sorted distinct column list and the (prs_idx, col_name) → value lookup.
    cur.execute(
        "SELECT lec.prepped_sample_idx, lec.column_name, lec.column_value "
        "FROM legacy_extra_column lec "
        "JOIN prepped_sample prs "
        "ON lec.prepped_sample_idx = prs.prepped_sample_idx "
        "JOIN compression_sample cs ON prs.compression_sample_idx = cs.compression_sample_idx "
        "WHERE cs.run_idx = ?",
        (run_idx,),
    )
    extra_rows = cur.fetchall()
    extra_col_names = sorted({col_name for _, col_name, _ in extra_rows})
    if not extra_col_names:
        return active_cols, rows

    # Warn so callers can see which carried-through columns are being
    # re-emitted from legacy_extra_column rather than from typed views
    warnings.warn(
        f"[Data] emitting {len(extra_col_names)} carried extra "
        f"column(s) from legacy_extra_column: {extra_col_names}.",
        LegacyExtraColumnWarning,
        stacklevel=2,
    )

    extra_values: dict[tuple[int, str], str | None] = {
        (prs_idx, col_name): col_value for prs_idx, col_name, col_value in extra_rows
    }

    # Each row's identity comes from the reserved key when the view carries
    # one; otherwise Sample_ID holds the prepped_sample_idx.
    if row_keys is None:
        sample_id_idx = active_cols.index(COL_SAMPLE_ID)
        row_keys = [row[sample_id_idx] for row in rows]

    # Append extra column values to each row
    merged_rows = []
    for row, prs_idx in zip(rows, row_keys):
        extra_vals = tuple(
            extra_values.get((prs_idx, col), "") for col in extra_col_names
        )
        merged_rows.append(row + extra_vals)

    return active_cols + extra_col_names, merged_rows


# ---------------------------------------------------------------------------
# Top-level reconstruction
# ---------------------------------------------------------------------------


def reconstruct_omnibus(conn, run_idx: int) -> str:
    """Rebuild the full omnibus CSV for a processing run.

    Args:
        conn: An open SQLite connection with a fully populated database.
        run_idx: The processing_run.run_idx to reconstruct the CSV for.

    Returns:
        str: The complete reconstructed omnibus CSV as a string.

    Raises:
        ValueError: If the run has no legacy format assigned, or if the Data
            section carries orig_name and any row's value is missing or blank.
    """
    cur = conn.cursor()

    # Resolve the legacy format for this run.
    fmt = get_run_legacy_format(cur, run_idx)
    if fmt is None:
        raise ValueError(f"Run {run_idx} has no legacy format assigned")
    legacy_format_idx = fmt[0]

    # Fetch the ordered list of sections for this format.
    section_views = get_format_sections(cur, legacy_format_idx)

    # A file with no [Section] labels has no way to delimit two sections, so
    # it writes its Data section alone.
    delimiter, has_section_labels = get_format_file_shape(cur, legacy_format_idx)
    if not has_section_labels:
        section_views = [s for s in section_views if s[0] == SECTION_DATA]

    # Write each section to the output buffer. Sectioned omnibus sheets are true
    # CSV (fields quoted/escaped as needed); a flat sheet (no [Section] labels) is
    # raw delimiter-joined text whose fields may carry literal quotes/commas, so
    # it round-trips through _RawRowWriter rather than csv's quoting.
    output = io.StringIO()
    writer = (
        csv.writer(output, delimiter=delimiter, lineterminator="\n")
        if has_section_labels
        else _RawRowWriter(output, delimiter)
    )
    for section_name, view_name, section_format in section_views:
        # Introspect the view once to get columns and run_idx presence
        all_cols, reserved = introspect_view(cur, view_name)
        has_run_idx = COL_RUN_IDX in reserved
        # A view with no printable key of its own carries the reserved
        # prepped_sample_idx so rows can be ordered and matched to their extras.
        key_col = (
            DB_COL_PREPPED_SAMPLE_IDX if DB_COL_PREPPED_SAMPLE_IDX in reserved else None
        )

        if section_format == FORMAT_TABULAR:
            # Filter out inactive optional columns before querying
            active_cols = _get_active_columns(
                cur, legacy_format_idx, section_name, all_cols, run_idx
            )

            # Emit rows lane-major, then by insertion order (Sample_ID
            # carries prepped_sample_idx here), matching the metapool
            # writer's layout; empty for sections lacking these columns
            # The reserved key orders deterministically when present; failing
            # that, lane-major then insertion order via Sample_ID.
            if key_col is not None:
                query_cols = [key_col] + active_cols
                order_by = [key_col]
            else:
                query_cols = active_cols
                order_by = [c for c in (COL_LANE, COL_SAMPLE_ID) if c in active_cols]
            rows = _query_view(
                cur, view_name, query_cols, has_run_idx, run_idx, order_by
            )

            # Split the reserved key back off; it is never written.
            row_keys = None
            if key_col is not None:
                row_keys = [row[0] for row in rows]
                rows = [row[1:] for row in rows]

            # Merge extra columns for the Data section
            if section_name == SECTION_DATA:
                _require_orig_names(active_cols, rows, row_keys)
                active_cols, rows = _merge_extra_columns(
                    cur, run_idx, active_cols, rows, row_keys
                )

            _write_tabular(
                writer,
                section_name if has_section_labels else None,
                active_cols,
                rows,
            )
        else:
            # Single-row sections (header_kv, values_only)
            rows = _query_view(cur, view_name, all_cols, has_run_idx, run_idx)
            row = rows[0] if rows else None

            if section_format == FORMAT_VALUES_ONLY:
                _write_values_only(writer, section_name, row)
            elif section_format == FORMAT_HEADER_KV:
                _write_header_kv(writer, section_name, all_cols, row)
            else:
                raise ValueError(f"Unknown section_format {section_format!r}")

    # Padding to a common width squares up a file whose sections differ in
    # column count; a single-section file has nothing to square up against.
    if not has_section_labels:
        return output.getvalue()
    return _pad_to_max_width(output.getvalue())
