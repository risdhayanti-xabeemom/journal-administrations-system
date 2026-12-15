"""Author portal: status chips and the Indonesian self-service pages."""

from __future__ import annotations

from dataclasses import replace
from datetime import date, datetime, timedelta, timezone
from decimal import Decimal
from pathlib import Path

import pytest
from sqlalchemy import create_engine, select
from sqlalchemy.orm import Session
from streamlit.testing.v1 import AppTest

import services.core as core
from author_portal import invoice_chip
from models import (
    Base, DocumentTemplate, EditorialStatus, InvoiceStatus, Journal, Payment, PaymentStatus,
    Role, Submission, TemplateStatus, User,
)
from services.docx_templates import GeneratedLoA

PDF = b"%PDF-1.4 proof"
TEMPLATE = Path(__file__).resolve().parents[1] / "templates" / "loa" / "jasens" / "v1" / "Draft_LoA_JASENS.docx"


@pytest.mark.parametrize(
    ("invoice_status", "payment_status", "expected"),
    [
        (InvoiceStatus.WAITING_PAYMENT, None, ("Belum bayar", "amber")),
        (InvoiceStatus.ISSUED, None, ("Belum bayar", "amber")),
        (InvoiceStatus.WAITING_PAYMENT, PaymentStatus.REJECTED, ("Ditolak", "red")),
        (InvoiceStatus.PAYMENT_SUBMITTED, PaymentStatus.SUBMITTED, ("Menunggu verifikasi", "purple")),
        (InvoiceStatus.PAID, PaymentStatus.VERIFIED, ("Lunas", "green")),
        (InvoiceStatus.CANCELLED, None, ("Dibatalkan", "red")),
    ],
)
def test_invoice_chip_mapping(invoice_status, payment_status, expected):
    assert invoice_chip(invoice_status, payment_status) == expected


def _seed(tmp_path, monkeypatch, *, abbreviation="JASENS", paid=False, verified_days_ago=1.0):
    """Create a SQLite file with an accepted submission, LoA and invoice; return (db_path, raw_token)."""
    monkeypatch.setattr(
        core, "settings",
        replace(core.settings, upload_dir=tmp_path / "uploads", document_dir=tmp_path / "docs"),
    )

    def render(template, submission, *, document_number, printed_date, output_stem, overrides=None, verification_token=None):
        out = core.settings.document_dir / "t"
        out.mkdir(parents=True, exist_ok=True)
        docx, pdf = out / f"{output_stem}.docx", out / f"{output_stem}.pdf"
        docx.write_bytes(TEMPLATE.read_bytes())
        pdf.write_bytes(b"%PDF-1.7\n% portal test\n")
        return GeneratedLoA(docx, pdf, 1, "f" * 64)

    monkeypatch.setattr(core, "_generate_template_loa", render)
    db_path = (tmp_path / "portal.db").as_posix()
    engine = create_engine("sqlite:///" + db_path)
    Base.metadata.create_all(engine)
    with Session(engine, expire_on_commit=False) as s:
        journal = Journal(
            name=f"{abbreviation} Journal", abbreviation=abbreviation, publisher="P", editor_in_chief="Dr. E",
            default_apc=Decimal("1000000"), currency="IDR", bank_name="Bank Uji", bank_account="123",
            account_holder="Yayasan Uji", loa_number_format="{sequence:03d}/SK/T/{roman_month}/{year}",
        )
        user = User(email="a@example.test", display_name="Admin", password_hash="x", role=Role.SUPER_ADMIN)
        s.add_all([journal, user]); s.flush()
        sub = Submission(
            journal_id=journal.id, ojs_submission_id="9", manuscript_title="Judul Artikel Uji",
            corresponding_author="A. Author", email="author@example.test",
            editorial_status=EditorialStatus.ACCEPTED, date_accepted=date.today(), created_by=user.id,
        )
        s.add(sub); s.flush()
        s.add(DocumentTemplate(
            journal_id=journal.id, template_type="LOA", original_filename=TEMPLATE.name, storage_path=str(TEMPLATE),
            version=1, status=TemplateStatus.ACTIVE, active_key=f"{journal.id}:LOA", uploaded_by=user.id,
            checksum="c", field_mapping='{"article_title":"article_title"}',
        ))
        s.commit()
        core.issue_loa(s, sub, user)
        invoice, raw = core.issue_invoice(
            s, sub, user, due_date=date.today() + timedelta(days=14), apc=Decimal("1000000"),
            discount=Decimal("0"), additional_charge=Decimal("0"), payment_method="Transfer", notes=None,
        )
        s.commit()
        if paid:
            pay = core.submit_payment(
                s, invoice, payer_name="A", payment_method="Bank", payment_date=date.today(),
                amount_paid=Decimal("1000000"), upload_name="p.pdf", upload_content=PDF, notes=None,
            )
            s.commit()
            core.verify_payment(s, pay, user)
            pay.verified_at = datetime.now(timezone.utc) - timedelta(days=verified_days_ago)
            s.commit()
    engine.dispose()
    return db_path, raw


