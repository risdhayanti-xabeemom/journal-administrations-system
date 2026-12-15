# Author Portal, Per-Journal Theme and Supabase File Storage Implementation Plan

> **For agentic workers:** REQUIRED SUB-SKILL: Use superpowers:subagent-driven-development or superpowers:executing-plans to implement this plan task-by-task. Steps use checkbox (`- [ ]`) syntax for tracking.

**Goal:** Authors upload their own payment proof and download their LoA for 7 days after payment verification, in a Theneeds-style portal whose accent colour follows the journal (ELKOLIND green, JASENS purple), with files kept in a private Supabase bucket.

**Architecture:** A small `services/file_storage.py` turns bytes into a string reference (legacy local path or `supabase:<key>`) and reads it back. Pure logic for the 7-day LoA window lives in `services/author_loa.py`. UI lives in a new `author_portal.py`; `app.py` only delegates. Theme is a palette lookup in `services/theme.py` that emits CSS variables.

**Tech Stack:** Python 3, Streamlit (AppTest for UI tests), SQLAlchemy 2, pytest, urllib (no new dependency).

**Spec:** `docs/superpowers/specs/2026-12-15-author-portal-design.md`

## Global Constraints

- LoA documents and their verification records are never deleted; only the author's download window ends (7 days from `Payment.verified_at`).
- No new DB columns, no migration. `Payment.proof_path` / `LoADocument.pdf_path` hold either a legacy local path or `supabase:<key>`; both must stay readable.
- Author credential stays the hashed token from `find_invoice_by_author_token` (90-day expiry).
- Supabase bucket must be PRIVATE (check as in `services/revision_storage.py`); no new dependency (use `urllib`).
- Accent colours: ELKOLIND green start `#1F9D55`, JASENS purple start `#6D3FD0`, default blue `#2F6FED`.
- UI copy for the author portal is Indonesian; existing admin copy stays English.
- Run tests with `/tmp/claude-0/s/664788176246/scratchpad/venv/bin/python -m pytest -q` (baseline: 128 passed). Call it `PYTEST` below.

## Review Focus

- SQLite returns naive datetimes for `verified_at`: window maths must not crash or be off by hours (Task 3).
- Payment rejected then verified later: window counts from the VERIFIED payment, not the rejected one (Task 3).
- LoA revoked or superseded: author must not download a non-VALID LoA; a newer VALID version is served instead (Task 3).
- Supabase down or misconfigured: author sees a friendly Indonesian message, never a traceback or URL (Task 1, Task 4).
- Old rows with local paths and new rows with `supabase:` refs both open in the admin pages (Task 2).
- Document number contains `/`: download filename must be sanitised (Task 3).

---

### Task 1: File storage with local and Supabase backends

**Files:**
- Create: `services/file_storage.py`
- Modify: `config.py` (settings), `.streamlit/secrets.toml.example`
- Test: `tests/test_file_storage.py`

**Interfaces:**
- Produces:
  - `class StoredFileError(RuntimeError)`
  - `put_file(kind: str, content: bytes, suffix: str) -> str` — `kind` in `{"proofs","loa"}`, `suffix` in `{".pdf",".png",".jpg",".jpeg"}`. Returns `supabase:<kind>/<32 hex><suffix>` when `settings.file_storage_backend == "supabase"`, otherwise writes under `settings.upload_dir / kind` and returns the absolute path string.
  - `read_file(ref: str | None) -> bytes | None` — `None` for empty/missing local file; raises `StoredFileError` on Supabase failure or invalid key.
  - `class SupabaseFileStorage(project_url: str, service_role_key: str, bucket: str, opener=urllib.request.urlopen)` with `put(kind, content, suffix) -> str` (returns the key without prefix) and `read(key) -> bytes`. The injectable `opener` is the test seam.
- Settings added to `config.Settings`: `file_storage_backend` (`FILE_STORAGE_BACKEND`, default `"local"`), `supabase_url` (`SUPABASE_URL`, fallback `REVISION_SUPABASE_URL`), `supabase_service_role_key` (`SUPABASE_SERVICE_ROLE_KEY`, fallback revision key), `supabase_bucket` (`SUPABASE_BUCKET`, fallback revision bucket, then `"jas-private"`).

