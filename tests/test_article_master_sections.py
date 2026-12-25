"""Header/footer of a journal master follow Word's section inheritance; a master without any is not an error."""

from __future__ import annotations

import io
import json

import pytest
from docx import Document
from docx.enum.section import WD_SECTION
from docx.oxml import OxmlElement

from services.article_metadata import ArticleMetadataError
from services.article_pages import assign_article_pages, printed_volume_issue
from services.article_revision_service import (
    auto_format_and_generate, authorized_article_artifact_bytes, create_article_revision_job,
    update_article_job_metadata,
)
from services.article_template_service import upload_article_template
from services.revision_analysis import analyze_manuscript
from test_article_revision import _manuscript_with_abstract_keywords, _template, case  # noqa: F401
from test_revision import _save


def _master(*, sections: int = 2, header: bool = True, first: bool = False, tracked: bool = False) -> bytes:
    document = Document(io.BytesIO(_template()))
    section = document.sections[0]
    for reference in list(section._sectPr.xpath("./w:headerReference|./w:footerReference|./w:titlePg")):
        section._sectPr.remove(reference)
    if header:
        section.header.is_linked_to_previous = False
        section.header.paragraphs[0].text = "JASENS HEADER"
        section.footer.is_linked_to_previous = False
        section.footer.paragraphs[0].text = "JASENS FOOTER"
    if first:
        section.different_first_page_header_footer = True
        section.first_page_header.is_linked_to_previous = False
        section.first_page_header.paragraphs[0].text = "JASENS BANNER"
    for _ in range(sections - 1):
        added = document.add_section(WD_SECTION.CONTINUOUS)
        added.different_first_page_header_footer = False
    if tracked:
        change = OxmlElement("w:sectPrChange")
        change.append(OxmlElement("w:sectPr"))
        document.sections[-1]._sectPr.append(change)
    return _save(document)


def _manuscript(sections: int = 1) -> bytes:
    document = Document(io.BytesIO(_manuscript_with_abstract_keywords()))
    document.sections[0].header.is_linked_to_previous = False
    document.sections[0].header.paragraphs[0].text = "HEADER PENULIS"
    for _ in range(sections - 1):
        document.add_section(WD_SECTION.NEW_PAGE)
    return _save(document)


@pytest.fixture()
def generate(case):  # noqa: F811
    session, store, _elkolind, journal, _editor, user, _finance, _submission = case

    def run(master: bytes, manuscript: bytes):
        upload_article_template(session, journal, user, filename="t.docx", content=master,
            rules={"header_footer_mode": "MASTER"}, storage=store)
        job = create_article_revision_job(session, journal, user, submission=None, title="Artikel", submission_identifier="1",
            mode="TEMPLATE_ONLY", filename="a.docx", content=manuscript, storage=store)
        artifact = auto_format_and_generate(session, journal, user, job.id, storage=store)[0]
        _, content = authorized_article_artifact_bytes(session, journal, user, artifact.id, storage=store)
        assert job.status == "FORMATTED"
        return Document(io.BytesIO(content)), json.loads(job.integrity_json)["master_header_footer"]

    return run


@pytest.mark.parametrize("options", [{"sections": 1}, {"sections": 2}, {"sections": 3}, {"sections": 1, "tracked": True}])
def test_header_and_footer_are_found_in_any_section(generate, options):
    document, details = generate(_master(**options), _manuscript())
    assert details["applied"] is True
    assert document.sections[0].header.paragraphs[0].text == "JASENS HEADER"
    assert document.sections[0].footer.paragraphs[0].text == "JASENS FOOTER"


def test_inherited_first_page_banner_only_opens_the_article(generate):
    document, _ = generate(_master(first=True), _manuscript(sections=2))
    assert [item.different_first_page_header_footer for item in document.sections] == [True, False]
    assert document.sections[0].first_page_header.paragraphs[0].text == "JASENS BANNER"
    assert document.sections[1].header.paragraphs[0].text == "JASENS HEADER"


def test_master_without_header_footer_keeps_the_authors(generate):
    document, details = generate(_master(header=False), _manuscript())
    assert details["applied"] is False
    assert document.sections[0].header.paragraphs[0].text == "HEADER PENULIS"


def _placeholder_master() -> bytes:
    """Same header structure as the JASENS master: sample authors with superscripts, then volume placeholders."""
    document = Document(io.BytesIO(_master()))
    header = document.sections[0].header
    names = header.paragraphs[0]
    names.text = "Penulis"
    names.add_run("1").font.superscript = True
    names.add_run(", Penulis")
    names.add_run("2 ").font.superscript = True
    header.add_paragraph("JASENS Vol. {{volume}} No. {{issue}} ({{publication_year}}) xx – xx")
    return _save(document)


