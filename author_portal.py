"""Author-facing portal (Indonesian): pay by uploading proof, then download the LoA for 7 days."""

from __future__ import annotations

from datetime import date
from decimal import Decimal
from html import escape

import streamlit as st
from sqlalchemy import select

from models import InvoiceStatus, Payment, PaymentStatus
from services.author_loa import LOA_WINDOW_DAYS, loa_access, log_loa_download, read_loa_for_author
from services.core import BusinessRuleError, find_invoice_by_author_token, money, submit_payment
from services.file_storage import StoredFileError
from services.theme import theme_css

TABS = ["Pembayaran", "LoA"]

_CSS = """
<style>
[data-testid="stAppViewContainer"] {background: #F5F8FF;}
[data-testid="stSidebar"], [data-testid="stHeader"] {display: none;}
.block-container {max-width: 560px; padding-top: 1.2rem; padding-bottom: 120px;}
.pt-card {background: #fff; border-radius: 20px; padding: 18px 20px; margin: 0 0 14px;
          box-shadow: 0 2px 14px rgba(20, 40, 90, .08);}
.pt-hero {background: var(--jas-accent); color: #fff; border-radius: 24px; padding: 22px 22px 18px;
          margin: 0 0 14px; box-shadow: 0 6px 18px rgba(20, 40, 90, .16);}
.pt-hero .pt-label {opacity: .85; font-size: .9rem;}
.pt-hero .pt-amount {font-size: 2.1rem; font-weight: 800; line-height: 1.15; margin: 2px 0 8px;}
.pt-hero .pt-meta {opacity: .9; font-size: .85rem;}
.pt-journal {color: var(--jas-accent-text); font-weight: 700; font-size: .9rem; margin-bottom: 2px;}
.pt-title {font-weight: 700; font-size: 1.15rem; margin: 0 0 12px; color: #15202B;}
.pt-chip {display: inline-block; padding: 4px 12px; border-radius: 999px; font-weight: 700; font-size: .8rem;
          border: 1.5px solid currentColor; background: #fff;}
.pt-green {color: #1B5E20; background: #CFF3D3;} .pt-amber {color: #7A4800; background: #FDE1A8;}
.pt-purple {color: #3B1E8C; background: #E6DAFB;} .pt-red {color: #8A1C13; background: #FBD9D6;}
.pt-hero .pt-chip {border-color: transparent;}
.st-key-portal-tab {position: fixed; bottom: 12px; left: 50%; transform: translateX(-50%);
                    width: min(92vw, 520px); background: #fff; border-radius: 999px; padding: 6px;
                    box-shadow: 0 4px 22px rgba(20, 40, 90, .18); z-index: 999;}
.st-key-portal-tab [role="radiogroup"] {display: flex; gap: 6px; width: 100%;}
.st-key-portal-tab label {flex: 1; justify-content: center; padding: 10px 6px; border-radius: 999px; cursor: pointer;}
.st-key-portal-tab [data-testid="stRadio"], .st-key-portal-tab [data-testid="stRadioGroup"] {width: 100%;}
.st-key-portal-tab [data-testid="stRadioOption"] > div > div:first-child {display: none;}
.st-key-portal-tab [data-testid="stRadioGroup"] > div {flex: 1;}
.st-key-portal-tab [data-testid="stRadioOption"] {margin: 0; width: 100%; justify-content: center;}
[data-testid="stTextInputRootElement"], [data-testid="stNumberInputContainer"], [data-testid="stDateInputField"],
[data-testid="stTextAreaRootElement"], [data-testid="stFileUploaderDropzone"], textarea,
[data-testid="stTextInputRootElement"] input, [data-testid="stNumberInputContainer"] input {
    background: #fff !important; border-radius: 12px !important;}
[data-testid="stTextInputRootElement"], [data-testid="stNumberInputContainer"], [data-testid="stDateInputField"],
[data-testid="stTextAreaRootElement"], [data-testid="stFileUploaderDropzone"] {border: 1px solid #D5DDEB !important;}
[data-testid="stForm"] {background: #fff; border: 0; border-radius: 20px; box-shadow: 0 2px 14px rgba(20, 40, 90, .08);}
.st-key-portal-tab label:has(input:checked) {background: var(--jas-accent-soft);}
.st-key-portal-tab label:has(input:checked) p {color: var(--jas-accent-text); font-weight: 700;}
.stButton > button, .stFormSubmitButton > button, .stDownloadButton > button {border-radius: 14px; font-weight: 700;}
.stFormSubmitButton > button[kind="primary"], .stDownloadButton > button[kind="primary"] {
    background: var(--jas-accent); border-color: var(--jas-accent); color: #fff;}
</style>
"""


