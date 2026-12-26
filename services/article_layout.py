"""Title size and paragraph spacing taken from the sample text of the journal's article template.

A template's Word styles can differ from its own sample text (JASENS: the style says 12 pt after a
paragraph, every sample paragraph uses 6 pt). The sample text is what authors see, so it wins.
"""

from __future__ import annotations

import copy
import io
import re
from collections import Counter
from difflib import SequenceMatcher
from zipfile import ZIP_DEFLATED, ZipFile

from docx import Document
from lxml import etree

from services.article_formatting import _figure_text_only, _ordinary_text_runs, _role
from services.article_tables import W_TAG, _content, _data_tables, _neighbour, _properties, _put, _text, _w
from services.revision_analysis import analyze_manuscript

SPACING_KEYS = ("space_before", "space_after", "line_spacing")
_FIGURE_CAPTION_RE = re.compile(r"(?:gambar|figure|fig)\s*\.?\s*\d+\b.*", re.I)
_TABLE_CAPTION_RE = re.compile(r"(?:tabel|table)\s*\.?\s*(?:\d+|[IVXLCDM]+)\b.*", re.I)
_ABSTRACT_RE = re.compile(r"\s*(?:abstract|abstrak)\b", re.I)
MIN_SAMPLE_WORDS = 8


def _style_id(paragraph: etree._Element) -> str:
    return _w(paragraph.find(f"{W_TAG}pPr/{W_TAG}pStyle"), default="") or ""


def _is_caption_style(paragraph: etree._Element) -> bool:
    return _style_id(paragraph).casefold() == "caption"


def _roles(content: bytes, root: etree._Element) -> list[tuple[etree._Element, str]]:
    """Body paragraphs with their role; blank paragraphs, table cells and figure text are left out."""
    structure = analyze_manuscript(content)
    paragraphs = list(root.find(W_TAG + "body").iter(W_TAG + "p"))
    result = []
    for info in structure.paragraphs:
        paragraph = paragraphs[info.index - 1]
        text = info.text.strip()
        if not text or _figure_text_only(paragraph) or any(item.tag == W_TAG + "tbl" for item in paragraph.iterancestors()):
            continue
        role = _role(info, -1, structure)
        if _is_caption_style(paragraph) or role in {"figure_caption", "table_caption"}:
            role = ("figure_caption" if _FIGURE_CAPTION_RE.match(text) else
                    "table_caption" if _TABLE_CAPTION_RE.match(text) else None)
        elif role == "heading1" and re.fullmatch(r"heading[2-9]", _style_id(paragraph), re.I):
            role = "heading2"
        elif role == "body" and paragraph.find(f"{W_TAG}pPr/{W_TAG}numPr") is not None:
            role = "list"
        if role:
            result.append((paragraph, role))
    return result


def _find_title(root: etree._Element, title: str = "") -> etree._Element | None:
    """The article title: the paragraph matching ``title``, else the first one below the journal banner table."""
    body, front, banner = root.find(W_TAG + "body"), [], None
    for node in body:
        if node.tag == W_TAG + "tbl":
            banner = len(front) if banner is None else banner
        elif node.tag == W_TAG + "p" and _text(node).strip():
            if _ABSTRACT_RE.match(_text(node)):
                break
            front.append(node)
    else:
        return None  # No abstract: the front matter cannot be told apart from the text.

    def plain(value: str) -> str:
        return re.sub(r"\W+", " ", value).casefold().strip()

    if plain(title):
        best = max(front, key=lambda item: SequenceMatcher(None, plain(_text(item)), plain(title)).ratio(), default=None)
        if best is not None and SequenceMatcher(None, plain(_text(best)), plain(title)).ratio() >= 0.85:
            return best
    candidate = front[banner] if banner is not None and banner < len(front) else None
    if candidate is None or "@" in _text(candidate) or len(_text(candidate).split()) < 4:
        return None
    return candidate


def _effective(paragraph, attribute: str) -> int:
    value, style = getattr(paragraph.paragraph_format, attribute), paragraph.style
    while value is None and style is not None:
        value, style = getattr(style.paragraph_format, attribute), style.base_style
    return int(value.twips) if value is not None else 0


def _line(paragraph) -> dict[str, object]:
    nodes, style = [paragraph._p.find(f"{W_TAG}pPr/{W_TAG}spacing")], paragraph.style
    while style is not None:
        nodes.append(style.element.find(f"{W_TAG}pPr/{W_TAG}spacing"))
        style = style.base_style
    node = next((item for item in nodes if _w(item, "line")), None)
    return {"line": int(_w(node, "line", "240")), "rule": _w(node, "lineRule", "auto")}