- [ ] **Step 1: Write failing tests** in `tests/test_file_storage.py` using a fake opener that records requests and serves an in-memory dict:
  - `test_supabase_put_then_read_round_trip`: put `b"%PDF-1"` as `("loa", ".pdf")`; returned key matches `^loa/[0-9a-f]{32}\.pdf$`; `read(key) == b"%PDF-1"`; every request carries `Authorization: Bearer <key>`.
  - `test_supabase_refuses_public_bucket`: bucket metadata `{"public": true}` raises `StoredFileError` and nothing is uploaded.
  - `test_supabase_rejects_bad_key`: `read("../x.pdf")` raises `StoredFileError` without calling the opener.
  - `test_supabase_http_error_message_has_no_url`: opener raises `HTTPError` 500; `str(exc)` contains `"HTTP 500"` and not the project URL.
  - `test_read_file_local_and_missing`: with `settings` replaced to backend `local` and `upload_dir=tmp_path`, `put_file("proofs", b"x", ".png")` returns an existing path and `read_file(path) == b"x"`; `read_file(str(tmp_path/"nope.pdf")) is None`; `read_file(None) is None`.
  - `test_read_file_routes_supabase_prefix`: monkeypatch the module-level `_supabase()` factory to a fake; `read_file("supabase:loa/<hex>.pdf")` returns its bytes.
- [ ] **Step 2: Run** `PYTEST tests/test_file_storage.py -q`. Expected: FAIL (module missing).
- [ ] **Step 3: Implement** `services/file_storage.py` modelled on `SupabaseRevisionStorage` (same private-bucket check and error-message style; key regex `^(proofs|loa)/[0-9a-f]{32}\.(pdf|png|jpg|jpeg)$`). `_supabase()` builds the client from settings and raises `StoredFileError` if url/key missing. Add the four settings to `config.py` and the commented examples to `.streamlit/secrets.toml.example`.
- [ ] **Step 4: Run** `PYTEST tests/test_file_storage.py -q`. Expected: all pass.
- [ ] **Step 5: Commit** `git add services/file_storage.py config.py .streamlit/secrets.toml.example tests/test_file_storage.py && git commit -m "Add private file storage with Supabase backend"`

---

### Task 2: Store proofs and LoA PDFs through file storage; read through it everywhere

**Files:**
- Modify: `services/core.py` (`store_private_upload`, LoA generation near line 787), `app.py` (sites that do `Path(x.proof_path|pdf_path).is_file()/read_bytes()` for payment proofs ~1190, ~1316, and LoA PDF ~885)
- Test: `tests/test_file_storage_wiring.py`

**Interfaces:**
- Consumes: `put_file`, `read_file`, `StoredFileError` from Task 1.
- Produces: `services.core.store_private_upload(filename, content) -> str` (signature unchanged; now returns a ref); `services.core.store_loa_pdf(pdf_path: Path | None) -> str | None` (uploads the generated file when backend is supabase and returns the ref, else `str(pdf_path)`; `None` in → `None` out).

- [ ] **Step 1: Write failing tests**:
  - `test_store_private_upload_supabase_returns_ref`: with settings backend `supabase` and `file_storage._supabase` faked, `store_private_upload("p.pdf", b"%PDF-1.4 x")` starts with `"supabase:proofs/"` and the fake holds the bytes.
  - `test_store_private_upload_local_unchanged`: backend `local`: returns a path under `settings.upload_dir`, file exists (existing behaviour; existing tests must still pass).
  - `test_store_loa_pdf_local_returns_path` and `test_store_loa_pdf_supabase_returns_ref_and_keeps_hash_input_local`.
- [ ] **Step 2: Run** `PYTEST tests/test_file_storage_wiring.py -q`. Expected: FAIL.
- [ ] **Step 3: Implement.** `store_private_upload` keeps `validate_payment_upload`, then `put_file("proofs", content, suffix)` (local branch must still honour `core.settings.upload_dir`, which tests replace: have `put_file` read `settings` through a module attribute that `core` passes in, or branch in `store_private_upload` — pick whichever keeps the existing tests green). In LoA issuance compute `document_hash` from the local generated file as today, then set `loa.pdf_path = store_loa_pdf(generated.pdf_path)`. In `app.py` add a helper `stored_bytes(ref) -> bytes | None` wrapping `read_file` and catching `StoredFileError` into `st.warning`, and replace the three sites (`is_file()` checks become `stored_bytes(...) is not None`).
- [ ] **Step 4: Run** full `PYTEST -q`. Expected: 128 + new tests pass.
- [ ] **Step 5: Commit** `git add -A services/core.py app.py tests/test_file_storage_wiring.py && git commit -m "Route proof and LoA PDF storage through file_storage"`

---

### Task 3: LoA download window for authors

**Files:**
- Create: `services/author_loa.py`
- Test: `tests/test_author_loa.py`

