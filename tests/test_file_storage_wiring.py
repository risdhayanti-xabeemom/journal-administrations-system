"""store_private_upload / store_loa_pdf route through file_storage on the Supabase backend."""

from __future__ import annotations

import re
from dataclasses import replace

import pytest

import services.core as core
from services import file_storage

PDF = b"%PDF-1.4 proof"


class FakeClient:
    def __init__(self):
        self.objects: dict[str, bytes] = {}

    def put(self, kind, content, suffix):
        key = f"{kind}/{len(self.objects):032x}{suffix}"
        self.objects[key] = content
        return key

    def read(self, key):
        return self.objects[key]


@pytest.fixture
def supabase(monkeypatch):
    client = FakeClient()
    monkeypatch.setattr(file_storage, "_supabase", lambda: client)
    monkeypatch.setattr(file_storage, "settings", replace(file_storage.settings, file_storage_backend="supabase"))
    monkeypatch.setattr(core, "settings", replace(core.settings, file_storage_backend="supabase"))
    return client


@pytest.fixture
def local(monkeypatch, tmp_path):
    monkeypatch.setattr(core, "settings", replace(core.settings, file_storage_backend="local", upload_dir=tmp_path))
    return tmp_path


def test_store_private_upload_supabase_returns_ref(supabase):
    ref = core.store_private_upload("p.pdf", PDF)
    assert re.fullmatch(r"supabase:proofs/[0-9a-f]{32}\.pdf", ref)
    assert list(supabase.objects.values()) == [PDF]


def test_store_private_upload_local_unchanged(local):
    ref = core.store_private_upload("p.pdf", PDF)
    assert ref.startswith(str(local))
    assert core.Path(ref).read_bytes() == PDF


def test_store_private_upload_still_validates_content(supabase):
    with pytest.raises(core.BusinessRuleError):
        core.store_private_upload("p.pdf", b"not a pdf")
    assert supabase.objects == {}


def test_store_loa_pdf_none_and_local(local, tmp_path):
    assert core.store_loa_pdf(None) is None
    pdf = tmp_path / "loa.pdf"
    pdf.write_bytes(PDF)
    assert core.store_loa_pdf(pdf) == str(pdf)


def test_store_loa_pdf_supabase_uploads_bytes(supabase, tmp_path):
    pdf = tmp_path / "loa.pdf"
    pdf.write_bytes(PDF)
    ref = core.store_loa_pdf(pdf)
    assert re.fullmatch(r"supabase:loa/[0-9a-f]{32}\.pdf", ref)
    assert list(supabase.objects.values()) == [PDF]


def test_legacy_local_ref_and_supabase_ref_both_readable(supabase, tmp_path):
    legacy = tmp_path / "old-proof.pdf"
    legacy.write_bytes(b"legacy")
    new_ref = core.store_private_upload("p.pdf", PDF)
    assert file_storage.read_file(str(legacy)) == b"legacy"
    assert file_storage.read_file(new_ref) == PDF
