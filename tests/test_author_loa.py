"""Author self-service LoA download: 7-day window from payment verification."""

from __future__ import annotations

from dataclasses import replace
from datetime import date, datetime, timedelta, timezone
from decimal import Decimal

import pytest
from sqlalchemy import select

import services.core as core
from services.author_loa import LOA_WINDOW_DAYS, loa_access, read_loa_for_author
from services.core import BusinessRuleError
from test_core import fake_loa_renderer, records, session  # noqa: F401  (shared fixtures)

PDF = b"%PDF-1.4 proof"
T0 = datetime(2026, 12, 1, 9, 0, tzinfo=timezone.utc)


@pytest.fixture(autouse=True)
def _uploads(monkeypatch, tmp_path):
    monkeypatch.setattr(core, "settings", replace(core.settings, upload_dir=tmp_path / "uploads"))


def _invoice(session, records):
    _, user, submission = records
    loa = core.issue_loa(session, submission, user)
    invoice, _ = core.issue_invoice(
        session, submission, user, due_date=date.today() + timedelta(days=14), apc=Decimal("1000000"),
        discount=Decimal("0"), additional_charge=Decimal("0"), payment_method="Bank", notes=None,
    )
    session.commit()
    return loa, invoice


def _submit(session, invoice):
    payment = core.submit_payment(
        session, invoice, payer_name="A. Author", payment_method="Bank", payment_date=date.today(),
        amount_paid=Decimal("1000000"), upload_name="p.pdf", upload_content=PDF, notes=None,
    )
    session.commit()
    return payment


def _verified(session, records, at=T0):
    _, user, _ = records
    loa, invoice = _invoice(session, records)
    payment = _submit(session, invoice)
    core.verify_payment(session, payment, user)
    payment.verified_at = at
    session.commit()
    return loa, invoice, payment


def test_unpaid_invoice_is_blocked(session, records, fake_loa_renderer):
    _, invoice = _invoice(session, records)
    assert loa_access(session, invoice, now=T0).state == "unpaid"
    with pytest.raises(BusinessRuleError):
        read_loa_for_author(session, invoice, now=T0)


def test_verified_payment_opens_window_for_seven_days(session, records, fake_loa_renderer):
    _, invoice, _ = _verified(session, records)
    assert LOA_WINDOW_DAYS == 7
    inside = loa_access(session, invoice, now=T0 + timedelta(days=6, hours=23))
    assert inside.state == "ok" and inside.days_left == 1
    assert loa_access(session, invoice, now=T0 + timedelta(days=7, seconds=1)).state == "expired"
    with pytest.raises(BusinessRuleError):
        read_loa_for_author(session, invoice, now=T0 + timedelta(days=7, seconds=1))


def test_window_uses_verified_not_rejected_payment(session, records, fake_loa_renderer):
    _, user, _ = records
    _, invoice = _invoice(session, records)
    first = _submit(session, invoice)
    core.reject_payment(session, first, user, "Wrong amount")
    first.verified_at = T0 - timedelta(days=30)  # must be ignored: status is REJECTED
    second = _submit(session, invoice)
    core.verify_payment(session, second, user)
    second.verified_at = T0
    session.commit()
    access = loa_access(session, invoice, now=T0 + timedelta(days=1))
    assert access.state == "ok" and access.days_left == 6


def test_naive_verified_at_from_sqlite_is_treated_as_utc(session, records, fake_loa_renderer):
    _, invoice, payment = _verified(session, records, at=T0.replace(tzinfo=None))
    session.expire_all()
    assert payment.verified_at.tzinfo is None  # what SQLite hands back
    access = loa_access(session, invoice, now=T0 + timedelta(days=2))
    assert access.state == "ok" and access.days_left == 5


def test_revoked_loa_not_served_and_newer_valid_version_is_served(session, records, fake_loa_renderer):
    _, user, submission = records
    loa, invoice, _ = _verified(session, records)
    core.revoke_loa(session, loa, user)
    session.commit()
    assert loa_access(session, invoice, now=T0 + timedelta(days=1)).state == "no_loa"
    newer = core.issue_loa(session, submission, user, reissue=True)
    session.commit()
    access = loa_access(session, invoice, now=T0 + timedelta(days=1))
    assert access.state == "ok" and access.loa.id == newer.id and newer.version == 2


def test_download_writes_audit_log_and_sanitises_filename(session, records, fake_loa_renderer):
    loa, invoice, _ = _verified(session, records)
    content, filename = read_loa_for_author(session, invoice, now=T0 + timedelta(days=1))
    session.commit()
    assert content.startswith(b"%PDF")
    assert "/" not in filename and " " not in filename and filename.endswith(".pdf")
    assert filename == loa.document_number.replace("/", "-").replace(" ", "-") + ".pdf"
    rows = list(session.scalars(select(core.AuditLog).where(core.AuditLog.action == "AUTHOR_LOA_DOWNLOADED")))
    assert len(rows) == 1 and rows[0].user_id is None and rows[0].journal_id == invoice.journal_id


def test_missing_pdf_file_raises_business_error(session, records, fake_loa_renderer):
    loa, invoice, _ = _verified(session, records)
    loa.pdf_path = None
    session.commit()
    assert loa_access(session, invoice, now=T0 + timedelta(days=1)).state == "no_loa"
    with pytest.raises(BusinessRuleError):
        read_loa_for_author(session, invoice, now=T0 + timedelta(days=1))


def test_storage_outage_becomes_friendly_business_error(session, records, fake_loa_renderer, monkeypatch):
    _, invoice, _ = _verified(session, records)
    from services import author_loa, file_storage

    def boom(ref):
        raise file_storage.StoredFileError("Private file storage is unavailable (GET HTTP 503).")

    monkeypatch.setattr(author_loa, "read_file", boom)
    with pytest.raises(BusinessRuleError) as info:
        read_loa_for_author(session, invoice, now=T0 + timedelta(days=1))
    assert "503" not in str(info.value) and "http" not in str(info.value).lower()


def test_render_read_without_audit_and_explicit_download_log(session, records, fake_loa_renderer):
    from services.author_loa import log_loa_download

    loa, invoice, _ = _verified(session, records)
    content, _ = read_loa_for_author(session, invoice, now=T0 + timedelta(days=1), audit=False)
    session.commit()
    assert content.startswith(b"%PDF")
    action = core.AuditLog.action == "AUTHOR_LOA_DOWNLOADED"
    assert list(session.scalars(select(core.AuditLog).where(action))) == []
    log_loa_download(session, invoice, loa)
    session.commit()
    assert len(list(session.scalars(select(core.AuditLog).where(action)))) == 1