**Interfaces:**
- Consumes: `read_file` (Task 1); `log_audit`, `BusinessRuleError` from `services.core`; models `Invoice`, `Payment`, `LoADocument`, enums.
- Produces:
  - `LOA_WINDOW_DAYS = 7`
  - `@dataclass(frozen=True) class LoAAccess: state: Literal["ok","unpaid","expired","no_loa"]; loa: LoADocument | None; expires_at: datetime | None; days_left: int`
  - `loa_access(session: Session, invoice: Invoice, now: datetime | None = None) -> LoAAccess`
  - `read_loa_for_author(session: Session, invoice: Invoice, now: datetime | None = None) -> tuple[bytes, str]` — returns `(pdf_bytes, filename)`; raises `BusinessRuleError` unless state is `"ok"`; filename is the document number with `/` and spaces replaced by `-`, plus `.pdf`; writes audit action `AUTHOR_LOA_DOWNLOADED` (object_type `loa_document`, `user_id=None`, `journal_id=invoice.journal_id`).

- [ ] **Step 1: Write failing tests** (build rows like `tests/test_payment_verification_ui.py`: journal, submission, `core.issue_invoice`, `core.issue_loa`, `core.submit_payment`, `core.verify_payment`; use a tmp SQLite engine; store files with local backend). Name and assert:
  - `test_unpaid_invoice_is_blocked`: state `"unpaid"`; `read_loa_for_author` raises `BusinessRuleError`.
  - `test_verified_payment_opens_window_for_seven_days`: `now = verified_at + 6 days 23h` → `"ok"`, `days_left == 1`; `now = verified_at + 7 days + 1 s` → `"expired"` and `read_loa_for_author` raises.
  - `test_window_uses_verified_not_rejected_payment`: reject one payment (old `verified_at`), submit + verify another later; expiry derives from the later one.
  - `test_naive_verified_at_from_sqlite_is_treated_as_utc`: set `payment.verified_at` to a naive datetime; no exception; days_left correct.
  - `test_revoked_loa_not_served_and_newer_valid_version_is_served`: revoke the LoA → `"no_loa"`; reissue → `"ok"` with the newer version.
  - `test_download_writes_audit_log_and_sanitises_filename`: document number `003/SK/ELK/XII/2026` → filename `003-SK-ELK-XII-2026.pdf`; one audit row with action `AUTHOR_LOA_DOWNLOADED` (query `AuditLog` by action).
  - `test_missing_pdf_file_raises_business_error`: `pdf_path=None` → `BusinessRuleError`, no traceback type leak.
- [ ] **Step 2: Run** `PYTEST tests/test_author_loa.py -q`. Expected: FAIL.
- [ ] **Step 3: Implement** `services/author_loa.py`: pick the latest `Payment` with `status == VERIFIED` for the invoice (max `verified_at`), `expires_at = verified_at + 7 days` (attach UTC to naive), `days_left = ceil((expires_at - now) / 1 day)` clamped ≥ 0; state order: invoice not PAID → `"unpaid"`; no VALID LoA for `invoice.submission_id` (highest `version`) or no readable file → `"no_loa"`; past expiry → `"expired"`. Translate `StoredFileError` into `BusinessRuleError("Dokumen sementara tidak dapat diambil, coba lagi nanti.")`.
- [ ] **Step 4: Run** `PYTEST tests/test_author_loa.py -q`. Expected: all pass.
- [ ] **Step 5: Commit** `git add services/author_loa.py tests/test_author_loa.py && git commit -m "Add 7-day author LoA download window"`

---

### Task 4: Per-journal theme

**Files:**
- Create: `services/theme.py`
- Modify: `app.py` (inject override CSS after journal selection at ~line 1803; replace hard-coded `--jas-blue` uses with `--jas-accent` in the global CSS block)
- Test: `tests/test_theme.py`

**Interfaces:**
- Produces:
  - `PALETTES: dict[str, Palette]` with keys `"ELKOLIND"`, `"JASENS"`, `"DEFAULT"`; `@dataclass(frozen=True) class Palette: accent: str; accent_soft: str; accent_text: str`
  - `palette_for(abbreviation: str | None) -> Palette` (case-insensitive; unknown/None → DEFAULT)
  - `theme_css(abbreviation: str | None) -> str` — a `<style>:root{--jas-accent:…;--jas-accent-soft:…;--jas-accent-text:…}</style>` string.

