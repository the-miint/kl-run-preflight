"""Tests for the consumer-facing wrappers in run_preflight.legacy.api."""

from __future__ import annotations

import tempfile
import unittest
import warnings
from pathlib import Path

from run_preflight import (
    create_db,
    load_legacy_csv,
    load_legacy_csv_text,
    migrate_legacy_csv_to_db_file,
    load_db_file,
    save_legacy_csv,
    save_legacy_sample_id_map_csv,
    set_input_sample_do_not_use,
)
from run_preflight.constants import (
    COL_QIITA_ID,
    COL_SAMPLE_PROJECT,
    ERR_CATEGORY_MISSING_ORIG_NAME,
    ERR_CATEGORY_MISSING_SAMPLE_NAME,
    IN_MEMORY_PATH,
    LABEL_NO_EFFECTIVE_SAMPLE_NAME,
    LABEL_NO_INPUT_SAMPLE_NAME,
)
from run_preflight.legacy import LegacyExtraColumnWarning
from run_preflight.legacy.roundtrip import roundtrip_via_api
from run_preflight.legacy.validate import _check_qiita_ids, validate_sections

from . import _helpers
from ._helpers import open_db

DATA_DIR = Path(__file__).parent / "data" / "legacy"
GOOD_CSV = DATA_DIR / "good_pacbio_metagv11.csv"
REPLICATES_CSV = DATA_DIR / "good_test1_Skin_replicates_15459_novaseq.csv"


class TestLoadLegacyCsvText(unittest.TestCase):
    def test_load_legacy_csv_text(self):
        # Parsing already-decoded text must produce the same database as
        # parsing the file, so a caller holding the content in memory is
        # not forced through a temporary file
        with warnings.catch_warnings():
            warnings.simplefilter("ignore", LegacyExtraColumnWarning)
            from_path = load_legacy_csv(str(GOOD_CSV))
            try:
                expected = _helpers.capture_db_snapshot(from_path)
            finally:
                from_path.close()

            with open(GOOD_CSV, newline="") as fh:
                text = fh.read()
            from_text = load_legacy_csv_text(text)
            try:
                actual = _helpers.capture_db_snapshot(from_text)
            finally:
                from_text.close()
        self.assertEqual(actual, expected)


