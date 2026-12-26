"""Page numbers of formatted articles: continuous within a volume, back to 1 for a new volume."""

from __future__ import annotations

import io
import json
import re
import tempfile
import uuid
from dataclasses import dataclass
from datetime import datetime, timezone
from pathlib import Path
from zipfile import ZIP_DEFLATED, ZipFile

import pandas as pd
from lxml import etree
from sqlalchemy import func, select
from sqlalchemy.orm import Session

from models import ArticleRevisionArtifact, ArticleRevisionJob, Journal, User
from services import article_metadata
from services.article_revision_service import (
    ArticleRevisionRuleError, _job, article_revision_jobs, authorized_article_artifact_bytes,
)
from services.core import log_audit
from services.docx_templates import _page_count, convert_docx_to_pdf
from services.revision_storage import RevisionStorage, get_revision_storage

W = "http://schemas.openxmlformats.org/wordprocessingml/2006/main"
W_TAG = f"{{{W}}}"
NS = {"w": W}
NUMBERABLE_STATUSES = {"FORMATTED", "COMPLETED"}
MAX_PAGE = 99999
# CT_SectPr children that must come after w:pgNumType.
_AFTER_PAGE_NUMBER = {W_TAG + name for name in (
    "cols", "formProt", "vAlign", "noEndnote", "titlePg", "textDirection", "bidi", "rtlGutter",
    "docGrid", "printerSettings", "sectPrChange",
)}


@dataclass(frozen=True)
class PageEntry:
    job_id: uuid.UUID
    article_key: str
    identifier: str
    title: str
    volume: str
    issue: str
    count: int
    start: int
    assigned_at: str

    @property
    def end(self) -> int:
        return self.start + self.count - 1

    @property
    def label(self) -> str:
        return f"#{self.identifier}" if self.identifier else self.title[:50]


def set_start_page(content: bytes, start: int) -> bytes:
    """Return the DOCX with native page numbering starting at ``start`` and running through every section."""
    with ZipFile(io.BytesIO(content)) as source:
        root = etree.fromstring(source.read("word/document.xml"))
        body = root.find(W_TAG + "body")
        sections = [item for item in body.iter(W_TAG + "sectPr")
                    if item.getparent().tag != W_TAG + "sectPrChange"]
        if not sections:
            sections = [etree.SubElement(body, W_TAG + "sectPr")]
        for index, section in enumerate(sections):
            numbering = section.find(W_TAG + "pgNumType")
            if numbering is not None:
                for name in ("start", "fmt"):
                    numbering.attrib.pop(W_TAG + name, None)
            elif index == 0:
                numbering = etree.Element(W_TAG + "pgNumType")
                position = next((i for i, child in enumerate(section) if child.tag in _AFTER_PAGE_NUMBER), len(section))
                section.insert(position, numbering)
            if index == 0:
                numbering.set(W_TAG + "start", str(start))
        document = etree.tostring(root, xml_declaration=True, encoding="UTF-8", standalone=True)
        result = io.BytesIO()
        with ZipFile(result, "w", ZIP_DEFLATED) as output:
            for member in source.infolist():
                output.writestr(member, document if member.filename == "word/document.xml" else source.read(member.filename))
    return result.getvalue()


def print_page_range(content: bytes, values: dict[str, str]) -> bytes:
    """Fill volume, issue, year and page range in the page headers and the first-page journal banner."""
    result = io.BytesIO()
    with ZipFile(io.BytesIO(content)) as source, ZipFile(result, "w", ZIP_DEFLATED) as output:
        for member in source.infolist():
            data = source.read(member.filename)
            if re.fullmatch(r"word/(?:document|[^/]*header[^/]*)\.xml", member.filename, re.I):
                root = etree.fromstring(data)
                if article_metadata.fill_volume_line(root, values):
                    data = etree.tostring(root, xml_declaration=True, encoding="UTF-8", standalone=True)
            output.writestr(member, data)
    return result.getvalue()


def has_page_number_field(content: bytes) -> bool:
    """True when a header or footer prints Word's automatic page number."""
    with ZipFile(io.BytesIO(content)) as archive:
        for name in archive.namelist():
            if re.fullmatch(r"word/[^/]*(?:header|footer)[^/]*\.xml", name, re.I):
                root = etree.fromstring(archive.read(name))
                codes = root.xpath(".//w:instrText/text() | .//w:fldSimple/@w:instr", namespaces=NS)
                if re.search(r"\bPAGE\b", "".join(codes), re.I):
                    return True
    return False


