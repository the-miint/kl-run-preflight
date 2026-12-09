"""Tests for db.get_illumina_sample_info."""

from __future__ import annotations

import os
import re
import sqlite3
import tempfile
import unittest

from pathlib import Path

from typing import get_args

import pytest

from run_preflight.constants import (
    EMP_515F_PRIMER,
    ERR_CATEGORY_INVARIANT,
    ERR_CATEGORY_MISSING_IDENTIFIER,
    ERR_CATEGORY_MISSING_SAMPLE_NAME,
    ERR_CATEGORY_UNPLACED_INPUT_SAMPLE,
    IN_MEMORY_PATH,
    LABEL_NO_COMPRESSION_SAMPLE,
    LABEL_NO_EFFECTIVE_SAMPLE_NAME,
    LABEL_NONSTANDARD_WITH_PROJECT,
    LABEL_STANDARD_NO_PROJECT,
    PLATFORM_ILLUMINA,
    SECTION_DATA,
    PlatformSpecificSampleKind,
)
from run_preflight.db import (
    AmpliconSampleRow,
    IlluminaSampleRow,
    InputSampleIdentifiers,
    InputSampleIdentity,
    PacbioSampleRow,
    PlatformSampleInfo,
    PreflightDataFacts,
    ProjectIdentifiers,
    ProjectIdentity,
    _barcodes_are_rc_for_primer,
    _has_do_not_use_token,
    create_db,
    get_amplicon_sample_info,
    get_illumina_sample_info,
    get_illumina_sample_rows,
    get_input_sample_identities,
    get_input_sample_idx_by_locator,
    get_input_sample_project_info,
    get_pacbio_sample_info,
    get_preflight_data_facts,
    get_project_identities,
    get_projects_missing_external_id,
    get_run_projects,
    get_view_columns,
    lookup_project_by_key,
    require_compressed_input_samples,
    require_named_input_samples,
    sample_kind_names,
)
from run_preflight.legacy.api import load_legacy_csv
from run_preflight.validation import strip_text
from run_preflight.updates import (
    set_input_sample_do_not_use,
    set_input_sample_identifier,
    set_project_identifier,
    set_pacbio_sample_run_details,
    set_prepped_sample_do_not_use,
)

from . import _helpers
from ._helpers import open_db

DATA_DIR = Path(__file__).parent / "data" / "legacy"
DO_NOT_USE_CSV = (
    DATA_DIR / "good_standard_metagv101_contains_donotuse_unsupported_roundtrip.csv"
)


def _seed_run_skeleton(
    conn: sqlite3.Connection,
    *,
    primary_bioproject_accession: str | None = "PRJNA001",
) -> tuple[int, int, int]:
    """Insert one project + plate + run; return (project_idx, plate_idx, run_idx)."""
    skeleton = _helpers.seed_run_skeleton(
        conn, bioproject_accession=primary_bioproject_accession
    )
    conn.commit()
    return skeleton


def _seed_illumina(
    conn: sqlite3.Connection,
    plate_idx: int,
    project_idx: int | None,
    run_idx: int,
    *,
    sample_name: str,
    well: str,
    sample_type_name: str = "standard",
) -> tuple[int, int]:
    """Seed sample chain + illumina_sample; return (input_sample_idx, ils_idx)."""
    ins_idx, prs_idx = _helpers.seed_committed_sample_chain(
        conn,
        plate_idx,
        project_idx,
        run_idx,
        sample_name,
        well,
        sample_type_name=sample_type_name,
    )
    ils_idx = _helpers.seed_illumina_sample(
        conn,
        prs_idx,
        i7_index_id=f"i7_{sample_name}",
        i5_index_id=f"i5_{sample_name}",
    )
    conn.commit()
    return ins_idx, ils_idx


def _seed_pacbio(
    conn: sqlite3.Connection,
    plate_idx: int,
    project_idx: int | None,
    run_idx: int,
    *,
    sample_name: str,
    well: str,
    sample_type_name: str = "standard",
) -> tuple[int, int]:
    """Seed sample chain + pacbio_sample; return (input_sample_idx, ps_idx)."""
    ins_idx, prs_idx = _helpers.seed_committed_sample_chain(
        conn,
        plate_idx,
        project_idx,
        run_idx,
        sample_name,
        well,
        sample_type_name=sample_type_name,
    )
    ps_idx = _helpers.seed_pacbio_sample(conn, prs_idx, barcode_id=f"bc_{sample_name}")
    conn.commit()
    return ins_idx, ps_idx


def _expected_illumina_row(sample_name: str) -> IlluminaSampleRow:
    """Build the IlluminaSampleRow _seed_illumina produces for *sample_name*."""
    return IlluminaSampleRow(
        f"i7_{sample_name}", "AAAA", f"i5_{sample_name}", "CCCC", None
    )


def _expected_pacbio_row(sample_name: str) -> PacbioSampleRow:
    """Build the PacbioSampleRow _seed_pacbio produces for *sample_name*."""
    return PacbioSampleRow(f"bc_{sample_name}", None, None, None, None)


def _seed_amplicon(
    conn: sqlite3.Connection,
    plate_idx: int,
    project_idx: int | None,
    run_idx: int,
    *,
    sample_name: str,
    well: str,
    sample_type_name: str = "standard",
) -> tuple[int, int]:
    """Seed sample chain + amplicon_sample; return (input_sample_idx, prs_idx).

    amplicon_sample has no surrogate key, so its handle is prepped_sample_idx.
    """
    ins_idx, prs_idx = _helpers.seed_committed_sample_chain(
        conn,
        plate_idx,
        project_idx,
        run_idx,
        sample_name,
        well,
        sample_type_name=sample_type_name,
    )
    _helpers.seed_amplicon_run(conn, run_idx)
    _helpers.seed_amplicon_sample(conn, prs_idx, barcode=f"bc_{sample_name}")
    conn.commit()
    return ins_idx, prs_idx


def _expected_amplicon_row(sample_name: str) -> AmpliconSampleRow:
    """Build the AmpliconSampleRow _seed_amplicon produces for *sample_name*."""
    return AmpliconSampleRow(f"bc_{sample_name}", True)


@pytest.fixture(params=_helpers.SQLITE_TEXT_ENCODINGS)
def identity_check_db(request):
    """Yield a seeded current-schema DB, one SQLite text encoding per parameter.

    Yields the connection plus each identity table's seeded row key.
    """
    conn = _helpers.build_encoded_schema_db("schema.sql", request.param)

    # Seed one row in each identity table
    project_idx, plate_idx, run_idx = _helpers.seed_run_skeleton(conn)
    ins_idx, _ = _helpers.seed_committed_sample_chain(
        conn, plate_idx, project_idx, run_idx, "S1", "A1"
    )
    row_idxs = {"project": project_idx, "input_sample": ins_idx}
    yield conn, row_idxs
    conn.close()


def _identity_check_accepts(
    conn: sqlite3.Connection,
    row_idxs: dict[str, int],
    table: str,
    pk_col: str,
    column: str,
    value: str,
) -> bool:
    """Return whether setting *column* to *value* passes the table's CHECKs."""
    try:
        conn.execute(
            f"UPDATE {table} SET {column} = ? WHERE {pk_col} = ?",
            (value, row_idxs[table]),
        )
    except sqlite3.IntegrityError:
        return False
    return True


class TestIdentityValueCheck:
    """Identity columns hold only values strip_text would leave unchanged."""

    def test_identity_columns_reject_unclean_values(self, identity_check_db):
        conn, row_idxs = identity_check_db
        unclean = _helpers.UNCLEAN_IDENTITY_VALUES
        results = {}
        expected = {}
        for (table, pk_col), columns in _helpers.IDENTITY_COLUMNS.items():
            for column in columns:
                clean = (f"clean_{column}", *_helpers.CLEAN_IDENTITY_VALUES)
                results[f"{table}.{column}"] = {
                    value: _identity_check_accepts(
                        conn, row_idxs, table, pk_col, column, value
                    )
                    for value in (*unclean, *clean)
                }
                column_expected = {value: False for value in unclean}
                column_expected.update({value: True for value in clean})
                expected[f"{table}.{column}"] = column_expected
        assert results == expected

    def test_identity_check_agrees_with_strip_text(self, identity_check_db):
        # Every BMP character, at either end, is accepted exactly when
        # strip_text would leave the value unchanged
        conn, row_idxs = identity_check_db
        disagreements = []
        for code in range(0x10000):
            if 0xD800 <= code <= 0xDFFF:
                continue
            for value in ("X" + chr(code), chr(code) + "X"):
                accepted = _identity_check_accepts(
                    conn,
                    row_idxs,
                    "project",
                    "project_idx",
                    "study_export_entity_id",
                    value,
                )
                if accepted != (strip_text(value) == value):
                    disagreements.append(value)
        assert disagreements == []


class TestLookupProjectByKey(unittest.TestCase):
    def test_lookup_project_by_key_raise_key_err(self):
        # A key outside ProjectLookupKey is rejected before any SQL runs
        conn = create_db(IN_MEMORY_PATH)
        try:
            with self.assertRaisesRegex(
                ValueError, r"^Unsupported project lookup key 'contact_email'"
            ):
                lookup_project_by_key(
                    conn.cursor(),
                    "contact_email",  # type: ignore[arg-type]
                    "x",
                    "bioproject_accession",
                )
        finally:
            conn.close()


