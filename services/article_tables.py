"""Give manuscript tables the ruled look of the captioned sample table in the journal's article template."""

from __future__ import annotations

import io
import re
from collections import Counter
from dataclasses import dataclass
from zipfile import ZIP_DEFLATED, ZipFile

from docx import Document
from lxml import etree
from reportlab.pdfbase.pdfmetrics import stringWidth

from services.revision_analysis import W

W_TAG = f"{{{W}}}"
MIN_SIZE = 12  # half points: never shrink table text below 6 pt
NARROW_MARGIN = 20  # twips
_FIGURE_TAGS = {W_TAG + "drawing", W_TAG + "pict", W_TAG + "object"}
_MATH = "{http://schemas.openxmlformats.org/officeDocument/2006/math}"
# Authors often leave out the full stop after the number ("Tabel 1 Hasil Pengujian").
_CAPTION_RE = re.compile(r"(?:tabel|table)\s*(?:\d+|[IVXLCDM]+)\b\s*[:.\-–]?\s*(?P<title>\S.*)", re.I)
_SENTENCE_RE = re.compile(r"(?:di\s?atas|di\s?bawah|dapat|adalah|merupakan|menunjuk\w*|menampilkan|memperlihatkan|menyajikan|"
                          r"berisi|memuat|shows?|presents?|lists?|summari[sz]es|is|are|dan|and)\b", re.I)
_ORDER = {
    "tblPr": ("tblStyle tblpPr tblOverlap bidiVisual tblStyleRowBandSize tblStyleColBandSize tblW jc tblCellSpacing "
              "tblInd tblBorders shd tblLayout tblCellMar tblLook tblCaption tblDescription tblPrChange").split(),
    "tcPr": ("cnfStyle tcW gridSpan hMerge vMerge tcBorders shd noWrap tcMar textDirection tcFitText vAlign hideMark "
             "headers cellIns cellDel cellMerge tcPrChange").split(),
    "pPr": ("pStyle keepNext keepLines pageBreakBefore framePr widowControl numPr suppressLineNumbers pBdr shd tabs "
            "suppressAutoHyphens kinsoku wordWrap overflowPunct topLinePunct autoSpaceDE autoSpaceDN bidi adjustRightInd "
            "snapToGrid spacing ind contextualSpacing mirrorIndents suppressOverlap jc textDirection textAlignment "
            "textboxTightWrap outlineLvl divId cnfStyle rPr sectPr pPrChange").split(),
    "rPr": ("rStyle rFonts b bCs i iCs caps smallCaps strike dstrike outline shadow emboss imprint noProof snapToGrid "
            "vanish webHidden color spacing w kern position sz szCs highlight u effect bdr shd fitText vertAlign rtl cs "
            "em lang eastAsianLayout specVanish oMath").split(),
}


@dataclass(frozen=True)
class TableStyle:
    top: dict[str, str]
    header: dict[str, str]
    bottom: dict[str, str]
    font: str | None
    size: int | None  # half points
    header_bold: bool
    header_align: str
    body_align: str
    space_before: int
    centered: bool


def _w(node: etree._Element | None, name: str = "val", default: str | None = None) -> str | None:
    return default if node is None else node.get(W_TAG + name, default)


def _properties(owner: etree._Element, name: str) -> etree._Element:
    node = owner.find(W_TAG + name)
    if node is None:
        node = etree.Element(W_TAG + name)
        owner.insert(0, node)
    return node


def _put(parent: etree._Element, name: str, **values: object) -> etree._Element:
    """Replace a property element, keeping the child order Word requires."""
    for old in parent.findall(W_TAG + name):
        parent.remove(old)
    node = etree.Element(W_TAG + name)
    for key, value in values.items():
        node.set(W_TAG + key, str(value))
    order = _ORDER[etree.QName(parent).localname]
    later = {W_TAG + item for item in order[order.index(name) + 1:]}
    parent.insert(next((i for i, child in enumerate(parent) if child.tag in later), len(parent)), node)
    return node


def _drop(parent: etree._Element | None, *names: str) -> None:
    for name in names if parent is not None else ():
        for node in parent.findall(W_TAG + name):
            parent.remove(node)


def _text(node: etree._Element) -> str:
    return "".join(item.text or "" for item in node.iter(W_TAG + "t"))


def _neighbour(table: etree._Element, step: int) -> etree._Element | None:
    node = table.getnext() if step > 0 else table.getprevious()
    while node is not None and node.tag == W_TAG + "p" and not _text(node).strip() \
            and not any(item.tag in _FIGURE_TAGS or item.tag == W_TAG + "sectPr" for item in node.iter()):
        node = node.getnext() if step > 0 else node.getprevious()
    return node


