"""Insert a {{signature}} placeholder just above the chief editor's name in a LoA template.

Usage: python scripts/add_signature_placeholder.py SRC.docx DST.docx "Editor Name"

An empty paragraph directly above the name is reused so the page layout does not grow;
otherwise a new paragraph is inserted. Check the result in the template preview before
uploading it as a new template version.
"""

from __future__ import annotations

import copy
import sys
from pathlib import Path

from docx import Document
from docx.oxml.ns import qn
from docx.text.paragraph import Paragraph

PLACEHOLDER = "{{signature}}"


def _text(paragraph_element) -> str:
    return "".join(node.text or "" for node in paragraph_element.iter(qn("w:t")))


def add_signature_placeholder(src: str | Path, dst: str | Path, editor_name: str) -> bool:
    """Write DST with the placeholder added; return False when SRC already has one.

    Works on every paragraph in the document XML, including paragraphs inside text boxes.
    Paragraphs in the legacy mc:Fallback copy of a text box are left alone.
    """
    document = Document(str(src))
    mc_fallback = "{http://schemas.openxmlformats.org/markup-compatibility/2006}Fallback"
    paragraphs = [p for p in document.element.iter(qn("w:p")) if not any(a.tag == mc_fallback for a in p.iterancestors())]
    if any(PLACEHOLDER in _text(p) for p in paragraphs):
        return False
    targets = [p for p in paragraphs if editor_name in _text(p)]
    if not targets:
        raise ValueError(f"Editor name {editor_name!r} was not found in {src}")
    for element in targets:
        previous = element.getprevious()
        reuse = (previous is not None and previous.tag == qn("w:p") and not _text(previous).strip()
                 and not previous.findall(".//" + qn("w:drawing")))
        holder = Paragraph(previous, None) if reuse else Paragraph(element, None).insert_paragraph_before()
        holder.add_run(PLACEHOLDER)
        # take the name's alignment/indent so the signature sits above the name
        name_format = element.find(qn("w:pPr"))
        own_format = holder._p.find(qn("w:pPr"))
        if own_format is not None:
            holder._p.remove(own_format)
        if name_format is not None:
            holder._p.insert(0, copy.deepcopy(name_format))
    document.save(str(dst))
    return True


if __name__ == "__main__":
    if len(sys.argv) != 4:
        raise SystemExit(__doc__)
    changed = add_signature_placeholder(*sys.argv[1:])
    print("placeholder added" if changed else "template already has a {{signature}} placeholder; nothing written")
