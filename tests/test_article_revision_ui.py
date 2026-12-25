"""Streamlit widget-level smoke test for the template-first editor workflow."""

from __future__ import annotations

import io
from pathlib import Path

from docx import Document
from sqlalchemy import create_engine, select
from sqlalchemy.orm import Session
from streamlit.testing.v1 import AppTest

from models import ArticleRevisionJob
from services.revision_storage import LocalRevisionStorage
from test_article_revision import _elkolind_template, _manuscript_with_abstract_keywords, _template
from test_revision import _manuscript, _save


def _article_app(folder: str, abbreviation: str = "UIARTICLE") -> None:
    from pathlib import Path
    from sqlalchemy import create_engine, select
    from sqlalchemy.orm import Session
    from models import Base, Journal, Role, User, UserJournal
    from article_revision_page import article_templates_panel, quick_template_revision_page

    engine = create_engine("sqlite:///" + (Path(folder) / "article-ui.db").as_posix())
    Base.metadata.create_all(engine)
    with Session(engine, expire_on_commit=False) as session:
        journal = session.scalar(select(Journal).where(Journal.abbreviation == abbreviation))
        if journal is None:
            journal = Journal(name="UI Article Journal", abbreviation=abbreviation)
            user = User(email="article-ui@local.test", display_name="UI Editor", password_hash="x", role=Role.JOURNAL_ADMIN)
            session.add_all([journal, user])
            session.flush()
            session.add(UserJournal(user_id=user.id, journal_id=journal.id))
            session.commit()
        else:
            user = session.scalar(select(User).where(User.email == "article-ui@local.test"))
        article_templates_panel(session, journal, user, lambda path, height=700: None)
        quick_template_revision_page(session, journal, user)
    engine.dispose()


def test_elkolind_margins_default_to_20mm_without_confirmation(tmp_path: Path, monkeypatch):
    import services.article_revision_service as revision_service
    import services.article_template_service as template_service

    storage = LocalRevisionStorage(tmp_path / "private")
    monkeypatch.setattr(revision_service, "get_revision_storage", lambda: storage)
    monkeypatch.setattr(template_service, "get_revision_storage", lambda: storage)
    app = AppTest.from_function(_article_app, args=(str(tmp_path), "ELKOLIND"), default_timeout=20).run()
    app.file_uploader[0].set_value(("ELKOLIND_article.docx", _elkolind_template(),
        "application/vnd.openxmlformats-officedocument.wordprocessingml.document"))
    next(button for button in app.button if button.label == "Upload and activate Article Template").click().run()
    assert not app.exception
    assert not any("margin" in message.value.casefold() for message in app.warning)
    assert not any("Save confirmed margins" in button.label for button in app.button)
    engine = create_engine("sqlite:///" + (tmp_path / "article-ui.db").as_posix())
    with Session(engine) as session:
        from models import Journal
        from services.article_template_service import active_article_template, article_template_config
        journal = session.scalar(select(Journal).where(Journal.abbreviation == "ELKOLIND"))
        rules = article_template_config(active_article_template(session, journal.id))["rules"]
        assert rules["left_margin_mm"] == 20 and rules["right_margin_mm"] == 20
        assert rules["require_lr_margin_confirmation"] is False
    engine.dispose()