class TestLegacyApi(unittest.TestCase):
    def setUp(self):
        # Per-test scratch dir for the intermediate DB and reconstructed CSV
        self._tmp = tempfile.TemporaryDirectory()
        self.tmp_dir = Path(self._tmp.name)

    def tearDown(self):
        self._tmp.cleanup()

    def test_migrate_legacy_csv_to_db_file(self):
        # Loading a known-good CSV should produce exactly one run row
        db_path = self.tmp_dir / "loaded.db"
        migrate_legacy_csv_to_db_file(str(GOOD_CSV), str(db_path))

        # Inspect the populated DB via the public load_db_file entry point
        conn = load_db_file(str(db_path))
        try:
            run_idxs = [
                row[0] for row in conn.execute("SELECT run_idx FROM processing_run")
            ]
        finally:
            conn.close()
        self.assertEqual(run_idxs, [1])

    def test_migrate_legacy_csv_to_db_file_validation_failure(self):
        # Build a CSV that parses but advertises an unknown sheet type so it
        # fails at the validation step rather than the parse step
        bad_csv = self.tmp_dir / "bad.csv"
        bad_csv.write_text(
            "[Header],,,\nSheetType,bogus_type,,\nSheetVersion,99,,\n,,,\n"
        )

        # Validation failure must raise a ValueError naming the unknown
        # format and must leave no DB file behind
        db_path = self.tmp_dir / "bad.db"
        with self.assertRaisesRegex(ValueError, r"Unknown format.*bogus_type"):
            migrate_legacy_csv_to_db_file(str(bad_csv), str(db_path))
        self.assertFalse(db_path.exists())

    def test_migrate_legacy_csv_to_db_file_preserves_existing_file_on_failure(self):
        # A load failure must not destroy whatever already sits at db_path;
        # nothing was written there, so nothing may be removed
        bad_csv = self.tmp_dir / "bad.csv"
        bad_csv.write_text(
            "[Header],,,\nSheetType,bogus_type,,\nSheetVersion,99,,\n,,,\n"
        )
        db_path = self.tmp_dir / "occupied.db"
        db_path.write_bytes(b"pre-existing content the caller still needs")
        before = db_path.read_bytes()

        with self.assertRaisesRegex(ValueError, r"Unknown format.*bogus_type"):
            migrate_legacy_csv_to_db_file(str(bad_csv), str(db_path))
        self.assertEqual(db_path.read_bytes(), before)

    def test_save_legacy_csv(self):
        # The written CSV should byte-equal the (normalized) original — a
        # weaker check (e.g. "starts with [Header]") would not catch
        # corruption inside the file
        normalized, reconstructed = roundtrip_via_api(GOOD_CSV, self.tmp_dir)
        self.assertEqual(reconstructed, normalized)

    def test_save_legacy_csv_no_runs(self):
        # Empty DB has the schema but no processing_run rows; the error
        # must report the actual found count (0)
        conn = create_db(IN_MEMORY_PATH)
        try:
            out_path = self.tmp_dir / "out.csv"
            with self.assertRaisesRegex(
                ValueError, r"Expected exactly one processing run, found 0"
            ):
                save_legacy_csv(conn, str(out_path))
        finally:
            conn.close()

    def test_load_legacy_csv_warns_on_extras(self):
        # PacBio CSVs carry a Lane column that is not part of any PacBio
        # view, so it must be flagged via LegacyExtraColumnWarning
        with self.assertWarnsRegex(LegacyExtraColumnWarning, r"\bLane\b"):
            conn = load_legacy_csv(str(GOOD_CSV))
        conn.close()

    def test_save_legacy_csv_warns_on_extras(self):
        # Load with warnings suppressed so only the save-side warning is
        # observed; otherwise the load warning would dominate the assertion
        with warnings.catch_warnings():
            warnings.simplefilter("ignore", LegacyExtraColumnWarning)
            conn = load_legacy_csv(str(GOOD_CSV))

        try:
            # Writing the DB back out re-emits the carried extras and must
            # warn naming the same Lane column
            out_path = self.tmp_dir / "out.csv"
            with self.assertWarnsRegex(LegacyExtraColumnWarning, r"\bLane\b"):
                save_legacy_csv(conn, str(out_path))
        finally:
            conn.close()

    def test_migrate_legacy_csv_to_db_file_rejects_deviant_header_constant(self):
        # Corrupt the Workflow value in a known-good Illumina v101 file;
        # validation must reject so the user is told at load time rather
        # than getting silently-replaced output from a round-trip
        src = (DATA_DIR / "good_test1_Skin_replicates_15459_novaseq.csv").read_text()
        corrupted = src.replace("Workflow,GenerateFASTQ", "Workflow,bcl2fastq")
        bad_csv = self.tmp_dir / "bad.csv"
        bad_csv.write_text(corrupted)

        # The error must name the field, the observed value, and the
        # expected value so the user knows exactly what cannot be preserved
        db_path = self.tmp_dir / "bad.db"
        with self.assertRaisesRegex(ValueError, r"Workflow.*bcl2fastq.*GenerateFASTQ"):
            migrate_legacy_csv_to_db_file(str(bad_csv), str(db_path))
        self.assertFalse(db_path.exists())

    def test_validate_sections_allows_missing_settings_keys(self):
        # Settings keys may legitimately be absent: the reconstructor's
        # _write_header_kv NULL-skips on output, so missing Settings keys
        # round-trip cleanly. Header keys, by contrast, must remain required.
        conn = create_db(IN_MEMORY_PATH)
        try:
            sections = {
                "Header": {
                    "SheetType": "standard_metag",
                    "SheetVersion": "101",
                },
                "Settings": {"ReverseComplement": "0"},
            }
            errors = validate_sections(conn, sections)
        finally:
            conn.close()

        # Settings missing MaskShortReads / OverrideCycles must NOT error
        settings_missing = [
            e for e in errors if e.startswith("[Settings]") and "missing columns" in e
        ]
        self.assertEqual(settings_missing, [])

    def test_absent_reverse_complement_stays_null(self):
        # An Illumina sheet whose [Settings] lacks ReverseComplement must
        # store NULL in illumina_run (not the False default), so that
        # reconstruction NULL-skips and round-trips byte-equal. The
        # previous BOOLEAN NOT NULL DEFAULT 0 column silently substituted
        # 0 and forced a spurious ReverseComplement,0 into the output.
        csv_path = DATA_DIR / "good_standard_metagv90_no_reverse_complement.csv"
        with warnings.catch_warnings():
            warnings.simplefilter("ignore", LegacyExtraColumnWarning)
            conn = load_legacy_csv(str(csv_path))
        try:
            rc = conn.execute("SELECT reverse_complement FROM illumina_run").fetchone()[
                0
            ]
        finally:
            conn.close()
        self.assertIsNone(rc)

    def test_validate_sections_accepts_all_settings_keys_in_v90(self):
        # After unifying the per-version Settings views into
        # omnibus_illumina_settings, all three keys (ReverseComplement,
        # MaskShortReads, OverrideCycles) are valid for v90 and v0 too,
        # not only v100/v101.
        conn = create_db(IN_MEMORY_PATH)
        try:
            sections = {
                "Header": {
                    "SheetType": "standard_metag",
                    "SheetVersion": "90",
                },
                "Settings": {
                    "ReverseComplement": "0",
                    "MaskShortReads": "1",
                    "OverrideCycles": "Y150;I8N2;I8N16;Y150",
                },
            }
            errors = validate_sections(conn, sections)
        finally:
            conn.close()

        # No Settings-related errors should be produced
        settings_errors = [e for e in errors if e.startswith("[Settings]")]
        self.assertEqual(settings_errors, [])

    def test_validate_sections_errors_on_missing_sheet_type(self):
        # SheetType drives format dispatch; absence must produce a clear
        # field-specific error rather than the misleading "Unknown
        # format:  v0" that the previous ("", 0) default lookup yielded.
        conn = create_db(IN_MEMORY_PATH)
        try:
            sections = {"Header": {"SheetVersion": "101"}}
            errors = validate_sections(conn, sections)
        finally:
            conn.close()

        self.assertEqual(errors, ["[Header] missing required field: SheetType"])

    def test_validate_sections_errors_on_missing_sheet_version(self):
        # SheetVersion is also required for format dispatch; absence must
        # produce a clear field-specific error rather than a silent v0 default
        conn = create_db(IN_MEMORY_PATH)
        try:
            sections = {"Header": {"SheetType": "standard_metag"}}
            errors = validate_sections(conn, sections)
        finally:
            conn.close()

        self.assertEqual(errors, ["[Header] missing required field: SheetVersion"])

    def test_validate_sections_errors_on_missing_header_section(self):
        # An entirely-missing [Header] section surfaces as both field-level
        # errors rather than a dedicated section-missing error
        conn = create_db(IN_MEMORY_PATH)
        try:
            errors = validate_sections(conn, {})
        finally:
            conn.close()

        self.assertEqual(
            errors,
            [
                "[Header] missing required field: SheetType",
                "[Header] missing required field: SheetVersion",
            ],
        )

    def test_save_legacy_csv_rejects_project_with_null_external_project_id(self):
        # Seed a project with NULL external_project_id; legacy CSV's
        # QiitaID column cannot represent NULL, so save must reject.
        db_path = self.tmp_dir / "no_qid.db"
        conn = create_db(str(db_path))
        try:
            _helpers.seed_run_with_project_lacking_qiita_id(conn)
        finally:
            conn.close()

        # The error names every offending project so the caller can
        # fix the missing identifier(s) in one pass.
        out_path = self.tmp_dir / "out.csv"
        with open_db(str(db_path)) as conn:
            with self.assertRaisesRegex(
                ValueError, r"proj_no_qid.*NULL external_project_id"
            ):
                save_legacy_csv(conn, str(out_path))
        self.assertFalse(out_path.exists())

    def test_load_legacy_csv_rejects_empty_qiita_id_cell(self):
        # An empty QiitaID would silently become external_project_id=''
        # in the DB; validation rejects at load time instead.
        src = (DATA_DIR / "good_test1_Skin_replicates_15459_novaseq.csv").read_text()
        # Replace the (only) Bioinformatics QiitaID value with an empty
        # field; the surrounding row layout is preserved verbatim.
        corrupted = src.replace(
            "Test1_Skin_Round_2_15459,15459,False,",
            "Test1_Skin_Round_2_15459,,False,",
        )
        bad_csv = self.tmp_dir / "empty_qid.csv"
        bad_csv.write_text(corrupted)

        # Validation must name the column and section so the user can
        # locate the offending cell in a multi-section file.
        db_path = self.tmp_dir / "empty_qid.db"
        with self.assertRaisesRegex(ValueError, r"Bioinformatics.*QiitaID.*empty"):
            migrate_legacy_csv_to_db_file(str(bad_csv), str(db_path))
        self.assertFalse(db_path.exists())

    def test_load_legacy_csv_rejects_shared_qiita_id(self):
        # Two projects sharing a QiitaID would violate external_project_id's
        # uniqueness; validation names both projects instead
        src = (
            DATA_DIR
            / "good_yyyy_mm_dd_Celeste_Adaptation_12986_16_17_18_21_matrix_samplesheet_novaseq.csv"  # noqa: E501
        ).read_text()
        corrupted = src.replace("TestProjB_10001,10001,", "TestProjB_10001,12986,")
        bad_csv = self.tmp_dir / "shared_qid.csv"
        bad_csv.write_text(corrupted)

        db_path = self.tmp_dir / "shared_qid.db"
        with self.assertRaisesRegex(
            ValueError,
            r"Bioinformatics.*QiitaID '12986'.*Celeste_Adaptation_12986.*TestProjB_10001",
        ):
            migrate_legacy_csv_to_db_file(str(bad_csv), str(db_path))
        self.assertFalse(db_path.exists())

    def test_load_legacy_csv_rejects_empty_qiita_ids_without_sharing_err(self):
        # Several empty QiitaID cells are reported once as empty, never as
        # one QiitaID shared by those projects
        src = (
            DATA_DIR
            / "good_yyyy_mm_dd_Celeste_Adaptation_12986_16_17_18_21_matrix_samplesheet_novaseq.csv"  # noqa: E501
        ).read_text()
        corrupted = src.replace(
            "Celeste_Adaptation_12986,12986,", "Celeste_Adaptation_12986,,"
        ).replace("TestProjB_10001,10001,", "TestProjB_10001,,")
        bad_csv = self.tmp_dir / "two_empty_qids.csv"
        bad_csv.write_text(corrupted)

        db_path = self.tmp_dir / "two_empty_qids.db"
        with self.assertRaises(ValueError) as ctx:
            migrate_legacy_csv_to_db_file(str(bad_csv), str(db_path))
        expected = (
            "Validation errors:\n  [Bioinformatics] QiitaID cell is empty; "
            "every project requires a non-empty value"
        )
        self.assertEqual(str(ctx.exception), expected)

    def test_load_legacy_csv_rejects_duplicated_project_row(self):
        # A repeated Bioinformatics row is reported as a duplicated project,
        # not as a QiitaID shared by that project with itself
        src = (DATA_DIR / "good_standard_metagv90.csv").read_text()
        project_row = "Project_1111,1111,False,AACC,GGTT,False,Knight Lab Kapa HP,Eqiiperiment,,,\n"  # noqa: E501
        expected = (
            "Validation errors:\n  [Bioinformatics] Sample_Project "
            "'Project_1111' appears in more than one row; every project "
            "requires exactly one"
        )
        # The project is reported once however many times its row repeats
        for row_count in (2, 3):
            with self.subTest(row_count=row_count):
                corrupted = src.replace(project_row, project_row * row_count)
                bad_csv = self.tmp_dir / f"dup_project_row_{row_count}.csv"
                bad_csv.write_text(corrupted)

                db_path = self.tmp_dir / f"dup_project_row_{row_count}.db"
                with self.assertRaises(ValueError) as ctx:
                    migrate_legacy_csv_to_db_file(str(bad_csv), str(db_path))
                self.assertEqual(str(ctx.exception), expected)

    def test__check_qiita_ids_skips_absent_project_names(self):
        # Empty or missing Sample_Project cells are never reported as one
        # repeated project
        cases = {
            "empty": [
                {COL_SAMPLE_PROJECT: "", COL_QIITA_ID: "1"},
                {COL_SAMPLE_PROJECT: "", COL_QIITA_ID: "2"},
            ],
            "missing_column": [{COL_QIITA_ID: "1"}, {COL_QIITA_ID: "2"}],
        }
        for case_name, rows in cases.items():
            with self.subTest(case=case_name):
                errors = _check_qiita_ids("Bioinformatics", rows)
                self.assertEqual(errors, [])

    def test_load_legacy_csv_reports_missing_sample_project_column(self):
        # A Bioinformatics section lacking Sample_Project is reported as a
        # missing column rather than crashing the QiitaID check
        src = (DATA_DIR / "good_test1_Skin_replicates_15459_novaseq.csv").read_text()
        corrupted = src.replace(
            "Sample_Project,QiitaID,BarcodesAreRC,",
            "Sample_Projectx,QiitaID,BarcodesAreRC,",
        )
        bad_csv = self.tmp_dir / "no_sample_project.csv"
        bad_csv.write_text(corrupted)

        db_path = self.tmp_dir / "no_sample_project.db"
        with self.assertRaisesRegex(
            ValueError, r"\[Bioinformatics\] missing columns: \['Sample_Project'\]"
        ):
            migrate_legacy_csv_to_db_file(str(bad_csv), str(db_path))
        self.assertFalse(db_path.exists())

    def test_validate_sections_skips_constant_check_for_pacbio(self):
        # PacBio uses a different Header view with no hardcoded literals,
        # so the constant-preservation check must not fire for PacBio
        # even when a deviant value is supplied. Other errors may appear
        # (e.g. missing sections), but not the constant-preservation one.
        conn = create_db(IN_MEMORY_PATH)
        try:
            sections = {
                "Header": {
                    "SheetType": "pacbio_metag",
                    "SheetVersion": "11",
                    "Workflow": "bcl2fastq",
                },
            }
            errors = validate_sections(conn, sections)
        finally:
            conn.close()

        # No error should mention the constant-preservation message
        constant_errors = [e for e in errors if "cannot be preserved" in e]
        self.assertEqual(constant_errors, [])


