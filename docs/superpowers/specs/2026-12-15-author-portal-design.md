# Author portal, per-journal theme, durable file storage (design)

Status: awaiting approval. Date: 2026-12-15.

## Intent
Authors should handle their own payment proof and LoA without the admin
relaying files by chat. The author-facing pages should feel like the
Theneeds.mlg shop app (rounded white cards, colored status chips, a summary
card on top, bottom navigation). Each journal has its own accent colour:
ELKOLIND green, JASENS purple.

## Goals
1. Per-journal theme (accent colour follows the selected journal / the
   journal of the author's invoice).
2. Author portal at the existing `/payment/<token>` link, restyled as
   "Pesanan Saya": invoice summary card, status chip (Belum bayar,
   Menunggu verifikasi, Lunas, Ditolak), proof-upload form, LoA tab.
3. Author downloads the LoA PDF themselves once the invoice is PAID.
   The download is open for 7 days from payment verification
   (`Payment.verified_at`), shows "tersedia X hari lagi", then the button
   disappears. The LoA record and PDF are NOT deleted (decision: option a),
   so the QR verification page keeps working. Admin can still download.
4. Proof uploads and generated LoA PDFs live in a private Supabase Storage
   bucket instead of the app's local disk (ephemeral on Streamlit Cloud).

## Non-goals / anti-goals
- No deletion of LoA documents or their verification records.
- No automatic PAID: an admin still verifies the proof.
- No admin "extend window" button (window is derived, so no schema change;
  add later if needed).
- No redesign of admin pages beyond the accent colour and a cleaner palette.
- No change to numbering, QR, invoice or receipt generation logic.

## Constraints (from the existing code)
- Author access is by hashed token, 90-day expiry (`find_invoice_by_author_token`).
  The portal must keep that as the only credential.
- `RevisionStorage` already has a Supabase REST client with a private-bucket
  check (`services/revision_storage.py`). Reuse its pattern rather than add
  a dependency.
- `init_database` only runs `create_all`; it never alters existing tables, so
  this design avoids new columns.
- DB columns `Payment.proof_path`, `LoADocument.pdf_path` hold strings. Old
  rows hold local paths; new rows hold a `supabase:<key>` reference. Readers
  must handle both.
- Network in the dev sandbox does not reach supabase.co: Supabase code is
  tested with a fake transport; real bucket is verified by the owner.

## Approaches considered
A. **Generalise storage + portal in `app.py` (chosen).** One small
   `services/file_storage.py` (local and Supabase backends, same interface),
   a `services/theme.py` (palette per journal + CSS), portal rewritten in
   place. Trade-off: `app.py` is already 1,883 lines; new UI code goes in a
   new module `author_portal.py` called from `app.py` to avoid growing it.
B. Separate author Streamlit app sharing the DB. Cleaner split, but a second
   deployment and secrets set. Rejected: more to run for one person.
C. Keep local disk and back it up. Rejected: files vanish on restart.

## Design
**Theme.** `services/theme.py`: `PALETTES = {"ELKOLIND": green, "JASENS": purple,
default: blue}` keyed by `Journal.abbreviation`; `theme_css(abbr)` returns the
CSS variables `--jas-accent`, `--jas-accent-soft`. The existing `:root`
`--jas-blue` is replaced by `--jas-accent`. Author portal uses a softer style
(light blue-grey background, 20px radius cards, no hard offset shadows) to
match the screenshots; admin keeps the current cream bordered look.

**Portal.** `author_portal.py` replaces `render_author_payment`. Tabs via
`st.radio` styled as a fixed bottom bar: Pembayaran | LoA. Top card: invoice
number, total, status chip. Upload form keeps the existing validation
(`submit_payment`). Rejected payments show the admin's note and let the author
re-upload (existing behaviour).

**LoA tab.** Visible always; button enabled only if invoice PAID, a VALID LoA
exists, and `now < verified_at + 7 days`. Otherwise a message: not yet paid /
window ended (contact admin). Each download writes an audit-log entry.
Expiry is enforced server-side on every render and read, not only by hiding
the button.

**Storage.** `file_storage.put(kind, content, suffix) -> ref`, `read(ref)`,
settings `FILE_STORAGE_BACKEND=local|supabase`, `SUPABASE_URL`,
`SUPABASE_SERVICE_ROLE_KEY`, `SUPABASE_BUCKET` (reuse the revision values if
the new ones are unset). Bucket must be private (checked as today). Proofs go
to `proofs/`, LoA PDFs to `loa/`. LoA generation still renders to a temp
file, uploads, stores the ref in `pdf_path`. Admin LoA/proof download paths
read through `file_storage.read`.

## Testing
pytest (existing suite plus): window maths (day 6 ok, day 8 blocked, unpaid
blocked), token still required, storage ref round-trip with fake Supabase,
legacy local path still readable, palette selection per journal.

## Left to the builder
Exact hex values (starting points: green #1F9D55, purple #6D3FD0), Indonesian
wording of chips, CSS details of the bottom bar.

## Owner to do
Create a PRIVATE Supabase bucket, add the three secrets in Streamlit Cloud.