def _is_caption(node: etree._Element | None) -> bool:
    """A short table title, not a sentence about the table such as "Tabel 1 menunjukkan ..."."""
    if node is None or node.tag != W_TAG + "p":
        return False
    text = _text(node).strip()
    match = _CAPTION_RE.fullmatch(text)
    return bool(match and len(text.split()) <= 30 and not _SENTENCE_RE.match(match.group("title")))


def _caption(table: etree._Element) -> tuple[etree._Element | None, bool]:
    """The table's caption and whether it stands below the table."""
    above, below = _neighbour(table, -1), _neighbour(table, 1)
    if _is_caption(above):
        return above, False
    if _is_caption(below):
        following = _neighbour(below, 1)
        # A caption directly followed by another table belongs to that table.
        if following is None or following.tag != W_TAG + "tbl":
            return below, True
    return None, False


def _data_tables(body: etree._Element) -> list[etree._Element]:
    """Captioned tables only: equation, figure and journal-banner layout tables have no table caption."""
    return [table for table in body.findall(W_TAG + "tbl")
            if table.find(W_TAG + "tr") is not None and next(table.iterdescendants(W_TAG + "tbl"), None) is None
            and _caption(table)[0] is not None]


def _visible(border: etree._Element | None) -> bool:
    return border is not None and _w(border) not in {None, "nil", "none"}


def _effective(paragraph, run, attribute: str):
    value = getattr(run.font, attribute) if run is not None else None
    style = paragraph.style
    while value is None and style is not None:
        value, style = getattr(style.font, attribute), style.base_style
    return value


def _alignment(paragraph) -> str:
    value, style = paragraph.alignment, paragraph.style
    while value is None and style is not None:
        value, style = style.paragraph_format.alignment, style.base_style
    return {1: "center", 2: "right"}.get(int(value) if value is not None else 0, "left")


def template_table_style(template: bytes) -> TableStyle | None:
    """Read the look of the template's first captioned table that uses horizontal rules only, if any."""
    document = Document(io.BytesIO(template))
    for node in _data_tables(document.element.body):
        table = next(item for item in document.tables if item._tbl is node)
        rows = node.findall(W_TAG + "tr")
        if len(rows) < 2:
            continue
        table_borders = node.find(f"{W_TAG}tblPr/{W_TAG}tblBorders")

        def side(row: etree._Element, name: str, fallback: str) -> etree._Element | None:
            cell = row.find(f"{W_TAG}tc/{W_TAG}tcPr/{W_TAG}tcBorders/{W_TAG}{name}")
            return cell if cell is not None else (table_borders.find(W_TAG + fallback) if table_borders is not None else None)

        vertical = [item for name in ("left", "right", "start", "end", "insideV") for item in node.iter(W_TAG + name)
                    if item.getparent().tag in {W_TAG + "tblBorders", W_TAG + "tcBorders"}]
        styled = table.style is not None and table.style.element.find(f"{W_TAG}tblPr/{W_TAG}tblBorders") is not None
        header = side(rows[0], "bottom", "insideH")
        if not _visible(header):
            header = side(rows[1], "top", "insideH")
        edges = side(rows[0], "top", "top"), header, side(rows[-1], "bottom", "bottom")
        if any(map(_visible, vertical)) or (styled and table_borders is None) or not all(map(_visible, edges)):
            continue
        rules = [{key: _w(edge, key) or default for key, default in
                  (("val", "single"), ("sz", "4"), ("space", "0"), ("color", "auto"))} for edge in edges]
        head, first = table.rows[0].cells[0].paragraphs[0], table.rows[1].cells[0].paragraphs[0]
        head_run, run = (next(iter(item.runs), None) for item in (head, first))
        size = _effective(first, run, "size")
        before = first.paragraph_format.space_before
        return TableStyle(*rules, font=_effective(first, run, "name"), size=round(size.pt * 2) if size else None,
            header_bold=bool(_effective(head, head_run, "bold")), header_align=_alignment(head),
            body_align=_alignment(first), space_before=int(before.twips) if before is not None else 0,
            centered=_w(node.find(f"{W_TAG}tblPr/{W_TAG}jc")) == "center")
    return None


def _span(cell: etree._Element) -> int:
    return int(_w(cell.find(f"{W_TAG}tcPr/{W_TAG}gridSpan"), default="1"))


def _header_rows(rows: list[etree._Element]) -> int:
    """One row, or more when a cell of the first row is merged downwards."""
    def merge(cell: etree._Element) -> str | None:
        node = cell.find(f"{W_TAG}tcPr/{W_TAG}vMerge")
        return None if node is None else _w(node, default="continue")

    def columns(row: etree._Element) -> dict[int, str | None]:
        result, position = {}, 0
        for cell in row.findall(W_TAG + "tc"):
            result[position] = merge(cell)
            position += _span(cell)
        return result

    merged = {position for position, value in columns(rows[0]).items() if value == "restart"}
    count = 1
    while merged and count < len(rows) - 1:
        merged &= {position for position, value in columns(rows[count]).items() if value == "continue"}
        count += bool(merged)
    return count


