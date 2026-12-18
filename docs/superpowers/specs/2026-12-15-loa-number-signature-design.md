# LoA preview number, separate signature, journal images on any storage (design)

Status: awaiting approval. Date: 2026-12-15.

## Intent
Admins want the LoA preview to look like the real letter, including its letter
number, and the chief editor's signature to be stored apart from the Word
template so the template can be replaced without re-editing the signature.

## Goals
1. **Preview shows the number the LoA will get.** A read-only "peek" of the next
   number (current sequence + 1, same journal/type/year, same format string)
   is passed to the template instead of `DRAFT PREVIEW — NOT ISSUED`.
   The admin screen says the number is an estimate, not reserved.
2. **Signature kept apart from the template.** New placeholder `{{signature}}`
   in the Word template is replaced by the journal's signature image (the
   existing "Editor signature" upload in journal Settings), in preview and in
   issued LoAs. Works for both ELKOLIND and JASENS.
3. **Signature stored privately.** Uploads go through `file_storage`
   (Supabase private bucket when configured), image types only (PNG/JPG), 1 MB max.
4. **Fix: journal images (logo, QRIS, stamp, signature) must be readable from any
   storage.** Since the Supabase storage change, a Settings upload of these
   becomes a `supabase:` reference that the invoice/receipt PDF code
   (`Path(...).is_file()`) cannot open, so those images silently disappear
   from invoice and receipt PDFs. Reading must go through `file_storage.read_file`.

## Non-goals / anti-goals
- No reservation of numbers (no gaps from abandoned previews). The number is
  only consumed on issuance, as today.
- No watermark or "DRAFT" text in the preview PDF (decision: number only).
- No new DB columns; `Journal.signature_path` keeps holding the reference.
- Template files without `{{signature}}` keep working unchanged.
- Signature size/position is not configurable per journal: fixed box 40 x 16 mm,
  aspect ratio kept, position decided by where `{{signature}}` sits in the template.

## Constraints
- Placeholder rules: every placeholder in a template must be mapped
  (`save_field_mapping`); `signature` becomes a known source like `verification_qr`.
- Like `{{verification_qr}}`, `{{signature}}` must not be text-replaced before the
  image is injected.
- Numbers on issuance still come from `next_document_number` (row-locked); the
  peek must never write.
- The repo is being made private, but signature images must still never be committed.

## Approaches considered
A. **Placeholder `{{signature}}` + image injection (chosen).** Same pattern the
   code already uses for the verification QR. Signature stays outside the template.
B. Overlay the signature on the PDF after conversion. Needs coordinates per
   template and breaks when the layout changes. Rejected.
C. Keep the signature inside the Word file. What exists today; contradicts the request.

## Design
- `services/core.py`: `peek_next_document_number(session, journal, document_type,
  issue_date) -> str`; shares one formatter with `next_document_number`.
  `generate_loa_preview` uses it. If the journal's format string is invalid the
  existing error is raised.
- `services/docx_templates.py`: `inject_signature(docx_path, image_bytes, *,
  width_mm=40, height_mm=16)`; `generate_from_template(..., signature_image=None)`.
  If the template has `{{signature}}` and an image is given, inject it; if no image,
  remove the placeholder (blank) so preview still renders.
- `services/core.py` issuance: if the active template contains `{{signature}}`
  and the journal has no readable signature, `issue_loa` refuses with a clear
  message. Preview shows a warning instead.
- `services/core.py`: `store_signature_upload(filename, content) -> str`
  (PNG/JPG signature check, <= 1 MB, kind `signatures`); `read_journal_image(ref)
  -> bytes | None` used by invoice/receipt PDF code.
- `services/template_service.py`: add `signature` to allowed mapping sources and
  default mapping; context gets `"signature": ""`.
- UI (`app.py`): LoA page shows "Nomor perkiraan: ..." under the preview;
  Settings uses `store_signature_upload` for the signature field and shows
  whether a signature is on file.
- Templates: ship JASENS and ELKOLIND copies with `{{signature}}` inserted above
  the editor's name, for upload as a new template version.

## Testing
Peek does not change the sequence and equals the number issued next; preview
passes the peeked number to the renderer; injected DOCX contains the image and
no leftover placeholder; missing signature blocks issuance but not preview;
legacy local-path and `supabase:` journal images both render in invoice PDFs;
signature upload rejects non-image and oversize files.

## Left to the builder
Exact wording of Indonesian/English admin messages, docPr ids, image media names.
