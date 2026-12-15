"""Journal images (logo, QRIS, stamp, signature) must be readable from any storage backend."""

from __future__ import annotations

import io
import re
from dataclasses import replace
from datetime import date, timedelta
from decimal import Decimal

import pytest
from PIL import Image as PILImage
from pypdf import PdfReader
from reportlab.lib.units import mm
from reportlab.platypus import Image, Spacer

import services.core as core
from services import file_storage
from test_core import fake_loa_renderer, records, session  # noqa: F401  (shared fixtures)


def _image_bytes(fmt: str = "PNG", size=(80, 30)) -> bytes:
    buffer = io.BytesIO()
    PILImage.new("RGB", size, (20, 40, 160)).save(buffer, fmt)
    return buffer.getvalue()


class FakeClient:
    def __init__(self):
        self.objects: dict[str, bytes] = {}

    def put(self, kind, content, suffix):
        key = f"{kind}/{len(self.objects):032x}{suffix}"
        self.objects[key] = content
        return key

    def read(self, key):
        if key not in self.objects:
            raise file_storage.StoredFileError("not found (GET HTTP 404)")
        return self.objects[key]


@pytest.fixture
def supabase(monkeypatch):
    client = FakeClient()
    monkeypatch.setattr(file_storage, "_supabase", lambda: client)
    monkeypatch.setattr(file_storage, "settings", replace(file_storage.settings, file_storage_backend="supabase"))
    monkeypatch.setattr(core, "settings", replace(core.settings, file_storage_backend="supabase"))
    return client


def test_read_journal_image_local_supabase_and_missing(supabase, tmp_path):
    local = tmp_path / "logo.png"
    local.write_bytes(b"local-bytes")
    key = supabase.put("signatures", b"remote-bytes", ".png")
    assert core.read_journal_image(str(local)) == b"local-bytes"
    assert core.read_journal_image(f"supabase:{key}") == b"remote-bytes"
    assert core.read_journal_image(str(tmp_path / "gone.png")) is None
    assert core.read_journal_image(None) is None
    assert core.read_journal_image("") is None


def test_read_journal_image_swallows_storage_errors(monkeypatch):
    def boom():
        raise file_storage.StoredFileError("down")

    monkeypatch.setattr(file_storage, "_supabase", boom)
    assert core.read_journal_image("supabase:signatures/" + "a" * 32 + ".png") is None


def test_optional_image_renders_supabase_ref(supabase):
    key = supabase.put("signatures", _image_bytes(), ".png")
    assert isinstance(core._optional_image(f"supabase:{key}", 40 * mm, 16 * mm), Image)
    assert isinstance(core._optional_image("supabase:signatures/" + "f" * 32 + ".png", 40 * mm, 16 * mm), Spacer)


def _image_count(pdf_path: str) -> int:
    count = 0
    for page in PdfReader(pdf_path).pages:
        xobjects = (page.get("/Resources") or {}).get("/XObject") or {}
        count += sum(1 for ref in xobjects.values() if ref.get_object().get("/Subtype") == "/Image")
    return count


def test_invoice_pdf_includes_supabase_logo(supabase, session, records, monkeypatch, tmp_path):
    monkeypatch.setattr(core, "settings", replace(core.settings, document_dir=tmp_path / "docs", upload_dir=tmp_path / "up"))
    journal, user, submission = records
    invoice, _ = core.issue_invoice(
        session, submission, user, due_date=date.today() + timedelta(days=14), apc=Decimal("1000000"),
        discount=Decimal("0"), additional_charge=Decimal("0"), payment_method="Bank", notes=None,
    )
    baseline = _image_count(core.generate_invoice_pdf(invoice))
    journal.logo_path = "supabase:" + supabase.put("proofs", _image_bytes(), ".png")
    assert _image_count(core.generate_invoice_pdf(invoice)) == baseline + 1


def test_store_signature_upload_accepts_png_and_jpg(supabase):
    png = core.store_signature_upload("ttd.png", _image_bytes("PNG"))
    jpg = core.store_signature_upload("ttd.JPG", _image_bytes("JPEG"))
    assert re.fullmatch(r"supabase:signatures/[0-9a-f]{32}\.png", png)
    assert jpg.endswith(".jpg")


@pytest.mark.parametrize(
    ("name", "content"),
    [
        pytest.param("ttd.pdf", b"%PDF-1.4 x", id="pdf-extension"),
        pytest.param("ttd.png", b"not really a png", id="wrong-magic"),
        pytest.param("ttd.png", b"\x89PNG\r\n\x1a\n" + b"0" * (1024 * 1024), id="over-1mb"),
    ],
)
def test_store_signature_upload_rejects_bad_files(supabase, name, content):
    with pytest.raises(core.BusinessRuleError):
        core.store_signature_upload(name, content)
    assert supabase.objects == {}


def test_png_header_with_garbage_body_is_rejected(supabase):
    with pytest.raises(core.BusinessRuleError):
        core.store_signature_upload("ttd.png", b"\x89PNG\r\n\x1a\n" + b"garbage" * 50)
    assert supabase.objects == {}


def test_oversized_pixel_dimensions_are_rejected(supabase):
    with pytest.raises(core.BusinessRuleError):
        core.store_signature_upload("ttd.png", _image_bytes("PNG", size=(5000, 10)))


class _Upload:
    def __init__(self, name, content):
        self.name, self._content = name, content

    def getvalue(self):
        return self._content


def test_save_journal_images_is_all_or_nothing(supabase):
    journal = type("J", (), {"logo_path": None, "signature_path": None, "stamp_path": None, "qris_path": None})()
    uploads = [(_Upload("logo.png", _image_bytes()), "logo_path"), (_Upload("ttd.png", b"bad"), "signature_path")]
    with pytest.raises(core.BusinessRuleError):
        core.save_journal_images(journal, uploads)
    assert supabase.objects == {} and journal.logo_path is None and journal.signature_path is None


def test_save_journal_images_stores_valid_uploads(supabase):
    journal = type("J", (), {"logo_path": None, "signature_path": None, "stamp_path": None, "qris_path": None})()
    core.save_journal_images(journal, [(_Upload("ttd.png", _image_bytes()), "signature_path"), (None, "logo_path")])
    assert journal.signature_path.startswith("supabase:signatures/") and journal.logo_path is None
