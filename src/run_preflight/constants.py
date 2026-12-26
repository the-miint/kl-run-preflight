"""Shared string-literal constants for the package.

Centralises section names, column/field names, section format types,
platform strings, and other repeated literals so that each value is
defined in exactly one place.
"""

from typing import Literal

# ---------------------------------------------------------------------------
# SQLite path sentinels and file format markers
# ---------------------------------------------------------------------------

# Passed to sqlite3.connect to request a transient database held in RAM
# rather than a file on disk.
IN_MEMORY_PATH = ":memory:"

# SQLite database files begin with this 16-byte magic header (see https://sqlite.org/fileformat.html)
SQLITE_MAGIC = b"SQLite format 3\x00"


# ---------------------------------------------------------------------------
# Section names
# ---------------------------------------------------------------------------

SECTION_HEADER = "Header"
SECTION_DATA = "Data"
SECTION_BIOINFORMATICS = "Bioinformatics"
SECTION_CONTACT = "Contact"
SECTION_SAMPLE_CONTEXT = "SampleContext"
SECTION_READS = "Reads"
SECTION_SETTINGS = "Settings"


# ---------------------------------------------------------------------------
# Section format types (legacy_samplesheet_view.section_format values)
# ---------------------------------------------------------------------------

FORMAT_HEADER_KV = "header_kv"
FORMAT_VALUES_ONLY = "values_only"
FORMAT_TABULAR = "tabular"


# ---------------------------------------------------------------------------
# Header-section field names (key-value pairs in [Header])
# ---------------------------------------------------------------------------

FIELD_SHEET_TYPE = "SheetType"
FIELD_SHEET_VERSION = "SheetVersion"
FIELD_ASSAY = "Assay"
FIELD_INVESTIGATOR_NAME = "Investigator Name"
FIELD_EXPERIMENT_NAME = "Experiment Name"
FIELD_DATE = "Date"
FIELD_DESCRIPTION = "Description"
FIELD_IEM_FILE_VERSION = "IEMFileVersion"
FIELD_WORKFLOW = "Workflow"
FIELD_APPLICATION = "Application"
FIELD_CHEMISTRY = "Chemistry"

# Header keys that the omnibus_illumina_header view emits as hardcoded
# literals.  The DB does not store these values, so any deviating input
# would be silently replaced at round-trip; the validator rejects such
# files so the user is told at load time instead of producing wrong
# output later.
EXPECTED_ILLUMINA_HEADER_CONSTANTS: dict[str, str] = {
    FIELD_IEM_FILE_VERSION: "4",
    FIELD_WORKFLOW: "GenerateFASTQ",
    FIELD_APPLICATION: "FASTQ Only",
    FIELD_CHEMISTRY: "Default",
}


# ---------------------------------------------------------------------------
# Settings-section field names (key-value pairs in [Settings])
# ---------------------------------------------------------------------------

FIELD_REVERSE_COMPLEMENT = "ReverseComplement"
FIELD_MASK_SHORT_READS = "MaskShortReads"
FIELD_OVERRIDE_CYCLES = "OverrideCycles"
FIELD_FILE_FORMAT_VERSION = "FileFormatVersion"


# ---------------------------------------------------------------------------
# Tabular column names (shared across Data, Bioinformatics, Contact)
# ---------------------------------------------------------------------------

COL_SAMPLE_PROJECT = "Sample_Project"
COL_SAMPLE_NAME = "Sample_Name"
COL_SAMPLE_PLATE = "Sample_Plate"
COL_SAMPLE_WELL = "Sample_Well"
COL_SAMPLE_ID = "Sample_ID"
COL_QIITA_ID = "QiitaID"
COL_EMAIL = "Email"
COL_HUMAN_FILTERING = "HumanFiltering"
COL_FORWARD_ADAPTER = "ForwardAdapter"
COL_REVERSE_ADAPTER = "ReverseAdapter"
COL_BARCODES_ARE_RC = "BarcodesAreRC"
COL_LIBRARY_CONSTRUCTION_PROTOCOL = "library_construction_protocol"
COL_EXPERIMENT_DESIGN_DESCRIPTION = "experiment_design_description"
COL_CONTAINS_REPLICATES = "contains_replicates"


# ---------------------------------------------------------------------------
# Data-section column names (fields specific to [Data] rows)
# ---------------------------------------------------------------------------

COL_WELL_ID_384 = "well_id_384"
COL_WELL_DESCRIPTION = "Well_description"
COL_TOTAL_RNA_CONC = "total_rna_concentration_ng_ul"
COL_VOL_EXTRACTED_ELUTION = "vol_extracted_elution_ul"
COL_ORIG_NAME = "orig_name"
COL_DESTINATION_WELL_384 = "destination_well_384"
COL_LANE = "Lane"

