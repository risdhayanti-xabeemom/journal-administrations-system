# Rencana: nomor halaman artikel per volume

Rancangan: `docs/superpowers/specs/2026-12-25-article-page-numbers-design.md`.

- [x] 1. `services/article_pages.py`: `set_start_page`, `has_page_number_field`, `count_pages` (DOCX/PDF).
- [x] 2. `page_ledger`, `suggested_start`, `page_warnings` (aturan volume, tabrakan, celah).
- [x] 3. `assign_article_pages` (validasi, artefak versi baru, audit) dan `ledger_xlsx`.
- [x] 4. UI "Nomor halaman" dan daftar per volume di `article_revision_page.py`; README; uji render LibreOffice.
