"""Header/footer of a journal master follow Word's section inheritance; a master without any is not an error."""

from __future__ import annotations

import io
import json

import pytest
from docx import Document
from docx.enum.section import WD_SECTION
from docx.oxml import OxmlElement

from services.article_revision_service import (
    auto_format_and_generate, authorized_article_artifact_bytes, create_article_revision_job,
)
from services.article_template_service import upload_article_template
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
