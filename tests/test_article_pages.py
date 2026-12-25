"""Page ranges: continuous within a volume, restarting at 1 for a new volume."""

from __future__ import annotations

import io
import json
import shutil
from pathlib import Path
from zipfile import ZipFile

import pytest
from docx import Document
from docx.enum.section import WD_SECTION
from docx.oxml import OxmlElement
from docx.oxml.ns import qn
from openpyxl import load_workbook
from streamlit.testing.v1 import AppTest

import article_revision_page
from models import ArticleRevisionArtifact, ArticleRevisionJob
from services import article_pages as pages
from services.article_revision_service import (
    ArticleRevisionRuleError, article_revision_history, auto_format_and_generate, authorized_article_artifact_bytes,
    create_article_revision_job,
)
from services.article_template_service import active_article_template, upload_article_template
from services.core import AuthorizationError
from services.revision_storage import LocalRevisionStorage
from test_article_revision import _elkolind_template, _manuscript_with_abstract_keywords, _template, case  # noqa: F401
from test_article_revision_ui import _article_app
from test_revision import _manuscript, _save


def _docx(page_total: int = 1, *, sections: int = 1, field: bool = False) -> bytes:
    document = Document()
    for number in range(page_total):
        document.add_paragraph(f"Isi {number}")
        if number < page_total - 1:
            document.add_page_break()
    for _ in range(sections - 1):
        document.add_section(WD_SECTION.CONTINUOUS)
    if field:
        simple = OxmlElement("w:fldSimple")
        simple.set(qn("w:instr"), " PAGE ")
        document.sections[0].footer.paragraphs[0]._p.append(simple)
    return _save(document)


def _starts(content: bytes) -> list[str | None]:
    result = []
    for section in Document(io.BytesIO(content)).sections:
        node = section._sectPr.find(qn("w:pgNumType"))
        result.append(None if node is None else node.get(qn("w:start")))
    return result


@pytest.fixture()
def make(case):  # noqa: F811
    session, store, _elkolind, journal, _editor, user, _finance, _submission = case

    def build(identifier: str, volume: str = "7") -> ArticleRevisionJob:
        if active_article_template(session, journal.id) is None:
            upload_article_template(session, journal, user, filename="t.docx", content=_template(), rules={}, storage=store)
        job = create_article_revision_job(session, journal, user, submission=None, title=f"Artikel {identifier}",
            submission_identifier=identifier, mode="TEMPLATE_ONLY", filename="a.docx", content=_manuscript(),
            metadata={"volume": volume}, storage=store)
        key, digest = store.put(job.id, "formatted_manuscript", _docx(field=True), ".docx")
        session.add(ArticleRevisionArtifact(job_id=job.id, kind="FORMATTED_MANUSCRIPT", version=1,
            filename="Formatted_Manuscript.docx", storage_key=key, sha256=digest, created_by=user.id))
        job.status = "FORMATTED"
        session.commit()
        session.refresh(job)
        return job

    def assign(job, start, count, volume="7", issue="1"):
        return pages.assign_article_pages(session, journal, user, job.id, volume=volume, issue=issue,
            start=start, count=count, storage=store)

    return session, store, journal, user, build, assign


def test_start_page_is_set_once_and_runs_through_all_sections():
    original = _docx(sections=3)
    once = pages.set_start_page(original, 37)
    assert _starts(once) == ["37", None, None]
    assert _starts(pages.set_start_page(once, 5)) == ["5", None, None]
    with ZipFile(io.BytesIO(original)) as before, ZipFile(io.BytesIO(once)) as after:
        assert before.namelist() == after.namelist()
        assert all(before.read(n) == after.read(n) for n in before.namelist() if n != "word/document.xml")
    assert [p.text for p in Document(io.BytesIO(once)).paragraphs] == [p.text for p in Document(io.BytesIO(original)).paragraphs]