class TestCreateDb(unittest.TestCase):
    def setUp(self):
        self.tmpdir = tempfile.TemporaryDirectory()
        self.db_path = os.path.join(self.tmpdir.name, "test.db")

    def tearDown(self):
        self.tmpdir.cleanup()

    def test_create_db_existing_file_raise_err(self):
        # The schema DDL is unguarded, so an existing file must be refused
        # by name rather than colliding partway through the script
        conn = create_db(self.db_path)
        conn.close()
        before = Path(self.db_path).read_bytes()

        with self.assertRaisesRegex(FileExistsError, r"refusing to overwrite"):
            create_db(self.db_path)
        self.assertEqual(Path(self.db_path).read_bytes(), before)

    def test_create_db_dangling_symlink_raise_err(self):
        # The guard tests the path itself, not what it resolves to: a link
        # to a not-yet-existing file would otherwise be followed and a full
        # database created through it at a place the caller never named
        link_target = Path(self.tmpdir.name) / "not_yet_there.db"
        link_path = Path(self.tmpdir.name) / "link.db"
        link_path.symlink_to(link_target)

        with self.assertRaisesRegex(FileExistsError, r"refusing to overwrite"):
            create_db(str(link_path))
        self.assertFalse(link_target.exists())


class TestGetPreflightDataFacts(unittest.TestCase):
    def setUp(self):
        self.tmpdir = tempfile.TemporaryDirectory()

    def tearDown(self):
        self.tmpdir.cleanup()

    def _facts_for(self, label, project_accession, sample_identifiers):
        """Build a fresh DB with one project and one sample per (kind, value, flag).

        A None value leaves that sample with no identifier, and a True flag
        marks it do-not-use. Returns the facts.
        """
        db_path = os.path.join(self.tmpdir.name, f"{label}.db")
        conn = create_db(db_path)
        conn.close()

        # Seed the project, then each sample and its one identifier
        with open_db(db_path) as conn:
            proj, plate, run = _seed_run_skeleton(
                conn, primary_bioproject_accession=project_accession
            )
            for position, sample in enumerate(sample_identifiers, start=1):
                kind, value, do_not_use = sample
                name = f"S{position}"
                ins_idx, _ = _seed_illumina(
                    conn, plate, proj, run, sample_name=name, well=f"A{position}"
                )
                if value is not None:
                    set_input_sample_identifier(conn, kind, value, sample_name=name)
                if do_not_use:
                    set_input_sample_do_not_use(conn, input_sample_idx=ins_idx)
            facts = get_preflight_data_facts(conn)
        return facts

    def test_get_preflight_data_facts(self):
        # Cover each condition of has_external_ids
        cases = {
            "complete": ("PRJNA001", [("biosample_accession", "SAMN1", False)]),
            "tube_id_counts": (
                "PRJNA001",
                [("matrix_tube_id", "0363132553", False)],
            ),
            "one_sample_unidentified": (
                "PRJNA001",
                [
                    ("biosample_accession", "SAMN1", False),
                    ("biosample_accession", None, False),
                ],
            ),
            "project_unidentified": (None, [("biosample_accession", "SAMN1", False)]),
            "no_samples": ("PRJNA001", []),
            "only_do_not_use_samples": (
                "PRJNA001",
                [("biosample_accession", "SAMN1", True)],
            ),
            "unidentified_sample_is_do_not_use": (
                "PRJNA001",
                [
                    ("biosample_accession", "SAMN1", False),
                    ("biosample_accession", None, True),
                ],
            ),
        }
        actual = {
            label: self._facts_for(label, project_accession, sample_identifiers)
            for label, (project_accession, sample_identifiers) in cases.items()
        }
        expected = {
            "complete": PreflightDataFacts(True, False),
            "tube_id_counts": PreflightDataFacts(True, False),
            "one_sample_unidentified": PreflightDataFacts(False, False),
            "project_unidentified": PreflightDataFacts(False, False),
            "no_samples": PreflightDataFacts(False, False),
            "only_do_not_use_samples": PreflightDataFacts(False, False),
            "unidentified_sample_is_do_not_use": PreflightDataFacts(True, False),
        }
        self.assertEqual(actual, expected)


