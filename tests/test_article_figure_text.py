"""Text boxes belong to the author's figure: formatting must leave them byte-for-byte unchanged."""

from __future__ import annotations

import io
from zipfile import ZipFile

import pytest
from docx import Document
from lxml import etree

from services.article_formatting import (
    apply_safe_fixes, audit_article, extract_style_profile, formatting_integrity,
)
from services.article_revision_service import auto_format_and_generate, create_article_revision_job
from services.article_template_service import ELKOLIND_INITIAL_RULES, upload_article_template
from test_article_revision import (  # noqa: F401
    _elkolind_template, _manuscript_with_abstract_keywords, _template, case,
)
from test_revision import _save

NAMESPACES = (
    'xmlns:w="http://schemas.openxmlformats.org/wordprocessingml/2006/main" '
    'xmlns:mc="http://schemas.openxmlformats.org/markup-compatibility/2006" '
    'xmlns:wps="http://schemas.microsoft.com/office/word/2010/wordprocessingShape" '
    'xmlns:wp="http://schemas.openxmlformats.org/drawingml/2006/wordprocessingDrawing" '
    'xmlns:a="http://schemas.openxmlformats.org/drawingml/2006/main" xmlns:v="urn:schemas-microsoft-com:vml"'
)
NS = {"w": "http://schemas.openxmlformats.org/wordprocessingml/2006/main"}
LABEL = "Mulai proses sensor membaca data lalu mengirim hasil ke server"


def _text_box_run(text: str) -> etree._Element:
    box = ('<w:txbxContent><w:p><w:pPr><w:jc w:val="right"/></w:pPr><w:r><w:rPr><w:rFonts w:ascii="Arial"/>'
           f'<w:b/><w:sz w:val="14"/></w:rPr><w:t>{text}</w:t></w:r></w:p></w:txbxContent>')
    return etree.fromstring(
        f'<w:r {NAMESPACES}><mc:AlternateContent><mc:Choice Requires="wps"><w:drawing><wp:inline><a:graphic>'
        f'<a:graphicData uri="x"><wps:wsp><wps:txbx>{box}</wps:txbx></wps:wsp></a:graphicData></a:graphic></wp:inline>'
        f'</w:drawing></mc:Choice><mc:Fallback><w:pict><v:shape><v:textbox>{box}</v:textbox></v:shape></w:pict>'
        '</mc:Fallback></mc:AlternateContent></w:r>')


def _manuscript(own_text: str, box_text: str = LABEL) -> bytes:
    document = Document(io.BytesIO(_manuscript_with_abstract_keywords()))
    heading = next(item for item in document.paragraphs if item.text == "Introduction")
    paragraph = document.add_paragraph(own_text)
    paragraph._p.append(_text_box_run(box_text))
    heading._p.addnext(paragraph._p)
    return _save(document)


def _figures(content: bytes) -> list[bytes]:
    with ZipFile(io.BytesIO(content)) as archive:
        root = etree.fromstring(archive.read("word/document.xml"))
    return [etree.tostring(item) for item in root.xpath(".//w:drawing|.//w:pict", namespaces=NS)]


@pytest.mark.parametrize("own_text", ["", "Alur sistem ditunjukkan pada bagan berikut ini."])
@pytest.mark.parametrize("box_text", [LABEL, "Gambar 1. Alur sistem"])
@pytest.mark.parametrize("elkolind", [False, True])
def test_text_inside_a_figure_is_never_formatted(own_text, box_text, elkolind):
    original = _manuscript(own_text, box_text)
    template, rules = (_elkolind_template(), ELKOLIND_INITIAL_RULES) if elkolind else (_template(), {})
    profile = extract_style_profile(template)
    findings = audit_article(original, profile, rules)
    safe = {item.id for item in findings if item.status == "SAFE_FIX_AVAILABLE"}
    assert safe
    formatted = apply_safe_fixes(original, findings, safe)
    integrity = formatting_integrity(original, formatted)
    assert integrity["passed"], integrity["checks"]
    assert _figures(formatted) == _figures(original)
    remaining = [item for item in audit_article(formatted, profile, rules) if item.status == "SAFE_FIX_AVAILABLE"]
    assert remaining == []


def test_the_paragraph_around_the_figure_is_still_formatted():
    original = _manuscript("Alur sistem ditunjukkan pada bagan berikut ini.")
    findings = audit_article(original, extract_style_profile(_template("Gadugi")), {})
    formatted = apply_safe_fixes(original, findings, {item.id for item in findings if item.status == "SAFE_FIX_AVAILABLE"})
    paragraph = next(item for item in Document(io.BytesIO(formatted)).paragraphs if item.text.startswith("Alur sistem"))
    assert paragraph.runs[0].font.name == "Gadugi"


def test_figure_damage_is_still_blocked():
    original = _manuscript("Alur sistem.")
    document = Document(io.BytesIO(original))
    for node in document.element.body.xpath(".//w:drawing//w:sz"):
        node.getparent().remove(node)
    assert formatting_integrity(original, _save(document))["checks"]["figures_unchanged"] is False


def test_fast_auto_format_succeeds_with_a_text_box(case):  # noqa: F811
    session, store, _elkolind, journal, _editor, user, _finance, _submission = case
    upload_article_template(session, journal, user, filename="t.docx", content=_template(), rules={}, storage=store)
    job = create_article_revision_job(session, journal, user, submission=None, title="Artikel", submission_identifier="1",
        mode="TEMPLATE_ONLY", filename="a.docx", content=_manuscript("Alur sistem."), storage=store)
    assert len(auto_format_and_generate(session, journal, user, job.id, storage=store)) == 2
    assert job.status == "FORMATTED"
