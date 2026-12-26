-- Let an amplicon prep template state its barcode orientation.
--
-- A BarcodesAreRC column, optional on the three amplicon layouts, sets
-- amplicon_run.barcodes_are_rc directly; without it the value is inferred from
-- the primer as before (db._barcodes_are_rc_for_primer). barcodes_are_rc_stated
-- records which of the two happened, so a sheet that stated the column writes
-- it back and one that did not still omits it. Rows already stored were all
-- inferred, which the column's default records.
--
-- The views reading amplicon_run are dropped and recreated with the new column,
-- since SQLite cannot alter a view in place.

ALTER TABLE amplicon_run ADD COLUMN barcodes_are_rc_stated BOOLEAN NOT NULL DEFAULT 0;

DROP VIEW amplicon_v1_data;
DROP VIEW amplicon_v2_data;
DROP VIEW amplicon_v3_data;
DROP VIEW amplicon_data_base;

CREATE VIEW amplicon_data_base AS
    SELECT cs.run_idx,
        prs.prepped_sample_idx,
        psn.sample_name AS "sample_name",
        a.barcode AS "barcode",
        ar.primer AS "primer",
        ar.linker AS "linker",
        ar.pcr_primers AS "pcr_primers",
        ar.sequencing_meth AS "sequencing_meth",
        ar.target_gene AS "target_gene",
        ar.target_subfragment AS "target_subfragment",
        ip.primer_plate AS "primer_plate",
        ip.plating AS "plating",
        ip.extractionkit_lot AS "extractionkit_lot",
        ip.extraction_robot AS "extraction_robot",
        ip.plate_name AS "sample_plate",
        psp.project_name AS "project_name",
        ins.sample_name AS "orig_name",
        prs.well_description AS "well_description",
        p.library_construction_protocol AS "library_construction_protocol",
        cs.compression_well AS "well_id_384",
        cs.compression_well AS "well_id",
        ins.well AS "well_id_96",
        ip.plate_contents_description AS "experiment_design_description",
        sr.instrument_type AS "instrument_model",
        sr.external_run_id AS "runid",
        ins.matrix_tube_id AS "TubeCode",
        CASE st.name
            WHEN 'extraction_blank' THEN 'negative_control'
            WHEN 'katharoseq_cells_positive_control' THEN 'positive_control'
            ELSE ''
        END AS "control_description",
        ip.platemap_generation_date AS "platemap_generation_date",
        ip.elution_vol AS "vol_extracted_elution_ul",
        ks.rack_id AS "Kathseq_RackID",
        ks.number_of_cells AS "number_of_cells",
        ar.barcodes_are_rc AS "BarcodesAreRC"
    FROM prepped_sample prs
    JOIN compression_sample cs ON prs.compression_sample_idx = cs.compression_sample_idx
    JOIN input_sample ins ON cs.input_sample_idx = ins.input_sample_idx
    JOIN input_plate ip ON ins.input_plate_idx = ip.input_plate_idx
    JOIN sample_type st ON ins.sample_type_idx = st.sample_type_idx
    JOIN processing_run sr ON cs.run_idx = sr.run_idx
    JOIN amplicon_run ar ON sr.run_idx = ar.run_idx
    JOIN amplicon_sample a ON prs.prepped_sample_idx = a.prepped_sample_idx
    JOIN prepped_sample_name psn ON prs.prepped_sample_idx = psn.prepped_sample_idx
    JOIN prepped_sample_project psp ON prs.prepped_sample_idx = psp.prepped_sample_idx
    JOIN project p ON psp.project_idx = p.project_idx
    LEFT JOIN katharoseq_sample ks ON ins.input_sample_idx = ks.input_sample_idx;

CREATE VIEW amplicon_v1_data AS
    SELECT run_idx, prepped_sample_idx, "sample_name", "barcode", "primer", "linker", "pcr_primers",
        "sequencing_meth", "target_gene", "target_subfragment", "primer_plate",
        "plating", "extractionkit_lot", "extraction_robot", "sample_plate",
        "project_name", "orig_name", "well_description",
        "library_construction_protocol", "well_id_384", "well_id_96",
        "experiment_design_description", "instrument_model", "runid",
        "TubeCode", "control_description", "platemap_generation_date",
        "vol_extracted_elution_ul", "Kathseq_RackID", "number_of_cells", "BarcodesAreRC"
    FROM amplicon_data_base;

CREATE VIEW amplicon_v2_data AS
    SELECT run_idx, prepped_sample_idx, "sample_name", "barcode", "primer", "linker", "pcr_primers",
        "sequencing_meth", "target_gene", "target_subfragment", "primer_plate",
        "plating", "extractionkit_lot", "extraction_robot", "sample_plate",
        "project_name", "orig_name", "well_description",
        "library_construction_protocol", "well_id", "well_id_96",
        "experiment_design_description", "instrument_model", "runid",
        "Kathseq_RackID", "number_of_cells", "BarcodesAreRC"
    FROM amplicon_data_base;

CREATE VIEW amplicon_v3_data AS
    SELECT run_idx, prepped_sample_idx, "sample_name", "barcode", "primer", "linker", "pcr_primers",
        "sequencing_meth", "target_gene", "target_subfragment", "primer_plate",
        "plating", "extractionkit_lot", "extraction_robot", "sample_plate",
        "project_name", "orig_name", "well_description",
        "library_construction_protocol", "well_id_384", "well_id_96",
        "experiment_design_description", "instrument_model", "runid",
        "TubeCode", "platemap_generation_date",
        "vol_extracted_elution_ul", "Kathseq_RackID", "number_of_cells", "BarcodesAreRC"
    FROM amplicon_data_base;

INSERT INTO legacy_samplesheet_optional_columns VALUES
    (15, 'Data', 'barcode_orientation', 'BarcodesAreRC',
     'check_states_barcodes_are_rc', NULL),
    (16, 'Data', 'barcode_orientation', 'BarcodesAreRC',
     'check_states_barcodes_are_rc', NULL),
    (17, 'Data', 'barcode_orientation', 'BarcodesAreRC',
     'check_states_barcodes_are_rc', NULL);