class TestGetIlluminaSampleInfo(unittest.TestCase):
    """End-to-end tests for get_illumina_sample_info."""

    def setUp(self):
        self.tmpdir = tempfile.TemporaryDirectory()
        self.db_path = os.path.join(self.tmpdir.name, "test.db")
        # Fresh DB per test; each test seeds its own projects/plates/samples.
        conn = create_db(self.db_path)
        conn.close()

    def tearDown(self):
        self.tmpdir.cleanup()

    def test_get_illumina_sample_info_non_control_single_project(self):
        # Non-control on a single-project plate: primary = own; secondary = []
        with open_db(self.db_path) as conn:
            proj, plate, run = _seed_run_skeleton(conn)
            _, ils_idx = _seed_illumina(
                conn, plate, proj, run, sample_name="S1", well="A1"
            )
            set_input_sample_identifier(
                conn, "biosample_accession", "SAMN001", sample_name="S1"
            )

        with open_db(self.db_path) as conn:
            result = get_illumina_sample_info(conn)

        self.assertEqual(
            result,
            [
                _helpers.expected_accession_only_info(
                    ils_idx,
                    "standard",
                    "SAMN001",
                    "PRJNA001",
                    [],
                    _expected_illumina_row("S1"),
                )
            ],
        )

    def test_get_illumina_sample_info_excludes_do_not_use_by_default(self):
        # Two non-controls; one flagged do-not-use is dropped by default
        # and returned only when include_do_not_use is True.
        with open_db(self.db_path) as conn:
            proj, plate, run = _seed_run_skeleton(conn)
            ins1, ils1 = _seed_illumina(
                conn, plate, proj, run, sample_name="S1", well="A1"
            )
            _, ils2 = _seed_illumina(
                conn, plate, proj, run, sample_name="S2", well="A2"
            )
            set_input_sample_identifier(
                conn, "biosample_accession", "SAMN001", sample_name="S1"
            )
            set_input_sample_identifier(
                conn, "biosample_accession", "SAMN002", sample_name="S2"
            )
            set_input_sample_do_not_use(conn, input_sample_idx=ins1)

        with open_db(self.db_path) as conn:
            default_result = get_illumina_sample_info(conn)
            full_result = get_illumina_sample_info(conn, include_do_not_use=True)

        self.assertEqual(
            default_result,
            [
                _helpers.expected_accession_only_info(
                    ils2,
                    "standard",
                    "SAMN002",
                    "PRJNA001",
                    [],
                    _expected_illumina_row("S2"),
                )
            ],
        )
        self.assertEqual(
            full_result,
            [
                _helpers.expected_accession_only_info(
                    ils1,
                    "standard",
                    "SAMN001",
                    "PRJNA001",
                    [],
                    _expected_illumina_row("S1"),
                ),
                _helpers.expected_accession_only_info(
                    ils2,
                    "standard",
                    "SAMN002",
                    "PRJNA001",
                    [],
                    _expected_illumina_row("S2"),
                ),
            ],
        )

    def test_get_illumina_sample_info_non_control_diff_project_from_plate_primary(self):
        # Non-control whose own project is not the plate primary: primary
        # bioproject accession = sample's own (not the plate primary's)
        with open_db(self.db_path) as conn:
            _, plate, run = _seed_run_skeleton(conn)
            other_proj = _helpers.seed_project(
                conn,
                project_name="proj2",
                external_project_id="2",
                bioproject_accession="PRJNA002",
            )
            _, ils_idx = _seed_illumina(
                conn, plate, other_proj, run, sample_name="S1", well="A1"
            )
            set_input_sample_identifier(
                conn, "biosample_accession", "SAMN001", sample_name="S1"
            )

        with open_db(self.db_path) as conn:
            result = get_illumina_sample_info(conn)

        self.assertEqual(
            result,
            [
                _helpers.expected_accession_only_info(
                    ils_idx,
                    "standard",
                    "SAMN001",
                    "PRJNA002",
                    [],
                    _expected_illumina_row("S1"),
                )
            ],
        )

    def test_get_illumina_sample_info_control_single_project(self):
        # Control on a single-project plate: primary = plate primary; secondary = []
        with open_db(self.db_path) as conn:
            _, plate, run = _seed_run_skeleton(conn)
            _, ils_idx = _seed_illumina(
                conn,
                plate,
                None,
                run,
                sample_name="blank1",
                well="A1",
                sample_type_name="extraction_blank",
            )
            set_input_sample_identifier(
                conn, "biosample_accession", "SAMN_BLK", sample_name="blank1"
            )

        with open_db(self.db_path) as conn:
            result = get_illumina_sample_info(conn)

        self.assertEqual(
            result,
            [
                _helpers.expected_accession_only_info(
                    ils_idx,
                    "extraction_blank",
                    "SAMN_BLK",
                    "PRJNA001",
                    [],
                    _expected_illumina_row("blank1"),
                )
            ],
        )

    def test_get_illumina_sample_info_control_multi_project(self):
        # Control on a multi-project plate: secondary lists every non-primary
        # plate project, ordered by project name. The two secondary projects
        # are seeded so that name order (proj2 then proj3) does NOT match
        # accession order (PRJNA111 then PRJNA999), proving the function
        # sorts by name, not accession.
        with open_db(self.db_path) as conn:
            _, plate, run = _seed_run_skeleton(conn)
            proj2 = _helpers.seed_project(
                conn,
                project_name="proj2",
                external_project_id="2",
                bioproject_accession="PRJNA999",
            )
            proj3 = _helpers.seed_project(
                conn,
                project_name="proj3",
                external_project_id="3",
                bioproject_accession="PRJNA111",
            )
            # Non-control samples from proj2 and proj3 land on the same plate
            # so input_plate_projects picks them up as secondaries
            _helpers.seed_input_sample(conn, plate, proj2, sample_name="S2")
            _helpers.seed_input_sample(conn, plate, proj3, sample_name="S3")
            _, ils_idx = _seed_illumina(
                conn,
                plate,
                None,
                run,
                sample_name="blank1",
                well="A1",
                sample_type_name="extraction_blank",
            )
            set_input_sample_identifier(
                conn, "biosample_accession", "SAMN_BLK", sample_name="blank1"
            )

        with open_db(self.db_path) as conn:
            result = get_illumina_sample_info(conn)

        self.assertEqual(
            result,
            [
                _helpers.expected_accession_only_info(
                    ils_idx,
                    "extraction_blank",
                    "SAMN_BLK",
                    "PRJNA001",
                    ["PRJNA999", "PRJNA111"],
                    _expected_illumina_row("blank1"),
                )
            ],
        )

    def test_get_illumina_sample_info_non_accession_identifiers(self):
        # Export entity IDs, or a matrix tube ID, identify an entity without
        # any accession; each case gets its own DB
        cases = {
            "export_ids": (
                None,
                [("study_export_entity_id", "QS1")],
                [("biosample_export_entity_id", "QB1")],
            ),
            "tube_id": ("PRJNA001", [], [("matrix_tube_id", "0363132553")]),
        }
        actual = {}
        sample_idxs = {}
        for label, (project_accession, project_ids, sample_ids) in cases.items():
            db_path = os.path.join(self.tmpdir.name, f"{label}.db")
            conn = create_db(db_path)
            conn.close()

            # Seed one sample, then apply this case's project and sample IDs
            with open_db(db_path) as conn:
                proj, plate, run = _seed_run_skeleton(
                    conn, primary_bioproject_accession=project_accession
                )
                _, sample_idxs[label] = _seed_illumina(
                    conn, plate, proj, run, sample_name="S1", well="A1"
                )
                for kind, value in project_ids:
                    set_project_identifier(conn, kind, value, project_name="proj1")
                for kind, value in sample_ids:
                    set_input_sample_identifier(conn, kind, value, sample_name="S1")
                actual[label] = get_illumina_sample_info(conn)

        expected = {
            "export_ids": [
                PlatformSampleInfo(
                    sample_idxs["export_ids"],
                    "standard",
                    InputSampleIdentifiers(None, None, "QB1", None),
                    ProjectIdentifiers(None, None, "QS1"),
                    (),
                    _expected_illumina_row("S1"),
                )
            ],
            "tube_id": [
                PlatformSampleInfo(
                    sample_idxs["tube_id"],
                    "standard",
                    InputSampleIdentifiers(None, None, None, "0363132553"),
                    ProjectIdentifiers("PRJNA001", None, None),
                    (),
                    _expected_illumina_row("S1"),
                )
            ],
        }
        self.assertEqual(actual, expected)

    def test_get_illumina_sample_info_control_secondary_project_export_id(self):
        # A secondary project with only an export entity ID is still identified
        with open_db(self.db_path) as conn:
            _, plate, run = _seed_run_skeleton(conn)
            proj2 = _helpers.seed_project(
                conn,
                project_name="proj2",
                external_project_id="2",
                bioproject_accession=None,
            )
            _helpers.seed_input_sample(conn, plate, proj2, sample_name="S2")
            _, ils_idx = _seed_illumina(
                conn,
                plate,
                None,
                run,
                sample_name="blank1",
                well="A1",
                sample_type_name="extraction_blank",
            )
            set_input_sample_identifier(
                conn, "biosample_accession", "SAMN_BLK", sample_name="blank1"
            )
            set_project_identifier(
                conn, "study_export_entity_id", "QS2", project_name="proj2"
            )

        with open_db(self.db_path) as conn:
            result = get_illumina_sample_info(conn)

        expected = [
            PlatformSampleInfo(
                ils_idx,
                "extraction_blank",
                InputSampleIdentifiers("SAMN_BLK", None, None, None),
                ProjectIdentifiers("PRJNA001", None, None),
                (ProjectIdentifiers(None, None, "QS2"),),
                _expected_illumina_row("blank1"),
            )
        ]
        self.assertEqual(result, expected)

    def test_get_illumina_sample_info_missing_biosample_identifier(self):
        # Setting no sample identifier leaves biosample NULL → raises
        with open_db(self.db_path) as conn:
            proj, plate, run = _seed_run_skeleton(conn)
            _, ils_idx = _seed_illumina(
                conn, plate, proj, run, sample_name="S1", well="A1"
            )

        with open_db(self.db_path) as conn:
            with self.assertRaises(ValueError) as ctx:
                get_illumina_sample_info(conn)

        self.assertEqual(
            str(ctx.exception),
            _helpers.expected_violation_message(
                ERR_CATEGORY_MISSING_IDENTIFIER,
                "illumina_sample_idx",
                [(ils_idx, "biosample")],
            ),
        )

    def test_get_illumina_sample_info_missing_multiple_biosample_identifiers(self):
        # Two rows with no biosample identifier both appear in the summary
        with open_db(self.db_path) as conn:
            proj, plate, run = _seed_run_skeleton(conn)
            _, ils1 = _seed_illumina(
                conn, plate, proj, run, sample_name="S1", well="A1"
            )
            _, ils2 = _seed_illumina(
                conn, plate, proj, run, sample_name="S2", well="A2"
            )

        with open_db(self.db_path) as conn:
            with self.assertRaises(ValueError) as ctx:
                get_illumina_sample_info(conn)

        self.assertEqual(
            str(ctx.exception),
            _helpers.expected_violation_message(
                ERR_CATEGORY_MISSING_IDENTIFIER,
                "illumina_sample_idx",
                [(ils1, "biosample"), (ils2, "biosample")],
            ),
        )

    def test_get_illumina_sample_info_missing_own_project_identifier(self):
        # Non-control whose own project has no identifier the reader counts
        with open_db(self.db_path) as conn:
            proj, plate, run = _seed_run_skeleton(
                conn, primary_bioproject_accession=None
            )
            _, ils_idx = _seed_illumina(
                conn, plate, proj, run, sample_name="S1", well="A1"
            )
            set_input_sample_identifier(
                conn, "biosample_accession", "SAMN001", sample_name="S1"
            )

        with open_db(self.db_path) as conn:
            with self.assertRaises(ValueError) as ctx:
                get_illumina_sample_info(conn)

        self.assertEqual(
            str(ctx.exception),
            _helpers.expected_violation_message(
                ERR_CATEGORY_MISSING_IDENTIFIER,
                "illumina_sample_idx",
                [(ils_idx, "primary_project")],
            ),
        )

    def test_get_illumina_sample_info_missing_primary_project_identifier_for_control(
        self,
    ):
        # Control inherits via plate primary; a primary project with no identifier errors
        with open_db(self.db_path) as conn:
            _, plate, run = _seed_run_skeleton(conn, primary_bioproject_accession=None)
            _, ils_idx = _seed_illumina(
                conn,
                plate,
                None,
                run,
                sample_name="blank1",
                well="A1",
                sample_type_name="extraction_blank",
            )
            set_input_sample_identifier(
                conn, "biosample_accession", "SAMN_BLK", sample_name="blank1"
            )

        with open_db(self.db_path) as conn:
            with self.assertRaises(ValueError) as ctx:
                get_illumina_sample_info(conn)

        self.assertEqual(
            str(ctx.exception),
            _helpers.expected_violation_message(
                ERR_CATEGORY_MISSING_IDENTIFIER,
                "illumina_sample_idx",
                [(ils_idx, "primary_project")],
            ),
        )

    def test_get_illumina_sample_info_missing_secondary_project_identifier_for_control(
        self,
    ):
        # Control on multi-project plate where one secondary project has no identifier
        with open_db(self.db_path) as conn:
            _, plate, run = _seed_run_skeleton(conn)
            proj2 = _helpers.seed_project(
                conn,
                project_name="proj2",
                external_project_id="2",
                bioproject_accession=None,
            )
            _helpers.seed_input_sample(conn, plate, proj2, sample_name="S2")
            _, ils_idx = _seed_illumina(
                conn,
                plate,
                None,
                run,
                sample_name="blank1",
                well="A1",
                sample_type_name="extraction_blank",
            )
            set_input_sample_identifier(
                conn, "biosample_accession", "SAMN_BLK", sample_name="blank1"
            )

        with open_db(self.db_path) as conn:
            with self.assertRaises(ValueError) as ctx:
                get_illumina_sample_info(conn)

        self.assertEqual(
            str(ctx.exception),
            _helpers.expected_violation_message(
                ERR_CATEGORY_MISSING_IDENTIFIER,
                "illumina_sample_idx",
                [(ils_idx, "secondary_projects")],
            ),
        )

    def test_get_illumina_sample_info_invariant_standard_null_project(self):
        # Standard sample_type with NULL project_idx violates the pairing
        with open_db(self.db_path) as conn:
            _, plate, run = _seed_run_skeleton(conn)
            _, ils_idx = _seed_illumina(
                conn,
                plate,
                None,
                run,
                sample_name="bad1",
                well="A1",
                sample_type_name="standard",
            )

        with open_db(self.db_path) as conn:
            with self.assertRaises(ValueError) as ctx:
                get_illumina_sample_info(conn)

        self.assertEqual(
            str(ctx.exception),
            _helpers.expected_violation_message(
                ERR_CATEGORY_INVARIANT,
                "illumina_sample_idx",
                [(ils_idx, LABEL_STANDARD_NO_PROJECT)],
            ),
        )

    def test_get_illumina_sample_info_invariant_control_with_project(self):
        # Control sample_type with non-NULL project_idx violates the pairing
        with open_db(self.db_path) as conn:
            proj, plate, run = _seed_run_skeleton(conn)
            _, ils_idx = _seed_illumina(
                conn,
                plate,
                proj,
                run,
                sample_name="bad1",
                well="A1",
                sample_type_name="extraction_blank",
            )

        with open_db(self.db_path) as conn:
            with self.assertRaises(ValueError) as ctx:
                get_illumina_sample_info(conn)

        self.assertEqual(
            str(ctx.exception),
            _helpers.expected_violation_message(
                ERR_CATEGORY_INVARIANT,
                "illumina_sample_idx",
                [(ils_idx, LABEL_NONSTANDARD_WITH_PROJECT)],
            ),
        )


