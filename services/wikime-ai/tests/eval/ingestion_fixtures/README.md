# Ingestion Rebuild Frozen Ground-Truth Fixtures (`V1_053` Phase 0.2)

This directory contains 12 strictly synthetic, frozen JSON evaluation fixtures covering
every core invariant of the three-layer ingestion rebuild (`plan_v1_053_ingestion_rebuild.md`).
**Zero personal or private data is included.**

## Fixture Index

See [`manifest.json`](manifest.json) for the complete index and SHA-256 checksums.

## Schema Contract

Each fixture JSON freezes:

- `fixture_id`, `description`
- `sources[]`: `{ source_id, filename, mime_type, origin_type, content_or_spec }`
  (for `synthetic_docx` / `synthetic_pdf` specs, `content_or_spec.rendered_text` holds the exact
  text against which character/line offsets are verified)
- `expected_source_count`, `expected_rejected_count`, `expected_extraction_completeness`
- `expected_source_spans[]`: `{ span_id, source_id, char_start, char_end, line_start, line_end, text }`
  using 0-based half-open character offsets `[char_start, char_end)` and 1-based inclusive line numbers
- `expected_units[]`: `{ unit_id, source_id, span_id, unit_type, subject_scope, attributed_speaker, epistemic_status, stated_source_date, event_at, due_at, valid_from, valid_to, date_precision, raw_time_expression, publication_state, review_reason, is_link_only, superseded_by_unit_id, related_entities }`
- `expected_review_required`, `expected_review_reasons`
- `expected_index_parity`
- `natural_qa_assertions[]`
