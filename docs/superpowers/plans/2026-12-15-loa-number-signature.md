# LoA Preview Number, Separate Signature, Journal Images Implementation Plan

> **For agentic workers:** REQUIRED SUB-SKILL: Use superpowers:subagent-driven-development or superpowers:executing-plans to implement this plan task-by-task. Steps use checkbox (`- [ ]`) syntax for tracking.

**Goal:** The LoA preview shows the number it will get, the chief editor's signature is stored separately and filled into a `{{signature}}` placeholder, and journal images work on any storage backend.

**Architecture:** A read-only number peek shares a formatter with the real allocator. `{{signature}}` is injected as an inline image exactly like the existing verification QR. Journal images are read through `file_storage.read_file`.

**Tech Stack:** Python 3, SQLAlchemy 2, lxml (DOCX XML), reportlab, Streamlit, pytest.

**Spec:** `docs/superpowers/specs/2026-12-15-loa-number-signature-design.md`

## Global Constraints

- No new DB columns; no watermark or DRAFT text in the preview PDF.
- Peek must never write to `document_sequences`.
- A template without `{{signature}}` must render exactly as before.
- Signature upload: PNG/JPG only, max 1 MB (1048576 bytes), stored under kind `signatures`.
- Signature box: 40 x 16 mm, aspect ratio kept.
- Never commit a real signature image; sample images in tests are generated in code.
- Run tests with `/tmp/claude-0/s/664788176246/scratchpad/venv/bin/python -m pytest -q` (baseline: 176 passed). Call it `PYTEST` below.

## Review Focus

- Number peek on a journal/year with no sequence row yet returns sequence 1 (Task 2).
- Peek after an LoA was issued returns the following number; two peeks in a row are identical (Task 2).
- Journal has a signature file reference that no longer exists / storage outage: preview still renders with a warning, issuance refuses with a clear message, no traceback (Task 4).
- Template has `{{signature}}` more than once or inside a table cell: both filled, no leftover text (Task 3).
- JPEG signature (not only PNG) embeds with the right content type (Task 3).
- Invoice/receipt PDF with a `supabase:` logo/QRIS/stamp/signature shows the image (Task 1).

---

### Task 1: Journal images readable from any storage; signature upload helper

**Files:**
- Modify: `services/core.py` (`_optional_image`, QRIS block ~404, logo ~446, `store_private_upload` neighbours), `services/file_storage.py` (allow kind `signatures`), `app.py` (Settings signature upload)
- Test: `tests/test_journal_images.py`

**Interfaces:**
- Consumes: `read_file`, `put_file`, `StoredFileError` from `services.file_storage`.
- Produces:
  - `services.core.read_journal_image(ref: str | None) -> bytes | None` (None for empty/missing/unreadable; never raises).
  - `services.core.store_signature_upload(filename: str, content: bytes) -> str` — raises `BusinessRuleError` unless suffix in `.png/.jpg/.jpeg`, magic bytes match, and `0 < len <= 1048576`; returns the reference (`put_file("signatures", ...)`).
  - `_optional_image(ref, width, height)` keeps its signature but now reads via `read_journal_image`.
  - `file_storage._KINDS` gains `"signatures"` (key regex too).

- [ ] **Step 1: Write failing tests** in `tests/test_journal_images.py` (fake client fixture as in `tests/test_file_storage_wiring.py`; generate PNG bytes with Pillow in the test):
  - `test_read_journal_image_local_supabase_and_missing`: local path -> bytes; `supabase:signatures/<hex>.png` via fake -> bytes; missing/`None`/storage error -> `None`.
  - `test_optional_image_renders_supabase_ref`: `_optional_image("supabase:signatures/...png", 40*mm, 16*mm)` is a reportlab `Image`, not a `Spacer`.
  - `test_invoice_pdf_includes_supabase_logo`: journal with `logo_path` = supabase ref (fake client holds a PNG); `generate_invoice_pdf` output PDF contains an image XObject (check with `pypdf`: any page `/XObject` with `/Subtype /Image`).
  - `test_store_signature_upload_accepts_png_and_jpg`, `..._rejects_pdf_extension`, `..._rejects_wrong_magic_bytes`, `..._rejects_over_1mb`.
  - `test_signature_upload_supabase_ref_prefix`: ref matches `^supabase:signatures/[0-9a-f]{32}\.png$`.