def count_pages(content: bytes) -> int:
    """Count pages with the configured PDF converter (Word itself may differ slightly)."""
    with tempfile.TemporaryDirectory(prefix="jas-article-pages-") as folder:
        source, target = Path(folder) / "article.docx", Path(folder) / "article.pdf"
        # Starting on an even number makes LibreOffice insert a blank page, so always count from 1.
        source.write_bytes(set_start_page(content, 1))
        convert_docx_to_pdf(source, target)
        return _page_count(target)


def normalize_volume(value: object) -> str:
    text = re.sub(r"^vol(?:ume)?\.?\s*", "", str(value or "").strip(), flags=re.I)
    return str(int(text)) if re.fullmatch(r"[0-9]{1,16}", text) else text.upper()


def _metadata(job: ArticleRevisionJob) -> dict[str, object]:
    return json.loads(job.metadata_json or "{}")


def _article_key(job: ArticleRevisionJob) -> str:
    identifier = (job.submission_identifier or "").strip().casefold()
    if identifier:
        return f"id:{identifier}"
    return f"submission:{job.submission_id}" if job.submission_id else f"job:{job.id}"


def saved_pages(job: ArticleRevisionJob) -> PageEntry | None:
    values = _metadata(job)
    if not values.get("page_start"):
        return None
    return PageEntry(job.id, _article_key(job), (job.submission_identifier or "").strip(), job.article_title,
        str(values["page_volume"]), str(values.get("page_issue") or ""), int(values["page_count"]),
        int(values["page_start"]), str(values.get("page_assigned_at") or ""))


def printed_volume_issue(job: ArticleRevisionJob, journal: Journal) -> tuple[str, str]:
    """Volume/issue already printed in the generated header; these must match the page list."""
    details = json.loads(job.integrity_json or "{}").get("master_header_footer") or {}
    if journal.abbreviation.upper() != "ELKOLIND" and not details.get("metadata_replacements"):
        return "", ""
    values = _metadata(job)
    return normalize_volume(values.get("volume")), str(values.get("issue") or "").strip()


def default_volume_issue(job: ArticleRevisionJob, journal: Journal) -> tuple[str, str]:
    saved, values = saved_pages(job), _metadata(job)
    if saved:
        return saved.volume, saved.issue
    return (normalize_volume(values.get("volume") or journal.default_volume),
            str(values.get("issue") or journal.default_issue or "").strip())


def page_ledger(session: Session, journal: Journal, user: User) -> list[PageEntry]:
    """Every numbered article of the journal; the newest assignment wins when an article has several jobs."""
    latest: dict[str, PageEntry] = {}
    for job in article_revision_jobs(session, journal, user):
        entry = saved_pages(job)
        if entry and (entry.article_key not in latest or entry.assigned_at > latest[entry.article_key].assigned_at):
            latest[entry.article_key] = entry
    return sorted(latest.values(), key=lambda item: (item.volume, item.start, item.end))


def _others(ledger: list[PageEntry], job: ArticleRevisionJob, volume: str) -> list[PageEntry]:
    key, volume = _article_key(job), normalize_volume(volume)
    return [item for item in ledger if item.volume == volume and item.article_key != key]


def last_article(ledger: list[PageEntry], job: ArticleRevisionJob, volume: str) -> PageEntry | None:
    return max(_others(ledger, job, volume), key=lambda item: item.end, default=None)


def suggested_start(ledger: list[PageEntry], job: ArticleRevisionJob, volume: str) -> int:
    saved = saved_pages(job)
    if saved and saved.volume == normalize_volume(volume):
        return saved.start
    previous = last_article(ledger, job, volume)
    return previous.end + 1 if previous else 1


def page_warnings(ledger: list[PageEntry], job: ArticleRevisionJob, volume: str, start: int, count: int) -> list[str]:
    others, end = _others(ledger, job, volume), start + count - 1
    warnings = [f"Bertabrakan dengan {item.label} (hal. {item.start}–{item.end})."
                for item in others if item.start <= end and start <= item.end]
    before = max((item for item in others if item.end < start), key=lambda item: item.end, default=None)
    after = min((item for item in others if item.start > end), key=lambda item: item.start, default=None)
    if before and before.end + 1 < start:
        warnings.append(f"Halaman {before.end + 1}–{start - 1} terlewat setelah {before.label}.")
    if after and end + 1 < after.start:
        warnings.append(f"Halaman {end + 1}–{after.start - 1} terlewat sebelum {after.label}.")
    if others and before is None and start > 1 and not any(item.start < start for item in others):
        warnings.append(f"Halaman 1–{start - 1} belum tercatat di app untuk volume ini.")
    return warnings