def template_layout(template: bytes, rules: dict[str, object] | None = None) -> dict[str, dict[str, object]]:
    """Spacing per paragraph role, or an empty result when the template holds no sample text to learn from."""
    document = Document(io.BytesIO(template))
    with ZipFile(io.BytesIO(template)) as archive:
        root = etree.fromstring(archive.read("word/document.xml"),
                                parser=etree.XMLParser(resolve_entities=False, no_network=True))
    wrapped = dict(zip(root.find(W_TAG + "body").findall(W_TAG + "p"), document.paragraphs))
    samples: dict[str, list] = {}
    for paragraph, role in _roles(template, root):
        if paragraph in wrapped and (role not in {"body", "list"} or len(_text(paragraph).split()) >= MIN_SAMPLE_WORDS):
            samples.setdefault(role, []).append(wrapped[paragraph])
    if len(samples.get("body", [])) < 3:
        return {}

    def common(items: list, attribute: str) -> int:
        return Counter(_effective(item, attribute) for item in items).most_common(1)[0][0]

    layout: dict[str, dict[str, object]] = {}
    for role, items in samples.items():
        layout[role] = {"space_before": common(items, "space_before"), "space_after": common(items, "space_after"),
                        "line_spacing": _line(items[0])}
    body = layout["body"]
    body["first_line_indent"] = common(samples["body"], "first_line_indent")
    for role, name in (("heading1", "Heading 1"), ("heading2", "Heading 2")):
        if role in layout and name in document.styles:
            # Word adds the space after a paragraph to the space before the heading.
            before = document.styles[name].paragraph_format.space_before
            layout[role]["space_before"] = max(0, (int(before.twips) if before is not None else 0) - int(body["space_after"]))
    # Items of one list stay together; the last one closes with the normal paragraph space.
    layout["list"] = {"space_before": 0, "space_after": 0, "line_spacing": dict(body["line_spacing"])}
    title = _find_title(root)
    if title is not None and title in wrapped:
        sample = wrapped[title]
        size = next((run.font.size for run in sample.runs if run.text.strip() and run.font.size), None)
        style = sample.style
        while size is None and style is not None:
            size, style = style.font.size, style.base_style
        if size is not None:
            layout["title"] = {"size": round(size.pt * 2), "space_before": _effective(sample, "space_before"),
                               "space_after": _effective(sample, "space_after"), "line_spacing": _line(sample)}
    for role, overrides in ((rules or {}).get("style_overrides") or {}).items():
        for key in ("space_before", "space_after"):
            if role in layout and f"{key}_pt" in overrides:
                layout[role][key] = round(overrides[f"{key}_pt"] * 20)
        if role in layout and "line_spacing_multiplier" in overrides:
            layout[role]["line_spacing"] = {"line": round(overrides["line_spacing_multiplier"] * 240), "rule": "auto"}
    if "title" in layout and (rules or {}).get("title_size_pt"):
        layout["title"]["size"] = round(float(rules["title_size_pt"]) * 2)
    return layout


def without_style_spacing(config: dict[str, object], template: bytes) -> dict[str, object]:
    """Leave spacing out of the style audit when ``format_layout`` sets it from the sample text."""
    if not template_layout(template, config.get("rules")):
        return config
    config = copy.deepcopy(config)
    for spec in config["profile"].get("styles", {}).values():
        for key in SPACING_KEYS:
            spec.pop(key, None)
    return config


def _set_spacing(paragraph: etree._Element, *, before: int, after: int, line: dict[str, object]) -> None:
    _put(_properties(paragraph, "pPr"), "spacing", before=before, after=after, line=line["line"], lineRule=line["rule"])


def format_layout(manuscript: bytes, template: bytes, *, title: str = "",
                  rules: dict[str, object] | None = None) -> tuple[bytes, dict[str, object]]:
    """Apply the sample title size and spacing. The input is returned unchanged if any content would differ."""
    layout = template_layout(template, rules)
    if not layout:
        return manuscript, {"paragraphs": 0, "title": False}
    with ZipFile(io.BytesIO(manuscript)) as source:
        root = etree.fromstring(source.read("word/document.xml"),
                                parser=etree.XMLParser(resolve_entities=False, no_network=True))
        before = _content(root)
        heading = _find_title(root, title) if "title" in layout else None
        items = [(node, role) for node, role in _roles(manuscript, root) if node is not heading]
        roles, count = dict(items), 0
        after_table = {_neighbour(table, 1) for table in _data_tables(root.find(W_TAG + "body"))}
        for paragraph, role in items:
            spec = layout.get(role)
            if spec is None:
                continue
            space_before, space_after = int(spec["space_before"]), int(spec["space_after"])
            if role == "list" and roles.get(paragraph.getnext()) != "list":
                space_after = int(layout["body"]["space_after"])
            if role in {"body", "list"} and paragraph in after_table:
                space_before = max(space_before, int(layout["body"]["space_after"]))
            _set_spacing(paragraph, before=space_before, after=space_after, line=spec["line_spacing"])
            properties = paragraph.find(W_TAG + "pPr")
            if role == "body" and not spec["first_line_indent"]:
                indent = properties.find(W_TAG + "ind")
                for key in ("firstLine", "firstLineChars") if indent is not None else ():
                    if indent.get(W_TAG + key):
                        indent.set(W_TAG + key, "0")
            count += 1
        if heading is not None:
            spec = layout["title"]
            _set_spacing(heading, before=spec["space_before"], after=spec["space_after"], line=spec["line_spacing"])
            for run in _ordinary_text_runs(heading):
                look = _properties(run, "rPr")
                _put(look, "sz", val=spec["size"])
                _put(look, "szCs", val=spec["size"])
        if _content(root) != before:
            return manuscript, {"paragraphs": 0, "title": False, "reason": "CONTENT_CHECK_FAILED"}
        result = io.BytesIO()
        with ZipFile(result, "w", ZIP_DEFLATED) as output:
            for member in source.infolist():
                output.writestr(member, etree.tostring(root, xml_declaration=True, encoding="UTF-8", standalone=True)
                                if member.filename == "word/document.xml" else source.read(member.filename))
    return result.getvalue(), {"paragraphs": count, "title": heading is not None,
                               **({"title_size_pt": layout["title"]["size"] / 2} if heading is not None else {})}