def test_streamlit_article_template_upload_audit_approval_and_download(tmp_path: Path, monkeypatch):
    import services.article_revision_service as revision_service
    import services.article_template_service as template_service

    storage = LocalRevisionStorage(tmp_path / "private")
    monkeypatch.setattr(revision_service, "get_revision_storage", lambda: storage)
    monkeypatch.setattr(template_service, "get_revision_storage", lambda: storage)
    app = AppTest.from_function(_article_app, args=(str(tmp_path),), default_timeout=20).run()
    assert not app.exception
    app.file_uploader[0].set_value(("article-master.docx", _template(),
        "application/vnd.openxmlformats-officedocument.wordprocessingml.document"))
    next(button for button in app.button if button.label == "Upload and activate Article Template").click().run()
    assert not app.exception
    assert "v1" in app.metric[2].value
    app.text_input[0].set_value("Controlled Revision of a Novel Method")
    app.text_input[1].set_value("11397")
    app.file_uploader[1].set_value(("author.docx", _manuscript(),
        "application/vnd.openxmlformats-officedocument.wordprocessingml.document"))
    next(button for button in app.button if button.label == "Create formatting job").click().run()
    assert not app.exception
    next(radio for radio in app.radio if radio.label == "Formatting workflow").set_value("GUIDED_REVIEW").run()
    next(button for button in app.button if button.label == "Run Template Compliance Check").click().run()
    assert not app.exception
    assert all(any(button.label == label for button in app.button) for label in (
        "Apply Suggested Fix", "Keep As Is", "Mark False Positive", "Manual Review Completed"))
    next(button for button in app.button if button.label == "Apply All Safe Fixes").click().run()
    assert not app.exception
    engine = create_engine("sqlite:///" + (tmp_path / "article-ui.db").as_posix())
    with Session(engine) as session:
        from models import Journal, User
        from services.article_revision_service import job_findings, resolve_article_review_findings
        job = session.scalar(select(ArticleRevisionJob))
        journal = session.scalar(select(Journal).where(Journal.abbreviation == "UIARTICLE"))
        user = session.scalar(select(User).where(User.email == "article-ui@local.test"))
        reviews = {item.id: "KEEP_AS_IS" for item in job_findings(job)
                   if item.status == "REVIEW_REQUIRED"}
        assert reviews
        resolve_article_review_findings(session, journal, user, job.id, reviews)
    engine.dispose()
    app.run()
    next(button for button in app.button if button.label == "Generate Formatted Manuscript and Compliance Report").click().run()
    assert not app.exception
    engine = create_engine("sqlite:///" + (tmp_path / "article-ui.db").as_posix())
    with Session(engine) as session:
        job = session.scalar(select(ArticleRevisionJob))
        assert job is not None and job.status == "FORMATTED" and len(job.artifacts) == 2
        assert {item.filename for item in job.artifacts} == {
            "Formatted_Manuscript.docx", "Template_Compliance_Report.xlsx"}
    engine.dispose()


def test_streamlit_fast_auto_format_is_default_one_click_workflow(tmp_path: Path, monkeypatch):
    import services.article_revision_service as revision_service
    import services.article_template_service as template_service

    storage = LocalRevisionStorage(tmp_path / "private")
    monkeypatch.setattr(revision_service, "get_revision_storage", lambda: storage)
    monkeypatch.setattr(template_service, "get_revision_storage", lambda: storage)
    app = AppTest.from_function(_article_app, args=(str(tmp_path),), default_timeout=20).run()
    app.file_uploader[0].set_value(("article-master.docx", _template(),
        "application/vnd.openxmlformats-officedocument.wordprocessingml.document"))
    next(button for button in app.button if button.label == "Upload and activate Article Template").click().run()
    app.text_input[0].set_value("Controlled Revision of a Novel Method")
    app.text_input[1].set_value("11397")
    app.file_uploader[1].set_value(("author.docx", _manuscript(),
        "application/vnd.openxmlformats-officedocument.wordprocessingml.document"))
    next(button for button in app.button if button.label == "Create formatting job").click().run()
    assert not app.exception
    workflow = next(radio for radio in app.radio if radio.label == "Formatting workflow")
    assert workflow.value == "FAST_AUTO_FORMAT"
    assert any(button.label == "Generate While Preserving Protected Objects" for button in app.button)
    next(button for button in app.button if button.label == "Auto Format & Generate").click().run()
    assert not app.exception
    assert any(message.value.startswith("Formatting completed.") for message in app.success)
    engine = create_engine("sqlite:///" + (tmp_path / "article-ui.db").as_posix())
    with Session(engine) as session:
        job = session.scalar(select(ArticleRevisionJob))
        assert job is not None and job.status == "FORMATTED" and len(job.artifacts) == 2
    engine.dispose()


DOCX_MIME = "application/vnd.openxmlformats-officedocument.wordprocessingml.document"


