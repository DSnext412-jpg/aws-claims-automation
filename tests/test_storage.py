from __future__ import annotations

import pytest

from app.storage import LocalDocumentStore, StoreError, sha256_bytes


def test_roundtrip_and_listing(tmp_path):
    store = LocalDocumentStore(tmp_path / "store")
    store.put_bytes("claims/a.txt", b"hello", content_type="text/plain")
    store.put_bytes("policies/b.md", b"# policy", content_type="text/markdown")

    assert store.exists("claims/a.txt")
    assert store.get_bytes("claims/a.txt") == b"hello"
    keys = {item["key"] for item in store.list("claims/")}
    assert keys == {"claims/a.txt"}
    assert len(store.list("")) == 2

    store.delete("claims/a.txt")
    assert not store.exists("claims/a.txt")


def test_traversal_is_rejected(tmp_path):
    store = LocalDocumentStore(tmp_path / "store")
    with pytest.raises(StoreError):
        store.put_bytes("../escape.txt", b"nope")


def test_missing_object_raises(tmp_path):
    store = LocalDocumentStore(tmp_path / "store")
    with pytest.raises(StoreError):
        store.get_bytes("claims/missing.txt")


def test_hash_is_deterministic():
    assert sha256_bytes(b"abc") == sha256_bytes(b"abc")
    assert sha256_bytes(b"abc") != sha256_bytes(b"abd")
