"""{{signature}} placeholder: replaced by an inline image, like the verification QR."""

from __future__ import annotations

import io
import json
import re
from pathlib import Path
from types import SimpleNamespace
from zipfile import ZipFile

import pytest
from docx import Document
from PIL import Image as PILImage

from services.docx_templates import (
    TemplateError, extract_placeholders, generate_from_template, inject_signature,
)
from services.template_service import save_field_mapping

MM = 36000


def _img(fmt: str = "PNG", size=(400, 100)) -> bytes:
    buffer = io.BytesIO()
    PILImage.new("RGB", size, (10, 10, 120)).save(buffer, fmt)
    return buffer.getvalue()


def _docx(tmp_path: Path, *, repeated: bool = False, in_table: bool = False, name: str = "t.docx") -> Path:
    doc = Document()
    doc.add_paragraph("Best regards,")
    doc.add_paragraph("{{signature}}")
    if repeated:
        doc.add_paragraph("again {{signature}} here")
    if in_table:
        doc.add_table(rows=1, cols=1).cell(0, 0).paragraphs[0].text = "{{signature}}"
    doc.add_paragraph("Prof. Editor")
    path = tmp_path / name
    doc.save(path)
    return path


def _read(path: Path, name: str) -> str:
    with ZipFile(path) as z:
        return z.read(name).decode("utf8")


def test_inject_signature_png_embeds_image_and_removes_placeholder(tmp_path):
    path = _docx(tmp_path)
    assert inject_signature(path, _img("PNG")) == 1
    with ZipFile(path) as z:
        names = z.namelist()
        xml = z.read("word/document.xml").decode("utf8")
        types = z.read("[Content_Types].xml").decode("utf8")
    assert any(re.fullmatch(r"word/media/signature\.png", n) for n in names)
    assert "<w:drawing" in xml and "{{signature}}" not in xml
    assert 'Extension="png"' in types
    assert "{{signature}}" not in extract_placeholders(path)


def test_inject_signature_jpeg_uses_jpeg_content_type(tmp_path):
    path = _docx(tmp_path)
    inject_signature(path, _img("JPEG"))
    with ZipFile(path) as z:
        assert any(n == "word/media/signature.jpeg" for n in z.namelist())
        assert 'Extension="jpeg"' in z.read("[Content_Types].xml").decode("utf8")


def test_signature_in_table_cell_and_repeated_placeholder_both_filled(tmp_path):
    path = _docx(tmp_path, repeated=True, in_table=True)
    assert inject_signature(path, _img()) == 3
    xml = _read(path, "word/document.xml")
    assert xml.count("<w:drawing") == 3 and "{{signature}}" not in xml
    ids = re.findall(r'<wp:docPr id="(\d+)"', xml)
    assert len(set(ids)) == 3  # unique drawing ids


def test_inject_signature_keeps_aspect_ratio_inside_box(tmp_path):
    path = _docx(tmp_path)
    inject_signature(path, _img(size=(400, 100)), width_mm=40, height_mm=16)
    cx, cy = (int(v) for v in re.search(r'<wp:extent cx="(\d+)" cy="(\d+)"', _read(path, "word/document.xml")).groups())
    assert cx <= 40 * MM and cy <= 16 * MM
    assert abs(cy / cx - 100 / 400) < 0.01
    path2 = _docx(tmp_path, name="tall.docx")
    inject_signature(path2, _img(size=(100, 100)), width_mm=40, height_mm=16)
    cx, cy = (int(v) for v in re.search(r'<wp:extent cx="(\d+)" cy="(\d+)"', _read(path2, "word/document.xml")).groups())
    assert cy <= 16 * MM and cx <= 40 * MM and abs(cx - cy) < 5


def test_inject_signature_rejects_non_image_bytes(tmp_path):
    path = _docx(tmp_path)
    with pytest.raises(TemplateError):
        inject_signature(path, b"definitely not an image")
    assert "{{signature}}" in extract_placeholders(path)  # untouched


def test_inject_signature_without_placeholder_returns_zero(tmp_path):
    doc = Document(); doc.add_paragraph("no placeholder"); path = tmp_path / "n.docx"; doc.save(path)
    assert inject_signature(path, _img()) == 0