def invoice_chip(invoice_status: InvoiceStatus, latest_payment_status: PaymentStatus | None) -> tuple[str, str]:
    """Label and colour tone shown to the author for an invoice."""
    if invoice_status == InvoiceStatus.PAID:
        return "Lunas", "green"
    if invoice_status == InvoiceStatus.CANCELLED:
        return "Dibatalkan", "red"
    if invoice_status == InvoiceStatus.PAYMENT_SUBMITTED:
        return "Menunggu verifikasi", "purple"
    if latest_payment_status == PaymentStatus.REJECTED:
        return "Ditolak", "red"
    return "Belum bayar", "amber"


def _show_error(exc: Exception) -> None:
    if isinstance(exc, StoredFileError):
        # Never show storage/config details to authors.
        st.error("Penyimpanan file sedang bermasalah. Coba lagi nanti atau hubungi admin jurnal.")
    elif isinstance(exc, (BusinessRuleError, ValueError)):
        st.error(str(exc))
    else:
        st.error("Terjadi kesalahan. Silakan coba lagi atau hubungi admin jurnal.")


def _payment_tab(session, invoice, latest) -> None:
    journal = invoice.journal
    with st.container():
        st.markdown(
            '<div class="pt-card"><b>Cara pembayaran</b><br>'
            f"Metode: {escape(invoice.payment_method or 'Hubungi admin jurnal')}<br>"
            f"Bank: {escape(journal.bank_name or '-')}<br>"
            f"No. rekening: {escape(journal.bank_account or '-')}<br>"
            f"Atas nama: {escape(journal.account_holder or '-')}</div>",
            unsafe_allow_html=True,
        )
    if latest:
        st.caption(f"Konfirmasi terakhir: {latest.status.value} ({latest.submitted_at:%d %b %Y %H:%M})")
        if latest.status == PaymentStatus.REJECTED and latest.internal_notes:
            st.warning(f"Perlu perbaikan: {latest.internal_notes}")
    if invoice.status == InvoiceStatus.PAID:
        st.success("Pembayaran sudah terverifikasi. Tidak perlu konfirmasi lagi.")
        return
    if invoice.status == InvoiceStatus.CANCELLED:
        st.error("Tagihan ini telah dibatalkan.")
        return
    if invoice.status == InvoiceStatus.PAYMENT_SUBMITTED:
        st.info("Bukti pembayaran Anda sedang diverifikasi admin.")
        return
    with st.form("author-payment-form", clear_on_submit=False):
        payer = st.text_input("Nama pengirim")
        method = st.text_input("Bank / metode pembayaran")
        paid_date = st.date_input("Tanggal transfer", value=date.today(), max_value=date.today())
        amount = st.number_input("Jumlah dibayar", min_value=0.0, value=float(invoice.total_amount), step=1000.0)
        proof = st.file_uploader("Bukti transfer (PDF, PNG, JPG; maks 5 MB)", type=["pdf", "png", "jpg", "jpeg"])
        notes = st.text_area("Catatan (opsional)")
        sent = st.form_submit_button("Kirim bukti pembayaran", type="primary", use_container_width=True)
    if not sent:
        return
    if not payer.strip() or not method.strip() or proof is None:
        st.error("Nama pengirim, metode pembayaran, dan bukti transfer wajib diisi.")
        return
    try:
        submit_payment(
            session, invoice, payer_name=payer, payment_method=method, payment_date=paid_date,
            amount_paid=Decimal(str(amount)), upload_name=proof.name, upload_content=proof.getvalue(),
            notes=notes or None,
        )
        session.commit()
    except Exception as exc:
        session.rollback()
        _show_error(exc)
        return
    st.success("Bukti pembayaran terkirim dan menunggu verifikasi.")
    st.rerun()