# Illumina index columns
COL_I7_INDEX_ID = "I7_Index_ID"
COL_INDEX = "index"
COL_I5_INDEX_ID = "I5_Index_ID"
COL_INDEX2 = "index2"

# PacBio / TellSeq shared data column
COL_BARCODE_ID = "barcode_id"
# PacBio data columns
COL_TWIST_ADAPTOR_ID = "twist_adaptor_id"
COL_SYNDNA_IS_TWISTED = "syndna_is_twisted"
# absquant columns
COL_MASS_SYNDNA_INPUT = "mass_syndna_input_ng"
COL_EXTRACTED_GDNA_CONC = "extracted_gdna_concentration_ng_ul"
COL_SYNDNA_POOL_NUMBER = "syndna_pool_number"
# absquant shared column (required for all absquant capabilities)
COL_SEQUENCED_SAMPLE_GDNA_MASS = "sequenced_sample_gdna_mass_ng"
# absquant total-sample-input metric columns
COL_EXTRACTED_SAMPLE_MASS = "extracted_sample_mass_g"
COL_EXTRACTED_SAMPLE_VOLUME = "extracted_sample_volume_ul"
COL_EXTRACTED_SAMPLE_SURFACE_AREA = "extracted_sample_surface_area_cm2"

# Legacy CSV → DB column aliases.  Some legacy formats use different column
# names for the same underlying data.  Keys are the CSV header names; values
# are the canonical DB constant names used throughout this codebase.
# NOTE: the reconstruction views in schema.sql hard-code the reverse mapping
# (DB → CSV) in their column aliases.  If you change an entry here, update the
# corresponding view alias to match.
LEGACY_COLUMN_ALIASES: dict[str, str] = {
    "calc_mass_sample_aliquot_input_g": COL_EXTRACTED_SAMPLE_MASS,
    "sample_volume_ul": COL_EXTRACTED_SAMPLE_VOLUME,
    "sample_surface_area_cm2": COL_EXTRACTED_SAMPLE_SURFACE_AREA,
}


# ---------------------------------------------------------------------------
# SampleContext column names (lowercase, distinct from Data columns)
# ---------------------------------------------------------------------------

COL_SC_SAMPLE_NAME = "sample_name"
COL_SC_SAMPLE_TYPE = "sample_type"


# ---------------------------------------------------------------------------
# Internal / filter column (in SQL views but excluded from CSV output)
# ---------------------------------------------------------------------------

COL_RUN_IDX = "run_idx"


# ---------------------------------------------------------------------------
# Platform and instrument_type strings
# ---------------------------------------------------------------------------

PLATFORM_PACBIO = "PacBio"
PLATFORM_ILLUMINA = "Illumina"
SEQUENCER_PACBIO_REVIO = "Pacbio_Revio"
SEQUENCER_UNKNOWN = "Unknown"

# assay_type reference value for the EMP 16S amplicon prep template.
ASSAY_AMPLICON = "Amplicon"

# Internal registry label for the flat amplicon prep template. The sheet carries
# no SheetType of its own (unlike the omnibus sheets), so this tags its formats in
# legacy_samplesheet_format; the specific layout (v1/v2/v3) is resolved from the
# column header (see db.get_amplicon_format_for_header).
SHEET_TYPE_AMPLICON = "amplicon"

# EMP V4 forward primer (515F). Its presence marks the EMP 515f-barcoded protocol,
# whose Golay set is the reverse-complemented "515rcbc" set, so the demux treats
# the barcodes as reverse-complemented. Read at ingest to infer and store
# amplicon_run.barcodes_are_rc when the sheet has no BarcodesAreRC column (see
# db._barcodes_are_rc_for_primer).
EMP_515F_PRIMER = "GTGYCAGCMGCCGCGGTAA"

# The platform-specific per-sample kinds, one per ``<kind>_sample`` table.
# tellseq is a library prep sequenced on Illumina, not a platform of its own;
# each member is the lowercase table prefix from which the table, primary-key
# column, and run view names are derived by convention.
PlatformSpecificSampleKind = Literal["illumina", "pacbio", "tellseq"]

# The settable identifier columns of a project and of an input_sample; each
# member is the column name it sets.
ProjectIdentifierKind = Literal["bioproject_accession", "study_export_entity_id"]
InputSampleIdentifierKind = Literal[
    "biosample_accession", "biosample_export_entity_id", "matrix_tube_id"
]