def _script(db_path: str, token: str) -> None:
    from sqlalchemy import create_engine
    from sqlalchemy.orm import Session

    import author_portal

    engine = create_engine("sqlite:///" + db_path)
    author_portal.render_author_portal(token, session_factory=lambda: Session(engine, expire_on_commit=False))


def _run(db_path, token):
    return AppTest.from_function(_script, args=(db_path, token), default_timeout=30).run()


def _texts(app) -> str:
    parts = [m.value for kind in ("markdown", "caption", "info", "warning", "error", "success") for m in getattr(app, kind)]
    return "\n".join(parts)


def test_portal_invalid_token_shows_error(tmp_path, monkeypatch):
    db, _ = _seed(tmp_path, monkeypatch)
    app = _run(db, "not-a-real-token")
    assert not app.exception
    assert any("tidak valid" in e.value for e in app.error)


def test_portal_unpaid_shows_upload_form_and_no_loa_button(tmp_path, monkeypatch):
    db, token = _seed(tmp_path, monkeypatch)
    app = _run(db, token)
    assert not app.exception
    assert "Belum bayar" in _texts(app)
    assert len(app.get("file_uploader")) == 1
    app.radio[0].set_value("LoA").run()
    assert not app.exception and not app.get("download_button")
    assert "setelah pembayaran" in _texts(app)


def test_portal_paid_within_window_shows_download_button(tmp_path, monkeypatch):
    db, token = _seed(tmp_path, monkeypatch, paid=True, verified_days_ago=1)
    app = _run(db, token)
    assert not app.exception and "Lunas" in _texts(app)
    app.radio[0].set_value("LoA").run()
    assert not app.exception
    assert len(app.get("download_button")) == 1
    assert "6 hari lagi" in _texts(app)


def test_portal_after_window_hides_download_and_explains(tmp_path, monkeypatch):
    db, token = _seed(tmp_path, monkeypatch, paid=True, verified_days_ago=8)
    app = _run(db, token)
    app.radio[0].set_value("LoA").run()
    assert not app.exception and not app.get("download_button")
    assert "hubungi admin" in _texts(app).lower()


def test_portal_uses_journal_accent(tmp_path, monkeypatch):
    db, token = _seed(tmp_path, monkeypatch, abbreviation="ELKOLIND")
    assert "--jas-accent:#15803D" in _texts(_run(db, token))


def test_storage_errors_are_shown_in_indonesian_without_config_details():
    def script() -> None:
        import author_portal
        from services.file_storage import StoredFileError

        author_portal._show_error(StoredFileError("Supabase storage is not configured (SUPABASE_URL / KEY)."))

    app = AppTest.from_function(script, default_timeout=20).run()
    assert not app.exception
    text = " ".join(e.value for e in app.error)
    assert "Penyimpanan" in text and "SUPABASE" not in text.upper() and "configured" not in text
