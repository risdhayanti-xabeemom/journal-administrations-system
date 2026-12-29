from __future__ import annotations

import hashlib
import html
import os
import re
import shutil
import subprocess
import tempfile
import uuid
import io
from contextlib import contextmanager
from dataclasses import dataclass
from datetime import date
from pathlib import Path
from zipfile import BadZipFile, ZIP_DEFLATED, ZipFile

from lxml import etree
import qrcode
from PIL import Image as PILImage, ImageDraw, ImageFont

from config import BASE_DIR, settings


WORD_NS = "http://schemas.openxmlformats.org/wordprocessingml/2006/main"
NS = {"w": WORD_NS}
PLACEHOLDER_RE = re.compile(r"\{\{[a-z][a-z0-9_]*\}\}")

REQUIRED_FIELDS = {
    "ELKOLIND": {
        "{{loa_number}}", "{{recipient_name}}", "{{ojs_submission_id}}", "{{authors}}",
        "{{article_title}}", "{{volume}}", "{{issue}}", "{{publication_month}}",
        "{{publication_year}}", "{{loa_date}}",
    },
    "JASENS": {
        "{{loa_number}}", "{{recipient_name}}", "{{recipient_affiliation}}",
        "{{article_title}}", "{{authors}}", "{{volume}}", "{{issue}}",
        "{{publication_month}}", "{{publication_year}}",
    },
}

INDONESIAN_MONTHS = (
    "Januari", "Februari", "Maret", "April", "Mei", "Juni",
    "Juli", "Agustus", "September", "Oktober", "November", "Desember",
)


class TemplateError(ValueError):
    pass


class PDFConverterUnavailable(RuntimeError):
    def __init__(self, message: str, *, docx_path: str | Path | None = None):
        super().__init__(message)
        self.docx_path = Path(docx_path) if docx_path else None


class PDFConversionError(RuntimeError):
    pass


@dataclass(frozen=True)
class GeneratedLoA:
    docx_path: Path
    pdf_path: Path | None
    page_count: int | None
    document_hash: str

    @property
    def overflow(self) -> bool:
        return bool(self.page_count and self.page_count > 1)


@contextmanager
def temp_docx_file(content: bytes):
    """Materialize DOCX bytes as a real closed file for tools (LibreOffice, Word) that need a path.

    Uses mkstemp/os.fdopen rather than NamedTemporaryFile so the file is fully closed
    before another process (the PDF converter) opens it; NamedTemporaryFile stays open
    and Windows refuses a second handle on the same file.
    """
    descriptor, name = tempfile.mkstemp(suffix=".docx")
    try:
        with os.fdopen(descriptor, "wb") as handle:
            handle.write(content)
        yield Path(name)
    finally:
        Path(name).unlink(missing_ok=True)


def sha256_file(path: str | Path) -> str:
    digest = hashlib.sha256()
    with Path(path).open("rb") as handle:
        for chunk in iter(lambda: handle.read(1024 * 1024), b""):
            digest.update(chunk)
    return digest.hexdigest()


def validate_docx_bytes(content: bytes) -> None:
    if not content.startswith(b"PK"):
        raise TemplateError("The uploaded file is not a valid DOCX package.")
    try:
        with ZipFile(__import__("io").BytesIO(content)) as archive:
            names = set(archive.namelist())
            if "[Content_Types].xml" not in names or "word/document.xml" not in names:
                raise TemplateError("The uploaded file is not a Word DOCX document.")
            if any(name.lower().endswith("vbaproject.bin") for name in names):
                raise TemplateError("Macro-enabled documents are not accepted as LoA templates.")
    except BadZipFile as exc:
        raise TemplateError("The uploaded DOCX package is damaged.") from exc


def _story_xml_parts(archive: ZipFile) -> list[str]:
    names = archive.namelist()
    return [
        name for name in names
        if name == "word/document.xml"
        or re.fullmatch(r"word/(header|footer)\d+\.xml", name)
        or re.fullmatch(r"word/(footnotes|endnotes|comments)\.xml", name)
    ]


