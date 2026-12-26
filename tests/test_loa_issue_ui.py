"""Issuing a LoA always tells the user what happened, and the draft label does not change the layout."""

from __future__ import annotations

import shutil
from pathlib import Path

import pytest
from docx import Document
from docx.oxml.ns import qn
from streamlit.testing.v1 import AppTest

from services.docx_templates import add_draft_header, convert_docx_to_pdf


def _loa_app(folder: str, issue_pages: int, failure: str) -> None:
    from datetime import date
    from pathlib import Path

    from sqlalchemy import create_engine, select
    from sqlalchemy.orm import Session

    import services.core as core
    from app import loa_page
    from models import Base, DocumentTemplate, EditorialStatus, Journal, Role, Submission, TemplateStatus, User
    from services.docx_templates import GeneratedLoA

    root = Path(folder)

    def render(template, submission, *, output_stem, verification_token=None, **_kwargs):
        if verification_token and failure:
            raise (core.BusinessRuleError if failure == "rule" else RuntimeError)("Penyimpanan bermasalah")
        docx, pdf = root / f"{output_stem}.docx", root / f"{output_stem}.pdf"
        docx.write_bytes(b"docx")
        pdf.write_bytes(b"%PDF-1.7\n")
        return GeneratedLoA(docx, pdf, issue_pages if verification_token else 1, "f" * 64)

    original, core._generate_template_loa = core._generate_template_loa, render
    engine = create_engine("sqlite:///" + (root / "loa.db").as_posix())
    Base.metadata.create_all(engine)
    try:
        with Session(engine, expire_on_commit=False) as session:
            journal = session.scalar(select(Journal))
            if journal is None:
                journal = Journal(name="J", abbreviation="JASENS", loa_number_format="{sequence:02d}/{journal}/{year}")
                user = User(email="a@local.test", display_name="A", password_hash="x", role=Role.SUPER_ADMIN)
                session.add_all([journal, user])
                session.flush()
                session.add_all([
                    Submission(journal_id=journal.id, manuscript_title="Judul", corresponding_author="A", email="b@local.test",
                               editorial_status=EditorialStatus.ACCEPTED, date_accepted=date.today()),
                    DocumentTemplate(journal_id=journal.id, template_type="LOA", original_filename="t.docx", storage_path="t",
                                     version=1, status=TemplateStatus.ACTIVE, active_key=f"{journal.id}:LOA",
                                     uploaded_by=user.id, checksum="c", field_mapping="{}"),
                ])
                session.commit()
            loa_page(session, journal, session.scalar(select(User)))
    finally:
        core._generate_template_loa = original
        engine.dispose()


def _click(app, label):
    app = next(item for item in app.button if item.label == label).click().run()
    assert not app.exception
    return app


def _previewed(tmp_path, issue_pages=1, failure=""):
    app = AppTest.from_function(_loa_app, args=(str(tmp_path), issue_pages, failure), default_timeout=25).run()
    return _click(app, "Generate Preview")


def test_success_message_survives_the_rerun(tmp_path):
    app = _click(_previewed(tmp_path), "Issue LoA")
    assert any("berhasil diterbitkan" in item.value for item in app.success)
    assert any("berhasil diterbitkan" in item.value for item in app.toast)


@pytest.mark.parametrize("failure,expected", [("rule", "Penyimpanan bermasalah"), ("crash", "RuntimeError")])
def test_failure_is_shown_above_the_button(tmp_path, failure, expected):
    app = _click(_previewed(tmp_path, failure=failure), "Issue LoA")
    assert any("belum terbit" in item.value for item in app.toast)
    nodes = list(app.main)
    error = next(i for i, node in enumerate(nodes) if node.type == "error" and expected in node.value)
    button = next(i for i, node in enumerate(nodes) if node.type == "button" and node.label == "Issue LoA")
    assert error < button


def test_letter_that_grows_when_issued_can_still_be_approved(tmp_path):
    app = _click(_previewed(tmp_path, issue_pages=2), "Issue LoA")
    assert any("2 pages" in item.value for item in app.error)
    app = next(item for item in app.checkbox if "multi-page" in item.label).check().run()
    app = _click(app, "Issue LoA")
    assert any("berhasil diterbitkan" in item.value for item in app.success)


def test_draft_label_keeps_later_headers_and_takes_no_space(tmp_path):
    path = tmp_path / "d.docx"
    document = Document()
    document.sections[0].header.paragraphs[0].text = "Kop"
    document.add_section()
    document.save(path)
    add_draft_header(path, "DRAFT")
    result = Document(path)
    assert result.sections[1].header.is_linked_to_previous
    first = result.sections[0].header.paragraphs
    assert [item.text for item in first] == ["DRAFT", "Kop"]
    assert first[0]._p.pPr.find(qn("w:framePr")) is not None


@pytest.mark.skipif(not shutil.which("soffice"), reason="needs LibreOffice")
def test_jasens_draft_has_the_page_count_of_the_letter(tmp_path):
    source = Path(__file__).resolve().parents[1] / "templates/loa/jasens/v2/Draft_LoA_JASENS_signature.docx"
    draft = tmp_path / "draft.docx"
    shutil.copy(source, draft)
    add_draft_header(draft, "DRAFT PREVIEW")
    assert convert_docx_to_pdf(draft, tmp_path / "d.pdf") == convert_docx_to_pdf(source, tmp_path / "s.pdf") == 1
