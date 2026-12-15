"""Private file storage: local and Supabase backends behind one reference string."""

from __future__ import annotations

import io
import json
import re
import urllib.error
from dataclasses import replace

import pytest

from services import file_storage
from services.file_storage import StoredFileError, SupabaseFileStorage

URL = "https://proj.supabase.co"
KEY = "service-key-123"


class FakeSupabase:
    """In-memory stand-in for urllib.request.urlopen against Supabase Storage."""

    def __init__(self, *, public: bool = False, fail_status: int | None = None):
        self.public = public
        self.fail_status = fail_status
        self.objects: dict[str, bytes] = {}
        self.requests: list = []

    def __call__(self, request, timeout=None):
        self.requests.append(request)
        if self.fail_status:
            raise urllib.error.HTTPError(request.full_url, self.fail_status, "boom", {}, None)
        url = request.full_url
        if "/bucket/" in url:
            return _Response(json.dumps({"public": self.public}).encode())
        key = url.split("/jas-private/", 1)[1]
        if request.get_method() == "POST":
            self.objects[key] = request.data
            return _Response(b"{}")
        return _Response(self.objects[key])


class _Response:
    def __init__(self, body: bytes):
        self._body = io.BytesIO(body)

    def read(self, n=-1):
        return self._body.read(n)

    def __enter__(self):
        return self

    def __exit__(self, *exc):
        return False


def _client(opener) -> SupabaseFileStorage:
    return SupabaseFileStorage(URL, KEY, "jas-private", opener=opener)


def test_supabase_put_then_read_round_trip():
    fake = FakeSupabase()
    client = _client(fake)
    key = client.put("loa", b"%PDF-1", ".pdf")
    assert re.fullmatch(r"loa/[0-9a-f]{32}\.pdf", key)
    assert client.read(key) == b"%PDF-1"
    assert fake.requests and all(r.get_header("Authorization") == f"Bearer {KEY}" for r in fake.requests)


def test_supabase_refuses_public_bucket():
    fake = FakeSupabase(public=True)
    with pytest.raises(StoredFileError):
        _client(fake).put("proofs", b"x", ".png")
    assert fake.objects == {}


def test_supabase_rejects_bad_key():
    fake = FakeSupabase()
    with pytest.raises(StoredFileError):
        _client(fake).read("../x.pdf")
    assert fake.requests == []


def test_supabase_http_error_message_has_no_url():
    with pytest.raises(StoredFileError) as info:
        _client(FakeSupabase(fail_status=500)).put("loa", b"x", ".pdf")
    assert "HTTP 500" in str(info.value)
    assert "supabase.co" not in str(info.value)


def test_read_file_local_and_missing(tmp_path, monkeypatch):
    monkeypatch.setattr(
        file_storage, "settings", replace(file_storage.settings, file_storage_backend="local", upload_dir=tmp_path)
    )
    ref = file_storage.put_file("proofs", b"x", ".png")
    assert ref.startswith(str(tmp_path))
    assert file_storage.read_file(ref) == b"x"
    assert file_storage.read_file(str(tmp_path / "nope.pdf")) is None
    assert file_storage.read_file(None) is None


def test_read_file_routes_supabase_prefix(monkeypatch):
    fake = FakeSupabase()
    client = _client(fake)
    key = client.put("loa", b"PDF!", ".pdf")
    monkeypatch.setattr(file_storage, "_supabase", lambda: client)
    assert file_storage.read_file(f"supabase:{key}") == b"PDF!"


def test_put_file_supabase_returns_prefixed_ref(monkeypatch):
    fake = FakeSupabase()
    monkeypatch.setattr(file_storage, "_supabase", lambda: _client(fake))
    monkeypatch.setattr(
        file_storage, "settings", replace(file_storage.settings, file_storage_backend="supabase")
    )
    ref = file_storage.put_file("proofs", b"abc", ".jpg")
    assert re.fullmatch(r"supabase:proofs/[0-9a-f]{32}\.jpg", ref)


@pytest.mark.parametrize("exc", [ConnectionResetError("reset"), __import__("http.client").client.IncompleteRead(b"x")])
def test_midstream_network_failures_become_stored_file_error(exc):
    def opener(request, timeout=None):
        raise exc

    with pytest.raises(StoredFileError) as info:
        _client(opener).read("loa/" + "a" * 32 + ".pdf")
    assert "supabase.co" not in str(info.value)


def test_private_bucket_check_is_done_once_per_client():
    fake = FakeSupabase()
    client = _client(fake)
    key = client.put("loa", b"x", ".pdf")
    client.read(key)
    client.read(key)
    bucket_checks = [r for r in fake.requests if "/bucket/" in r.full_url]
    assert len(bucket_checks) == 1
