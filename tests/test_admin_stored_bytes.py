"""Admin pages must not hit Supabase once per row on every rerun."""

from __future__ import annotations

import streamlit as st
from streamlit.testing.v1 import AppTest

import app as app_module
from services.file_storage import StoredFileError

REF_A = "supabase:loa/" + "a" * 32 + ".pdf"
REF_B = "supabase:loa/" + "b" * 32 + ".pdf"


def _script(refs: list[str]) -> None:
    import streamlit as st

    from app import stored_bytes

    st.write("|".join(str(stored_bytes(r)) for r in refs))


def _run(refs):
    return AppTest.from_function(_script, args=(refs,), default_timeout=20).run()


def test_successful_reads_are_cached_per_ref(monkeypatch):
    st.cache_data.clear()
    calls: list[str] = []
    monkeypatch.setattr(app_module, "read_file", lambda ref: calls.append(ref) or b"PDF")
    result = _run([REF_A, REF_A, REF_A])
    assert not result.exception and result.markdown[0].value == "b'PDF'|b'PDF'|b'PDF'"
    assert calls == [REF_A]


def test_storage_outage_fails_fast_for_remaining_rows(monkeypatch):
    st.cache_data.clear()
    calls: list[str] = []

    def down(ref):
        calls.append(ref)
        raise StoredFileError("Private file storage is unavailable (GET HTTP 503).")

    monkeypatch.setattr(app_module, "read_file", down)
    result = _run([REF_A, REF_B, REF_A, REF_B])
    assert not result.exception
    assert result.markdown[0].value == "None|None|None|None"
    assert len(calls) == 1
    assert len(result.warning) == 1


def test_legacy_local_ref_is_read_directly(monkeypatch, tmp_path):
    st.cache_data.clear()
    f = tmp_path / "old.pdf"
    f.write_bytes(b"legacy")
    assert _run([str(f), ""]).markdown[0].value == "b'legacy'|None"
