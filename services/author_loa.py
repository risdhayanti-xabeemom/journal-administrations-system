"""Author self-service LoA download, open for 7 days after the payment is verified.

The window only limits what the author can fetch through the portal. The LoA record,
its PDF and its public verification page are never touched.
"""

from __future__ import annotations

import math
from dataclasses import dataclass
from datetime import datetime, timedelta, timezone
from typing import Literal

from sqlalchemy import select
from sqlalchemy.orm import Session

from models import Invoice, InvoiceStatus, LoADocument, LoAStatus, Payment, PaymentStatus
from services.core import BusinessRuleError, log_audit
from services.file_storage import StoredFileError, read_file

LOA_WINDOW_DAYS = 7

State = Literal["ok", "unpaid", "expired", "no_loa"]


@dataclass(frozen=True)
class LoAAccess:
    state: State
    loa: LoADocument | None = None
    expires_at: datetime | None = None
    days_left: int = 0


def _utc(value: datetime) -> datetime:
    return value.replace(tzinfo=timezone.utc) if value.tzinfo is None else value


def _verified_at(session: Session, invoice: Invoice) -> datetime | None:
    payments = session.scalars(
        select(Payment).where(
            Payment.invoice_id == invoice.id,
            Payment.status == PaymentStatus.VERIFIED,
            Payment.verified_at.is_not(None),
        )
    )
    stamps = [_utc(p.verified_at) for p in payments]
    return max(stamps) if stamps else None


def _valid_loa(session: Session, invoice: Invoice) -> LoADocument | None:
    return session.scalar(
        select(LoADocument)
        .where(LoADocument.submission_id == invoice.submission_id, LoADocument.status == LoAStatus.VALID)
        .order_by(LoADocument.version.desc())
    )


def loa_access(session: Session, invoice: Invoice, now: datetime | None = None) -> LoAAccess:
    now = _utc(now) if now else datetime.now(timezone.utc)
    verified = _verified_at(session, invoice) if invoice.status == InvoiceStatus.PAID else None
    if verified is None:
        return LoAAccess("unpaid")
    loa = _valid_loa(session, invoice)
    if loa is None or not loa.pdf_path:
        return LoAAccess("no_loa")
    expires = verified + timedelta(days=LOA_WINDOW_DAYS)
    if now >= expires:
        return LoAAccess("expired", loa, expires, 0)
    days_left = max(1, math.ceil((expires - now) / timedelta(days=1)))
    return LoAAccess("ok", loa, expires, days_left)


def log_loa_download(session: Session, invoice: Invoice, loa: LoADocument) -> None:
    log_audit(
        session,
        action="AUTHOR_LOA_DOWNLOADED",
        object_type="loa_document",
        object_id=loa.id,
        user_id=None,
        journal_id=invoice.journal_id,
        new={"invoice": invoice.invoice_number, "version": loa.version},
    )


def read_loa_for_author(
    session: Session, invoice: Invoice, now: datetime | None = None, *, audit: bool = True
) -> tuple[bytes, str]:
    """Return ``(pdf_bytes, filename)`` if the window is open; otherwise raise BusinessRuleError.

    ``audit=False`` is for rendering a download button; the click then calls ``log_loa_download``.
    """
    access = loa_access(session, invoice, now)
    if access.state != "ok" or access.loa is None:
        raise BusinessRuleError("LoA tidak tersedia untuk diunduh.")
    try:
        content = read_file(access.loa.pdf_path)
    except StoredFileError as exc:
        raise BusinessRuleError("Dokumen sementara tidak dapat diambil, coba lagi nanti.") from exc
    if content is None:
        raise BusinessRuleError("File LoA tidak ditemukan. Hubungi admin jurnal.")
    if audit:
        log_loa_download(session, invoice, access.loa)
    filename = access.loa.document_number.replace("/", "-").replace(" ", "-") + ".pdf"
    return content, filename