def _loa_tab(session, invoice, session_factory) -> None:
    access = loa_access(session, invoice)
    if access.state == "unpaid":
        st.info("LoA tersedia setelah pembayaran Anda terverifikasi oleh admin.")
    elif access.state == "no_loa":
        st.info("LoA belum diterbitkan. Silakan hubungi admin jurnal.")
    elif access.state == "expired":
        st.warning(
            f"Masa unduh {LOA_WINDOW_DAYS} hari telah berakhir. Silakan hubungi admin jurnal untuk mendapatkan LoA."
        )
    else:
        loa = access.loa
        cache_key = f"portal-loa-{loa.id}"
        try:
            if cache_key not in st.session_state:
                st.session_state[cache_key] = read_loa_for_author(session, invoice, audit=False)
        except (BusinessRuleError, StoredFileError) as exc:
            _show_error(exc)
            return
        content, filename = st.session_state[cache_key]
        invoice_id, loa_id = invoice.id, loa.id

        def _log_click() -> None:
            with session_factory() as audit_session:
                from models import Invoice, LoADocument

                log_loa_download(audit_session, audit_session.get(Invoice, invoice_id), audit_session.get(LoADocument, loa_id))
                audit_session.commit()

        st.markdown(
            f'<div class="pt-card"><b>Letter of Acceptance</b><br>{escape(loa.document_number)}<br>'
            f'<span class="pt-journal">Tersedia {access.days_left} hari lagi</span></div>',
            unsafe_allow_html=True,
        )
        st.download_button(
            "Unduh LoA (PDF)", content, file_name=filename, mime="application/pdf", type="primary",
            use_container_width=True, key=f"loa-dl-{loa.id}", on_click=_log_click,
        )
        st.caption(f"Unduhan dibuka {LOA_WINDOW_DAYS} hari sejak pembayaran diverifikasi.")


def render_author_portal(token: str, session_factory=None) -> None:
    if session_factory is None:
        from services.database import SessionLocal as session_factory
    with session_factory() as session:
        invoice = find_invoice_by_author_token(session, token)
        if not invoice:
            st.error("Tautan ini tidak valid atau sudah kedaluwarsa. Hubungi admin jurnal untuk tautan baru.")
            return
        st.markdown(theme_css(invoice.journal.abbreviation) + _CSS, unsafe_allow_html=True)
        latest = session.scalar(
            select(Payment).where(Payment.invoice_id == invoice.id).order_by(Payment.submitted_at.desc())
        )
        label, tone = invoice_chip(invoice.status, latest.status if latest else None)
        st.markdown(f'<div class="pt-journal">{escape(invoice.journal.name)}</div>', unsafe_allow_html=True)
        st.markdown(f'<div class="pt-title">{escape(invoice.submission.manuscript_title)}</div>', unsafe_allow_html=True)
        st.markdown(
            '<div class="pt-hero"><div class="pt-label">Total tagihan</div>'
            f'<div class="pt-amount">{escape(money(invoice.total_amount, invoice.currency))}</div>'
            f'<div class="pt-meta">Invoice {escape(invoice.invoice_number)} &middot; jatuh tempo {invoice.due_date:%d %b %Y}</div>'
            f'<div style="margin-top:12px"><span class="pt-chip pt-{tone}">{label}</span></div></div>',
            unsafe_allow_html=True,
        )
        tab = st.radio("Menu", TABS, horizontal=True, key="portal-tab", label_visibility="collapsed")
        if tab == "Pembayaran":
            _payment_tab(session, invoice, latest)
        else:
            _loa_tab(session, invoice, session_factory)