class TestGetProjectsMissingExternalId(unittest.TestCase):
    """Tests for db.get_projects_missing_external_id."""

    def setUp(self):
        self.tmpdir = tempfile.TemporaryDirectory()
        self.db_path = os.path.join(self.tmpdir.name, "test.db")
        conn = create_db(self.db_path)
        conn.close()

    def tearDown(self):
        self.tmpdir.cleanup()

    def test_get_projects_missing_external_id_none_missing(self):
        # Every reachable project has external_project_id set
        with open_db(self.db_path) as conn:
            _, plate, run = _seed_run_skeleton(conn)
            _helpers.seed_sample_chain(conn, plate, 1, run, sample_name="S1")
            conn.commit()
            missing = get_projects_missing_external_id(conn, run)
        self.assertEqual(missing, [])

    def test_get_projects_missing_external_id_primary_missing(self):
        # Primary plate project lacks external_project_id (row is
        # valid only because bioproject_accession is non-null)
        with open_db(self.db_path) as conn:
            run_idx = _helpers.seed_run_with_project_lacking_qiita_id(conn)
            missing = get_projects_missing_external_id(conn, run_idx)
        self.assertEqual(missing, ["proj_no_qid"])

    def test_get_projects_missing_external_id_secondary_missing(self):
        # Plate primary is fine, but a per-sample project on the same
        # plate lacks external_project_id
        with open_db(self.db_path) as conn:
            _, plate, run = _seed_run_skeleton(conn)
            secondary_idx = _helpers.seed_project(
                conn,
                project_name="proj_secondary_no_qid",
                external_project_id=None,
                bioproject_accession="PRJNA999",
            )
            _helpers.seed_sample_chain(
                conn, plate, secondary_idx, run, sample_name="S1"
            )
            conn.commit()
            missing = get_projects_missing_external_id(conn, run)
        self.assertEqual(missing, ["proj_secondary_no_qid"])


class TestRequireNamedInputSamples(unittest.TestCase):
    """Tests for db.require_named_input_samples."""

    def setUp(self):
        self.tmpdir = tempfile.TemporaryDirectory()
        self.db_path = os.path.join(self.tmpdir.name, "test.db")
        conn = create_db(self.db_path)
        conn.close()

    def tearDown(self):
        self.tmpdir.cleanup()

    def test_require_named_input_samples(self):
        # A named sample and a replicate named only at the prep level both pass
        with open_db(self.db_path) as conn:
            proj1, plate, run = _seed_run_skeleton(conn)
            _helpers.seed_committed_sample_chain(conn, plate, proj1, run, "S1", "A1")
            _helpers.seed_committed_sample_chain(
                conn,
                plate,
                proj1,
                run,
                None,
                "A2",
                prs_name="R1.r1",
                biosample_accession="SAMN002",
            )
            result = require_named_input_samples(conn, include_do_not_use=True)

        self.assertIsNone(result)

    def test_require_named_input_samples_raise_nameless_err(self):
        # Every nameless sample is listed in one error; a blank replicate name
        # counts as nameless even though its input sample is named
        with open_db(self.db_path) as conn:
            proj1, plate, run = _seed_run_skeleton(conn)
            _helpers.seed_committed_sample_chain(conn, plate, proj1, run, "S1", "A1")
            ins2, _ = _helpers.seed_committed_sample_chain(
                conn, plate, proj1, run, None, "A2", biosample_accession="SAMN002"
            )
            ins3, _ = _helpers.seed_committed_sample_chain(
                conn, plate, proj1, run, None, "A3", biosample_accession="SAMN003"
            )
            ins4, _ = _helpers.seed_committed_sample_chain(
                conn, plate, proj1, run, "S4", "A4", prs_name=""
            )
            with self.assertRaises(ValueError) as ctx:
                require_named_input_samples(conn, include_do_not_use=False)

        expected = _helpers.expected_violation_message(
            ERR_CATEGORY_MISSING_SAMPLE_NAME,
            "input_sample_idx",
            [(idx, LABEL_NO_EFFECTIVE_SAMPLE_NAME) for idx in (ins2, ins3, ins4)],
        )
        self.assertEqual(str(ctx.exception), expected)

    def test_require_named_input_samples_do_not_use(self):
        # A flagged nameless sample is ignored unless flagged samples are included
        with open_db(self.db_path) as conn:
            proj1, plate, run = _seed_run_skeleton(conn)
            ins1, _ = _helpers.seed_committed_sample_chain(
                conn, plate, proj1, run, None, "A1", biosample_accession="SAMN001"
            )
            set_input_sample_do_not_use(conn, ins1)
            default_result = require_named_input_samples(conn, include_do_not_use=False)
            with self.assertRaises(ValueError) as ctx:
                require_named_input_samples(conn, include_do_not_use=True)

        actual = (default_result, str(ctx.exception))
        expected = (
            None,
            _helpers.expected_violation_message(
                ERR_CATEGORY_MISSING_SAMPLE_NAME,
                "input_sample_idx",
                [(ins1, LABEL_NO_EFFECTIVE_SAMPLE_NAME)],
            ),
        )
        self.assertEqual(actual, expected)


class TestRequireCompressedInputSamples(unittest.TestCase):
    """Tests for db.require_compressed_input_samples."""

    def setUp(self):
        self.conn = create_db(IN_MEMORY_PATH)
        self.project_idx, self.plate_idx, self.run_idx = _helpers.seed_run_skeleton(
            self.conn
        )

    def tearDown(self):
        self.conn.close()

    def test_require_compressed_input_samples(self):
        # Every input sample on the compression plate passes
        _helpers.seed_sample_chain(
            self.conn, self.plate_idx, self.project_idx, self.run_idx, well="A1"
        )
        result = require_compressed_input_samples(self.conn)
        self.assertIsNone(result)

    def test_require_compressed_input_samples_raise_uncompressed_err(self):
        # Every input sample with no compression_sample row is listed in one error
        _helpers.seed_sample_chain(
            self.conn, self.plate_idx, self.project_idx, self.run_idx, well="A1"
        )
        unplaced = [
            _helpers.seed_input_sample(
                self.conn, self.plate_idx, self.project_idx, sample_name=name
            )
            for name in ("S2", "S3")
        ]
        with self.assertRaises(ValueError) as ctx:
            require_compressed_input_samples(self.conn)

        expected = _helpers.expected_violation_message(
            ERR_CATEGORY_UNPLACED_INPUT_SAMPLE,
            "input_sample_idx",
            [(idx, LABEL_NO_COMPRESSION_SAMPLE) for idx in unplaced],
        )
        self.assertEqual(str(ctx.exception), expected)


class TestGetInputSampleProjectInfo(unittest.TestCase):
    """Tests for db.get_input_sample_project_info."""

    def setUp(self):
        self.tmpdir = tempfile.TemporaryDirectory()
        self.db_path = os.path.join(self.tmpdir.name, "test.db")
        conn = create_db(self.db_path)
        conn.close()

    def tearDown(self):
        self.tmpdir.cleanup()

    def test_get_input_sample_project_info(self):
        # One plate (primary proj1) carrying: a standard sample on its own
        # project, a standard sample on a secondary project, a control
        # (NULL project, inherits the plate primary's QiitaID), and a
        # replicated sample (two prepped rows) that must collapse to one row.
        with open_db(self.db_path) as conn:
            proj1, plate, run = _seed_run_skeleton(conn)
            proj2 = _helpers.seed_project(
                conn,
                project_name="proj2",
                external_project_id="2",
                bioproject_accession="PRJNA002",
            )
            _helpers.seed_sample_chain(
                conn, plate, proj1, run, sample_name="S1", well="A1"
            )
            _helpers.seed_sample_chain(
                conn, plate, proj2, run, sample_name="S2", well="A2"
            )
            _helpers.seed_sample_chain(
                conn,
                plate,
                None,
                run,
                sample_name="blank1",
                sample_type_name="extraction_blank",
                well="A3",
            )
            _, rep_cs, _ = _helpers.seed_sample_chain(
                conn, plate, proj1, run, sample_name="R1", well="A4"
            )
            # Second prepped row makes R1 a replicate; it must not duplicate R1
            _helpers.seed_prepped_sample(conn, rep_cs, well="A5", sample_name="R1.A5")
            conn.commit()

        with open_db(self.db_path) as conn:
            result = get_input_sample_project_info(conn)

        self.assertEqual(
            result,
            [
                ("R1", "1", False),
                ("S1", "1", False),
                ("S2", "2", False),
                ("blank1", "1", True),
            ],
        )


class TestGetRunProjects(unittest.TestCase):
    """Tests for db.get_run_projects."""

    def setUp(self):
        self.tmpdir = tempfile.TemporaryDirectory()
        self.db_path = os.path.join(self.tmpdir.name, "test.db")
        conn = create_db(self.db_path)
        conn.close()

    def tearDown(self):
        self.tmpdir.cleanup()

    def test_get_run_projects(self):
        # Primary (proj1) plus a per-sample secondary (proj2) on the plate
        with open_db(self.db_path) as conn:
            proj1, plate, run = _seed_run_skeleton(conn)
            proj2 = _helpers.seed_project(
                conn,
                project_name="proj2",
                external_project_id="2",
                bioproject_accession="PRJNA002",
            )
            _helpers.seed_sample_chain(conn, plate, proj1, run, sample_name="S1")
            _helpers.seed_sample_chain(
                conn, plate, proj2, run, sample_name="S2", well="A2"
            )
            conn.commit()
            result = get_run_projects(conn, run)

        self.assertEqual(result, [("proj1", "1"), ("proj2", "2")])

    def test_get_run_projects_null_external_id(self):
        # A reachable project with no QiitaID surfaces with None
        with open_db(self.db_path) as conn:
            project_idx = _helpers.seed_project(
                conn,
                project_name="proj_no_qid",
                external_project_id=None,
                bioproject_accession="PRJNA001",
            )
            plate_idx = _helpers.seed_plate(conn, project_idx)
            run_idx = _helpers.seed_processing_run(conn)
            _helpers.seed_sample_chain(
                conn, plate_idx, project_idx, run_idx, sample_name="S1"
            )
            conn.commit()
            result = get_run_projects(conn, run_idx)

        self.assertEqual(result, [("proj_no_qid", None)])