def test_generate_from_template_with_image_injects(tmp_path):
    out = tmp_path / "out.docx"
    generate_from_template(_docx(tmp_path), out, {"signature": ""}, signature_image=_img())
    xml = _read(out, "word/document.xml")
    assert "<w:drawing" in xml and "{{signature}}" not in xml


def test_generate_from_template_without_image_blanks_placeholder(tmp_path):
    out = tmp_path / "out.docx"
    generate_from_template(_docx(tmp_path), out, {})  # no mapping, no image: must not raise
    assert "{{signature}}" not in _read(out, "word/document.xml") and "<w:drawing" not in _read(out, "word/document.xml")


def test_signature_is_an_allowed_mapping_source(tmp_path):
    path = _docx(tmp_path)
    template = SimpleNamespace(id="t", journal_id="j", field_mapping="{}", storage_path="k")
    storage = SimpleNamespace(read=lambda key: path.read_bytes())

    class Sess:
        def add(self, *_): pass

    save_field_mapping(Sess(), template, SimpleNamespace(id="u"), json.dumps({"signature": "signature"}), storage=storage)
    assert json.loads(template.field_mapping) == {"signature": "signature"}


def test_qr_placeholder_text_is_removed_when_qr_is_injected(tmp_path):
    from services.docx_templates import inject_verification_qr

    doc = Document(); doc.add_paragraph("{{verification_qr}}"); path = tmp_path / "q.docx"; doc.save(path)
    inject_verification_qr(path, "https://example.org/?verify=abc", size_mm=20, placement="template-placeholder")
    xml = _read(path, "word/document.xml")
    assert "<w:drawing" in xml and "{{verification_qr}}" not in xml


def _with_textbox(tmp_path: Path, *, alternate_content: bool) -> Path:
    """A document whose {{signature}} sits inside a text box (optionally with Word's Choice/Fallback copies)."""
    from lxml import etree

    w = "http://schemas.openxmlformats.org/wordprocessingml/2006/main"
    mc = "http://schemas.openxmlformats.org/markup-compatibility/2006"
    inner = f'<w:txbxContent xmlns:w="{w}"><w:p><w:r><w:t>{{{{signature}}}}</w:t></w:r></w:p></w:txbxContent>'
    if alternate_content:
        xml = (f'<w:r xmlns:w="{w}" xmlns:mc="{mc}"><mc:AlternateContent><mc:Choice Requires="wps">{inner}</mc:Choice>'
               f"<mc:Fallback>{inner}</mc:Fallback></mc:AlternateContent></w:r>")
    else:
        xml = f'<w:r xmlns:w="{w}">{inner}</w:r>'
    doc = Document()
    outer = doc.add_paragraph("anchor")
    outer._p.append(etree.fromstring(xml))
    path = tmp_path / "box.docx"
    doc.save(path)
    return path


@pytest.mark.parametrize("alternate", [False, True], ids=["plain-textbox", "choice-fallback-textbox"])
def test_signature_in_textbox_is_injected_once_and_leaves_no_placeholder(tmp_path, alternate):
    path = _with_textbox(tmp_path, alternate_content=alternate)
    assert inject_signature(path, _img()) == 1
    assert _read(path, "word/document.xml").count("<w:drawing") == 1
    assert not extract_placeholders(path)


def test_signature_placeholder_in_footer_is_detected(tmp_path):
    from services.docx_templates import signature_placeholder_outside_body

    doc = Document()
    doc.add_paragraph("body {{signature}}")
    assert signature_placeholder_outside_body(_save(doc, tmp_path / "a.docx")) is False
    doc.sections[0].footer.paragraphs[0].text = "{{signature}}"
    assert signature_placeholder_outside_body(_save(doc, tmp_path / "b.docx")) is True


def _save(doc, path: Path) -> Path:
    doc.save(path)
    return path


def test_add_draft_header_puts_label_in_every_header(tmp_path):
    from docx import Document
    from services.docx_templates import add_draft_header

    path = tmp_path / "draft.docx"
    document = Document()
    document.add_paragraph("Isi surat")
    document.save(path)
    add_draft_header(path, "DRAFT PREVIEW — BUKAN LoA RESMI")
    section = Document(str(path)).sections[0]
    assert "DRAFT PREVIEW" in "".join(p.text for p in section.header.paragraphs)
    assert "DRAFT PREVIEW" in "".join(p.text for p in section.first_page_header.paragraphs)
