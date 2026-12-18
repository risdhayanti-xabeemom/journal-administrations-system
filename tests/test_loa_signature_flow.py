"""Journal signature is filled into the LoA preview and issued LoA via the {{signature}} placeholder."""

from __future__ import annotations

import io
from dataclasses import replace
from pathlib import Path
from zipfile import ZipFile

import pytest
from docx import Document
from PIL import Image as PILImage
from sqlalchemy import func, select

import services.core as core
import services.docx_templates as docx_templates
import services.revision_storage as revision_storage
from models import DocumentSequence, LoADocument
from services import file_storage
from services.template_service import upload_loa_template
from test_core import records, session  # noqa: F401  (shared fixtures)

REFUSAL = "Unggah tanda tangan chief editor di menu Journals sebelum menerbitkan LoA."


def _png(path: Path) -> Path:
    buffer = io.BytesIO()
    PILImage.new("RGB", (300, 90), (10, 10, 120)).save(buffer, "PNG")
    path.write_bytes(buffer.getvalue())
    return path


def _template_bytes(tmp_path: Path, *, with_signature: bool) -> bytes:
    doc = Document()
    for text in ("{{loa_number}}", "{{recipient_name}}", "{{article_title}}", "{{authors}}"):
        doc.add_paragraph(text)
    if with_signature:
        doc.add_paragraph("{{signature}}")
    doc.add_paragraph("Prof. Editor")
    path = tmp_path / "tpl.docx"
    doc.save(path)
    return path.read_bytes()


@pytest.fixture
def env(session, records, tmp_path, monkeypatch):
    journal, user, submission = records
    monkeypatch.setattr(
        revision_storage, "settings",
        replace(revision_storage.settings, revision_storage_backend="local", revision_storage_dir=tmp_path / "rev"),
    )
    monkeypatch.setattr(core, "settings", replace(core.settings, document_dir=tmp_path / "docs", upload_dir=tmp_path / "up"))

    def fake_convert(docx, pdf):
        Path(pdf).parent.mkdir(parents=True, exist_ok=True)
        Path(pdf).write_bytes(b"%PDF-1.7 fake")
        return 1

    monkeypatch.setattr(docx_templates, "convert_docx_to_pdf", fake_convert)

    def install(with_signature: bool = True):
        upload_loa_template(session, journal, user, original_filename="t.docx",
                            content=_template_bytes(tmp_path, with_signature=with_signature))
        session.commit()

    return journal, user, submission, install, tmp_path


def _xml(docx_path) -> str:
    with ZipFile(docx_path) as z:
        return z.read("word/document.xml").decode("utf8")


def _counts(session):
    return (session.scalar(select(func.count()).select_from(DocumentSequence)),
            session.scalar(select(func.count()).select_from(LoADocument)))


def test_preview_embeds_signature_when_journal_has_one(session, env):
    journal, user, submission, install, tmp = env
    install()
    journal.signature_path = str(_png(tmp / "ttd.png"))
    preview = core.generate_loa_preview(session, submission, user)
    xml = _xml(preview.docx_path)
    assert "<w:drawing" in xml and "{{signature}}" not in xml


def test_preview_without_signature_still_renders_blank(session, env):
    journal, user, submission, install, _ = env
    install()
    preview = core.generate_loa_preview(session, submission, user)
    xml = _xml(preview.docx_path)
    assert "<w:drawing" not in xml and "{{signature}}" not in xml


def test_issue_refuses_when_template_has_placeholder_but_no_signature(session, env):
    _, user, submission, install, _ = env
    install()
    with pytest.raises(core.BusinessRuleError, match="tanda tangan"):
        core.issue_loa(session, submission, user)
    session.rollback()
    assert _counts(session) == (0, 0)


def test_issue_succeeds_with_signature(session, env):
    journal, user, submission, install, tmp = env
    install()
    journal.signature_path = str(_png(tmp / "ttd.png"))
    loa = core.issue_loa(session, submission, user)
    assert "<w:drawing" in _xml(loa.docx_path)


def test_storage_outage_for_signature_blocks_issue_not_preview(session, env, monkeypatch):
    journal, user, submission, install, _ = env
    install()
    journal.signature_path = "supabase:signatures/" + "a" * 32 + ".png"

    def down():
        raise file_storage.StoredFileError("down (GET HTTP 503)")

    monkeypatch.setattr(file_storage, "_supabase", down)
    assert core.generate_loa_preview(session, submission, user).docx_path
    with pytest.raises(core.BusinessRuleError) as info:
        core.issue_loa(session, submission, user)
    assert REFUSAL == str(info.value) and "503" not in str(info.value)
    session.rollback()
    assert _counts(session) == (0, 0)