def test_later_section_restart_is_removed_and_schema_order_kept():
    document = Document(io.BytesIO(_docx(sections=2)))
    restart = OxmlElement("w:pgNumType")
    restart.set(qn("w:start"), "1")
    document.sections[1]._sectPr.append(restart)
    result = pages.set_start_page(_save(document), 12)
    assert _starts(result) == ["12", None]
    names = [child.tag.split("}")[1] for child in Document(io.BytesIO(result)).sections[0]._sectPr]
    assert names.index("pgMar") < names.index("pgNumType") < names.index("cols")


def test_page_field_detection():
    assert pages.has_page_number_field(_docx(field=True))
    assert not pages.has_page_number_field(_docx())


@pytest.mark.skipif(not shutil.which("soffice"), reason="LibreOffice is not installed")
def test_page_count_ignores_an_even_start_page():
    assert pages.count_pages(pages.set_start_page(_docx(3), 38)) == 3


def test_volume_continues_across_issues_and_new_volume_restarts(make):
    session, _store, journal, user, build, assign = make
    first, second, third = build("333"), build("507"), build("780", volume="8")
    assign(first, 1, 36)
    ledger = pages.page_ledger(session, journal, user)
    assert pages.suggested_start(ledger, second, "Vol. 07") == 37
    assert pages.suggested_start(ledger, third, "8") == 1
    assign(second, 37, 6, issue="2")
    ledger = pages.page_ledger(session, journal, user)
    assert [(item.identifier, item.start, item.end) for item in ledger] == [("333", 1, 36), ("507", 37, 42)]
    assert pages.suggested_start(ledger, second, "7") == 37


def test_assignment_creates_new_version_and_keeps_the_old_one(make):
    session, store, journal, user, build, assign = make
    job = build("333")
    job.status = "COMPLETED"
    session.commit()
    artifact = assign(job, 37, 10)
    assert artifact.version == 2 and artifact.filename == "Formatted_Manuscript_hal_37-46.docx"
    assert len(job.artifacts) == 2 and job.status == "FORMATTED"
    _, content = authorized_article_artifact_bytes(session, journal, user, artifact.id, storage=store)
    assert _starts(content) == ["37"]
    assert json.loads(job.metadata_json)["volume"] == "7"
    assert assign(job, 40, 10).version == 3
    event = [e for e in article_revision_history(session, journal, user, job.id) if e.action == "ARTICLE_PAGES_ASSIGNED"][-1]
    assert json.loads(event.previous_value)["start"] == 37 and json.loads(event.new_value)["end"] == 49


def test_overlap_and_gap_are_warned_but_other_articles_do_not_move(make):
    session, _store, journal, user, build, assign = make
    first, second, third = build("1"), build("2"), build("3")
    assign(first, 1, 10)
    assign(third, 21, 10)
    ledger = pages.page_ledger(session, journal, user)
    assert pages.page_warnings(ledger, second, "7", 11, 10) == []
    assert "Bertabrakan dengan #1" in pages.page_warnings(ledger, second, "7", 10, 11)[0]
    assert pages.page_warnings(ledger, second, "7", 12, 8) == [
        "Halaman 11–11 terlewat setelah #1.", "Halaman 20–20 terlewat sebelum #3."]
    assign(first, 1, 12)
    assert pages.saved_pages(third).start == 21


def test_same_article_in_two_jobs_is_counted_once(make):
    session, _store, journal, user, build, assign = make
    old, new = build("333"), build("333")
    assign(old, 1, 10)
    assert pages.suggested_start(pages.page_ledger(session, journal, user), new, "7") == 1
    assign(new, 1, 12)
    assert [item.end for item in pages.page_ledger(session, journal, user)] == [12]


@pytest.mark.parametrize("volume, issue, start, count", [("", "1", 1, 1), ("7/8", "1", 1, 1), ("7", "a b", 1, 1),
                                                         ("7", "1", 0, 1), ("7", "1", 1, 0), ("7", "1", 99999, 2)])
def test_invalid_values_are_rejected(make, volume, issue, start, count):
    _session, _store, _journal, _user, build, assign = make
    job = build("333")
    with pytest.raises(ArticleRevisionRuleError):
        assign(job, start, count, volume, issue)
    assert pages.saved_pages(job) is None and len(job.artifacts) == 1