class TestGetProjectIdentities(unittest.TestCase):
    """Tests for db.get_project_identities."""

    def setUp(self):
        self.tmpdir = tempfile.TemporaryDirectory()
        self.db_path = os.path.join(self.tmpdir.name, "test.db")
        conn = create_db(self.db_path)
        conn.close()

    def tearDown(self):
        self.tmpdir.cleanup()

    def test_get_project_identities(self):
        # Primary project only
        with open_db(self.db_path) as conn:
            proj1, plate, run = _seed_run_skeleton(conn)
            _helpers.seed_committed_sample_chain(conn, plate, proj1, run, "S1", "A1")
            result = get_project_identities(conn)

        expected = {
            proj1: ProjectIdentity(
                proj1, "proj1", ProjectIdentifiers("PRJNA001", None, None)
            )
        }
        self.assertEqual(result, expected)

    def test_get_project_identities_primary_and_secondary(self):
        # A per-sample project on the plate is in scope; a project reached by
        # no sample in the run is not
        with open_db(self.db_path) as conn:
            proj1, plate, run = _seed_run_skeleton(conn)
            proj2 = _helpers.seed_project(
                conn, project_name="proj2", external_project_id="2"
            )
            _helpers.seed_project(
                conn,
                project_name="proj3",
                external_project_id="3",
                bioproject_accession="PRJNA003",
            )
            _helpers.seed_committed_sample_chain(conn, plate, proj1, run, "S1", "A1")
            _helpers.seed_committed_sample_chain(conn, plate, proj2, run, "S2", "A2")
            set_project_identifier(
                conn, "study_export_entity_id", "E2", project_name="proj2"
            )
            result = get_project_identities(conn)

        expected = {
            proj1: ProjectIdentity(
                proj1, "proj1", ProjectIdentifiers("PRJNA001", None, None)
            ),
            proj2: ProjectIdentity(
                proj2, "proj2", ProjectIdentifiers(None, None, "E2")
            ),
        }
        self.assertEqual(result, expected)

    def test_get_project_identities_no_identifier(self):
        # A project carrying only external_project_id has no identifier set
        with open_db(self.db_path) as conn:
            proj1, plate, run = _seed_run_skeleton(
                conn, primary_bioproject_accession=None
            )
            _helpers.seed_committed_sample_chain(conn, plate, proj1, run, "S1", "A1")
            result = get_project_identities(conn)

        expected = {
            proj1: ProjectIdentity(proj1, "proj1", ProjectIdentifiers(None, None, None))
        }
        self.assertEqual(result, expected)


def _locator(input_sample_idx: int, run: str = "exp1", plate: str = "plate1") -> str:
    """Build the locator the seeding helpers' defaults produce."""
    return f"input_sample_idx={input_sample_idx};run={run};plate={plate}"


class TestGetInputSampleIdentities(unittest.TestCase):
    """Tests for db.get_input_sample_identities."""

    def setUp(self):
        self.tmpdir = tempfile.TemporaryDirectory()
        self.db_path = os.path.join(self.tmpdir.name, "test.db")
        conn = create_db(self.db_path)
        conn.close()

    def tearDown(self):
        self.tmpdir.cleanup()

    def test_get_input_sample_identities(self):
        # A non-control on the primary project, one on a per-sample project
        # with no biosample identifier (not an error here), and a control
        # whose shared plate gives it a secondary project
        with open_db(self.db_path) as conn:
            proj1, plate, run = _seed_run_skeleton(conn)
            proj2 = _helpers.seed_project(
                conn, project_name="proj2", external_project_id="2"
            )
            ins1, _ = _helpers.seed_committed_sample_chain(
                conn, plate, proj1, run, "S1", "A1"
            )
            ins2, _ = _helpers.seed_committed_sample_chain(
                conn, plate, proj2, run, "S2", "A2"
            )
            ins3, _ = _helpers.seed_committed_sample_chain(
                conn,
                plate,
                None,
                run,
                "blank1",
                "A3",
                sample_type_name="extraction_blank",
            )
            set_input_sample_identifier(
                conn, "biosample_accession", "SAMN001", input_sample_idx=ins1
            )
            result = get_input_sample_identities(conn)

        no_ids = InputSampleIdentifiers(None, None, None, None)
        expected = [
            InputSampleIdentity(
                ins1,
                "S1",
                "standard",
                InputSampleIdentifiers("SAMN001", None, None, None),
                proj1,
                (),
                False,
                _locator(ins1),
            ),
            InputSampleIdentity(
                ins2, "S2", "standard", no_ids, proj2, (), False, _locator(ins2)
            ),
            InputSampleIdentity(
                ins3,
                "blank1",
                "extraction_blank",
                no_ids,
                proj1,
                (proj2,),
                False,
                _locator(ins3),
            ),
        ]
        self.assertEqual(result, expected)

    def test_get_input_sample_identities_collapses_replicates(self):
        # Two preps of one input sample yield a single identity
        with open_db(self.db_path) as conn:
            proj1, plate, run = _seed_run_skeleton(conn)
            ins1, cs1, _ = _helpers.seed_sample_chain(
                conn, plate, proj1, run, sample_name="S1", prs_name="S1.r1"
            )
            _helpers.seed_prepped_sample(conn, cs1, well="A2", sample_name="S1.r2")
            conn.commit()
            result = get_input_sample_identities(conn)

        no_ids = InputSampleIdentifiers(None, None, None, None)
        expected = [
            InputSampleIdentity(
                ins1, "S1", "standard", no_ids, proj1, (), False, _locator(ins1)
            )
        ]
        self.assertEqual(result, expected)

    def test_get_input_sample_identities_do_not_use(self):
        # S1 is excluded by its input-sample flag and S2 because its only prep
        # is flagged; S3 keeps one unflagged prep and S4 is unflagged
        with open_db(self.db_path) as conn:
            proj1, plate, run = _seed_run_skeleton(conn)
            ins1, _ = _helpers.seed_committed_sample_chain(
                conn, plate, proj1, run, "S1", "A1"
            )
            ins2, prs2 = _helpers.seed_committed_sample_chain(
                conn, plate, proj1, run, "S2", "A2"
            )
            ins3, cs3, prs3 = _helpers.seed_sample_chain(
                conn, plate, proj1, run, sample_name="S3", well="A3", prs_name="S3.r1"
            )
            _helpers.seed_prepped_sample(conn, cs3, well="A4", sample_name="S3.r2")
            ins4, _ = _helpers.seed_committed_sample_chain(
                conn, plate, proj1, run, "S4", "A5"
            )
            conn.commit()
            set_input_sample_do_not_use(conn, ins1)
            set_prepped_sample_do_not_use(conn, prs2)
            set_prepped_sample_do_not_use(conn, prs3)
            default_result = get_input_sample_identities(conn)
            full_result = get_input_sample_identities(conn, include_do_not_use=True)

        # Only S1 and S2 are effectively do-not-use; the default call omits them
        no_ids = InputSampleIdentifiers(None, None, None, None)
        full_expected = [
            InputSampleIdentity(
                idx, name, "standard", no_ids, proj1, (), flagged, _locator(idx)
            )
            for idx, name, flagged in [
                (ins1, "S1", True),
                (ins2, "S2", True),
                (ins3, "S3", False),
                (ins4, "S4", False),
            ]
        ]
        default_expected = full_expected[2:]
        self.assertEqual(
            (default_result, full_result), (default_expected, full_expected)
        )

    def test_get_input_sample_identities_invariant_violation(self):
        # A standard sample with no project of its own violates the pairing
        with open_db(self.db_path) as conn:
            _, plate, run = _seed_run_skeleton(conn)
            ins1, _ = _helpers.seed_committed_sample_chain(
                conn, plate, None, run, "bad1", "A1"
            )
            with self.assertRaises(ValueError) as ctx:
                get_input_sample_identities(conn)

        self.assertEqual(
            str(ctx.exception),
            _helpers.expected_violation_message(
                ERR_CATEGORY_INVARIANT,
                "input_sample_idx",
                [(ins1, LABEL_STANDARD_NO_PROJECT)],
            ),
        )


class TestGetInputSampleIdxByLocator(unittest.TestCase):
    """Tests for db.get_input_sample_idx_by_locator."""

    def setUp(self):
        self.tmpdir = tempfile.TemporaryDirectory()
        self.db_path = os.path.join(self.tmpdir.name, "test.db")
        conn = create_db(self.db_path)
        proj1, plate, run = _seed_run_skeleton(conn)
        self.ins1, _ = _helpers.seed_committed_sample_chain(
            conn, plate, proj1, run, "S1", "A1"
        )
        self.ins2, _ = _helpers.seed_committed_sample_chain(
            conn, plate, proj1, run, "S2", "A2"
        )
        conn.close()

    def tearDown(self):
        self.tmpdir.cleanup()

    def test_get_input_sample_idx_by_locator(self):
        # Every locator the reader hands out resolves back to its sample
        with open_db(self.db_path) as conn:
            identities = get_input_sample_identities(conn)
            result = [
                get_input_sample_idx_by_locator(conn, i.locator) for i in identities
            ]

        self.assertEqual(result, [self.ins1, self.ins2])

    def test_get_input_sample_idx_by_locator_do_not_use(self):
        # A sample flagged do-not-use still resolves
        with open_db(self.db_path) as conn:
            set_input_sample_do_not_use(conn, self.ins1)
            result = get_input_sample_idx_by_locator(conn, _locator(self.ins1))

        self.assertEqual(result, self.ins1)

    def test_get_input_sample_idx_by_locator_unparseable(self):
        with open_db(self.db_path) as conn:
            with pytest.raises(
                ValueError, match="^Unparseable input_sample locator: 'garbage'$"
            ):
                get_input_sample_idx_by_locator(conn, "garbage")

    def test_get_input_sample_idx_by_locator_missing(self):
        locator = _locator(999)
        with open_db(self.db_path) as conn:
            with pytest.raises(
                ValueError,
                match=f"^No input_sample in this preflight matches locator {re.escape(repr(locator))}$",  # noqa: E501
            ):
                get_input_sample_idx_by_locator(conn, locator)

    def test_get_input_sample_idx_by_locator_mismatch(self):
        # The idx exists, but the run or plate name is not this preflight's
        expected = _locator(self.ins1)
        for locator in (
            _locator(self.ins1, run="other"),
            _locator(self.ins1, plate="other"),
        ):
            with self.subTest(locator=locator), open_db(self.db_path) as conn:
                with pytest.raises(
                    ValueError,
                    match=f"^Locator {re.escape(repr(locator))} does not match this preflight's {re.escape(repr(expected))}$",  # noqa: E501
                ):
                    get_input_sample_idx_by_locator(conn, locator)


