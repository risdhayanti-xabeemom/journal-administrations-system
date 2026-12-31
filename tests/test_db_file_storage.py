"""Journal images default to the database, so a restart (wiped local disk) cannot lose them."""

from __future__ import annotations

import io
from contextlib import contextmanager
from dataclasses import replace

import pytest
from PIL import Image as PILImage
from sqlalchemy import create_engine
from sqlalchemy.orm import sessionmaker

from models import Base
from services import core, file_storage
from services.file_storage import StoredFileError


def _png() -> bytes:
    buffer = io.BytesIO()
    PILImage.new("RGB", (60, 20), (10, 20, 30)).save(buffer, "PNG")
    return buffer.getvalue()


@pytest.fixture
def db(monkeypatch, tmp_path):
    engine = create_engine("sqlite:///:memory:", connect_args={"check_same_thread": False},
                           poolclass=__import__("sqlalchemy.pool", fromlist=["StaticPool"]).StaticPool)
    Base.metadata.create_all(engine)
    factory = sessionmaker(bind=engine, expire_on_commit=False)

    @contextmanager
    def scope():
        session = factory()
        try:
            yield session
            session.commit()
        except Exception:
            session.rollback()
            raise
        finally:
            session.close()

    monkeypatch.setattr(file_storage, "_db_session", scope)
    local = replace(file_storage.settings, file_storage_backend="local", upload_dir=tmp_path / "up")
    monkeypatch.setattr(file_storage, "settings", local)
    monkeypatch.setattr(core, "settings", replace(core.settings, file_storage_backend="local", upload_dir=tmp_path / "up"))
    return tmp_path


def test_signature_goes_to_database_and_survives_disk_wipe(db):
    ref = core.store_signature_upload("ttd.png", _png())
    assert ref.startswith("db:")
    assert not (db / "up").exists()  # nothing written to local disk
    assert core.read_journal_image(ref) == _png()


def test_logo_stamp_qris_use_database_too(db):
    ref = core.store_journal_image("logo.png", _png())
    assert ref.startswith("db:") and file_storage.read_file(ref) == _png()


def test_payment_proofs_and_loa_pdfs_are_unchanged(db):
    ref = file_storage.put_file("proofs", b"%PDF-x", ".pdf")
    assert not ref.startswith("db:") and file_storage.read_file(ref) == b"%PDF-x"


def test_missing_or_invalid_reference(db):
    import uuid

    assert file_storage.read_file(f"db:{uuid.uuid4()}") is None
    with pytest.raises(StoredFileError):
        file_storage.read_file("db:not-a-uuid")
    assert core.read_journal_image("db:not-a-uuid") is None
