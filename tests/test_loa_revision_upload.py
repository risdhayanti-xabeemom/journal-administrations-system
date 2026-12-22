"""An admin can replace the file of a VALID LoA with a manually corrected revision."""

from __future__ import annotations

import hashlib
import io
import json
import zipfile

import pytest
from sqlalchemy import select

from models import AuditLog, LoAStatus, Role, User
from services import file_storage
from services.core import BusinessRuleError, hash_password, issue_loa, upload_loa_revision
from test_core import fake_loa_renderer, records, session  # noqa: F401

PDF = b"%PDF-1.7\n% revised\n"


def sha256_bytes(content: bytes) -> str:
    return hashlib.sha256(content).hexdigest()


def _docx() -> bytes:
    buffer = io.BytesIO()
    with zipfile.ZipFile(buffer, "w") as archive:
        archive.writestr("[Content_Types].xml", "<Types/>")
        archive.writestr("word/document.xml", "<w/>")
    return buffer.getvalue()


def _issued(session, records):
    _, user, submission = records[:3]
    return issue_loa(session, submission, user), user


def test_revision_replaces_files_but_keeps_number_and_verification(session, records, fake_loa_renderer):
    loa, user = _issued(session, records)
    number, verification_id, old_hash = loa.document_number, loa.verification_id, loa.document_hash
    upload_loa_revision(session, loa, user, pdf=("LoA revisi.pdf", PDF), docx=("LoA revisi.docx", _docx()), reason="Nama penulis kedua dilengkapi")
    assert loa.document_number == number
    assert loa.verification_id == verification_id
    assert loa.status == LoAStatus.VALID
    assert loa.verification.document_status.value == "VALID"
    assert loa.document_hash == sha256_bytes(PDF) != old_hash
    assert file_storage.read_file(loa.pdf_path) == PDF


def test_revision_is_audited_with_previous_hash(session, records, fake_loa_renderer):
    loa, user = _issued(session, records)
    old_hash = loa.document_hash
    upload_loa_revision(session, loa, user, pdf=("a.pdf", PDF), docx=None, reason="Nama dilengkapi")
    entry = session.scalar(select(AuditLog).where(AuditLog.action == "LOA_REVISION_UPLOADED"))
    assert json.loads(entry.previous_value)["document_hash"] == old_hash
    assert json.loads(entry.new_value)["document_hash"] == sha256_bytes(PDF)
    assert json.loads(entry.new_value)["reason"] == "Nama dilengkapi"


@pytest.mark.parametrize(
    "pdf, reason",
    [
        (("a.pdf", b"not a pdf"), "ok"),
        (("a.docx", PDF), "ok"),
        (("a.pdf", b""), "ok"),
        (("a.pdf", PDF), "   "),
    ],
)
def test_invalid_revision_is_rejected_without_changes(session, records, fake_loa_renderer, pdf, reason):
    loa, user = _issued(session, records)
    before = (loa.pdf_path, loa.docx_path, loa.document_hash)
    with pytest.raises(BusinessRuleError):
        upload_loa_revision(session, loa, user, pdf=pdf, docx=None, reason=reason)
    assert (loa.pdf_path, loa.docx_path, loa.document_hash) == before


def test_docx_must_be_a_zip(session, records, fake_loa_renderer):
    loa, user = _issued(session, records)
    with pytest.raises(BusinessRuleError):
        upload_loa_revision(session, loa, user, pdf=("a.pdf", PDF), docx=("a.docx", b"plain text"), reason="ok")


def test_only_valid_loa_can_be_revised(session, records, fake_loa_renderer):
    loa, user = _issued(session, records)
    loa.status = LoAStatus.REVOKED
    with pytest.raises(BusinessRuleError):
        upload_loa_revision(session, loa, user, pdf=("a.pdf", PDF), docx=None, reason="ok")


def test_non_admin_cannot_revise(session, records, fake_loa_renderer):
    loa, _ = _issued(session, records)
    finance = User(email="f@example.test", display_name="F", password_hash=hash_password("correct horse battery staple"), role=Role.FINANCE)
    session.add(finance)
    session.flush()
    with pytest.raises(Exception):
        upload_loa_revision(session, loa, finance, pdf=("a.pdf", PDF), docx=None, reason="ok")