class TestHasDoNotUseToken(unittest.TestCase):
    """Unit tests for db._has_do_not_use_token."""

    def test__has_do_not_use_token_mid_segment(self):
        self.assertTrue(_has_do_not_use_token("15902.donotuse.DBS0715.FE.E10"))

    def test__has_do_not_use_token_leading_and_trailing(self):
        self.assertTrue(_has_do_not_use_token("donotuse.sample"))
        self.assertTrue(_has_do_not_use_token("sample.donotuse"))

    def test__has_do_not_use_token_case_insensitive(self):
        self.assertTrue(_has_do_not_use_token("Foo.DoNotUse.Bar"))

    def test__has_do_not_use_token_substring_not_delimited(self):
        # Token must be a whole dot-delimited segment, not a substring
        self.assertFalse(_has_do_not_use_token("donotusenow.sample"))
        self.assertFalse(_has_do_not_use_token("x.predonotuse.y"))

    def test__has_do_not_use_token_absent(self):
        self.assertFalse(_has_do_not_use_token("15902.DBS0715.FE.E10"))

    def test__has_do_not_use_token_empty_or_none(self):
        self.assertFalse(_has_do_not_use_token(""))
        self.assertFalse(_has_do_not_use_token(None))


class TestDoNotUseIngest(unittest.TestCase):
    """End-to-end do-not-use detection from a legacy v101 replicate CSV.

    The fixture covers: an input-level flag (orig_name has the token), a
    prep-level flag on one replicate only, and a clean sample.
    """

    def setUp(self):
        self.conn = load_legacy_csv(str(DO_NOT_USE_CSV))

    def tearDown(self):
        self.conn.close()

    def test_populate_db_sets_input_sample_do_not_use(self):
        result = self.conn.execute(
            "SELECT sample_name, do_not_use FROM input_sample ORDER BY sample_name"
        ).fetchall()
        self.assertEqual(
            result,
            [("SX.donotuse.A", 1), ("SY.B", 0), ("SZ.C", 0)],
        )

    def test_populate_db_sets_prepped_sample_do_not_use(self):
        result = self.conn.execute(
            "SELECT COALESCE(prs.sample_name, ins.sample_name), prs.do_not_use "
            "FROM prepped_sample prs "
            "JOIN compression_sample cs "
            "  ON prs.compression_sample_idx = cs.compression_sample_idx "
            "JOIN input_sample ins ON cs.input_sample_idx = ins.input_sample_idx "
            "ORDER BY 1"
        ).fetchall()
        self.assertEqual(
            result,
            [
                ("SX.A.A1", None),
                ("SY.B.A5", None),
                ("SY.donotuse.B.A3", 1),
                ("SZ.C.A7", None),
            ],
        )

    def test_populate_db_effective_do_not_use_hard_floor(self):
        # SX.A.A1's prep flag is NULL (inherit) but its input flag is 1,
        # so the effective flag is 1 (the input flag is a hard floor).
        result = self.conn.execute(
            "SELECT sample_name, do_not_use FROM run_illumina_sample ORDER BY sample_name"
        ).fetchall()
        self.assertEqual(
            result,
            [
                ("SX.A.A1", 1),
                ("SY.B.A5", 0),
                ("SY.donotuse.B.A3", 1),
                ("SZ.C.A7", 0),
            ],
        )

    def test_get_illumina_sample_rows_excludes_do_not_use_by_default(self):
        names = [row[5] for row in get_illumina_sample_rows(self.conn)]
        self.assertEqual(names, ["SY.B.A5", "SZ.C.A7"])

    def test_get_illumina_sample_rows_includes_do_not_use_when_requested(self):
        names = [
            row[5]
            for row in get_illumina_sample_rows(self.conn, include_do_not_use=True)
        ]
        self.assertEqual(names, ["SX.A.A1", "SY.donotuse.B.A3", "SY.B.A5", "SZ.C.A7"])

    def test_get_input_sample_project_info_excludes_only_fully_flagged_samples(self):
        # SX is dropped (its sole prep is flagged); SY survives because one
        # of its two replicates is not flagged.
        result = get_input_sample_project_info(self.conn)
        self.assertEqual(
            result,
            [("SY.B", "12345", False), ("SZ.C", "12345", False)],
        )

    def test_get_input_sample_project_info_includes_do_not_use_when_requested(self):
        result = get_input_sample_project_info(self.conn, include_do_not_use=True)
        self.assertEqual(
            result,
            [
                ("SX.donotuse.A", "12345", False),
                ("SY.B", "12345", False),
                ("SZ.C", "12345", False),
            ],
        )


class TestGetPacbioSampleInfo(unittest.TestCase):
    """get_pacbio_sample_info wires the shared helper to pacbio_sample_idx."""

    def setUp(self):
        self.tmpdir = tempfile.TemporaryDirectory()
        self.db_path = os.path.join(self.tmpdir.name, "test.db")
        conn = create_db(self.db_path)
        conn.close()

    def tearDown(self):
        self.tmpdir.cleanup()

    def test_get_pacbio_sample_info_non_control_single_project(self):
        # Non-control on a single-project plate: primary = own; secondary = []
        with open_db(self.db_path) as conn:
            proj, plate, run = _seed_run_skeleton(conn)
            _, ps_idx = _seed_pacbio(
                conn, plate, proj, run, sample_name="S1", well="A1"
            )
            set_input_sample_identifier(
                conn, "biosample_accession", "SAMN001", sample_name="S1"
            )

        with open_db(self.db_path) as conn:
            result = get_pacbio_sample_info(conn)

        self.assertEqual(
            result,
            [
                _helpers.expected_accession_only_info(
                    ps_idx,
                    "standard",
                    "SAMN001",
                    "PRJNA001",
                    [],
                    _expected_pacbio_row("S1"),
                )
            ],
        )

    def test_get_pacbio_sample_info_control_multi_project(self):
        # Control on a multi-project plate: secondary lists every non-primary
        # plate project, ordered by project name.
        with open_db(self.db_path) as conn:
            _, plate, run = _seed_run_skeleton(conn)
            proj2 = _helpers.seed_project(
                conn,
                project_name="proj2",
                external_project_id="2",
                bioproject_accession="PRJNA999",
            )
            proj3 = _helpers.seed_project(
                conn,
                project_name="proj3",
                external_project_id="3",
                bioproject_accession="PRJNA111",
            )
            _helpers.seed_input_sample(conn, plate, proj2, sample_name="S2")
            _helpers.seed_input_sample(conn, plate, proj3, sample_name="S3")
            _, ps_idx = _seed_pacbio(
                conn,
                plate,
                None,
                run,
                sample_name="blank1",
                well="A1",
                sample_type_name="extraction_blank",
            )
            set_input_sample_identifier(
                conn, "biosample_accession", "SAMN_BLK", sample_name="blank1"
            )

        with open_db(self.db_path) as conn:
            result = get_pacbio_sample_info(conn)

        self.assertEqual(
            result,
            [
                _helpers.expected_accession_only_info(
                    ps_idx,
                    "extraction_blank",
                    "SAMN_BLK",
                    "PRJNA001",
                    ["PRJNA999", "PRJNA111"],
                    _expected_pacbio_row("blank1"),
                )
            ],
        )

    def test_get_pacbio_sample_info_excludes_do_not_use_by_default(self):
        # One flagged do-not-use is dropped by default, returned when requested.
        with open_db(self.db_path) as conn:
            proj, plate, run = _seed_run_skeleton(conn)
            ins1, ps1 = _seed_pacbio(
                conn, plate, proj, run, sample_name="S1", well="A1"
            )
            _, ps2 = _seed_pacbio(conn, plate, proj, run, sample_name="S2", well="A2")
            set_input_sample_identifier(
                conn, "biosample_accession", "SAMN001", sample_name="S1"
            )
            set_input_sample_identifier(
                conn, "biosample_accession", "SAMN002", sample_name="S2"
            )
            set_input_sample_do_not_use(conn, input_sample_idx=ins1)

        with open_db(self.db_path) as conn:
            default_result = get_pacbio_sample_info(conn)
            full_result = get_pacbio_sample_info(conn, include_do_not_use=True)

        self.assertEqual(
            default_result,
            [
                _helpers.expected_accession_only_info(
                    ps2,
                    "standard",
                    "SAMN002",
                    "PRJNA001",
                    [],
                    _expected_pacbio_row("S2"),
                )
            ],
        )
        self.assertEqual(
            full_result,
            [
                _helpers.expected_accession_only_info(
                    ps1,
                    "standard",
                    "SAMN001",
                    "PRJNA001",
                    [],
                    _expected_pacbio_row("S1"),
                ),
                _helpers.expected_accession_only_info(
                    ps2,
                    "standard",
                    "SAMN002",
                    "PRJNA001",
                    [],
                    _expected_pacbio_row("S2"),
                ),
            ],
        )

    def test_get_pacbio_sample_info_kind_row_carries_populated_fields(self):
        # Populated pacbio-specific columns flow through into kind_row.
        with open_db(self.db_path) as conn:
            proj, plate, run = _seed_run_skeleton(conn)
            _, ps_idx = _seed_pacbio(
                conn, plate, proj, run, sample_name="S1", well="A1"
            )
            set_input_sample_identifier(
                conn, "biosample_accession", "SAMN001", sample_name="S1"
            )
            set_pacbio_sample_run_details(
                conn,
                sample_name="S1",
                smrt_cell_well_sample_id="1_A01",
                movie_context_id="m84137_260702_104358_s3",
            )

        with open_db(self.db_path) as conn:
            result = get_pacbio_sample_info(conn)

        expected_row = PacbioSampleRow(
            "bc_S1", None, None, "1_A01", "m84137_260702_104358_s3"
        )
        self.assertEqual(
            result,
            [
                _helpers.expected_accession_only_info(
                    ps_idx, "standard", "SAMN001", "PRJNA001", [], expected_row
                )
            ],
        )

    def test_get_pacbio_sample_info_syndna_is_twisted_coerced_to_bool(self):
        # SQLite BOOLEAN stored as 1/0/NULL surfaces as Python True/False/None.
        with open_db(self.db_path) as conn:
            proj, plate, run = _seed_run_skeleton(conn)
            _, ps1 = _seed_pacbio(conn, plate, proj, run, sample_name="S1", well="A1")
            _, ps2 = _seed_pacbio(conn, plate, proj, run, sample_name="S2", well="A2")
            _, ps3 = _seed_pacbio(conn, plate, proj, run, sample_name="S3", well="A3")
            # Store the raw boolean integers directly; NULL is left on S3.
            for ps_idx, stored in ((ps1, 1), (ps2, 0)):
                conn.execute(
                    "UPDATE pacbio_sample SET syndna_is_twisted = ? "
                    "WHERE pacbio_sample_idx = ?",
                    (stored, ps_idx),
                )
            for name in ("S1", "S2", "S3"):
                set_input_sample_identifier(
                    conn, "biosample_accession", f"SAMN_{name}", sample_name=name
                )
            conn.commit()

        with open_db(self.db_path) as conn:
            result = get_pacbio_sample_info(conn)

        self.assertEqual(
            result,
            [
                _helpers.expected_accession_only_info(
                    ps1,
                    "standard",
                    "SAMN_S1",
                    "PRJNA001",
                    [],
                    PacbioSampleRow("bc_S1", None, True, None, None),
                ),
                _helpers.expected_accession_only_info(
                    ps2,
                    "standard",
                    "SAMN_S2",
                    "PRJNA001",
                    [],
                    PacbioSampleRow("bc_S2", None, False, None, None),
                ),
                _helpers.expected_accession_only_info(
                    ps3,
                    "standard",
                    "SAMN_S3",
                    "PRJNA001",
                    [],
                    PacbioSampleRow("bc_S3", None, None, None, None),
                ),
            ],
        )
        # 1 == True and 0 == False in Python, so equality above cannot prove
        # coercion; assert the concrete types of the surfaced values.
        twisted_types = [type(row.kind_row.syndna_is_twisted) for row in result]
        self.assertEqual(twisted_types, [bool, bool, type(None)])