class TestSaveLegacySampleIdMapCsv(unittest.TestCase):
    def setUp(self):
        self._tmp = tempfile.TemporaryDirectory()
        self.tmp_dir = Path(self._tmp.name)
        self.out_path = self.tmp_dir / "out.csv"
        self.conn = create_db(IN_MEMORY_PATH)

    def tearDown(self):
        self.conn.close()
        self._tmp.cleanup()

    def _seed_illumina_run(self) -> tuple[int, int, int]:
        """Return (project_idx, plate_idx, run_idx) with illumina_run config."""
        project_idx, plate_idx = _helpers.seed_project_and_plate(self.conn)
        run_idx = _helpers.seed_processing_run(self.conn)
        _helpers.seed_illumina_run_config(self.conn, run_idx)
        return project_idx, plate_idx, run_idx

    def test_save_legacy_sample_id_map_csv(self):
        # Non-replicates: prepped_sample.sample_name is NULL so Sample_Name
        # falls through to input_sample.sample_name
        project_idx, plate_idx, run_idx = self._seed_illumina_run()
        _, _, prs1 = _helpers.seed_sample_chain(
            self.conn,
            plate_idx,
            project_idx,
            run_idx,
            sample_name="S1",
            well="A1",
        )
        _, _, prs2 = _helpers.seed_sample_chain(
            self.conn,
            plate_idx,
            project_idx,
            run_idx,
            sample_name="S2",
            well="A2",
        )
        _helpers.seed_illumina_sample(self.conn, prs1)
        _helpers.seed_illumina_sample(self.conn, prs2)
        self.conn.commit()

        save_legacy_sample_id_map_csv(self.conn, str(self.out_path))

        expected = "illumina_sample_idx,Sample_Name\n1,S1\n2,S2\n"
        self.assertEqual(self.out_path.read_text(), expected)

    def test_save_legacy_sample_id_map_csv_excludes_do_not_use_by_default(self):
        # A do_not_use-flagged sample is dropped by default and returned
        # only when include_do_not_use is True.
        project_idx, plate_idx, run_idx = self._seed_illumina_run()
        ins1, _, prs1 = _helpers.seed_sample_chain(
            self.conn, plate_idx, project_idx, run_idx, sample_name="S1", well="A1"
        )
        _, _, prs2 = _helpers.seed_sample_chain(
            self.conn, plate_idx, project_idx, run_idx, sample_name="S2", well="A2"
        )
        _helpers.seed_illumina_sample(self.conn, prs1)
        _helpers.seed_illumina_sample(self.conn, prs2)
        set_input_sample_do_not_use(self.conn, input_sample_idx=ins1)
        self.conn.commit()

        save_legacy_sample_id_map_csv(self.conn, str(self.out_path))
        self.assertEqual(
            self.out_path.read_text(), "illumina_sample_idx,Sample_Name\n2,S2\n"
        )

        save_legacy_sample_id_map_csv(
            self.conn, str(self.out_path), include_do_not_use=True
        )
        self.assertEqual(
            self.out_path.read_text(),
            "illumina_sample_idx,Sample_Name\n1,S1\n2,S2\n",
        )

    def _assert_nameless_err(self, writer) -> None:
        """Assert *writer* refuses a run holding one nameless sample, unwritten."""
        project_idx, plate_idx, run_idx = self._seed_illumina_run()
        ins_idx, _, prs_idx = _helpers.seed_sample_chain(
            self.conn,
            plate_idx,
            project_idx,
            run_idx,
            sample_name=None,
            biosample_accession="SAMN001",
        )
        _helpers.seed_illumina_sample(self.conn, prs_idx)
        self.conn.commit()

        expected_message = _helpers.expected_violation_message(
            ERR_CATEGORY_MISSING_SAMPLE_NAME,
            "input_sample_idx",
            [(ins_idx, LABEL_NO_EFFECTIVE_SAMPLE_NAME)],
        )
        self._assert_refused(self.conn, writer, expected_message)

    def _assert_refused(self, conn, writer, expected_message: str) -> None:
        """Assert *writer* raises *expected_message* on *conn* and writes nothing."""
        with self.assertRaises(ValueError) as ctx:
            writer(conn, str(self.out_path))

        actual = (str(ctx.exception), self.out_path.exists())
        expected = (expected_message, False)
        self.assertEqual(actual, expected)

    def test_save_legacy_csv_nameless_err(self):
        # The omnibus CSV cannot represent a sample that has no name
        self._assert_nameless_err(save_legacy_csv)

    def test_save_legacy_csv_missing_orig_name_err(self):
        # A replicated input sample with no name of its own would write a
        # blank orig_name on each replicate row, though each replicate is named
        with warnings.catch_warnings():
            warnings.simplefilter("ignore", LegacyExtraColumnWarning)
            conn = load_legacy_csv(str(REPLICATES_CSV))
        try:
            replicate_rows = conn.execute(
                "SELECT prs.prepped_sample_idx FROM prepped_sample prs "
                "JOIN compression_sample cs "
                "  ON prs.compression_sample_idx = cs.compression_sample_idx "
                "WHERE cs.input_sample_idx = 1 ORDER BY prs.prepped_sample_idx"
            ).fetchall()
            replicate_idxs = [idx for (idx,) in replicate_rows]
            # The case under test needs an input sample with several replicates
            self.assertEqual(len(replicate_idxs), 2)
            _helpers.make_input_sample_biosample_only(
                conn, replicate_idxs[0], "SAMN00000001"
            )

            expected_message = _helpers.expected_violation_message(
                ERR_CATEGORY_MISSING_ORIG_NAME,
                "prepped_sample_idx",
                [(idx, LABEL_NO_INPUT_SAMPLE_NAME) for idx in replicate_idxs],
            )
            self._assert_refused(conn, save_legacy_csv, expected_message)
        finally:
            conn.close()

    def test_save_legacy_sample_id_map_csv_nameless_err(self):
        # The map cannot represent a sample that has no name
        self._assert_nameless_err(save_legacy_sample_id_map_csv)

    def test_save_legacy_sample_id_map_csv_excludes_flagged_nameless(self):
        # A flagged nameless sample is excluded by default, so it blocks nothing
        project_idx, plate_idx, run_idx = self._seed_illumina_run()
        _, _, prs1 = _helpers.seed_sample_chain(
            self.conn, plate_idx, project_idx, run_idx, sample_name="S1", well="A1"
        )
        ins2, _, prs2 = _helpers.seed_sample_chain(
            self.conn,
            plate_idx,
            project_idx,
            run_idx,
            sample_name=None,
            well="A2",
            biosample_accession="SAMN002",
        )
        _helpers.seed_illumina_sample(self.conn, prs1)
        _helpers.seed_illumina_sample(self.conn, prs2)
        self.conn.commit()
        set_input_sample_do_not_use(self.conn, ins2)

        save_legacy_sample_id_map_csv(self.conn, str(self.out_path))

        expected = "illumina_sample_idx,Sample_Name\n1,S1\n"
        self.assertEqual(self.out_path.read_text(), expected)

    def test_save_legacy_sample_id_map_csv_replicates(self):
        # Replicates: prepped_sample.sample_name populated, so the per-
        # replicate alias appears as Sample_Name instead of orig_name
        project_idx, plate_idx, run_idx = self._seed_illumina_run()
        _, _, prs1 = _helpers.seed_sample_chain(
            self.conn,
            plate_idx,
            project_idx,
            run_idx,
            sample_name="origA",
            well="A1",
            prs_name="origA.A1",
        )
        _, _, prs2 = _helpers.seed_sample_chain(
            self.conn,
            plate_idx,
            project_idx,
            run_idx,
            sample_name="origB",
            well="A2",
            prs_name="origB.A2",
        )
        _helpers.seed_illumina_sample(self.conn, prs1)
        _helpers.seed_illumina_sample(self.conn, prs2)
        self.conn.commit()

        save_legacy_sample_id_map_csv(self.conn, str(self.out_path))

        expected = "illumina_sample_idx,Sample_Name\n1,origA.A1\n2,origB.A2\n"
        self.assertEqual(self.out_path.read_text(), expected)

    def test_save_legacy_sample_id_map_csv_ordering(self):
        # Output rows are ordered by illumina_sample_idx independent of
        # the underlying prepped_sample insertion order
        project_idx, plate_idx, run_idx = self._seed_illumina_run()
        _, _, prs_alpha = _helpers.seed_sample_chain(
            self.conn,
            plate_idx,
            project_idx,
            run_idx,
            sample_name="alpha",
            well="A1",
        )
        _, _, prs_beta = _helpers.seed_sample_chain(
            self.conn,
            plate_idx,
            project_idx,
            run_idx,
            sample_name="beta",
            well="A2",
        )
        # Insert illumina_sample for beta first so idx=1 is beta, idx=2 is alpha
        ils_first = _helpers.seed_illumina_sample(self.conn, prs_beta)
        ils_second = _helpers.seed_illumina_sample(self.conn, prs_alpha)
        self.conn.commit()
        self.assertEqual((ils_first, ils_second), (1, 2))

        save_legacy_sample_id_map_csv(self.conn, str(self.out_path))

        expected = "illumina_sample_idx,Sample_Name\n1,beta\n2,alpha\n"
        self.assertEqual(self.out_path.read_text(), expected)

    def test_save_legacy_sample_id_map_csv_no_illumina_samples(self):
        # A run with no illumina_sample rows must raise ValueError, reported
        # ahead of its nameless sample, which the map would never write
        project_idx, plate_idx, run_idx = self._seed_illumina_run()
        _helpers.seed_sample_chain(
            self.conn,
            plate_idx,
            project_idx,
            run_idx,
            sample_name=None,
            well="A1",
            biosample_accession="SAMN001",
        )
        self.conn.commit()

        with self.assertRaisesRegex(ValueError, r"no illumina_sample rows"):
            save_legacy_sample_id_map_csv(self.conn, str(self.out_path))