# Alternative lookup keys a setter accepts, of which a caller supplies exactly
# one; each member is the lookup key's name.
ProjectLookupKey = Literal["project_name", "external_project_id", "project_idx"]
InputSampleIdentifierLookupKey = Literal["sample_name", "input_sample_idx"]
PacbioSampleLookupKey = Literal["sample_name", "pacbio_sample_idx"]

# Invisible characters stripped from a value's ends alongside whitespace: every
# Unicode 16.0 format (Cf) character in the Basic Multilingual Plane, plus NUL
INVISIBLE_FORMAT_CHARS = "\u00ad\u0600\u0601\u0602\u0603\u0604\u0605\u061c\u06dd\u070f\u0890\u0891\u08e2\u180e\u200b\u200c\u200d\u200e\u200f\u202a\u202b\u202c\u202d\u202e\u2060\u2061\u2062\u2063\u2064\u2066\u2067\u2068\u2069\u206a\u206b\u206c\u206d\u206e\u206f\ufeff\ufff9\ufffa\ufffb\x00"  # noqa: E501


# ---------------------------------------------------------------------------
# Sample-type strings (values in the sample_type reference table)
# ---------------------------------------------------------------------------

SAMPLE_TYPE_STANDARD = "standard"

# Dot-delimited token marking a sample (or replicate) as "do not use";
# detected case-insensitively in sample names during legacy ingest.
DO_NOT_USE_TOKEN = "donotuse"


# ---------------------------------------------------------------------------
# SampleContext type mappings (source value -> DB sample_type name)
# ---------------------------------------------------------------------------

CONTEXT_TYPE_CONTROL_BLANK = "control blank"
CONTEXT_TYPE_CONTROL_KATHAROSEQ = "control katharoseq"
DB_TYPE_EXTRACTION_BLANK = "extraction_blank"
DB_TYPE_KATHAROSEQ_POSITIVE = "katharoseq_cells_positive_control"

CONTEXT_TYPE_MAP = {
    CONTEXT_TYPE_CONTROL_BLANK: DB_TYPE_EXTRACTION_BLANK,
    CONTEXT_TYPE_CONTROL_KATHAROSEQ: DB_TYPE_KATHAROSEQ_POSITIVE,
}


# ---------------------------------------------------------------------------
# Check-function name strings (legacy_samplesheet_optional_columns)
# ---------------------------------------------------------------------------

# Values must use the `check_` prefix to flag them as function-handle
# strings rather than CSV column names — they are stored in the
# `check_function` field of legacy_samplesheet_optional_columns rows.
CHECK_CONTAINS_REPLICATES = "check_contains_replicates"
CHECK_CONTAINS_KATHAROSEQ = "check_contains_katharoseq"
CHECK_STATES_BARCODES_ARE_RC = "check_states_barcodes_are_rc"
CHECK_HAS_SEQUENCED_GDNA_MASS = "check_has_sequenced_gdna_mass"
CHECK_HAS_EXTRACTED_SAMPLE_MASS = "check_has_extracted_sample_mass"
CHECK_HAS_EXTRACTED_SAMPLE_VOLUME = "check_has_extracted_sample_volume"
CHECK_HAS_EXTRACTED_SAMPLE_SURFACE_AREA = "check_has_extracted_sample_surface_area"


# ---------------------------------------------------------------------------
# Update / audit table and column names
# ---------------------------------------------------------------------------

# Tables
TABLE_INPUT_SAMPLE = "input_sample"
TABLE_PREPPED_SAMPLE = "prepped_sample"
TABLE_ILLUMINA_SAMPLE = "illumina_sample"
TABLE_TELLSEQ_SAMPLE = "tellseq_sample"
TABLE_PACBIO_SAMPLE = "pacbio_sample"
TABLE_ILLUMINA_RUN = "illumina_run"
TABLE_PROJECT = "project"
TABLE_CHANGE_LOG = "change_log"

# Columns mutated by UPDATE statements
DB_COL_BIOPROJECT_ACCESSION = "bioproject_accession"
DB_COL_BIOSAMPLE_ACCESSION = "biosample_accession"
DB_COL_LANE = "lane"
DB_COL_MASK_SHORT_READS = "mask_short_reads"
DB_COL_OVERRIDE_CYCLES = "override_cycles"
DB_COL_PROJECT_NAME = "project_name"
DB_COL_EXTERNAL_PROJECT_ID = "external_project_id"
DB_COL_DO_NOT_USE = "do_not_use"
DB_COL_SMRT_CELL_WELL_SAMPLE_ID = "smrt_cell_well_sample_id"
DB_COL_MOVIE_CONTEXT_ID = "movie_context_id"