class TestGetAmpliconSampleInfo(unittest.TestCase):
    """get_amplicon_sample_info wires the shared helper to amplicon_sample.

    Amplicon is not a platform sample kind, so this exercises the source_names
    generalization: the same accession-resolution path, keyed by
    prepped_sample_idx, with an AmpliconSampleRow kind_row.
    """

    def setUp(self):
        self.tmpdir = tempfile.TemporaryDirectory()
        self.db_path = os.path.join(self.tmpdir.name, "test.db")
        conn = create_db(self.db_path)
        conn.close()

    def tearDown(self):
        self.tmpdir.cleanup()

    def test_get_amplicon_sample_info_non_control_single_project(self):
        # Non-control on a single-project plate: primary = own; secondary = []
        with open_db(self.db_path) as conn:
            proj, plate, run = _seed_run_skeleton(conn)
            _, prs_idx = _seed_amplicon(
                conn, plate, proj, run, sample_name="S1", well="A1"
            )
            set_input_sample_identifier(
                conn, "biosample_accession", "SAMN001", sample_name="S1"
            )

        with open_db(self.db_path) as conn:
            result = get_amplicon_sample_info(conn)

        self.assertEqual(
            result,
            [
                _helpers.expected_accession_only_info(
                    prs_idx,
                    "standard",
                    "SAMN001",
                    "PRJNA001",
                    [],
                    _expected_amplicon_row("S1"),
                )
            ],
        )

    def test_get_amplicon_sample_info_control_multi_project(self):
        # Control on a multi-project plate: secondary lists every non-primary
        # plate project, ordered by project name.
        with open_db(self.db_path) as conn:
            _, plate, run = _seed_run_skeleton(conn)
            proj2 = _helpers.seed_project(
                conn,
                project_name="proj2",
                external_project_id="2",
                bioproject_accession="PRJNA999",
            )
            proj3 = _helpers.seed_project(
                conn,
                project_name="proj3",
                external_project_id="3",
                bioproject_accession="PRJNA111",
            )
            _helpers.seed_input_sample(conn, plate, proj2, sample_name="S2")
            _helpers.seed_input_sample(conn, plate, proj3, sample_name="S3")
            _, prs_idx = _seed_amplicon(
                conn,
                plate,
                None,
                run,
                sample_name="blank1",
                well="A1",
                sample_type_name="extraction_blank",
            )
            set_input_sample_identifier(
                conn, "biosample_accession", "SAMN_BLK", sample_name="blank1"
            )

        with open_db(self.db_path) as conn:
            result = get_amplicon_sample_info(conn)

        self.assertEqual(
            result,
            [
                _helpers.expected_accession_only_info(
                    prs_idx,
                    "extraction_blank",
                    "SAMN_BLK",
                    "PRJNA001",
                    ["PRJNA999", "PRJNA111"],
                    _expected_amplicon_row("blank1"),
                )
            ],
        )

    def test_get_amplicon_sample_info_excludes_do_not_use_by_default(self):
        # One flagged do-not-use is dropped by default, returned when requested.
        with open_db(self.db_path) as conn:
            proj, plate, run = _seed_run_skeleton(conn)
            ins1, prs1 = _seed_amplicon(
                conn, plate, proj, run, sample_name="S1", well="A1"
            )
            _, prs2 = _seed_amplicon(
                conn, plate, proj, run, sample_name="S2", well="A2"
            )
            set_input_sample_identifier(
                conn, "biosample_accession", "SAMN001", sample_name="S1"
            )
            set_input_sample_identifier(
                conn, "biosample_accession", "SAMN002", sample_name="S2"
            )
            set_input_sample_do_not_use(conn, input_sample_idx=ins1)

        with open_db(self.db_path) as conn:
            default_result = get_amplicon_sample_info(conn)
            full_result = get_amplicon_sample_info(conn, include_do_not_use=True)

        self.assertEqual([r.sample_idx for r in default_result], [prs2])
        self.assertEqual([r.sample_idx for r in full_result], [prs1, prs2])

    def test_get_amplicon_sample_info_missing_identifier(self):
        # No biosample identifier set -> the reader raises.
        with open_db(self.db_path) as conn:
            proj, plate, run = _seed_run_skeleton(conn)
            _, prs_idx = _seed_amplicon(
                conn, plate, proj, run, sample_name="S1", well="A1"
            )

        with open_db(self.db_path) as conn:
            with self.assertRaises(ValueError) as ctx:
                get_amplicon_sample_info(conn)
        self.assertEqual(
            str(ctx.exception),
            _helpers.expected_violation_message(
                ERR_CATEGORY_MISSING_IDENTIFIER,
                "prepped_sample_idx",
                [(prs_idx, "biosample")],
            ),
        )

    def test_run_amplicon_sample_exposes_expected_columns(self):
        with open_db(self.db_path) as conn:
            cols = [
                r[1] for r in conn.execute("PRAGMA table_info(run_amplicon_sample)")
            ]
        self.assertEqual(
            cols,
            [
                "prepped_sample_idx",
                "barcode",
                "barcodes_are_rc",
                "run_idx",
                "input_sample_idx",
                "sample_name",
                "do_not_use",
                "project_name",
            ],
        )


class TestBarcodesAreRcInference(unittest.TestCase):
    """barcodes_are_rc is inferred from the primer at ingest, fail-loud."""

    def test_emp_515f_primer_is_rc(self):
        self.assertIs(_barcodes_are_rc_for_primer(EMP_515F_PRIMER), True)

    def test_unrecognised_primer_raises(self):
        with self.assertRaises(ValueError) as ctx:
            _barcodes_are_rc_for_primer("ACGTACGT")
        self.assertIn("barcode orientation", str(ctx.exception))