class TestLoadLegacyCsvInvisibleChars(unittest.TestCase):
    def test_load_legacy_csv_text_ignores_invisible_format_chars(self):
        # A leading byte-order mark, a zero-width space beside a section
        # label, or a row of only zero-width spaces does not hide structure
        src = (DATA_DIR / "good_standard_metagv90.csv").read_text()
        src_lines = src.splitlines(keepends=True)
        data_label_pos = next(
            i for i, line in enumerate(src_lines) if line.startswith("[Data]")
        )
        zwsp_row_lines = [
            *src_lines[: data_label_pos + 1],
            "\u200b,\u200b\n",
            *src_lines[data_label_pos + 1 :],
        ]
        variants = {
            "leading_bom": "\ufeff" + src,
            "zwsp_after_data_label": src.replace("[Data]", "[Data]\u200b", 1),
            "zwsp_only_row_in_data": "".join(zwsp_row_lines),
        }
        expected_conn = load_legacy_csv_text(src)
        try:
            expected_count = _helpers.count_input_samples(expected_conn)
        finally:
            expected_conn.close()
        for variant_name, text in variants.items():
            with self.subTest(variant=variant_name):
                conn = load_legacy_csv_text(text)
                try:
                    count = _helpers.count_input_samples(conn)
                finally:
                    conn.close()
                self.assertEqual(count, expected_count)


if __name__ == "__main__":
    unittest.main()