def latest_manuscript(job: ArticleRevisionJob) -> ArticleRevisionArtifact | None:
    return max((item for item in job.artifacts if item.kind == "FORMATTED_MANUSCRIPT"),
               key=lambda item: item.version, default=None)


def assign_article_pages(session: Session, journal: Journal, user: User, job_id: uuid.UUID, *, volume: str,
                         issue: str, start: int, count: int,
                         storage: RevisionStorage | None = None) -> ArticleRevisionArtifact:
    """Save the page range and store a new manuscript version numbered from ``start``."""
    job = _job(session, journal, user, job_id)
    source = latest_manuscript(job)
    if job.status not in NUMBERABLE_STATUSES or source is None:
        raise ArticleRevisionRuleError("Format artikel dulu sebelum mengatur nomor halaman.")
    volume, issue = normalize_volume(volume), str(issue or "").strip()
    if not re.fullmatch(r"[A-Za-z0-9-]{1,16}", volume):
        raise ArticleRevisionRuleError("Volume wajib diisi (huruf, angka, atau tanda hubung).")
    if issue and not re.fullmatch(r"[A-Za-z0-9-]{1,16}", issue):
        raise ArticleRevisionRuleError("Nomor terbitan hanya boleh huruf, angka, atau tanda hubung.")
    for printed, chosen in zip(printed_volume_issue(job, journal), (volume, issue)):
        if printed and printed != chosen:
            raise ArticleRevisionRuleError(f"Volume dan nomor harus sama dengan yang tercetak di artikel {journal.abbreviation}.")
    start, count = int(start), int(count)
    if start < 1 or count < 1 or start + count - 1 > MAX_PAGE:
        raise ArticleRevisionRuleError("Halaman awal dan jumlah halaman minimal 1.")
    store = storage or get_revision_storage()
    _, content = authorized_article_artifact_bytes(session, journal, user, source.id, storage=store)
    numbered = set_start_page(content, start)
    if journal.abbreviation.upper() != "ELKOLIND":
        numbered = print_page_range(numbered, {
            "volume": volume, "issue": issue, "publication_year": str(_metadata(job).get("publication_year") or ""),
            "e_issn": article_metadata.journal_e_issn(journal.abbreviation, journal.e_issn),
            "page_start": str(start), "page_end": str(start + count - 1)})
    key, digest = store.put(job.id, "formatted_manuscript", numbered, ".docx")
    version = (session.scalar(select(func.max(ArticleRevisionArtifact.version))
                              .where(ArticleRevisionArtifact.job_id == job.id)) or 0) + 1
    artifact = ArticleRevisionArtifact(job_id=job.id, kind="FORMATTED_MANUSCRIPT", version=version,
        filename=f"Formatted_Manuscript_hal_{start}-{start + count - 1}.docx", storage_key=key, sha256=digest,
        created_by=user.id)
    session.add(artifact)
    previous = saved_pages(job)
    values = _metadata(job)
    values.update(page_volume=volume, page_issue=issue, page_start=str(start), page_count=str(count),
                  page_assigned_at=datetime.now(timezone.utc).isoformat())
    job.metadata_json = json.dumps(values, ensure_ascii=False)
    job.status = "FORMATTED"
    log_audit(session, action="ARTICLE_PAGES_ASSIGNED", object_type="article_revision_job", object_id=job.id,
        user_id=user.id, journal_id=journal.id,
        previous={"volume": previous.volume, "issue": previous.issue, "start": previous.start, "end": previous.end}
        if previous else None,
        new={"volume": volume, "issue": issue, "start": start, "end": start + count - 1, "version": version})
    session.commit()
    session.refresh(job)
    return artifact


def ledger_rows(entries: list[PageEntry]) -> list[dict[str, object]]:
    return [{"ID Artikel": item.identifier, "Judul": item.title, "Nomor": item.issue, "Jumlah Halaman": item.count,
             "Halaman Awal": item.start, "Halaman Akhir": item.end} for item in entries]


def ledger_xlsx(ledger: list[PageEntry]) -> bytes:
    """One sheet per volume. Text that looks like a formula is escaped."""
    result = io.BytesIO()
    with pd.ExcelWriter(result, engine="openpyxl") as writer:
        for volume in sorted({item.volume for item in ledger}):
            rows = [{key: f"'{value}" if isinstance(value, str) and value[:1] in "=+-@" and value else value
                     for key, value in row.items()}
                    for row in ledger_rows([item for item in ledger if item.volume == volume])]
            pd.DataFrame(rows).to_excel(writer, sheet_name=f"Vol {volume}", index=False)
    return result.getvalue()
