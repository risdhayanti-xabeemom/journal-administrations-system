"""Manuscript tables follow the captioned sample table of the journal template; their content never changes."""

from __future__ import annotations

import io
import json

import pytest
from docx import Document
from docx.enum.section import WD_SECTION
from docx.oxml import OxmlElement
from docx.oxml.ns import qn
from docx.shared import Pt

from services.article_revision_service import (
    auto_format_and_generate, authorized_article_artifact_bytes, create_article_revision_job,
)
from services.article_tables import format_tables, template_table_style
from services.article_template_service import upload_article_template
from test_article_revision import _manuscript_with_abstract_keywords, _template, case  # noqa: F401
from test_revision import _save


def _border(cell, **sides: int) -> None:
    borders = OxmlElement("w:tcBorders")
    for name, size in sides.items():
        edge = OxmlElement(f"w:{name}")
        for key, value in (("val", "single"), ("sz", str(size)), ("space", "0"), ("color", "000000")):
            edge.set(qn(f"w:{key}"), value)
        borders.append(edge)
    cell._tc.get_or_add_tcPr().append(borders)


def _with_sample(content: bytes, *, vertical: bool = False) -> bytes:
    document = Document(io.BytesIO(content))
    document.add_paragraph("Tabel 1. Contoh")
    table = document.add_table(rows=3, cols=2)
    for number, row in enumerate(table.rows):
        for cell in row.cells:
            cell.paragraphs[0].add_run("Contoh").font.size = Pt(8)
            sides = {0: {"top": 12, "bottom": 4}, 2: {"bottom": 4}}.get(number, {})
            _border(cell, **sides, **({"left": 4} if vertical else {}))
    return _save(document)


def _table(document, rows: int = 3, cols: int = 2):
    table = document.add_table(rows=rows, cols=cols)
    table.style = "Table Grid"
    for y, row in enumerate(table.rows):
        for x, cell in enumerate(row.cells):
            cell.text = f"{y},{x} µg"
    return table


def _edges(row) -> set[str]:
    return {f"{item.tag.split('}')[1]}{item.get(qn('w:sz'))}" for item in row._tr.xpath("./w:tc/w:tcPr/w:tcBorders/*")}


def _format(document) -> tuple:
    content, details = format_tables(_save(document), _with_sample(_save(Document())))
    return Document(io.BytesIO(content)), details


def test_sample_table_defines_rules_and_size():
    style = template_table_style(_with_sample(_save(Document())))
    assert (style.top["sz"], style.header["sz"], style.bottom["sz"], style.size) == ("12", "4", "4", 16)
    assert template_table_style(_with_sample(_save(Document()), vertical=True)) is None
    assert template_table_style(_save(Document())) is None


def test_grid_table_becomes_horizontal_rules_with_same_text():
    document = Document()
    document.add_paragraph("Tabel 1 Hasil Pengujian")
    table = _table(document)
    before = [[cell.text for cell in row.cells] for row in table.rows]
    result, details = _format(document)
    table = result.tables[0]
    assert details == {"formatted": 1, "captions_moved": 0}
    assert [[cell.text for cell in row.cells] for row in table.rows] == before
    assert [_edges(row) for row in table.rows] == [{"top12", "bottom4"}, {"top4"}, {"bottom4"}]
    assert set(table._tbl.xpath("./w:tblPr/w:tblBorders/*/@w:val")) == {"none"}
    assert {run.font.size.pt for row in table.rows for cell in row.cells for run in cell.paragraphs[0].runs} == {8}


def test_merged_header_puts_the_rule_below_its_last_row():
    document = Document()
    document.add_paragraph("Tabel 1. Hasil")
    table = _table(document, rows=4)
    table.cell(0, 0).merge(table.cell(1, 0))
    result, _ = _format(document)
    assert [_edges(row) for row in result.tables[0].rows] == [{"top12"}, {"bottom4"}, {"top4"}, {"bottom4"}]


def test_caption_below_moves_above_but_a_sentence_does_not():
    document = Document()
    document.add_paragraph("Hasil disajikan berikut.")
    _table(document)
    document.add_paragraph("Tabel 1 Hasil Pengujian")
    document.add_paragraph("Tabel 1 menunjukkan bahwa sensor bekerja.")
    result, details = _format(document)
    assert details["captions_moved"] == 1
    assert [item.text for item in result.paragraphs][:2] == ["Hasil disajikan berikut.", "Tabel 1 Hasil Pengujian"]
    assert result.tables[0]._tbl.getprevious() is result.paragraphs[1]._p
    assert result.tables[0]._tbl.getnext() is result.paragraphs[2]._p