def _replace_text_in_root(root: etree._Element, replacements: dict[str, str]) -> int:
    count = 0
    paragraphs = root.xpath(".//w:p", namespaces=NS)
    if root.tag == f"{{{WORD_NS}}}p":
        paragraphs.insert(0, root)  # a paragraph passed as root must be searched too
    for paragraph in paragraphs:
        for old, new in replacements.items():
            if not old:
                continue
            while True:
                nodes = paragraph.xpath(".//w:t", namespaces=NS)
                values = [node.text or "" for node in nodes]
                combined = "".join(values)
                start = combined.find(old)
                if start < 0:
                    break
                end = start + len(old)
                cursor = 0
                overlaps: list[tuple[etree._Element, int, int]] = []
                for node, value in zip(nodes, values):
                    node_start, node_end = cursor, cursor + len(value)
                    if node_end > start and node_start < end:
                        overlaps.append((node, node_start, node_end))
                    cursor = node_end
                if not overlaps:
                    break
                first, first_start, _ = overlaps[0]
                last, last_start, _ = overlaps[-1]
                first_value = first.text or ""
                last_value = last.text or ""
                prefix = first_value[: max(0, start - first_start)]
                suffix = last_value[max(0, end - last_start):]
                first.text = prefix + new + (suffix if first is last else "")
                for node, _, _ in overlaps[1:-1]:
                    node.text = ""
                if last is not first:
                    last.text = suffix
                count += 1
    return count


def replace_docx_text(
    source: str | Path,
    destination: str | Path,
    replacements: dict[str, object],
    *,
    require_all: bool = True,
) -> dict[str, int]:
    """Replace paragraph text without rebuilding the Word package or its visual objects."""
    source, destination = Path(source), Path(destination)
    clean = {key: "" if value is None else str(value) for key, value in replacements.items()}
    counts = {key: 0 for key in clean}
    destination.parent.mkdir(parents=True, exist_ok=True)
    temporary = destination.with_name(f".{destination.name}.{uuid.uuid4().hex}.tmp")
    with ZipFile(source, "r") as source_zip, ZipFile(temporary, "w", ZIP_DEFLATED) as output_zip:
        story_parts = set(_story_xml_parts(source_zip))
        for info in source_zip.infolist():
            payload = source_zip.read(info.filename)
            if info.filename in story_parts:
                parser = etree.XMLParser(remove_blank_text=False, resolve_entities=False)
                root = etree.fromstring(payload, parser)
                part_matches = 0
                for key, value in clean.items():
                    matched = _replace_text_in_root(root, {key: value})
                    counts[key] += matched
                    part_matches += matched
                if part_matches:
                    payload = etree.tostring(
                        root,
                        xml_declaration=True,
                        encoding="UTF-8",
                        standalone=True,
                    )
            output_zip.writestr(info, payload)
    if require_all:
        missing = [key for key, matches in counts.items() if matches == 0]
        if missing:
            temporary.unlink(missing_ok=True)
            raise TemplateError(f"Template fields not found: {', '.join(missing)}")
    os.replace(temporary, destination)
    return counts


def extract_placeholders(path: str | Path) -> set[str]:
    found: set[str] = set()
    with ZipFile(path) as archive:
        for name in _story_xml_parts(archive):
            root = etree.fromstring(archive.read(name))
            for paragraph in root.xpath(".//w:p", namespaces=NS):
                text = "".join(node.text or "" for node in paragraph.xpath(".//w:t", namespaces=NS))
                found.update(PLACEHOLDER_RE.findall(text))
    return found


