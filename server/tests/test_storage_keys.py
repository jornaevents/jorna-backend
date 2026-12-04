"""Supabase's new secret keys aren't JWTs: they go in the apikey header only.
The legacy service_role key still goes as a bearer token too."""

from app.services.storage_service import StorageError, _storage_headers

import pytest

LEGACY = "eyJhbGciOiJIUzI1NiJ9.eyJyb2xlIjoic2VydmljZV9yb2xlIn0.c2lnbmF0dXJl"


def test_a_secret_key_goes_only_in_apikey(monkeypatch):
    monkeypatch.delenv("SUPABASE_SERVICE_KEY", raising=False)
    monkeypatch.setenv("SUPABASE_SECRET_KEY", "sb_secret_abc123")
    assert _storage_headers() == {"apikey": "sb_secret_abc123"}


def test_the_legacy_key_still_works_and_the_secret_key_wins(monkeypatch):
    monkeypatch.delenv("SUPABASE_SECRET_KEY", raising=False)
    monkeypatch.setenv("SUPABASE_SERVICE_KEY", LEGACY)
    assert _storage_headers() == {"apikey": LEGACY, "Authorization": f"Bearer {LEGACY}"}
    monkeypatch.setenv("SUPABASE_SECRET_KEY", "sb_secret_abc123")
    assert _storage_headers() == {"apikey": "sb_secret_abc123"}


def test_neither_key_is_a_clear_error(monkeypatch):
    monkeypatch.delenv("SUPABASE_SECRET_KEY", raising=False)
    monkeypatch.delenv("SUPABASE_SERVICE_KEY", raising=False)
    with pytest.raises(StorageError) as err:
        _storage_headers()
    assert "SUPABASE_SECRET_KEY" in err.value.detail
