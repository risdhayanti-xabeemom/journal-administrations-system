"""The LoA preview shows the number the LoA will get, without consuming it."""

from __future__ import annotations

from datetime import date

import pytest
from sqlalchemy import func, select

import services.core as core
from models import DocumentSequence, DocumentType
from services.docx_templates import GeneratedLoA
from test_core import fake_loa_renderer, records, session  # noqa: F401  (shared fixtures)

TODAY = date(2026, 12, 15)


def _sequence_rows(session) -> int:
    return session.scalar(select(func.count()).select_from(DocumentSequence))


def test_peek_without_sequence_row_returns_one_and_writes_nothing(session, records):
    journal, _, _ = records
    number = core.peek_next_document_number(session, journal, DocumentType.LOA, TODAY)
    assert number == "001/SK/TEST/XII/2026"
    assert _sequence_rows(session) == 0


def test_peek_twice_is_identical_and_equals_next_issued_number(session, records, fake_loa_renderer):
    journal, user, submission = records
    first = core.peek_next_document_number(session, journal, DocumentType.LOA, date.today())
    second = core.peek_next_document_number(session, journal, DocumentType.LOA, date.today())
    assert first == second
    assert core.issue_loa(session, submission, user).document_number == first


def test_peek_after_issue_is_next_number(session, records, fake_loa_renderer):
    journal, user, submission = records
    core.issue_loa(session, submission, user)
    session.commit()
    number = core.peek_next_document_number(session, journal, DocumentType.LOA, date.today())
    assert number.startswith("002/")


def test_peek_uses_issue_year_sequence(session, records, fake_loa_renderer):
    journal, user, submission = records
    core.issue_loa(session, submission, user)
    session.commit()
    assert core.peek_next_document_number(session, journal, DocumentType.LOA, date(date.today().year + 1, 1, 5)).startswith("001/")


def test_preview_passes_peeked_number_to_renderer(session, records, monkeypatch):
    journal, user, submission = records
    seen = {}

    def render(template, submission, *, document_number, printed_date, output_stem, overrides=None, verification_token=None):
        seen["number"] = document_number
        return GeneratedLoA(None, None, 1, "f" * 64)

    monkeypatch.setattr(core, "_generate_template_loa", render)
    expected = core.peek_next_document_number(session, journal, DocumentType.LOA, date.today())
    core.generate_loa_preview(session, submission, user)
    assert seen["number"] == expected
    assert seen["number"] != "DRAFT PREVIEW — NOT ISSUED"
    assert _sequence_rows(session) == 0