def _qr_drawing_xml(
    relationship_id: str,
    width_emu: int,
    height_emu: int,
    placement: str,
    x_emu: int = 0,
    y_emu: int = 0,
    label: str = "Verify Document",
) -> etree._Element:
    namespaces = {
        "w": WORD_NS,
        "wp": "http://schemas.openxmlformats.org/drawingml/2006/wordprocessingDrawing",
        "a": "http://schemas.openxmlformats.org/drawingml/2006/main",
        "pic": "http://schemas.openxmlformats.org/drawingml/2006/picture",
        "r": "http://schemas.openxmlformats.org/officeDocument/2006/relationships",
    }
    if placement == "template-placeholder":
        frame = f"""
        <wp:inline distT="0" distB="0" distL="0" distR="0">
          <wp:extent cx="{width_emu}" cy="{height_emu}"/>
          <wp:docPr id="9901" name="LoA verification QR" descr="{html.escape(label, quote=True)}"/>
          <wp:cNvGraphicFramePr/>
          <a:graphic><a:graphicData uri="http://schemas.openxmlformats.org/drawingml/2006/picture">
            <pic:pic><pic:nvPicPr><pic:cNvPr id="0" name="verification-qr.png"/><pic:cNvPicPr/></pic:nvPicPr>
            <pic:blipFill><a:blip r:embed="{relationship_id}"/><a:stretch><a:fillRect/></a:stretch></pic:blipFill>
            <pic:spPr><a:xfrm><a:off x="0" y="0"/><a:ext cx="{width_emu}" cy="{height_emu}"/></a:xfrm><a:prstGeom prst="rect"><a:avLst/></a:prstGeom></pic:spPr>
            </pic:pic>
          </a:graphicData></a:graphic>
        </wp:inline>"""
    else:
        frame = f"""
        <wp:anchor distT="0" distB="0" distL="0" distR="0" simplePos="0" relativeHeight="251700000" behindDoc="0" locked="0" layoutInCell="1" allowOverlap="1">
          <wp:simplePos x="0" y="0"/>
          <wp:positionH relativeFrom="page"><wp:posOffset>{x_emu}</wp:posOffset></wp:positionH>
          <wp:positionV relativeFrom="page"><wp:posOffset>{y_emu}</wp:posOffset></wp:positionV>
          <wp:extent cx="{width_emu}" cy="{height_emu}"/><wp:effectExtent l="0" t="0" r="0" b="0"/><wp:wrapNone/>
          <wp:docPr id="9901" name="LoA verification QR" descr="{html.escape(label, quote=True)}"/><wp:cNvGraphicFramePr/>
          <a:graphic><a:graphicData uri="http://schemas.openxmlformats.org/drawingml/2006/picture">
            <pic:pic><pic:nvPicPr><pic:cNvPr id="0" name="verification-qr.png"/><pic:cNvPicPr/></pic:nvPicPr>
            <pic:blipFill><a:blip r:embed="{relationship_id}"/><a:stretch><a:fillRect/></a:stretch></pic:blipFill>
            <pic:spPr><a:xfrm><a:off x="0" y="0"/><a:ext cx="{width_emu}" cy="{height_emu}"/></a:xfrm><a:prstGeom prst="rect"><a:avLst/></a:prstGeom></pic:spPr>
            </pic:pic>
          </a:graphicData></a:graphic>
        </wp:anchor>"""
    return etree.fromstring(f'<w:drawing xmlns:w="{namespaces["w"]}" xmlns:wp="{namespaces["wp"]}" xmlns:a="{namespaces["a"]}" xmlns:pic="{namespaces["pic"]}" xmlns:r="{namespaces["r"]}">{frame}</w:drawing>')