def test_unformatted_job_and_other_journal_editor_are_rejected(make, case):  # noqa: F811
    session, store, journal, _user, build, assign = make
    job = build("333")
    with pytest.raises(AuthorizationError):
        pages.assign_article_pages(session, journal, case[4], job.id, volume="7", issue="1", start=1, count=1, storage=store)
    job.status = "ANALYZED"
    session.commit()
    with pytest.raises(ArticleRevisionRuleError):
        assign(job, 1, 1)


def test_elkolind_pages_must_match_the_printed_volume(case):  # noqa: F811
    session, store, journal, _other, editor, _outsider, _finance, submission = case
    upload_article_template(session, journal, editor, filename="e.docx", content=_elkolind_template(),
        rules={"required_sections": ["Introduction", "References"], "left_margin_mm": 14.32, "right_margin_mm": 14.32}, storage=store)
    job = create_article_revision_job(session, journal, editor, submission=submission, title=submission.manuscript_title,
        submission_identifier="11397", mode="TEMPLATE_ONLY", filename="a.docx", content=_manuscript_with_abstract_keywords(),
        metadata={"volume": "13", "issue": "3", "publication_month": "September", "publication_year": "2026",
                  "doi_suffix": "11397", "first_author": "A. Author"}, storage=store)
    auto_format_and_generate(session, journal, editor, job.id, storage=store)
    with pytest.raises(ArticleRevisionRuleError, match="ELKOLIND"):
        pages.assign_article_pages(session, journal, editor, job.id, volume="14", issue="3", start=1, count=5, storage=store)
    artifact = pages.assign_article_pages(session, journal, editor, job.id, volume="13", issue="3", start=488, count=7, storage=store)
    _, content = authorized_article_artifact_bytes(session, journal, editor, artifact.id, storage=store)
    assert _starts(content)[0] == "488" and pages.has_page_number_field(content)


def test_excel_has_one_sheet_per_volume_and_escapes_formulas(make):
    session, _store, journal, user, build, assign = make
    risky = build("333")
    risky.article_title = "=1+1"
    assign(risky, 1, 5)
    assign(build("780"), 1, 4, volume="8")
    workbook = load_workbook(io.BytesIO(pages.ledger_xlsx(pages.page_ledger(session, journal, user))))
    assert workbook.sheetnames == ["Vol 7", "Vol 8"]
    assert [cell.value for cell in workbook["Vol 7"][2]] == ["333", "'=1+1", "1", 5, 1, 5]


def test_editor_sets_pages_in_the_app(tmp_path: Path, monkeypatch):
    import services.article_revision_service as revision_service
    import services.article_template_service as template_service

    storage = LocalRevisionStorage(tmp_path / "private")
    for module in (revision_service, template_service, pages):
        monkeypatch.setattr(module, "get_revision_storage", lambda: storage)
    monkeypatch.setattr(article_revision_page, "count_pages", lambda content: 10)
    mime = "application/vnd.openxmlformats-officedocument.wordprocessingml.document"
    app = AppTest.from_function(_article_app, args=(str(tmp_path),), default_timeout=20).run()

    def click(label):
        next(item for item in app.button if item.label == label).click().run()
        assert not app.exception

    def number(label):
        return next(item for item in app.number_input if item.label == label)

    app.file_uploader[0].set_value(("master.docx", _template(), mime))
    click("Upload and activate Article Template")
    app.text_input[0].set_value("Controlled Revision of a Novel Method")
    app.text_input[1].set_value("11397")
    app.file_uploader[1].set_value(("author.docx", _manuscript(), mime))
    click("Create formatting job")
    click("Auto Format & Generate")
    assert next(item for item in app.button if item.label == "Simpan & buat ulang DOCX").disabled
    next(item for item in app.text_input if item.label == "Volume").set_value("7").run()
    assert (number("Jumlah halaman").value, number("Halaman awal").value) == (10, 1)
    number("Halaman awal").set_value(37).run()
    click("Simpan & buat ulang DOCX")
    assert any("Halaman 37–46 tersimpan" in item.value for item in app.success)
    assert any(item.label == "Volume" for item in app.selectbox)