@pytest.fixture()
def placeholder_job(case):  # noqa: F811
    session, store, _elkolind, journal, _editor, user, _finance, _submission = case
    upload_article_template(session, journal, user, filename="t.docx", content=_placeholder_master(),
        rules={"header_footer_mode": "MASTER"}, storage=store)
    job = create_article_revision_job(session, journal, user, submission=None, title="Artikel", submission_identifier="1",
        mode="TEMPLATE_ONLY", filename="a.docx", content=_manuscript(), storage=store)

    def run(**metadata: str):
        update_article_job_metadata(session, journal, user, job.id, metadata=metadata, article_title="Artikel")
        artifact = auto_format_and_generate(session, journal, user, job.id, storage=store)[0]
        _, content = authorized_article_artifact_bytes(session, journal, user, artifact.id, storage=store)
        return Document(io.BytesIO(content)), printed_volume_issue(job, journal)

    return run


def test_journal_header_prints_volume_and_real_authors(placeholder_job):
    document, printed = placeholder_job(volume="5", issue="2", publication_year="2026", authors="Ani Sari, Budi Santoso")
    lines = [item.text for item in document.sections[0].header.paragraphs]
    assert lines[0].strip() == "Ani Sari, Budi Santoso"
    assert not any(run.font.superscript and run.text.strip() for run in document.sections[0].header.paragraphs[0].runs)
    assert "JASENS Vol. 5 No. 2 (2026) xx – xx" in lines
    assert printed == ("5", "2")


@pytest.mark.parametrize("metadata, message", [
    ({}, "volume"),
    ({"volume": "5", "issue": "2", "publication_year": "26", "authors": "Ani"}, "four digits"),
    ({"volume": "5", "issue": "2", "publication_year": "2026"}, "Penulis1"),
])
def test_incomplete_header_data_is_never_printed(placeholder_job, metadata, message):
    with pytest.raises(ArticleMetadataError, match=message):
        placeholder_job(**metadata)


def test_whole_paragraph_in_a_heading_style_is_text_not_a_heading():
    manuscript = Document()
    manuscript.add_paragraph("Abstrak", style="Heading 1")
    text = ("Kualitas udara yang buruk di dalam ruangan dapat mengganggu kesehatan. " * 8).strip()
    manuscript.add_paragraph(text, style="Heading 1")
    manuscript.add_paragraph("Pendahuluan", style="Heading 1")
    structure = analyze_manuscript(_save(manuscript))
    assert [item.kind for item in structure.paragraphs] == ["ABSTRACT_HEADING", "PARAGRAPH", "SECTION_HEADING"]
    assert structure.abstract == text


def _lines(document, first_page: bool = True) -> list[str]:
    if first_page:
        return [item.text.strip() for item in document.tables[0].cell(0, 0).paragraphs]
    return [item.text.strip() for item in document.sections[0].header.paragraphs]


def test_first_page_and_header_get_volume_then_pages(case):  # noqa: F811
    session, store, _elkolind, journal, _editor, user, _finance, _submission = case
    upload_article_template(session, journal, user, filename="t.docx", content=_placeholder_master(),
        rules={"header_footer_mode": "MASTER"}, storage=store)
    manuscript = Document(io.BytesIO(_manuscript()))
    table = manuscript.add_table(rows=1, cols=1)
    manuscript.paragraphs[0]._p.addprevious(table._tbl)
    line = table.cell(0, 0).paragraphs[0]
    for part in ("  ", "V", "ol. x No. ", "x (20xx", ") xx - ", "xx"):
        line.add_run(part)
    reference = "Vol. 9 No. 8 (2019) 12 - 15"
    manuscript.add_paragraph(reference)
    job = create_article_revision_job(session, journal, user, submission=None, title="Artikel", submission_identifier="1",
        mode="TEMPLATE_ONLY", filename="a.docx", content=_save(manuscript), storage=store,
        metadata={"volume": "5", "issue": "2", "publication_year": "2026", "authors": "Ani Sari"})

    def read(artifact):
        return Document(io.BytesIO(authorized_article_artifact_bytes(session, journal, user, artifact.id, storage=store)[1]))

    document = read(auto_format_and_generate(session, journal, user, job.id, storage=store)[0])
    assert _lines(document) == ["Vol. 5 No. 2 (2026) xx - xx"]
    # Assigning pages twice must replace the earlier range, not keep it.
    for start, end in ((37, 40), (9, 12)):
        document = read(assign_article_pages(session, journal, user, job.id, volume="5", issue="2",
                                             start=start, count=4, storage=store))
        assert _lines(document) == [f"Vol. 5 No. 2 (2026) {start} - {end}"]
        assert f"JASENS Vol. 5 No. 2 (2026) {start} – {end}" in _lines(document, first_page=False)
        assert document.paragraphs[-1].text == reference