- [ ] **Step 2: Run** `PYTEST tests/test_journal_images.py -q`. Expected: FAIL.
- [ ] **Step 3: Implement.** In `core.py` replace the three `Path(x).is_file()` image sites (QRIS check at ~404, logo ~446, `_optional_image`) with `read_journal_image` and `reportlab.platypus.Image(io.BytesIO(bytes), ...)`; add `store_signature_upload`; add `"signatures"` to `file_storage` kinds/regex. In `app.py` Settings, use `store_signature_upload` for the signature field only (other images keep `store_private_upload`), and show "Tanda tangan tersimpan"/"Belum ada tanda tangan" under the uploader.
- [ ] **Step 4: Run** full `PYTEST -q`. Expected: all pass.
- [ ] **Step 5: Commit** `git add -A services app.py tests/test_journal_images.py && git commit -m "Read journal images through file storage; add signature upload"`

---

### Task 2: Number peek and preview number

**Files:**
- Modify: `services/core.py` (`next_document_number`, `generate_loa_preview`), `app.py` (LoA page caption)
- Test: `tests/test_loa_number_preview.py`

**Interfaces:**
- Produces:
  - `services.core.peek_next_document_number(session: Session, journal: Journal, document_type: DocumentType, issue_date: date) -> str` — read-only.
  - `next_document_number` and the peek share `_format_document_number(journal, document_type, issue_date, value: int) -> str` (extracted from the existing formatting block).

- [ ] **Step 1: Write failing tests** (reuse `session`, `records`, `fake_loa_renderer` imported from `test_core`; replace `core._generate_template_loa` with a capturing fake to read `document_number`):
  - `test_peek_without_sequence_row_returns_one_and_writes_nothing`: result matches the journal's format with sequence 1 (`001/SK/TEST/<roman>/<year>`); `DocumentSequence` row count stays 0.
  - `test_peek_twice_is_identical_and_equals_next_issued_number`: two peeks equal; `issue_loa(...).document_number` equals them.
  - `test_peek_after_issue_is_next_number`: after one issue, peek ends `002/...`.
  - `test_preview_passes_peeked_number_to_renderer`: `generate_loa_preview` calls the renderer with `document_number == peek(...)` and `!= "DRAFT PREVIEW — NOT ISSUED"`; sequence still unchanged afterwards.
- [ ] **Step 2: Run** `PYTEST tests/test_loa_number_preview.py -q`. Expected: FAIL.
- [ ] **Step 3: Implement** as in Interfaces. Peek: `select(DocumentSequence.current_value)` for (journal, type, year) with `scalar` default 0, `+1`. In `app.py`, under the preview PDF, show `st.caption(f"Nomor perkiraan: {peek...}. Belum dipesan; dapat berubah bila LoA lain terbit lebih dulu.")` using the same printed date year.
- [ ] **Step 4: Run** full `PYTEST -q`. Expected: all pass.
- [ ] **Step 5: Commit** `git add -A services app.py tests/test_loa_number_preview.py && git commit -m "Show the upcoming LoA number in the preview"`

---

### Task 3: `{{signature}}` placeholder in DOCX generation

**Files:**
- Modify: `services/docx_templates.py`, `services/template_service.py` (allowed sources + default mapping), `services/core.py` (`_loa_context` adds `"signature": ""`)
- Test: `tests/test_docx_signature.py`

**Interfaces:**
- Produces:
  - `docx_templates.inject_signature(docx_path: str | Path, image_bytes: bytes, *, width_mm: int = 40, height_mm: int = 16) -> int` — replaces every `{{signature}}` placeholder (body, tables) with an inline image scaled to fit the box keeping aspect ratio; returns how many it filled; raises `TemplateError` for unsupported image bytes (only PNG/JPEG).
  - `generate_from_template(..., signature_image: bytes | None = None)`: with an image, `signature` is excluded from text replacement and injected; without, `{{signature}}` is replaced by an empty string.
  - `"signature"` is an allowed mapping source and appears in default mappings.

- [ ] **Step 1: Write failing tests** (build minimal DOCX files with `python-docx` in `tmp_path`; Pillow-generated PNG and JPEG bytes):
  - `test_inject_signature_png_embeds_image_and_removes_placeholder`: output zip has `word/media/signature*.png`, `document.xml` contains `<w:drawing` and no `{{signature}}`; content-types has png default.
  - `test_inject_signature_jpeg_uses_jpeg_content_type`.
  - `test_signature_in_table_cell_and_repeated_placeholder_both_filled`: two placeholders (one in a table cell) -> returns 2, no leftover text.
  - `test_inject_signature_keeps_aspect_ratio_inside_box`: a 400x100 image yields `extent cx` <= 40 mm in EMU and `cy/cx == 100/400`.
  - `test_inject_signature_rejects_non_image_bytes`: raises `TemplateError`.
  - `test_generate_from_template_without_image_blanks_placeholder`: template with `{{signature}}` and no image renders (converter faked or `output_pdf=None`), no `Unresolved template placeholders` error.
  - `test_signature_is_an_allowed_mapping_source`: `save_field_mapping` accepts `"signature": "signature"`.