class TestPacbioSmrtCellWellSampleIdConstraint(unittest.TestCase):
    """pacbio_sample.smrt_cell_well_sample_id CHECK accepts <1|2>_<A-D>01 and rejects everything else."""

    def setUp(self):
        self.tmpdir = tempfile.TemporaryDirectory()
        self.db_path = os.path.join(self.tmpdir.name, "test.db")
        conn = create_db(self.db_path)
        conn.close()

    def tearDown(self):
        self.tmpdir.cleanup()

    def _insert_pacbio_with_smrt_cell_well_sample_id(
        self, conn, plate, proj, run, name, smrt_cell_well_sample_id
    ):
        # Each pacbio_sample needs its own prepped_sample (UNIQUE constraint).
        _ins, _cs, prs = _helpers.seed_sample_chain(
            conn, plate, proj, run, sample_name=name, well="A1"
        )
        conn.execute(
            "INSERT INTO pacbio_sample (prepped_sample_idx, barcode_id, smrt_cell_well_sample_id) "
            "VALUES (?, 'bc', ?)",
            (prs, smrt_cell_well_sample_id),
        )

    def test_pacbio_smrt_cell_well_sample_id_valid_values_accepted(self):
        with open_db(self.db_path) as conn:
            proj, plate, run = _seed_run_skeleton(conn)
            for i, value in enumerate(
                ["1_A01", "2_A01", "1_B01", "2_C01", "1_D01", None]
            ):
                self._insert_pacbio_with_smrt_cell_well_sample_id(
                    conn, plate, proj, run, f"S{i}", value
                )
            stored = conn.execute(
                "SELECT smrt_cell_well_sample_id FROM pacbio_sample ORDER BY pacbio_sample_idx"
            ).fetchall()

        self.assertEqual(
            stored,
            [("1_A01",), ("2_A01",), ("1_B01",), ("2_C01",), ("1_D01",), (None,)],
        )

    def test_pacbio_smrt_cell_well_sample_id_invalid_values_rejected(self):
        with open_db(self.db_path) as conn:
            proj, plate, run = _seed_run_skeleton(conn)
            for i, value in enumerate(
                ["A01", "3_A01", "1_E01", "1_A02", "1_a01", "0_A01"]
            ):
                with self.assertRaises(sqlite3.IntegrityError):
                    self._insert_pacbio_with_smrt_cell_well_sample_id(
                        conn, plate, proj, run, f"S{i}", value
                    )


class TestRunPacbioSampleView(unittest.TestCase):
    """run_pacbio_sample surfaces the pacbio-specific columns."""

    def test_run_pacbio_sample_exposes_pacbio_columns(self):
        conn = create_db(IN_MEMORY_PATH)
        try:
            cols = [r[1] for r in conn.execute("PRAGMA table_info(run_pacbio_sample)")]
        finally:
            conn.close()
        for expected in ("smrt_cell_well_sample_id", "movie_context_id"):
            self.assertIn(expected, cols)


class TestSampleKindNamingConvention(unittest.TestCase):
    """Every declared sample kind resolves to real schema objects."""

    def test_sample_kind_names_match_schema(self):
        # Guards the derive-by-convention contract: adding a kind without its
        # table/idx column fails here rather than at runtime.
        conn = create_db(IN_MEMORY_PATH)
        try:
            for kind in get_args(PlatformSpecificSampleKind):
                names = sample_kind_names(kind)
                table_row = conn.execute(
                    "SELECT name FROM sqlite_master WHERE type='table' AND name = ?",
                    (names.table,),
                ).fetchone()
                self.assertIsNotNone(table_row, f"missing table {names.table}")
                cols = [r[1] for r in conn.execute(f"PRAGMA table_info({names.table})")]
                self.assertIn(names.idx_col, cols)
        finally:
            conn.close()

    def test_sample_row_sample_kind_reports_declared_kind(self):
        # Each row class reports its own kind; the info helper relies on this
        # instead of a separately-passed kind argument.
        valid_kinds = get_args(PlatformSpecificSampleKind)
        reported = {
            PacbioSampleRow.sample_kind(),
            IlluminaSampleRow.sample_kind(),
        }
        self.assertEqual(reported, {"pacbio", "illumina"})
        self.assertTrue(reported.issubset(set(valid_kinds)))


class TestPlatformRunConfigPairing(unittest.TestCase):
    """A run's platform and its platform-specific run-config table agree."""

    def test_illumina_run_paired_with_platform(self):
        # Covers every load path at once, sectioned and flat alike: a loader
        # that records an Illumina run without its illumina_run row yields a
        # database claiming a platform it holds no configuration for, and a
        # loader that attaches one to a PacBio run is equally wrong.
        loaded: dict[str, tuple[str, int]] = {}
        for legacy_path in sorted(DATA_DIR.glob("good_*")):
            conn = load_legacy_csv(str(legacy_path))
            try:
                platform = conn.execute(
                    "SELECT sp.name FROM processing_run pr "
                    "JOIN sequencing_platform sp ON pr.platform_idx = sp.platform_idx"
                ).fetchone()[0]
                run_config_rows = conn.execute(
                    "SELECT count(*) FROM illumina_run"
                ).fetchone()[0]
            finally:
                conn.close()
            loaded[legacy_path.name] = (platform, run_config_rows)

        # Every Illumina run carries exactly one illumina_run row; no other
        # platform carries any. Collect the offenders rather than comparing
        # whole mappings, so a failure names the sheets at fault instead of
        # printing a diff of every sheet that loaded correctly.
        violations = {
            name: (platform, run_config_rows)
            for name, (platform, run_config_rows) in loaded.items()
            if run_config_rows != (1 if platform == PLATFORM_ILLUMINA else 0)
        }
        self.assertEqual(violations, {})


class TestSectionFormatConsistency(unittest.TestCase):
    """One section name never carries two different section formats."""

    def test_section_format_is_single_valued_per_section_name(self):
        # get_section_formats folds the whole registry into one
        # {section_name: section_format} dict before any format is known, so a
        # section name registered with two formats would resolve by row order
        # and silently change how every other format's file is parsed.
        conn = create_db(":memory:")
        try:
            rows = conn.execute(
                "SELECT section_name, section_format "
                "FROM legacy_samplesheet_view "
                "GROUP BY section_name, section_format"
            ).fetchall()
        finally:
            conn.close()

        # Collect the offending section names with the formats they conflict
        # over, so a failure names them instead of printing the whole registry.
        formats_by_section: dict[str, set[str]] = {}
        for section_name, section_format in rows:
            formats_by_section.setdefault(section_name, set()).add(section_format)
        conflicts = {
            name: sorted(formats)
            for name, formats in formats_by_section.items()
            if len(formats) > 1
        }
        self.assertEqual(conflicts, {})


class TestRegistryLoadConfig(unittest.TestCase):
    """Every registered format declares how a file of it loads."""

    def test_every_format_declares_platform_and_instrument(self):
        # A row missing either value cannot be loaded at all, and the loader
        # has no inference left to fall back on.
        conn = create_db(":memory:")
        try:
            rows = conn.execute(
                "SELECT legacy_sheet_type, legacy_version, platform_idx, "
                "default_instrument_type FROM legacy_samplesheet_format"
            ).fetchall()
        finally:
            conn.close()

        # Name the offending formats rather than diffing the whole registry.
        incomplete = {
            f"{sheet_type} v{version}": (platform_idx, instrument)
            for sheet_type, version, platform_idx, instrument in rows
            if platform_idx is None or instrument is None
        }
        self.assertEqual(incomplete, {})

    def test_every_platform_idx_resolves(self):
        conn = create_db(":memory:")
        try:
            unresolved = conn.execute(
                "SELECT f.legacy_sheet_type, f.legacy_version FROM "
                "legacy_samplesheet_format f LEFT JOIN sequencing_platform sp "
                "ON f.platform_idx = sp.platform_idx WHERE sp.platform_idx IS NULL"
            ).fetchall()
        finally:
            conn.close()
        self.assertEqual([f"{s} v{v}" for s, v in unresolved], [])

    def test_every_sample_kind_names_a_real_table(self):
        # NULL is legitimate — it means the format has no platform-specific
        # per-sample rows — but any non-NULL value must be a declared kind
        # whose table exists.
        valid_kinds = get_args(PlatformSpecificSampleKind)
        conn = create_db(":memory:")
        try:
            rows = conn.execute(
                "SELECT legacy_sheet_type, legacy_version, sample_kind "
                "FROM legacy_samplesheet_format WHERE sample_kind IS NOT NULL"
            ).fetchall()
            bad = {}
            for sheet_type, version, kind in rows:
                if kind not in valid_kinds:
                    bad[f"{sheet_type} v{version}"] = f"{kind!r} is not a declared kind"
                    continue
                table = sample_kind_names(kind).table
                exists = conn.execute(
                    "SELECT 1 FROM sqlite_master WHERE type='table' AND name = ?",
                    (table,),
                ).fetchone()
                if exists is None:
                    bad[f"{sheet_type} v{version}"] = f"missing table {table}"
        finally:
            conn.close()
        self.assertEqual(bad, {})

    def test_every_declared_role_column_exists_in_the_data_view(self):
        # The loader reads Data by these names, so a name the format's own view
        # does not emit is a KeyError at load time. Failing here instead names
        # the format and the column.
        conn = create_db(":memory:")
        try:
            formats = conn.execute(
                "SELECT f.legacy_sheet_type, f.legacy_version, lv.view_name, "
                " f.sample_name_column, f.plate_column, f.project_column, "
                " f.well_description_column, f.well_column "
                "FROM legacy_samplesheet_format f "
                "JOIN legacy_samplesheet_view lv "
                "  ON f.legacy_format_idx = lv.legacy_format_idx "
                "WHERE lv.section_name = ?",
                (SECTION_DATA,),
            ).fetchall()
            cur = conn.cursor()
            missing = {}
            for sheet_type, version, view_name, *role_columns in formats:
                view_columns = set(get_view_columns(cur, view_name))
                absent = sorted(set(role_columns) - view_columns)
                if absent:
                    missing[f"{sheet_type} v{version}"] = absent
        finally:
            conn.close()
        self.assertEqual(missing, {})

    def test_only_pre_v101_standard_metag_disallows_replicates(self):
        # The flag replaces a bare version comparison, which was only
        # meaningful within one format family. Asserting the exact set keeps a
        # future format from silently inheriting the restriction or escaping it.
        conn = create_db(":memory:")
        try:
            unsupported = conn.execute(
                "SELECT legacy_sheet_type || ' v' || legacy_version "
                "FROM legacy_samplesheet_format WHERE replicates_supported = 0"
            ).fetchall()
        finally:
            conn.close()
        self.assertEqual(
            sorted(name for (name,) in unsupported),
            ["standard_metag v0", "standard_metag v100", "standard_metag v90"],
        )


if __name__ == "__main__":
    unittest.main()