def test_two_tables_keep_their_own_caption():
    document = Document()
    document.add_paragraph("Tabel 1. Satu")
    _table(document)
    document.add_paragraph("Tabel 2. Dua")
    _table(document)
    result, details = _format(document)
    assert details == {"formatted": 2, "captions_moved": 0}
    assert [item._tbl.getprevious().xpath("string(.)") for item in result.tables] == ["Tabel 1. Satu", "Tabel 2. Dua"]


def test_layout_table_without_caption_is_left_alone():
    document = Document()
    document.add_paragraph("Rumus daya:")
    _table(document, rows=1)
    document.add_paragraph("Tabel 1 menunjukkan hasilnya.")
    content = _save(document)
    assert format_tables(content, _with_sample(_save(Document())))[0] == content


@pytest.mark.parametrize("cols, expected", [(3, {8.0}), (8, None)])
def test_wide_table_gets_the_largest_size_that_fits_the_column(cols, expected):
    document = Document()
    document.add_paragraph("Tabel 1. Hasil")
    table = _table(document, cols=cols)
    for cell in table.rows[0].cells:
        cell.text = "Terbuka"
    section = document.add_section(WD_SECTION.CONTINUOUS)
    for item in (document.sections[0], section):
        item._sectPr.find(qn("w:cols")).set(qn("w:num"), "2")
    result, _ = _format(document)
    table = result.tables[0]
    sizes = {run.font.size.pt for row in table.rows for cell in row.cells for run in cell.paragraphs[0].runs}
    assert sizes == expected if expected else len(sizes) == 1 and 6 <= sizes.pop() < 8
    section = result.sections[0]
    column = (section.page_width.twips - section.left_margin.twips - section.right_margin.twips - 720) // 2
    assert sum(int(item) for item in table._tbl.xpath("./w:tblGrid/w:gridCol/@w:w")) <= column


def test_generated_article_has_template_tables(case):  # noqa: F811
    session, store, _elkolind, journal, _editor, user, _finance, _submission = case
    upload_article_template(session, journal, user, filename="t.docx", content=_with_sample(_template()), rules={}, storage=store)
    manuscript = Document(io.BytesIO(_manuscript_with_abstract_keywords()))
    anchor = next(item for item in manuscript.paragraphs if item.text == "Introduction")
    caption, table = manuscript.add_paragraph("Tabel 7 Hasil Uji"), _table(manuscript)
    anchor._p.addnext(caption._p)
    caption._p.addprevious(table._tbl)
    job = create_article_revision_job(session, journal, user, submission=None, title="Artikel", submission_identifier="1",
        mode="TEMPLATE_ONLY", filename="a.docx", content=_save(manuscript), storage=store)
    artifact = auto_format_and_generate(session, journal, user, job.id, storage=store)[0]
    result = Document(io.BytesIO(authorized_article_artifact_bytes(session, journal, user, artifact.id, storage=store)[1]))
    table = next(item for item in result.tables if item.cell(0, 0).text == "0,0 µg")
    assert "top12" in _edges(table.rows[0])
    assert table._tbl.getprevious().xpath("string(.)") == "Tabel 7 Hasil Uji"
    details = json.loads(job.integrity_json)["tables"]
    assert details["formatted"] >= 1 and details["captions_moved"] == 1


def test_table_that_never_fits_keeps_its_widths_and_smaller_text():
    document = Document()
    document.add_paragraph("Tabel 1. Hasil")
    table = _table(document, cols=18)
    for row in table.rows:
        for cell in row.cells:
            cell.text = "Pengukuran"
            cell.paragraphs[0].runs[0].font.size = Pt(5)
    widths = table._tbl.xpath("./w:tblGrid/w:gridCol/@w:w")
    result, details = _format(document)
    table = result.tables[0]
    assert details["formatted"] == 1 and "top12" in _edges(table.rows[0])
    assert table._tbl.xpath("./w:tblGrid/w:gridCol/@w:w") == widths
    assert {run.font.size.pt for cell in table.rows[0].cells for run in cell.paragraphs[0].runs} == {5}