def _start_job(tmp_path: Path, monkeypatch, *, abbreviation: str, template: bytes, manuscript: bytes,
               rules: str | None = None) -> AppTest:
    import article_revision_page
    import services.article_pages as article_pages
    import services.article_revision_service as revision_service
    import services.article_template_service as template_service

    storage = LocalRevisionStorage(tmp_path / "private")
    for module in (revision_service, template_service, article_pages):
        monkeypatch.setattr(module, "get_revision_storage", lambda: storage)
    monkeypatch.setattr(article_revision_page, "count_pages", lambda content: 10)
    app = AppTest.from_function(_article_app, args=(str(tmp_path), abbreviation), default_timeout=20).run()
    app.file_uploader[0].set_value(("article-master.docx", template, DOCX_MIME))
    if rules:
        app.text_area[0].set_value(rules)
    _click(app, "Upload and activate Article Template")
    app.text_input[0].set_value("Controlled Revision of a Novel Method")
    app.text_input[1].set_value("11397")
    app.file_uploader[1].set_value(("author.docx", manuscript, DOCX_MIME))
    _click(app, "Create formatting job")
    return app


def _click(app: AppTest, label: str) -> None:
    next(button for button in app.button if button.label == label).click().run()
    assert not app.exception


def _downloads(app: AppTest) -> list[str]:
    return [item.proto.label for item in app.get("download_button") if "Manuscript" in item.proto.label]


def test_accepting_suggestions_also_generates_the_download(tmp_path: Path, monkeypatch):
    app = _start_job(tmp_path, monkeypatch, abbreviation="JASENS", template=_template(),
                     manuscript=_manuscript_with_abstract_keywords())
    _click(app, "Analyze Only")
    assert not _downloads(app)
    assert any("DOCX belum dibuat" in item.value for item in app.info)
    _click(app, "Accept Suggestions & Generate")
    assert _downloads(app) == ["Download Formatted Manuscript · v1"]
    assert not any("DOCX belum dibuat" in item.value for item in app.info)


def test_generation_error_stays_visible_after_accept(tmp_path: Path, monkeypatch):
    app = _start_job(tmp_path, monkeypatch, abbreviation="ELKOLIND", template=_elkolind_template(),
                     manuscript=_manuscript_with_abstract_keywords())

    def shown() -> bool:
        return any("Provide article metadata" in item.value and "Review or correct ELKOLIND metadata" in item.value
                   for item in app.error)

    _click(app, "Auto Format & Generate")
    assert shown() and not _downloads(app)
    _click(app, "Accept Suggestions & Generate")
    assert shown() and not _downloads(app)
    for label, value in (("Volume", "13"), ("Issue", "3"), ("Publication month", "September"),
                         ("Publication year", "2026"), ("DOI suffix (fallback)", "11397"), ("First author", "A. Author")):
        [item for item in app.text_input if item.label == label][-1].set_value(value)
    _click(app, "Save metadata and rerun audit")
    assert not shown()
    _click(app, "Auto Format & Generate")
    assert _downloads(app) == ["Download Formatted Manuscript · v1"]


def test_jasens_header_data_can_be_filled_after_the_error(tmp_path: Path, monkeypatch):
    document = Document(io.BytesIO(_template()))
    header = document.sections[0].header
    header.is_linked_to_previous = False
    header.paragraphs[0].text = "Penulis1, Penulis2"
    header.add_paragraph("Vol. {{volume}} No. {{issue}} ({{publication_year}})")
    app = _start_job(tmp_path, monkeypatch, abbreviation="JASENS", template=_save(document),
                     manuscript=_manuscript_with_abstract_keywords(), rules='{"header_footer_mode": "MASTER"}')
    _click(app, "Auto Format & Generate")
    assert any("Data terbitan untuk header" in item.value for item in app.error)
    for label, value in (("Volume terbitan", "5"), ("Nomor terbitan", "1"), ("Tahun terbit", "2026"),
                         ("Penulis di header (tanpa angka)", "Ani Sari")):
        next(item for item in app.text_input if item.label == label).set_value(value)
    _click(app, "Simpan data terbitan")
    assert not app.error
    _click(app, "Auto Format & Generate")
    assert _downloads(app) == ["Download Formatted Manuscript · v1"]
    assert next(item for item in app.text_input if item.label == "Volume").disabled
