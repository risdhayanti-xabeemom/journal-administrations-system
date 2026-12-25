# Nomor halaman artikel per volume

**Tujuan:** editor tidak lagi menghitung halaman di spreadsheet dan mengubah nomor awal di Word satu per satu.
Disetujui pengguna 2026-12-25 (tanpa impor spreadsheet).

## Perilaku
- Bagian "Nomor halaman" muncul di Quick Template Revision setelah artikel diformat (FORMATTED/COMPLETED).
- Isian: volume, nomor, jumlah halaman (dihitung otomatis lewat LibreOffice, bisa diubah), halaman awal, dan halaman akhir (hitungan).
- Halaman awal yang disarankan = halaman terakhir pada volume itu + 1 (lintas nomor terbitan); volume baru = 1; selalu bisa diubah.
- Simpan = versi DOCX baru dengan nomor awal tersebut; versi lama tetap ada. Job COMPLETED kembali ke FORMATTED supaya diperiksa lagi.
- Tabrakan dan celah halaman hanya diperingatkan. Artikel lain tidak pernah digeser otomatis.
- Daftar halaman per volume, bisa diunduh ke Excel.

## Bukan tujuan
Impor/sinkron Google Sheets; menggeser artikel lain; mengubah teks halaman yang diketik manual.

## Pendekatan
1. **Simpan di `metadata_json` job, `w:pgNumType` pada DOCX hasil (dipilih):** tanpa migrasi database, naskah tidak diformat ulang.
2. Tabel baru untuk daftar halaman: lebih rapi, tetapi perlu migrasi manual di produksi.
3. Placeholder halaman di template: semua template harus diubah dan nomor per halaman tetap perlu `w:pgNumType`.

## Keputusan pembuat
- Artikel yang sama (ID sama) pada beberapa job dihitung sekali; penetapan terbaru yang berlaku.
- ELKOLIND: bila volume/nomor sudah tercetak dari metadata, isiannya dikunci supaya header dan daftar tidak berbeda.
- Semua logika ada di modul baru `services/article_pages.py`; modul lama tidak mendapat nama baru yang diimpor.
