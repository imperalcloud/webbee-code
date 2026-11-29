import base64
import os
import pytest
from unittest.mock import MagicMock, AsyncMock

from webbee.tools import LocalToolExecutor


def test_view_image_missing_file(tmp_path):
    ex = LocalToolExecutor(str(tmp_path))
    res = ex.run("view_image", {"path": "nonexistent.png"})
    assert not res["ok"]
    assert "not found" in res["content"]


def test_view_image_native_vision(tmp_path):
    ex = LocalToolExecutor(str(tmp_path))
    img_file = tmp_path / "sample.png"
    # Write a tiny PNG 1x1
    png_bytes = (
        b"\x89PNG\r\n\x1a\n\x00\x00\x00\rIHDR\x00\x00\x00\x01\x00\x00\x00\x01\x08\x06"
        b"\x00\x00\x00\x1f\x15c4\x00\x00\x00\rIDATx\x9cc`\x00\x00\x00\x02\x00\x01H\xaf"
        b"\xa4q\x00\x00\x00\x00IEND\xaeB`\x82"
    )
    img_file.write_bytes(png_bytes)

    res = ex.run("view_image", {"path": "sample.png"})
    assert res["ok"]
    assert res.get("native_vision") is True
    assert res.get("mime_type") == "image/png"
    assert res.get("size") == len(png_bytes)
    assert res.get("image_data") == base64.b64encode(png_bytes).decode("ascii")
    assert "Native Vision Image Payload" not in res["content"]
    assert "sample.png" in res["content"]


def test_view_image_unshrinkable_oversize_states_plainly(tmp_path):
    from webbee import tools as T

    ex = LocalToolExecutor(str(tmp_path))
    bad_big = tmp_path / "corrupt_big.png"
    bad_big.write_bytes(b"not a real raster image" * (T.IMAGE_MAX_BYTES // 10))

    res = ex.run("view_image", {"path": "corrupt_big.png"})
    assert res["ok"] is True
    assert res.get("native_vision") is False
    assert "image_data" not in res
    assert "Native Vision Image Payload" not in res["content"]
    assert "could not be shrunk" in res["content"]
    assert "not attached" in res["content"]


def test_view_image_native_vision_skips_read_native(tmp_path, monkeypatch):
    import webbee.native_read as nr

    called = []

    def _boom(*args, **kwargs):
        called.append((args, kwargs))
        return {"ok": True, "content": "should not be fetched"}

    monkeypatch.setattr(nr, "read_native", _boom)

    ex = LocalToolExecutor(str(tmp_path), client_factory=lambda: MagicMock())
    img_file = tmp_path / "sample.png"
    png_bytes = (
        b"\x89PNG\r\n\x1a\n\x00\x00\x00\rIHDR\x00\x00\x00\x01\x00\x00\x00\x01\x08\x06"
        b"\x00\x00\x00\x1f\x15c4\x00\x00\x00\rIDATx\x9cc`\x00\x00\x00\x02\x00\x01H\xaf"
        b"\xa4q\x00\x00\x00\x00IEND\xaeB`\x82"
    )
    img_file.write_bytes(png_bytes)

    res = ex.run("view_image", {"path": "sample.png"})
    assert res["ok"] is True
    assert res.get("native_vision") is True
    assert res.get("image_data") == base64.b64encode(png_bytes).decode("ascii")
    assert called == []
    assert "OCR / Text Context" not in res["content"]


def test_view_image_unshrinkable_falls_back_to_read_native(tmp_path, monkeypatch):
    from webbee import tools as T
    import webbee.native_read as nr

    called = []

    def _fake_read_native(client_factory, p, rel):
        called.append(rel)
        return {"ok": True, "content": "extracted fallback text"}

    monkeypatch.setattr(nr, "read_native", _fake_read_native)

    ex = LocalToolExecutor(str(tmp_path), client_factory=lambda: MagicMock())
    bad_big = tmp_path / "corrupt_big.png"
    bad_big.write_bytes(b"not a real raster image" * (T.IMAGE_MAX_BYTES // 10))

    res = ex.run("view_image", {"path": "corrupt_big.png"})
    assert res["ok"] is True
    assert res.get("native_vision") is False
    assert "image_data" not in res
    assert called == ["corrupt_big.png"]
    assert "OCR / Text Context:\nextracted fallback text" in res["content"]


def test_web_search_missing_query(tmp_path):
    ex = LocalToolExecutor(str(tmp_path))
    res = ex.run("web_search", {"query": ""})
    assert not res["ok"]
    assert "argument is missing" in res["content"]


def test_web_search_no_client_factory(tmp_path):
    ex = LocalToolExecutor(str(tmp_path), client_factory=None)
    res = ex.run("web_search", {"query": "python 3.14"})
    assert not res["ok"]
    assert "needs cloud reach" in res["content"]


def test_web_search_success_formatting(tmp_path):
    mock_client = MagicMock()
    mock_client.run_tool = AsyncMock(return_value={
        "ok": True,
        "data": {
            "items": [
                {
                    "title": "Imperal Cloud",
                    "url": "https://imperal.io",
                    "snippet": "First ICNLI AI Cloud OS"
                }
            ]
        }
    })
    ex = LocalToolExecutor(str(tmp_path), client_factory=lambda: mock_client)
    res = ex.run("web_search", {"query": "imperal cloud"})
    assert res["ok"]
    assert "Imperal Cloud" in res["content"]
    assert "https://imperal.io" in res["content"]
    assert "First ICNLI AI Cloud OS" in res["content"]


def test_read_url_no_client_factory(tmp_path):
    ex = LocalToolExecutor(str(tmp_path), client_factory=None)
    res = ex.run("read_url", {"url": "https://example.com"})
    assert not res["ok"]
    assert "needs cloud reach" in res["content"]


def test_read_url_success(tmp_path):
    mock_client = MagicMock()
    mock_client.run_tool = AsyncMock(return_value={
        "ok": True,
        "data": {
            "content": "# Example Domain\nThis domain is for use in illustrative examples.",
            "title": "Example Domain"
        }
    })
    ex = LocalToolExecutor(str(tmp_path), client_factory=lambda: mock_client)
    res = ex.run("read_url", {"url": "https://example.com"})
    assert res["ok"]
    assert "Example Domain" in res["content"]