def test_template_without_placeholder_is_unaffected(session, env):
    _, user, submission, install, _ = env
    install(with_signature=False)
    loa = core.issue_loa(session, submission, user)
    assert loa.status.value == "VALID" and "<w:drawing" not in _xml(loa.docx_path)


def test_signature_status_reports_template_and_image(session, env):
    journal, _, _, install, tmp = env
    install()
    assert core.signature_status(session, journal) == (True, False)
    journal.signature_path = str(_png(tmp / "ttd.png"))
    assert core.signature_status(session, journal) == (True, True)


def test_add_signature_placeholder_script_inserts_paragraph_before_name(tmp_path):
    from scripts.add_signature_placeholder import add_signature_placeholder

    doc = Document()
    doc.add_paragraph("Best regards,")
    doc.add_paragraph("Editor-in-Chief")
    doc.add_paragraph("Prof. Dr. Ratna Ika Putri, S.T., M.T")
    src, dst = tmp_path / "src.docx", tmp_path / "dst.docx"
    doc.save(src)
    assert add_signature_placeholder(src, dst, "Ratna Ika Putri") is True
    texts = [p.text for p in Document(dst).paragraphs]
    name_at = next(i for i, t in enumerate(texts) if "Ratna Ika Putri" in t)
    assert texts[name_at - 1] == "{{signature}}"
    assert texts.count("{{signature}}") == 1
    # an empty paragraph right above the name is reused, not added
    doc2 = Document()
    doc2.add_paragraph("Editor-in-Chief"); doc2.add_paragraph(""); doc2.add_paragraph("Prof. Ratna Ika Putri")
    src2 = tmp_path / "s2.docx"; doc2.save(src2)
    add_signature_placeholder(src2, tmp_path / "d2.docx", "Ratna Ika Putri")
    assert len(Document(tmp_path / "d2.docx").paragraphs) == 3


def test_placeholder_paragraph_takes_the_names_alignment(tmp_path):
    from docx.enum.text import WD_ALIGN_PARAGRAPH
    from scripts.add_signature_placeholder import add_signature_placeholder

    doc = Document()
    doc.add_paragraph("Best regards,")
    name = doc.add_paragraph("Prof. Ratna Ika Putri")
    name.alignment = WD_ALIGN_PARAGRAPH.RIGHT
    src = tmp_path / "s.docx"; doc.save(src)
    add_signature_placeholder(src, tmp_path / "d.docx", "Ratna Ika Putri")
    placeholder = next(p for p in Document(tmp_path / "d.docx").paragraphs if p.text == "{{signature}}")
    assert placeholder.alignment == WD_ALIGN_PARAGRAPH.RIGHT


def test_shipped_jasens_v2_template_has_one_placeholder_and_still_generates(tmp_path):
    from services.docx_templates import SIGNATURE_PLACEHOLDER, extract_placeholders, generate_from_template

    v2 = Path(__file__).resolve().parents[1] / "templates/loa/jasens/v2/Draft_LoA_JASENS_signature.docx"
    assert SIGNATURE_PLACEHOLDER in extract_placeholders(v2)
    out = tmp_path / "out.docx"
    generate_from_template(v2, out, {
        "loa_number": "01/XII/JASENS/2026", "recipient_name": "R", "recipient_affiliation": "A", "article_title": "T",
        "authors": "X", "volume": "1", "issue": "1", "publication_month": "Sep", "publication_year": "2026",
    })
    assert "{{signature}}" not in _xml(out) and "<w:drawing" in _xml(out)  # template's own logos remain


def test_upload_of_template_with_signature_in_footer_is_rejected(session, env, tmp_path):
    from services.docx_templates import TemplateError

    journal, user, _, _, _ = env
    doc = Document()
    for text in ("{{loa_number}}", "{{recipient_name}}", "{{article_title}}", "{{authors}}"):
        doc.add_paragraph(text)
    doc.sections[0].footer.paragraphs[0].text = "{{signature}}"
    path = tmp_path / "footer.docx"
    doc.save(path)
    with pytest.raises(TemplateError, match="footer|header"):
        upload_loa_template(session, journal, user, original_filename="f.docx", content=path.read_bytes())