def _labelled_qr_png(url: str, label: str) -> tuple[bytes, float]:
    """Create a labelled QR image while keeping the encoded payload URL-only."""
    qr = qrcode.QRCode(
        error_correction=qrcode.constants.ERROR_CORRECT_M,
        box_size=12,
        border=4,
    )
    qr.add_data(url)
    qr.make(fit=True)
    qr_image = qr.make_image(fill_color="black", back_color="white").convert("RGB")
    font = ImageFont.load_default()
    temporary_draw = ImageDraw.Draw(qr_image)
    left, top, right, bottom = temporary_draw.textbbox((0, 0), label, font=font)
    text_width, text_height = right - left, bottom - top
    gap = max(8, qr_image.width // 60)
    padding = max(10, qr_image.width // 50)
    canvas_width = max(qr_image.width, text_width + (padding * 2))
    canvas_height = qr_image.height + gap + text_height + padding
    canvas = PILImage.new("RGB", (canvas_width, canvas_height), "white")
    canvas.paste(qr_image, ((canvas_width - qr_image.width) // 2, 0))
    draw = ImageDraw.Draw(canvas)
    draw.text(
        ((canvas_width - text_width) // 2, qr_image.height + gap),
        label,
        fill="black",
        font=font,
    )
    image_buffer = io.BytesIO()
    canvas.save(image_buffer, format="PNG")
    return image_buffer.getvalue(), canvas_height / canvas_width


def inject_verification_qr(
    docx_path: str | Path,
    url: str,
    *,
    size_mm: int,
    placement: str,
    label: str = "Scan to Verify LoA",
) -> None:
    path = Path(docx_path)
    if size_mm < 10 or size_mm > 40:
        raise TemplateError("LoA QR size must be between 10 and 40 mm.")
    image_bytes, image_ratio = _labelled_qr_png(url, label)
    temporary = path.with_name(f".{path.name}.{uuid.uuid4().hex}.qr.tmp")
    with ZipFile(path, "r") as source_zip:
        document_root = etree.fromstring(source_zip.read("word/document.xml"))
        relationships_name = "word/_rels/document.xml.rels"
        relationships_root = etree.fromstring(source_zip.read(relationships_name))
        relationship_ns = "http://schemas.openxmlformats.org/package/2006/relationships"
        ids = [node.get("Id", "") for node in relationships_root]
        numeric = [int(value[3:]) for value in ids if value.startswith("rId") and value[3:].isdigit()]
        relationship_id = f"rId{max(numeric, default=0) + 1}"
        etree.SubElement(relationships_root, f"{{{relationship_ns}}}Relationship", {
            "Id": relationship_id,
            "Type": "http://schemas.openxmlformats.org/officeDocument/2006/relationships/image",
            "Target": "media/verification-qr.png",
        })
        width_emu = int(size_mm * 36000)
        height_emu = int(width_emu * image_ratio)
        page_width, page_height = 11908800, 16835760
        pg_size = document_root.find(".//w:sectPr/w:pgSz", namespaces=NS)
        if pg_size is not None:
            page_width = int(pg_size.get(f"{{{WORD_NS}}}w", "18760")) * 635
            page_height = int(pg_size.get(f"{{{WORD_NS}}}h", "26520")) * 635
        inset = int(10 * 36000)
        positions = {
            "top-left": (inset, inset),
            "top-right": (page_width - width_emu - inset, inset),
            "bottom-left": (inset, page_height - height_emu - inset),
            "bottom-right": (page_width - width_emu - inset, page_height - height_emu - inset),
        }
        if placement == "template-placeholder":
            target_run = None
            for paragraph in document_root.xpath(".//w:p", namespaces=NS):
                text_nodes = paragraph.xpath(".//w:t", namespaces=NS)
                if "{{verification_qr}}" in "".join(node.text or "" for node in text_nodes):
                    _replace_text_in_root(paragraph, {"{{verification_qr}}": ""})
                    target_run = paragraph.find(".//w:r", namespaces=NS)
                    break
            if target_run is None:
                raise TemplateError("QR placement is 'template-placeholder', but {{verification_qr}} is not present.")
            target_run.append(
                _qr_drawing_xml(
                    relationship_id,
                    width_emu,
                    height_emu,
                    placement,
                    label=label,
                )
            )
        else:
            if placement not in positions:
                raise TemplateError(f"Unsupported LoA QR placement: {placement}")
            x_emu, y_emu = positions[placement]
            paragraph = etree.Element(f"{{{WORD_NS}}}p")
            run = etree.SubElement(paragraph, f"{{{WORD_NS}}}r")
            run.append(
                _qr_drawing_xml(
                    relationship_id,
                    width_emu,
                    height_emu,
                    placement,
                    x_emu,
                    y_emu,
                    label=label,
                )
            )
            body = document_root.find(".//w:body", namespaces=NS)
            section = body.find("w:sectPr", namespaces=NS)
            body.insert(body.index(section) if section is not None else len(body), paragraph)
        content_types_root = etree.fromstring(source_zip.read("[Content_Types].xml"))
        ct_ns = "http://schemas.openxmlformats.org/package/2006/content-types"
        if not content_types_root.xpath("./ct:Default[@Extension='png']", namespaces={"ct": ct_ns}):
            etree.SubElement(content_types_root, f"{{{ct_ns}}}Default", {"Extension": "png", "ContentType": "image/png"})
        changed = {
            "word/document.xml": etree.tostring(document_root, xml_declaration=True, encoding="UTF-8", standalone=True),
            relationships_name: etree.tostring(relationships_root, xml_declaration=True, encoding="UTF-8", standalone=True),
            "[Content_Types].xml": etree.tostring(content_types_root, xml_declaration=True, encoding="UTF-8", standalone=True),
        }
        with ZipFile(temporary, "w", ZIP_DEFLATED) as output_zip:
            for info in source_zip.infolist():
                output_zip.writestr(info, changed.get(info.filename, source_zip.read(info.filename)))
            output_zip.writestr("word/media/verification-qr.png", image_bytes)
    os.replace(temporary, path)


SIGNATURE_PLACEHOLDER = "{{signature}}"
_WP_NS = "http://schemas.openxmlformats.org/drawingml/2006/wordprocessingDrawing"
_A_NS = "http://schemas.openxmlformats.org/drawingml/2006/main"
_PIC_NS = "http://schemas.openxmlformats.org/drawingml/2006/picture"
_R_NS = "http://schemas.openxmlformats.org/officeDocument/2006/relationships"
_MC_NS = "http://schemas.openxmlformats.org/markup-compatibility/2006"


def _inline_picture(relationship_id: str, width_emu: int, height_emu: int, docpr_id: int, name: str, descr: str) -> etree._Element:
    return etree.fromstring(
        f'<w:drawing xmlns:w="{WORD_NS}" xmlns:wp="{_WP_NS}" xmlns:a="{_A_NS}" xmlns:pic="{_PIC_NS}" xmlns:r="{_R_NS}">'
        f'<wp:inline distT="0" distB="0" distL="0" distR="0"><wp:extent cx="{width_emu}" cy="{height_emu}"/>'
        f'<wp:docPr id="{docpr_id}" name="{html.escape(name, quote=True)}" descr="{html.escape(descr, quote=True)}"/><wp:cNvGraphicFramePr/>'
        f'<a:graphic><a:graphicData uri="{_PIC_NS}"><pic:pic><pic:nvPicPr><pic:cNvPr id="0" name="{html.escape(name, quote=True)}"/><pic:cNvPicPr/></pic:nvPicPr>'
        f'<pic:blipFill><a:blip r:embed="{relationship_id}"/><a:stretch><a:fillRect/></a:stretch></pic:blipFill>'
        f'<pic:spPr><a:xfrm><a:off x="0" y="0"/><a:ext cx="{width_emu}" cy="{height_emu}"/></a:xfrm><a:prstGeom prst="rect"><a:avLst/></a:prstGeom></pic:spPr>'
        f"</pic:pic></a:graphicData></a:graphic></wp:inline></w:drawing>"
    )


def _run_holding_text_offset(paragraph: etree._Element, offset: int) -> etree._Element | None:
    cursor = 0
    for run in paragraph.xpath(".//w:r", namespaces=NS):
        length = sum(len(node.text or "") for node in run.xpath("./w:t", namespaces=NS))
        if cursor <= offset < cursor + max(length, 1) and length:
            return run
        cursor += length
    runs = paragraph.xpath(".//w:r", namespaces=NS)
    return runs[0] if runs else None


def inject_signature(docx_path: str | Path, image_bytes: bytes, *, width_mm: int = 40, height_mm: int = 16) -> int:
    """Replace every {{signature}} placeholder with an inline image; return how many were filled."""
    try:
        with PILImage.open(io.BytesIO(image_bytes)) as probe:
            fmt, (pixel_w, pixel_h) = probe.format, probe.size
    except Exception as exc:
        raise TemplateError("Signature image is not a valid PNG or JPEG.") from exc
    if fmt not in {"PNG", "JPEG"} or pixel_w <= 0 or pixel_h <= 0:
        raise TemplateError("Signature image must be PNG or JPEG.")
    extension, content_type = ("png", "image/png") if fmt == "PNG" else ("jpeg", "image/jpeg")
    scale = min((width_mm * 36000) / pixel_w, (height_mm * 36000) / pixel_h)
    width_emu, height_emu = max(1, int(pixel_w * scale)), max(1, int(pixel_h * scale))

    path = Path(docx_path)
    with ZipFile(path, "r") as source_zip:
        document_root = etree.fromstring(source_zip.read("word/document.xml"))
        targets = []
        ns = {**NS, "mc": _MC_NS}
        fallback_copies = []
        for paragraph in document_root.xpath(".//w:p", namespaces=ns):
            if paragraph.xpath(".//w:p", namespaces=ns):
                continue  # outer paragraph of a text box: its inner paragraph is handled on its own
            combined = "".join(node.text or "" for node in paragraph.xpath(".//w:t", namespaces=NS))
            if SIGNATURE_PLACEHOLDER not in combined:
                continue
            if paragraph.xpath("ancestor::mc:Fallback", namespaces=ns):
                fallback_copies.append(paragraph)  # legacy duplicate of a text box: blank it, never draw in it
            else:
                targets.append((paragraph, combined.count(SIGNATURE_PLACEHOLDER), combined.find(SIGNATURE_PLACEHOLDER)))
        if not targets:
            return 0
        relationships_name = "word/_rels/document.xml.rels"
        relationships_root = etree.fromstring(source_zip.read(relationships_name))
        numeric = [int(node.get("Id", "")[3:]) for node in relationships_root
                   if node.get("Id", "").startswith("rId") and node.get("Id", "")[3:].isdigit()]
        relationship_id = f"rId{max(numeric, default=0) + 1}"
        media_name = f"signature.{extension}"
        etree.SubElement(relationships_root, "{http://schemas.openxmlformats.org/package/2006/relationships}Relationship", {
            "Id": relationship_id, "Type": f"{_R_NS}/image", "Target": f"media/{media_name}",
        })
        existing_ids = [int(v) for v in document_root.xpath("//wp:docPr/@id", namespaces={"wp": _WP_NS}) if str(v).isdigit()]
        next_id = max(existing_ids + [9901]) + 1
        filled = 0
        for paragraph, occurrences, start in targets:
            run = _run_holding_text_offset(paragraph, start)
            _replace_text_in_root(paragraph, {SIGNATURE_PLACEHOLDER: ""})
            if run is None:
                run = etree.SubElement(paragraph, f"{{{WORD_NS}}}r")
            for _ in range(occurrences):
                run.append(_inline_picture(relationship_id, width_emu, height_emu, next_id, media_name, "Chief editor signature"))
                next_id += 1
                filled += 1
        for copy_of_box in fallback_copies:
            _replace_text_in_root(copy_of_box, {SIGNATURE_PLACEHOLDER: ""})
        content_types_root = etree.fromstring(source_zip.read("[Content_Types].xml"))
        ct_ns = "http://schemas.openxmlformats.org/package/2006/content-types"
        if not content_types_root.xpath(f"./ct:Default[@Extension='{extension}']", namespaces={"ct": ct_ns}):
            etree.SubElement(content_types_root, f"{{{ct_ns}}}Default", {"Extension": extension, "ContentType": content_type})
        changed = {
            "word/document.xml": etree.tostring(document_root, xml_declaration=True, encoding="UTF-8", standalone=True),
            relationships_name: etree.tostring(relationships_root, xml_declaration=True, encoding="UTF-8", standalone=True),
            "[Content_Types].xml": etree.tostring(content_types_root, xml_declaration=True, encoding="UTF-8", standalone=True),
        }
        temporary = path.with_name(f".{path.name}.{uuid.uuid4().hex}.sig.tmp")
        with ZipFile(temporary, "w", ZIP_DEFLATED) as output_zip:
            for info in source_zip.infolist():
                output_zip.writestr(info, changed.get(info.filename, source_zip.read(info.filename)))
            output_zip.writestr(f"word/media/{media_name}", image_bytes)
    os.replace(temporary, path)
    return filled


def signature_placeholder_outside_body(path: str | Path) -> bool:
    """True when {{signature}} appears in a header, footer, footnote or comment part (only the body is supported)."""
    with ZipFile(path) as archive:
        for name in _story_xml_parts(archive):
            if name == "word/document.xml":
                continue
            root = etree.fromstring(archive.read(name))
            for paragraph in root.xpath(".//w:p", namespaces=NS):
                if SIGNATURE_PLACEHOLDER in "".join(node.text or "" for node in paragraph.xpath(".//w:t", namespaces=NS)):
                    return True
    return False


def pin_anchor_vertical_to_page(docx_path: str | Path, anchor_index: int, y_emu: int) -> None:
    """Pin an existing floating object to its audited page position without recreating it."""
    path = Path(docx_path)
    temporary = path.with_name(f".{path.name}.{uuid.uuid4().hex}.anchor.tmp")
    with ZipFile(path, "r") as source_zip, ZipFile(temporary, "w", ZIP_DEFLATED) as output_zip:
        root = etree.fromstring(source_zip.read("word/document.xml"))
        wp_ns = "http://schemas.openxmlformats.org/drawingml/2006/wordprocessingDrawing"
        anchors = root.xpath(".//wp:anchor", namespaces={"wp": wp_ns})
        try:
            anchor = anchors[anchor_index]
        except IndexError as exc:
            raise TemplateError(f"Floating object {anchor_index} was not found.") from exc
        vertical = anchor.find(f"{{{wp_ns}}}positionV")
        if vertical is None:
            raise TemplateError(f"Floating object {anchor_index} has no vertical position.")
        vertical.set("relativeFrom", "page")
        position = vertical.find(f"{{{wp_ns}}}posOffset")
        if position is None:
            for child in list(vertical):
                vertical.remove(child)
            position = etree.SubElement(vertical, f"{{{wp_ns}}}posOffset")
        position.text = str(y_emu)
        document_xml = etree.tostring(root, xml_declaration=True, encoding="UTF-8", standalone=True)
        for info in source_zip.infolist():
            output_zip.writestr(info, document_xml if info.filename == "word/document.xml" else source_zip.read(info.filename))
    os.replace(temporary, path)


def validate_required_fields(path: str | Path, journal_abbreviation: str) -> set[str]:
    placeholders = extract_placeholders(path)
    required = REQUIRED_FIELDS.get(journal_abbreviation.upper(), set())
    missing = sorted(required - placeholders)
    if missing:
        raise TemplateError(f"Missing required placeholders: {', '.join(missing)}")
    return placeholders


def indonesian_date(value: date) -> str:
    return f"{value.day} {INDONESIAN_MONTHS[value.month - 1]} {value.year}"


def _page_count(pdf_path: Path) -> int:
    try:
        from pypdf import PdfReader
    except ImportError as exc:
        raise PDFConversionError("pypdf is required to inspect generated PDF pages.") from exc
    return len(PdfReader(str(pdf_path)).pages)


def _convert_with_libreoffice(input_docx: Path, output_pdf: Path) -> None:
    executable = settings.libreoffice_path or shutil.which("soffice") or shutil.which("libreoffice")
    if not executable:
        raise PDFConverterUnavailable(
            "LibreOffice is not configured. Set LIBREOFFICE_PATH or choose the Microsoft Word converter on Windows."
        )
    with tempfile.TemporaryDirectory(prefix="jas-lo-") as temp_dir:
        profile = Path(temp_dir, "profile").as_uri()
        command = [
            str(executable), f"-env:UserInstallation={profile}", "--headless", "--convert-to", "pdf",
            "--outdir", temp_dir, str(input_docx),
        ]
        completed = subprocess.run(command, capture_output=True, text=True, timeout=120, check=False)
        produced = Path(temp_dir, f"{input_docx.stem}.pdf")
        if completed.returncode or not produced.is_file():
            detail = (completed.stderr or completed.stdout or "unknown conversion error").strip()
            raise PDFConversionError(f"LibreOffice could not convert the DOCX: {detail}")
        output_pdf.parent.mkdir(parents=True, exist_ok=True)
        shutil.copy2(produced, output_pdf)


def _convert_with_word(input_docx: Path, output_pdf: Path) -> None:
    if os.name != "nt":
        raise PDFConverterUnavailable("The Microsoft Word converter is available only on Windows.")
    script = BASE_DIR / "scripts" / "convert_docx_to_pdf.ps1"
    completed = subprocess.run(
        [
            "powershell", "-NoProfile", "-NonInteractive", "-ExecutionPolicy", "Bypass", "-File", str(script),
            "-InputDocx", str(input_docx.resolve()), "-OutputPdf", str(output_pdf.resolve()),
        ],
        capture_output=True,
        text=True,
        timeout=120,
        check=False,
    )
    if completed.returncode or not output_pdf.is_file():
        detail = (completed.stderr or completed.stdout or "Microsoft Word is unavailable").strip()
        raise PDFConversionError(f"Microsoft Word could not convert the DOCX: {detail}")


def convert_docx_to_pdf(input_docx: str | Path, output_pdf: str | Path) -> int:
    input_docx, output_pdf = Path(input_docx), Path(output_pdf)
    output_pdf.parent.mkdir(parents=True, exist_ok=True)
    converter = settings.docx_pdf_converter
    errors: list[str] = []
    candidates = [converter] if converter != "auto" else (["word", "libreoffice"] if os.name == "nt" else ["libreoffice"])
    for candidate in candidates:
        try:
            if candidate == "word":
                _convert_with_word(input_docx, output_pdf)
            elif candidate == "libreoffice":
                _convert_with_libreoffice(input_docx, output_pdf)
            elif candidate == "none":
                raise PDFConverterUnavailable("DOCX-to-PDF conversion is disabled by DOCX_PDF_CONVERTER=none.")
            else:
                raise PDFConverterUnavailable(f"Unknown DOCX_PDF_CONVERTER value: {candidate}")
            return _page_count(output_pdf)
        except (PDFConverterUnavailable, PDFConversionError) as exc:
            errors.append(str(exc))
    raise PDFConverterUnavailable(" No fallback converter succeeded. ".join(errors))


def generate_from_template(
    template_path: str | Path,
    output_docx: str | Path,
    values: dict[str, object],
    *,
    output_pdf: str | Path | None = None,
    qr_url: str | None = None,
    qr_size_mm: int = 20,
    qr_placement: str = "bottom-right",
    qr_label: str = "Scan to Verify LoA",
    signature_image: bytes | None = None,
    draft_label: str | None = None,
) -> GeneratedLoA:
    replacements = {
        f"{{{{{key}}}}}": value
        for key, value in values.items()
        if not (key == "verification_qr" and qr_url and qr_placement == "template-placeholder")
        and not (key == "signature" and signature_image)
    }
    if not signature_image and "signature" not in values:
        replacements[SIGNATURE_PLACEHOLDER] = ""  # placeholder without an image: leave it blank
    replace_docx_text(template_path, output_docx, replacements, require_all=False)
    if signature_image:
        inject_signature(output_docx, signature_image)
    if qr_url:
        inject_verification_qr(
            output_docx,
            qr_url,
            size_mm=qr_size_mm,
            placement=qr_placement,
            label=qr_label,
        )
    if draft_label:
        add_draft_header(output_docx, draft_label)
    remaining = extract_placeholders(output_docx)
    unresolved = sorted(item for item in remaining if item not in {"{{verification_qr}}"})
    if unresolved:
        raise TemplateError(f"Unresolved template placeholders: {', '.join(unresolved)}")
    pdf_path = Path(output_pdf) if output_pdf else None
    try:
        page_count = convert_docx_to_pdf(output_docx, pdf_path) if pdf_path else None
    except (PDFConverterUnavailable, PDFConversionError) as exc:
        raise PDFConverterUnavailable(
            f"{exc} The generated DOCX was retained at {Path(output_docx)}.",
            docx_path=output_docx,
        ) from exc
    return GeneratedLoA(Path(output_docx), pdf_path, page_count, sha256_file(output_docx))


def add_draft_header(docx_path: str | Path, label: str) -> None:
    """Print a red draft label at the bottom edge of every page.

    The label sits in a frame positioned on the page, so the letter keeps the layout and the page
    count it will have once issued.
    """
    from docx import Document
    from docx.enum.text import WD_LINE_SPACING
    from docx.oxml import OxmlElement
    from docx.oxml.ns import qn
    from docx.shared import Pt, RGBColor

    document = Document(str(docx_path))
    created = False
    for index, section in enumerate(document.sections):
        for kind in ("header", "first_page_header", "even_page_header"):
            header = getattr(section, kind)
            if header.is_linked_to_previous:
                if index:  # Shows the previous section's header, label included.
                    if created and kind == "header":
                        section.header_distance = Pt(0)
                    continue
                header.is_linked_to_previous = False
                # The template has no header: the new empty one must not take up any height.
                blank = header.paragraphs[0].paragraph_format
                blank.space_before = blank.space_after = Pt(0)
                blank.line_spacing_rule, blank.line_spacing = WD_LINE_SPACING.EXACTLY, Pt(1)
                if kind == "header":
                    created = True
                    section.header_distance = Pt(0)
            elif kind == "header":
                created = False
            anchor = OxmlElement("w:p")
            header._element.insert(0, anchor)
            paragraph = header.paragraphs[0]
            frame = OxmlElement("w:framePr")
            for key, value in (("wrap", "around"), ("vAnchor", "page"), ("hAnchor", "page"), ("xAlign", "center"),
                               ("y", str(int(section.page_height.twips) - 260))):
                frame.set(qn(f"w:{key}"), value)
            paragraph._p.get_or_add_pPr().append(frame)
            paragraph.paragraph_format.space_before = paragraph.paragraph_format.space_after = Pt(0)
            run = paragraph.add_run(label)
            run.bold = True
            run.font.size = Pt(9)
            run.font.color.rgb = RGBColor(0xC0, 0x00, 0x00)
    document.save(str(docx_path))


def escaped_filename(value: str) -> str:
    value = html.unescape(value)
    return re.sub(r"[^A-Za-z0-9._-]+", "-", value).strip("-.") or "document"
