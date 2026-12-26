"""Title size, spacing and e-ISSN follow the template's sample text, not only its Word styles."""

from __future__ import annotations

import io
import json

import pytest
from docx import Document
from docx.oxml import OxmlElement
from docx.oxml.ns import qn
from docx.shared import Pt

from services.article_layout import format_layout, template_layout
from services.article_metadata import fill_volume_line, journal_e_issn
from services.article_revision_service import (
    auto_format_and_generate, authorized_article_artifact_bytes, create_article_revision_job,
)
from services.article_template_service import upload_article_template
from test_article_revision import case  # noqa: F401
from test_revision import _save

TITLE = "Rancang Bangun Sistem Monitoring Kualitas Udara"
TEXT = "Kalimat contoh yang cukup panjang untuk dibaca sebagai teks isi artikel jurnal."


def _article(*, title_size: int, after: int, line: float | None = None, issn: str = "xxxx-xxxx"):
    """The style says 12 pt after a paragraph; ``after`` is what the text itself uses."""
    document = Document()
    document.styles["Normal"].paragraph_format.space_after = Pt(12)
    document.styles["Heading 1"].paragraph_format.space_before = Pt(12)
    document.styles["Heading 1"].paragraph_format.space_after = Pt(6)
    document.add_paragraph("Terbit online pada laman web jurnal")
    document.add_table(rows=1, cols=1).cell(0, 0).text = f"ISSN Media Elektronik: {issn}"
    title = document.add_paragraph()
    title.add_run(TITLE).font.size = Pt(title_size)
    title.paragraph_format.space_after = Pt(15)
    document.add_paragraph("Ani Sari, Budi Santoso")

    def text(value: str, style: str | None = None):
        paragraph = document.add_paragraph(value, style=style)
        if style is None:
            paragraph.paragraph_format.space_after = Pt(after)
            paragraph.paragraph_format.line_spacing = line
        return paragraph

    text("Abstrak", "Heading 1")
    text(TEXT)
    text("Kata kunci: udara, sensor, monitoring")
    text("Pendahuluan", "Heading 1")
    for _ in range(3):
        text(TEXT)
    text("Daftar Rujukan", "Heading 1")
    for number in range(2):
        text(f"Penulis, A. ({2020 + number}). Judul rujukan. Jurnal Contoh.").paragraph_format.space_after = Pt(0)
    return document


def _format(document, **kwargs):
    content, details = format_layout(_save(document), _save(_article(title_size=15, after=6)), **kwargs)
    return Document(io.BytesIO(content)), details


def _after(document, start: str) -> list[float]:
    return [item.paragraph_format.space_after.pt for item in document.paragraphs if item.text.startswith(start)]


def test_sample_text_wins_over_the_word_style():
    layout = template_layout(_save(_article(title_size=15, after=6)))
    assert layout["body"]["space_after"] == 120
    assert layout["heading1"]["space_before"] + layout["body"]["space_after"] == 240
    assert layout["reference"]["space_after"] == 0
    assert layout["title"]["size"] == 30
    assert template_layout(_save(Document())) == {}


@pytest.mark.parametrize("title", [TITLE, "Judul lain di OJS"])
def test_title_and_spacing_are_corrected(title):
    result, details = _format(_article(title_size=24, after=0, line=1.5), title=title)
    assert details["title_size_pt"] == 15
    heading = next(item for item in result.paragraphs if item.text == TITLE)
    assert {run.font.size.pt for run in heading.runs} == {15}
    assert next(item for item in result.paragraphs if item.text.startswith("Ani")).runs[0].font.size is None
    assert _after(result, "Kalimat contoh") == [6] * 4 and _after(result, "Penulis,") == [0, 0]
    assert {item.paragraph_format.line_spacing for item in result.paragraphs if item.text == TEXT} == {1.0}


def test_paragraph_with_a_citation_field_gets_the_same_spacing():
    document = _article(title_size=15, after=0)
    paragraph = [item for item in document.paragraphs if item.text == TEXT][2]
    field = OxmlElement("w:fldSimple")
    field.set(qn("w:instr"), " ADDIN CITATION ")
    paragraph._p.append(field)
    result, _ = _format(document)
    assert _after(result, "Kalimat contoh") == [6] * 4


def test_list_items_stay_together():
    document = _article(title_size=15, after=0)
    anchor = [item for item in document.paragraphs if item.text == TEXT][1]
    for name in ("Butir dua", "Butir satu"):
        item = document.add_paragraph(name)
        item._p.get_or_add_pPr().get_or_add_numPr().get_or_add_numId().val = 1
        anchor._p.addnext(item._p)
    result, _ = _format(document)
    assert _after(result, "Butir satu") == [0] and _after(result, "Butir dua") == [6]


def test_e_issn_is_fixed_for_jasens_and_spares_the_print_issn():
    assert journal_e_issn("jasens", "0000-0000") == "2723-5467"
    assert journal_e_issn("LAIN", "1234-5678") == "1234-5678" and journal_e_issn("LAIN", None) == ""
    document = Document()
    for text in ("ISSN Media Elektronik: xxxx-xxxx", "e-ISSN: 1111-2222 | p-ISSN: 3333-4444", "Abstrak", "e-ISSN: xxxx-xxxx"):
        document.add_paragraph(text)
    from lxml import etree
    root = etree.fromstring(etree.tostring(document.element))
    assert fill_volume_line(root, {"e_issn": "2723-5467"}) == 2
    lines = ["".join(item.itertext()) for item in root.iter(qn("w:p"))]
    assert lines == ["ISSN Media Elektronik: 2723-5467", "e-ISSN: 2723-5467 | p-ISSN: 3333-4444", "Abstrak", "e-ISSN: xxxx-xxxx"]


def test_generated_article_uses_sample_layout_and_e_issn(case):  # noqa: F811
    session, store, _elkolind, journal, _editor, user, _finance, _submission = case
    journal.abbreviation = "JASENS"
    session.commit()
    upload_article_template(session, journal, user, filename="t.docx", content=_save(_article(title_size=15, after=6)),
                            rules={"header_footer_mode": "MASTER"}, storage=store)
    job = create_article_revision_job(session, journal, user, submission=None, title=TITLE, submission_identifier="1",
        mode="TEMPLATE_ONLY", filename="a.docx", content=_save(_article(title_size=24, after=0)), storage=store)
    artifact = auto_format_and_generate(session, journal, user, job.id, storage=store)[0]
    result = Document(io.BytesIO(authorized_article_artifact_bytes(session, journal, user, artifact.id, storage=store)[1]))
    assert result.tables[0].cell(0, 0).text == "ISSN Media Elektronik: 2723-5467"
    assert _after(result, "Kalimat contoh") == [6] * 4
    assert json.loads(job.integrity_json)["layout"]["title_size_pt"] == 15
    # The audit no longer reports the 12 pt of the Word style against the 6 pt of the sample text.
    assert not [item for item in json.loads(job.findings_json) if "space after" in item["check"]]