- [ ] **Step 2: Run** `PYTEST tests/test_docx_signature.py -q`. Expected: FAIL.
- [ ] **Step 3: Implement** by generalising the existing QR drawing helpers: a shared inline-picture XML builder (distinct `docPr` id, media name `signature.<ext>`), relationship id allocation as in `inject_verification_qr`, and content-type defaults for `png`/`jpeg`. Find placeholders with the same paragraph scan used for the QR, but loop over all matches.
- [ ] **Step 4: Run** full `PYTEST -q`. Expected: all pass.
- [ ] **Step 5: Commit** `git add -A services tests/test_docx_signature.py && git commit -m "Support a {{signature}} image placeholder in LoA templates"`

---

### Task 4: Wire the journal signature into LoA preview and issuance; sample templates

**Files:**
- Modify: `services/core.py` (`_generate_template_loa`, `issue_loa`), `app.py` (preview warning), `README.md`
- Create: `scripts/add_signature_placeholder.py`, `templates/loa/jasens/v2/Draft_LoA_JASENS_signature.docx`, `templates/loa/elkolind/v2/LoA Elkolind-2026_signature.docx`
- Test: `tests/test_loa_signature_flow.py`

**Interfaces:**
- Consumes: `read_journal_image` (Task 1), `peek_next_document_number` (Task 2), `inject_signature`/`signature_image` (Task 3).
- Produces: `_generate_template_loa(...)` reads `journal.signature_path` via `read_journal_image` and passes `signature_image` into `generate_from_template`; `issue_loa` raises `BusinessRuleError("Unggah tanda tangan chief editor di Settings sebelum menerbitkan LoA.")` when the template contains `{{signature}}` and no signature bytes are readable; `scripts/add_signature_placeholder.py SRC DST "<editor name>"` inserts a paragraph `{{signature}}` before the first paragraph containing the name and saves DST.

- [ ] **Step 1: Write failing tests** (fixtures from `test_core`; a signature-bearing template built with python-docx; fake converter where the PDF is not needed):
  - `test_preview_embeds_signature_when_journal_has_one`: preview DOCX contains a signature image.
  - `test_preview_without_signature_still_renders_blank`: no exception, no placeholder text, preview result returned.
  - `test_issue_refuses_when_template_has_placeholder_but_no_signature`: `BusinessRuleError` with the message above; no `LoADocument`, no sequence consumed (`session.rollback()` then count).
  - `test_issue_succeeds_with_signature`: issued DOCX embeds the image.
  - `test_storage_outage_for_signature_blocks_issue_not_preview`: `read_journal_image` returns None because storage raised -> same refusal on issue, preview OK.
  - `test_template_without_placeholder_unaffected`: existing fixture template issues exactly as before (no new refusal).
  - `test_add_signature_placeholder_script_inserts_paragraph_before_name`: run the script function on a generated docx; the new paragraph index is just before the name paragraph.
- [ ] **Step 2: Run** `PYTEST tests/test_loa_signature_flow.py -q`. Expected: FAIL.
- [ ] **Step 3: Implement.** Detect "template contains `{{signature}}`" via `extract_placeholders` on the materialised template. On the LoA page show `st.warning` under the preview when the template has the placeholder and no signature is on file. Run the script on the two shipped templates to create the v2 copies (editor-name anchor: "Ratna Ika Putri" for JASENS; inspect the ELKOLIND file for its editor name and use it); open both v2 files' preview PDF once via the real converter if LibreOffice exists, otherwise state that visual check is pending. Add a README section: where to upload the signature, how to upload the v2 template as a new version, and that real signatures are never committed.
- [ ] **Step 4: Run** full `PYTEST -q`. Expected: all pass.
- [ ] **Step 5: Commit** `git add -A services app.py scripts templates README.md tests/test_loa_signature_flow.py && git commit -m "Fill the journal signature into LoA preview and issuance"`

---

## Self-review

- Spec coverage: preview number (Task 2), `{{signature}}` placeholder (Task 3), wiring + issuance refusal + templates (Task 4), private signature upload and the journal-image regression fix (Task 1). Non-goals (watermark, reservation, per-journal size) absent.
- Types: `read_journal_image`, `store_signature_upload` (Task 1) used in Task 4; `peek_next_document_number` (Task 2) used by app caption; `inject_signature` / `signature_image` (Task 3) used in Task 4.
- Review Focus items map to named tests in Tasks 1-4.