def _column_width(table: etree._Element, body: etree._Element) -> int:
    """Text width (twips) of the page column that holds the table."""
    section = next((item for item in table.itersiblings() for item in item.iter(W_TAG + "sectPr")), None)
    if section is None:
        section = body.find(W_TAG + "sectPr")
    try:
        size, margin, columns = (section.find(W_TAG + name) for name in ("pgSz", "pgMar", "cols"))
        width = int(_w(size, "w")) - int(_w(margin, "left")) - int(_w(margin, "right"))
        separate = [int(_w(item, "w")) for item in (columns if columns is not None else []) if _w(item, "w")]
        if separate:
            return min(separate)
        count = int(_w(columns, "num", "1"))
        return (width - int(_w(columns, "space", "720")) * (count - 1)) // count
    except (AttributeError, TypeError, ValueError):
        return 0


def _fit(table: etree._Element, rows: list[etree._Element], half_points: int, available: int,
         side_margin: int | None = None) -> list[int] | None:
    """Grid widths in which no word breaks at the given size, or None when the page column is too narrow."""
    grid = [int(_w(item, "w", "0")) for item in table.findall(f"{W_TAG}tblGrid/{W_TAG}gridCol")]
    if not grid or not all(grid) or any(
            sum(map(_span, row.findall(W_TAG + "tc"))) != len(grid) for row in rows):
        return None
    margins = table.find(f"{W_TAG}tblPr/{W_TAG}tblCellMar")
    sides = [margins.find(W_TAG + name) if margins is not None else None for name in ("left", "right")]
    padding = (sum(int(_w(item, "w", "108")) for item in sides) if side_margin is None else 2 * side_margin) + 30
    need = [padding] * len(grid)
    spanning = []
    for row in rows:
        position = 0
        for cell in row.findall(W_TAG + "tc"):
            words = [word for part in cell.iter(W_TAG + "p") for word in
                     "".join((n.text or "") if n.tag == W_TAG + "t" else " " for n in part.iter(
                         W_TAG + "t", W_TAG + "br", W_TAG + "tab")).split()]
            width = padding + int(max((stringWidth(word.encode("cp1252", "replace").decode("cp1252"),
                                                   "Times-Roman", half_points / 2) for word in words), default=0) * 20)
            if _span(cell) == 1:
                need[position] = max(need[position], width)
            else:
                spanning.append((position, _span(cell), width))
            position += _span(cell)
    for position, span, width in spanning:
        missing = width - sum(need[position:position + span])
        for index in range(position, position + span) if missing > 0 else ():
            need[index] += -(-missing // span)
    total = sum(need)
    if available and total > available:
        return None
    if all(have >= minimum for have, minimum in zip(grid, need)) and (not available or sum(grid) <= available):
        return grid
    target = max(total, min(sum(grid), available or sum(grid)))
    return [width + (target - total) * width // total for width in need]


def _restyle(table: etree._Element, style: TableStyle, available: int) -> None:
    rows = table.findall(W_TAG + "tr")
    header_count = _header_rows(rows)
    properties = _properties(table, "tblPr")
    borders = _put(properties, "tblBorders")
    for name in ("top", "left", "bottom", "right", "insideH", "insideV"):
        etree.SubElement(borders, W_TAG + name).set(W_TAG + "val", "none")
    _drop(properties, "shd")
    if style.centered:
        _put(properties, "jc", val="center")
        _drop(properties, "tblInd")
    # Prefer the template size; a table with many columns first gets narrow cell margins, then smaller text.
    size, widths = style.size, None
    for candidate in range(style.size, MIN_SIZE - 1, -1) if style.size else ():
        for side_margin in (None, NARROW_MARGIN):
            if widths := _fit(table, rows, candidate, available, side_margin):
                break
        if widths:
            size = candidate
            if side_margin is not None:
                margins = _put(properties, "tblCellMar")
                for name in ("left", "right"):
                    edge = etree.SubElement(margins, W_TAG + name)
                    edge.set(W_TAG + "w", str(side_margin))
                    edge.set(W_TAG + "type", "dxa")
            break
    if widths:
        for node, width in zip(table.findall(f"{W_TAG}tblGrid/{W_TAG}gridCol"), widths):
            node.set(W_TAG + "w", str(width))
        _put(properties, "tblW", w=sum(widths), type="dxa")
        _put(properties, "tblLayout", type="fixed")
    for number, row in enumerate(rows):
        _drop(row, "tblPrEx")
        row_properties = row.find(W_TAG + "trPr")
        _drop(row_properties, "trHeight")
        if style.centered and row_properties is not None:
            _drop(row_properties, "jc")
        position = 0
        for cell in row.findall(W_TAG + "tc"):
            cell_properties = _properties(cell, "tcPr")
            _drop(cell_properties, "tcBorders", "shd")
            edges = {"top": style.top if number == 0 else style.header if number == header_count else None,
                     "bottom": style.header if number == header_count - 1 else style.bottom if number == len(rows) - 1 else None}
            if any(edges.values()):
                node = _put(cell_properties, "tcBorders")
                for name, rule in edges.items():
                    if rule:
                        edge = etree.SubElement(node, W_TAG + name)
                        for key, value in rule.items():
                            edge.set(W_TAG + key, value)
            if widths:
                _put(cell_properties, "tcW", w=sum(widths[position:position + _span(cell)]), type="dxa")
            position += _span(cell)
            for paragraph in cell.iter(W_TAG + "p"):
                if any(item.tag in _FIGURE_TAGS for item in paragraph.iterancestors()):
                    continue
                settings = _properties(paragraph, "pPr")
                _put(settings, "spacing", before=style.space_before, after=0, line=240, lineRule="auto")
                _put(settings, "jc", val=style.header_align if number < header_count else style.body_align)
            for run in cell.iter(W_TAG + "r"):
                if any(item.tag in _FIGURE_TAGS or item.tag.startswith(_MATH) for item in run.iterancestors()):
                    continue
                look = _properties(run, "rPr")
                if style.font:
                    fonts = look.find(W_TAG + "rFonts")
                    # Symbol fonts carry meaning (Ω, µ), so only the text font is replaced.
                    if not re.search(r"symbol|wingdings", _w(fonts, "ascii", "") or "", re.I):
                        fonts = fonts if fonts is not None else _put(look, "rFonts")
                        for key in ("asciiTheme", "hAnsiTheme"):
                            fonts.attrib.pop(W_TAG + key, None)
                        fonts.set(W_TAG + "ascii", style.font)
                        fonts.set(W_TAG + "hAnsi", style.font)
                if size:
                    current = _w(look.find(W_TAG + "sz"))
                    # A table too wide for the template size keeps its own smaller text.
                    if widths or not (current and current.isdigit() and int(current) < size):
                        _put(look, "sz", val=size)
                        _put(look, "szCs", val=size)
                if number < header_count and not style.header_bold:
                    _put(look, "b", val="0")


def _content(root: etree._Element) -> tuple:
    """Everything that must survive restyling: text, cells, figures and equations (order-free for captions)."""
    return (Counter(_text(item) for item in root.iter(W_TAG + "p")),
            [[[_text(cell) for cell in row.iter(W_TAG + "tc")] for row in table.iter(W_TAG + "tr")]
             for table in root.iter(W_TAG + "tbl")],
            [etree.tostring(item, with_tail=False) for item in root.iter(*_FIGURE_TAGS)],
            [etree.tostring(item, with_tail=False) for item in root.iter(_MATH + "oMath")],
            len(list(root.iter(W_TAG + "sectPr"))))


def format_tables(manuscript: bytes, template: bytes) -> tuple[bytes, dict[str, object]]:
    """Return the manuscript with template-styled tables. The input is returned unchanged if content would differ."""
    style = template_table_style(template)
    if style is None:
        return manuscript, {"formatted": 0, "captions_moved": 0, "reason": "NO_TEMPLATE_TABLE"}
    with ZipFile(io.BytesIO(manuscript)) as source:
        root = etree.fromstring(source.read("word/document.xml"),
                                parser=etree.XMLParser(resolve_entities=False, no_network=True))
        before, body = _content(root), root.find(W_TAG + "body")
        tables, moved = _data_tables(body), 0
        for table in tables:
            caption, below = _caption(table)
            _restyle(table, style, _column_width(table, body))
            if below and caption.find(f"{W_TAG}pPr/{W_TAG}sectPr") is None:
                table.addprevious(caption)
                moved += 1
            _put(_properties(caption, "pPr"), "keepNext")
        if not tables:
            return manuscript, {"formatted": 0, "captions_moved": 0}
        if _content(root) != before:
            return manuscript, {"formatted": 0, "captions_moved": 0, "reason": "CONTENT_CHECK_FAILED"}
        result = io.BytesIO()
        with ZipFile(result, "w", ZIP_DEFLATED) as output:
            for member in source.infolist():
                output.writestr(member, etree.tostring(root, xml_declaration=True, encoding="UTF-8", standalone=True)
                                if member.filename == "word/document.xml" else source.read(member.filename))
    return result.getvalue(), {"formatted": len(tables), "captions_moved": moved}
