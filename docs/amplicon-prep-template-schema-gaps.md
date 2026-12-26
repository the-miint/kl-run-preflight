# Amplicon prep template — what we store, and what's deferred

The EMP amplicon prep template is a flat, tab-delimited sheet (one row per
sample), unlike the sectioned Illumina/PacBio omnibus sheets. It is **free-form**:
studies vary the column set and order. It loads through the same parse → validate
→ populate → reconstruct path as the omnibus sheets.

## Formats and resolution

The sheet carries no `SheetType`, so its layout is resolved from the column header
(`db.get_amplicon_format_for_header`, widest typed-column match). Three layouts
are registered, spanning the real variety seen so far:

| Format | 384-well | Distinguishing columns |
|---|---|---|
| `amplicon` v1 | `well_id_384` | tube + plate tier + `control_description` |
| `amplicon` v2 | `well_id` | narrow — no tube/plate-detail tier |
| `amplicon` v3 | `well_id_384` | wide **without** `control_description` |

`control_description` is derived from `sample_type`, so its presence can't be a
data-based optional — it distinguishes v1 from v3. `Kathseq_RackID` /
`number_of_cells` are an optional group on all three. A new layout that no
registered format matches raises at load, naming its header — register another
format (a small, expected treadmill).

Recognised columns are typed into their schema homes (see the `amplicon_v{1,2,3}_data`
views in `sql/schema.sql` for the authoritative column→home mapping); every other
column round-trips **verbatim** via `legacy_extra_column`. Round-trip is
**data-exact** — same column set and per-row values; a flat sheet's reconstruction
emits a canonical column order and does not preserve the source's order.

## Deferred

- **More amplicon assays.** `barcodes_are_rc` is stored on `amplicon_run`. A
  sheet may state it in an optional `BarcodesAreRC` column (True/False, the same
  on every row); without that column it is inferred from the primer at ingest
  (`db._barcodes_are_rc_for_primer`), where only the EMP 515f assay is
  recognised and any other primer raises. `amplicon_run.barcodes_are_rc_stated`
  records which source applied, so the column is written back only for a sheet
  that had it. Recognising another assay from its primer alone means extending
  that mapping (and the format registry).

## Qiita handoff (barcode roster)

Qiita's golay-demux needs a per-sample `(prep_sample_idx, barcode,
barcodes_are_rc)` roster. Qiita mints `prep_sample.idx` from a `biosample_idx`, so
the bridge is a **biosample external ID**, not a shared idx: preflight
`sample_name` / input_sample external ID → Qiita biosample → `prep_sample.idx`.
Flow: register the study's biosamples in Qiita → write external IDs back into
the preflight DB (`set_input_sample_identifier`) → at submit, read
`get_amplicon_sample_info` (its `AmpliconSampleRow` carries `barcode` and
`barcodes_are_rc`) and join on any external ID the sample's `biosample` record
carries (`biosample_accession`, `biosample_export_entity_id`, or
`matrix_tube_id`).