# Resolution key column: effective Sample_Name exposed by the sample views
DB_COL_SAMPLE_NAME = "sample_name"

# Primary-key index column names referenced by UPDATE statements
DB_COL_INPUT_SAMPLE_IDX = "input_sample_idx"
DB_COL_PREPPED_SAMPLE_IDX = "prepped_sample_idx"
DB_COL_ILLUMINA_SAMPLE_IDX = "illumina_sample_idx"
DB_COL_TELLSEQ_SAMPLE_IDX = "tellseq_sample_idx"
DB_COL_PACBIO_SAMPLE_IDX = "pacbio_sample_idx"
DB_COL_RUN_IDX = "run_idx"
DB_COL_PROJECT_IDX = "project_idx"

# Field names and separators of the input-sample locator
LOCATOR_FIELD_INPUT_SAMPLE_IDX = "input_sample_idx"
LOCATOR_FIELD_RUN = "run"
LOCATOR_FIELD_PLATE = "plate"
LOCATOR_SEPARATOR = ";"
LOCATOR_KEY_VALUE_SEPARATOR = "="

# Error categories and per-row labels for reported data violations
ERR_CATEGORY_INVARIANT = "control / project_idx invariant violation"
ERR_CATEGORY_MISSING_IDENTIFIER = "missing required identifier"
ERR_CATEGORY_MISSING_ORIG_NAME = "missing orig_name"
ERR_CATEGORY_MISSING_SAMPLE_NAME = "missing sample name"
ERR_CATEGORY_UNPLACED_INPUT_SAMPLE = "input sample not on the compression plate"
LABEL_STANDARD_NO_PROJECT = "standard sample_type with NULL project_idx"
LABEL_NONSTANDARD_WITH_PROJECT = "non-standard sample_type with non-NULL project_idx"
LABEL_NO_EFFECTIVE_SAMPLE_NAME = "no effective sample name"
LABEL_NO_INPUT_SAMPLE_NAME = "input sample has no sample name"
LABEL_NO_COMPRESSION_SAMPLE = "no compression_sample row"


# ---------------------------------------------------------------------------
# Reserved reconstruction-view columns
# ---------------------------------------------------------------------------

# Columns a reconstruction view may carry for the pipeline's own use and that
# never reach the output: run_idx scopes a query to one run, and
# prepped_sample_idx identifies the row for a view that emits no printable key
# of its own. Introspection strips both from a view's column list.
RESERVED_VIEW_COLUMNS: frozenset[str] = frozenset(
    {COL_RUN_IDX, DB_COL_PREPPED_SAMPLE_IDX}
)


# ---------------------------------------------------------------------------
# Amplicon prep-template Data column names
# ---------------------------------------------------------------------------

# Run-constant prep facts; the wet lab does not mix primers within a run.
COL_AMPLICON_PRIMER = "primer"
COL_AMPLICON_LINKER = "linker"
COL_AMPLICON_TARGET_GENE = "target_gene"
COL_AMPLICON_TARGET_SUBFRAGMENT = "target_subfragment"
COL_AMPLICON_PCR_PRIMERS = "pcr_primers"
COL_AMPLICON_SEQUENCING_METH = "sequencing_meth"

# Per-sample amplicon facts.
COL_AMPLICON_BARCODE = "barcode"
COL_MATRIX_TUBE_ID = "TubeCode"
COL_KATHAROSEQ_RACK_ID = "Kathseq_RackID"
COL_KATHAROSEQ_NUMBER_OF_CELLS = "number_of_cells"

# Plate-constant prep facts, carried on input_plate.
COL_PRIMER_PLATE = "primer_plate"
COL_PLATING = "plating"
COL_EXTRACTIONKIT_LOT = "extractionkit_lot"
COL_EXTRACTION_ROBOT = "extraction_robot"
COL_PLATEMAP_GENERATION_DATE = "platemap_generation_date"
COL_PLATE_CONTENTS_DESCRIPTION = "experiment_design_description"

COL_CONTROL_DESCRIPTION = "control_description"

# The prep template's control_description value for each SampleContext type;
# a standard sample carries an empty value.
CONTROL_DESCRIPTION_FOR_CONTEXT_TYPE: dict[str | None, str] = {
    CONTEXT_TYPE_CONTROL_BLANK: "negative_control",
    CONTEXT_TYPE_CONTROL_KATHAROSEQ: "positive_control",
    None: "",
}

# The 96-well input-plate position, which only the prep template records; the
# omnibus formats carry no such column and leave input_sample.well NULL.
COL_WELL_ID_96 = "well_id_96"

# The instrument a sheet names, overriding its format's declared default.
COL_INSTRUMENT_MODEL = "instrument_model"