- [ ] **Step 1: Write failing tests**: `palette_for("elkolind").accent == "#1F9D55"`; `palette_for("JASENS").accent == "#6D3FD0"`; `palette_for("XYZ")` and `palette_for(None)` equal DEFAULT (`#2F6FED`); `theme_css("JASENS")` contains `--jas-accent:#6D3FD0` and `--jas-accent-soft`; accent text on accent colour has WCAG contrast ≥ 4.5 against white for every palette (compute luminance in the test).
- [ ] **Step 2: Run** `PYTEST tests/test_theme.py -q`. Expected: FAIL.
- [ ] **Step 3: Implement** `services/theme.py`. In `app.py` define `--jas-accent` defaults in the global `:root` (same value as the old `--jas-blue`), switch the CSS rules that used `--jas-blue` to it, and call `st.markdown(theme_css(journal.abbreviation), unsafe_allow_html=True)` right after `journal = next(...)`.
- [ ] **Step 4: Run** full `PYTEST -q`. Expected: all pass. Then smoke-check by running `streamlit run app.py` headless and screenshotting the login page with Playwright (default blue; no console errors).
- [ ] **Step 5: Commit** `git add services/theme.py app.py tests/test_theme.py && git commit -m "Add per-journal accent theme"`

---

### Task 5: Author portal UI (Theneeds style) and deployment notes

**Files:**
- Create: `author_portal.py`
- Modify: `app.py` (`render_author_payment` becomes a thin call to `author_portal.render_author_portal(token)`; remove the old body), `README.md` (Supabase secrets + bucket instructions)
- Test: `tests/test_author_portal.py`

**Interfaces:**
- Consumes: `find_invoice_by_author_token`, `submit_payment`, `money`, `loa_access`, `read_loa_for_author`, `theme_css`.
- Produces:
  - `invoice_chip(invoice_status: InvoiceStatus, latest_payment_status: PaymentStatus | None) -> tuple[str, str]` returning `(label, tone)`: `ISSUED`/`WAITING_PAYMENT` → `("Belum bayar","amber")`; latest payment REJECTED → `("Ditolak","red")`; `PAYMENT_SUBMITTED` → `("Menunggu verifikasi","purple")`; `PAID` → `("Lunas","green")`; `CANCELLED` → `("Dibatalkan","red")`.
  - `render_author_portal(token: str) -> None`.

- [ ] **Step 1: Write failing tests**: `test_invoice_chip_mapping` covering all five rows above; AppTest smoke `test_portal_invalid_token_shows_error` (text "tautan ... tidak valid atau kedaluwarsa"); `test_portal_paid_within_window_shows_download_button` (seed as in Task 3, run `render_author_portal(raw_token)` inside an AppTest script, assert a download button exists and the text "tersedia 7 hari lagi" or "6 hari lagi"); `test_portal_after_window_hides_download_and_explains` (patch the verified_at to 8 days ago; no download button; message mentions menghubungi admin); `test_portal_unpaid_shows_upload_form_and_no_loa_button`.
- [ ] **Step 2: Run** `PYTEST tests/test_author_portal.py -q`. Expected: FAIL.
- [ ] **Step 3: Implement** `author_portal.py`: inject `theme_css(invoice.journal.abbreviation)` plus portal CSS (page background `#F5F8FF`-style light, white cards, 20px radius, soft shadow, pill chips by tone, bottom bar via `st.radio(horizontal=True)` styled `position: fixed; bottom: 12px`, with bottom padding on the page). Tabs "Pembayaran" and "LoA". Pembayaran: summary card (title, invoice no., total, chip), payment instructions, existing upload form calling `submit_payment`, rejection note shown when present. LoA: use `loa_access`; state `ok` → `st.download_button` fed by `read_loa_for_author` + "tersedia N hari lagi"; `unpaid` → info "LoA tersedia setelah pembayaran terverifikasi"; `expired` → "Masa unduh 7 hari telah berakhir, hubungi admin jurnal"; `no_loa` → "LoA belum diterbitkan". Catch `BusinessRuleError` and show it via `st.error`. Update README with `FILE_STORAGE_BACKEND`, `SUPABASE_*` secrets and "create a PRIVATE bucket named `jas-private`".
- [ ] **Step 4: Run** full `PYTEST -q`. Expected: all pass. Then run the app headless against a seeded temp SQLite DB and capture mobile (390 px) screenshots of the portal for ELKOLIND and JASENS with Playwright; confirm green/purple accents and no console errors.
- [ ] **Step 5: Commit** `git add author_portal.py app.py README.md tests/test_author_portal.py && git commit -m "Add Theneeds-style author portal with self-service LoA download"`

---

## Self-review

- Spec coverage: theme (Task 4), portal + upload (Task 5), 7-day LoA window without deletion (Task 3), Supabase storage for proofs and LoA (Tasks 1–2), owner setup notes (Task 5 README). Non-goals (extend button, admin redesign, new columns) are absent from tasks.
- Types: `put_file`/`read_file`/`StoredFileError` (Task 1) are the names used in Tasks 2–3; `LoAAccess`/`loa_access`/`read_loa_for_author` (Task 3) are the names used in Task 5; `palette_for`/`theme_css` (Task 4) used in Task 5.
- Review Focus items each map to a named test in the owning task.
