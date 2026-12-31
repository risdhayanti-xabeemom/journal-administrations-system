"""Private storage for payment proofs and generated LoA PDFs.

A stored file is identified by one string reference:
- ``supabase:<kind>/<32 hex><suffix>`` for the private Supabase Storage bucket;
- ``db:<uuid>`` for a small journal image kept in the application database (survives restarts);
- anything else is a legacy absolute path on the local disk.
"""

from __future__ import annotations

import http.client
import json
import re
import urllib.error
import urllib.request
import uuid
from pathlib import Path
from urllib.parse import quote, urlparse

from config import settings

SUPABASE_PREFIX = "supabase:"
DB_PREFIX = "db:"
_KINDS = {"proofs", "loa", "signatures", "images"}
# Journal images are small and must never vanish with Streamlit Cloud's temporary disk.
_DB_KINDS = {"signatures", "images"}
_SUFFIXES = {".pdf": "application/pdf", ".png": "image/png", ".jpg": "image/jpeg", ".jpeg": "image/jpeg"}
_KEY_RE = re.compile(r"(proofs|loa|signatures|images)/[0-9a-f]{32}\.(pdf|png|jpg|jpeg)")
_MAX_BYTES = 25 * 1024 * 1024


class StoredFileError(RuntimeError):
    """Storage is unavailable or the reference is invalid; message is safe to show."""


class SupabaseFileStorage:
    """Server-side access to an administrator-created PRIVATE Storage bucket."""

    def __init__(self, project_url: str, service_role_key: str, bucket: str, opener=urllib.request.urlopen):
        parsed = urlparse(project_url)
        if parsed.scheme != "https" or not parsed.hostname or parsed.username or parsed.password:
            raise StoredFileError("Supabase URL must be an HTTPS project URL without credentials.")
        if not service_role_key or not re.fullmatch(r"[a-zA-Z0-9_-]{3,63}", bucket):
            raise StoredFileError("Configure the Supabase service key and a valid private bucket name.")
        self.base = project_url.rstrip("/") + "/storage/v1"
        self.key = service_role_key
        self.bucket = bucket
        self._open = opener
        self._bucket_is_private = False

    def _request(self, method: str, url: str, *, content: bytes | None = None, mime: str | None = None) -> bytes:
        headers = {"Authorization": f"Bearer {self.key}", "apikey": self.key}
        if mime:
            headers.update({"Content-Type": mime, "x-upsert": "false"})
        request = urllib.request.Request(url, data=content, headers=headers, method=method)
        try:
            with self._open(request, timeout=45) as response:
                return response.read(_MAX_BYTES + 1)
        except (OSError, http.client.HTTPException) as exc:  # includes URLError, TimeoutError, resets
            # Never echo upstream URLs or bodies; the status code / reason is enough to diagnose.
            detail = f"HTTP {exc.code}" if isinstance(exc, urllib.error.HTTPError) else type(exc).__name__
            raise StoredFileError(f"Private file storage is unavailable ({method} {detail}).") from exc

    def _object_url(self, key: str, *, authenticated: bool) -> str:
        if not _KEY_RE.fullmatch(key):
            raise StoredFileError("Invalid private storage key.")
        prefix = "object/authenticated" if authenticated else "object"
        return f"{self.base}/{prefix}/{quote(self.bucket)}/{quote(key, safe='/')}"

    def _ensure_private_bucket(self) -> None:
        if self._bucket_is_private:
            return
        try:
            metadata = json.loads(self._request("GET", f"{self.base}/bucket/{quote(self.bucket)}"))
        except (ValueError, TypeError) as exc:
            raise StoredFileError("Private bucket metadata could not be verified.") from exc
        if not isinstance(metadata, dict) or metadata.get("public") is not False:
            raise StoredFileError("Storage bucket must be PRIVATE. Nothing was uploaded or downloaded.")
        self._bucket_is_private = True

    def put(self, kind: str, content: bytes, suffix: str) -> str:
        if kind not in _KINDS or suffix not in _SUFFIXES:
            raise StoredFileError("Invalid file type for private storage.")
        key = f"{kind}/{uuid.uuid4().hex}{suffix}"
        self._ensure_private_bucket()
        self._request("POST", self._object_url(key, authenticated=False), content=content, mime=_SUFFIXES[suffix])
        return key

    def read(self, key: str) -> bytes:
        url = self._object_url(key, authenticated=True)
        self._ensure_private_bucket()
        content = self._request("GET", url)
        if len(content) > _MAX_BYTES:
            raise StoredFileError("Stored file exceeds the size limit.")
        return content


def _supabase() -> SupabaseFileStorage:
    if not settings.supabase_url or not settings.supabase_service_role_key:
        raise StoredFileError("Supabase storage is not configured (SUPABASE_URL / SUPABASE_SERVICE_ROLE_KEY).")
    return SupabaseFileStorage(settings.supabase_url, settings.supabase_service_role_key, settings.supabase_bucket)


def _db_session():
    from services.database import session_scope  # lazy: avoids an import cycle and an engine at import time

    return session_scope()


def _put_blob(kind: str, content: bytes) -> str:
    from models import StoredBlob

    try:
        with _db_session() as session:
            blob = StoredBlob(kind=kind, content=content)
            session.add(blob)
            session.flush()
            return DB_PREFIX + str(blob.id)
    except Exception as exc:
        raise StoredFileError(f"Database file storage is unavailable ({type(exc).__name__}).") from exc


def _read_blob(ref: str) -> bytes | None:
    from models import StoredBlob

    try:
        blob_id = uuid.UUID(ref[len(DB_PREFIX):])
    except ValueError as exc:
        raise StoredFileError("Invalid stored file reference.") from exc
    try:
        with _db_session() as session:
            blob = session.get(StoredBlob, blob_id)
            return bytes(blob.content) if blob else None
    except Exception as exc:
        raise StoredFileError(f"Database file storage is unavailable ({type(exc).__name__}).") from exc


def put_file(kind: str, content: bytes, suffix: str) -> str:
    """Store bytes and return the reference to keep in the database."""
    if settings.file_storage_backend == "supabase":
        return SUPABASE_PREFIX + _supabase().put(kind, content, suffix)
    if kind not in _KINDS or suffix not in _SUFFIXES:
        raise StoredFileError("Invalid file type for private storage.")
    if kind in _DB_KINDS:
        return _put_blob(kind, content)
    path = Path(settings.upload_dir) / kind / f"{uuid.uuid4().hex}{suffix}"
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_bytes(content)
    return str(path)


def read_file(ref: str | None) -> bytes | None:
    """Return stored bytes, or None when the reference is empty or a local file is gone."""
    if not ref:
        return None
    if ref.startswith(SUPABASE_PREFIX):
        return _supabase().read(ref[len(SUPABASE_PREFIX):])
    if ref.startswith(DB_PREFIX):
        return _read_blob(ref)
    path = Path(ref)
    return path.read_bytes() if path.is_file() else None
