"""inspect_page (truth-loop stage 10, client side): one CDP call gives the kernel the page's boxes,
roles and computed colors per viewport width, and one screenshot.

A fake browser on a local port speaks the real wire protocol (HTTP /json/list, a websocket
upgrade, masked client frames, unmasked server frames), so the framing is tested end to end."""
import base64
import hashlib
import json
import socket
import struct
import threading

from webbee import browser
from webbee.tools import LocalToolExecutor


def _frame(text: str) -> bytes:
    data = text.encode()
    n = len(data)
    if n < 126:
        return bytes([0x81, n]) + data
    if n < 65536:
        return bytes([0x81, 126]) + struct.pack(">H", n) + data
    return bytes([0x81, 127]) + struct.pack(">Q", n) + data


def _read_frame(conn) -> str:
    def exact(k):
        buf = b""
        while len(buf) < k:
            chunk = conn.recv(k - len(buf))
            if not chunk:
                raise ConnectionError
            buf += chunk
        return buf
    b1, b2 = exact(2)
    n = b2 & 0x7F
    if n == 126:
        n = struct.unpack(">H", exact(2))[0]
    elif n == 127:
        n = struct.unpack(">Q", exact(8))[0]
    assert b2 & 0x80, "a client frame must be masked"
    mask = exact(4)
    data = bytes(b ^ mask[i % 4] for i, b in enumerate(exact(n)))
    if b1 & 0x0F == 0x8:
        raise ConnectionError
    return data.decode()


class FakeBrowser:
    """One tab; the page is 412px wide below 400px (a broken mobile layout)."""

    def __init__(self, *, scroll_height: int = 900, elements_total: int | None = None,
                 inner_scroller: dict | None = None, sections: list[dict] | None = None,
                 focus_box: dict | None = None, focus_error: str = ""):
        self.sock = socket.socket()
        self.sock.bind(("127.0.0.1", 0))
        self.sock.listen(4)
        self.port = self.sock.getsockname()[1]
        self.width = 1440
        self.scroll_height = scroll_height
        self.elements_total = elements_total
        self.inner_scroller = inner_scroller
        self.sections = sections
        self.focus_box = focus_box
        self.focus_error = focus_error
        self.calls = []
        self.shot_params = []
        self.scroll_evals = []
        self.collect_cfgs = []
        threading.Thread(target=self._serve, daemon=True).start()

    def _serve(self):
        while True:
            try:
                conn, _ = self.sock.accept()
            except OSError:
                return
            threading.Thread(target=self._handle, args=(conn,), daemon=True).start()

    def _handle(self, conn):
        req = b""
        while b"\r\n\r\n" not in req:
            req += conn.recv(4096)
        line = req.split(b"\r\n", 1)[0].decode()
        if "Upgrade: websocket" in req.decode():
            key = [h.split(":", 1)[1].strip() for h in req.decode().split("\r\n") if h.startswith("Sec-WebSocket-Key")][0]
            acc = base64.b64encode(hashlib.sha1((key + "258EAFA5-E914-47DA-95CA-C5AB0DC85B11").encode()).digest()).decode()
            conn.sendall(f"HTTP/1.1 101 Switching Protocols\r\nUpgrade: websocket\r\nConnection: Upgrade\r\n"
                         f"Sec-WebSocket-Accept: {acc}\r\n\r\n".encode())
            try:
                while True:
                    msg = json.loads(_read_frame(conn))
                    self.calls.append(msg["method"])
                    conn.sendall(_frame(json.dumps({"id": msg["id"], "result": self._answer(msg)})))
            except (ConnectionError, OSError):
                conn.close()
            return
        body = json.dumps([{"id": "T1", "type": "page", "url": "http://localhost:3000/", "title": "Home",
                            "webSocketDebuggerUrl": f"ws://127.0.0.1:{self.port}/devtools/page/T1"}])
        if "/json/new" in line:
            body = json.dumps({"id": "T2", "type": "page", "url": "about:blank",
                               "webSocketDebuggerUrl": f"ws://127.0.0.1:{self.port}/devtools/page/T2"})
        conn.sendall(f"HTTP/1.1 200 OK\r\nContent-Length: {len(body)}\r\n\r\n{body}".encode())
        conn.close()

    def _answer(self, msg):
        m, p = msg["method"], msg.get("params") or {}
        if m == "Emulation.setDeviceMetricsOverride":
            self.width = p["width"]
        if m == "Page.getLayoutMetrics":
            return {"cssContentSize": {"width": self.width, "height": self.scroll_height}}
        if m == "Runtime.evaluate":
            expr = p["expression"]
            if expr == "document.readyState":
                return {"result": {"value": "complete"}}
            if "data-webbee-scroller" in expr and "scrollTop" in expr:
                self.scroll_evals.append(expr)
                import re as _re
                m_top = _re.search(r"scrollTop\s*=\s*(\d+)", expr)
                val = int(m_top.group(1)) if m_top else 0
                return {"result": {"value": val}}
            cfg = {}
            marker = "})("
            idx = expr.rfind(marker)
            if idx != -1:
                raw_cfg = expr[idx + len(marker):].strip()
                if raw_cfg.endswith(")"):
                    raw_cfg = raw_cfg[:-1]
                try:
                    cfg = json.loads(raw_cfg)
                except Exception:
                    cfg = {}
                self.collect_cfgs.append(cfg)
            focused = bool(cfg.get("selector") or cfg.get("region"))
            if focused and self.focus_error:
                return {"result": {"value": json.dumps({"focus_error": self.focus_error})}}
            page = {"width": self.width, "height": 900,
                    "scroll_width": 412 if self.width < 400 else self.width,
                    "scroll_height": self.scroll_height,
                    "title": "Home", "url": "http://localhost:3000/",
                    "elements_total": self.elements_total if self.elements_total is not None else 1,
                    "inner_scroller": self.inner_scroller,
                    "elements": [{"id": "cta", "tag": "button", "role": "button", "text": "Start", "x": 10, "y": 10,
                                  "w": 120, "h": 48, "z_index": 0, "color": "rgb(255, 255, 255)",
                                  "background": "rgb(0, 0, 0)", "font_size": 16, "font_weight": 600,
                                  "has_handlers": True}]}
            if cfg.get("collectSections") and self.sections is not None:
                page["sections"] = self.sections
            if focused and self.focus_box is not None:
                page["focus"] = self.focus_box
            return {"result": {"value": json.dumps(page)}}
        if m == "Page.captureScreenshot":
            self.shot_params.append(dict(p))
            return {"data": base64.b64encode(b"\xff\xd8jpeg" * 100).decode()}
        return {}


def test_inspect_page_returns_boxes_per_width_and_a_screenshot():
    fb = FakeBrowser()
    out = browser.inspect_page(tab="Home", port=fb.port)
    assert out["ok"] is True, out
    assert [v["width"] for v in out["viewports"]] == [375, 768, 1440]
    assert out["viewports"][0]["scroll_width"] == 412 and out["viewports"][2]["scroll_width"] == 1440
    assert out["viewports"][1]["elements"][0]["background"] == "rgb(0, 0, 0)"
    # Every width now receives a full-page captureBeyondViewport screenshot in images[]
    assert len(out["images"]) == 3
    assert [im["label"] for im in out["images"]] == [
        "375px, вся страница",
        "768px, вся страница",
        "1440px, вся страница",
    ]
    assert all(im["mime_type"] == "image/jpeg" and im["data"] for im in out["images"])
    assert all(sp.get("captureBeyondViewport") is True and "clip" in sp for sp in fb.shot_params)
    assert out["png_base64"].startswith("data:image/jpeg;base64,")
    assert "375px: 1 boxes, page 412px wide" in out["content"]
    assert fb.calls[-1] == "Emulation.clearDeviceMetricsOverride"


def test_inspect_page_slices_tall_page_and_reports_truncated_elements():
    fb = FakeBrowser(scroll_height=5400, elements_total=1234)
    out = browser.inspect_page(tab="Home", widths=[1440], port=fb.port)
    assert out["ok"] is True, out
    assert 2 <= len(out["images"]) <= browser.MAX_IMAGES
    assert out["images"][0]["label"].startswith("1440px, верх")
    assert out["images"][-1]["label"].startswith("1440px, низ")
    ys = [sp["clip"]["y"] for sp in fb.shot_params]
    assert ys[0] == 0.0 and ys[-1] > ys[0]
    assert out["viewports"][0]["elements_total"] == 1234
    assert "of 1234" in out["content"]


def test_inspect_page_three_widths_tall_page_fits_max_images():
    fb = FakeBrowser(scroll_height=4800)
    out = browser.inspect_page(tab="Home", port=fb.port)
    assert out["ok"] is True, out
    assert len(out["images"]) == browser.MAX_IMAGES
    labels = [im["label"] for im in out["images"]]
    assert any(lb.startswith("375px,") for lb in labels)
    assert any(lb.startswith("768px,") for lb in labels)
    assert sum(1 for lb in labels if lb.startswith("1440px,")) == 2


def test_inspect_page_inner_scroller_captures_multiple_positions_and_resets():
    fb = FakeBrowser(scroll_height=900, inner_scroller={"tag": "div", "id": "app", "scroll_height": 3600, "client_height": 900})
    out = browser.inspect_page(tab="Home", widths=[1440], port=fb.port)
    assert out["ok"] is True, out
    assert len(out["images"]) >= 2
    assert out["images"][0]["label"].startswith("1440px, верх")
    assert out["images"][-1]["label"].startswith("1440px, низ")
    # Last scroll eval resets scrollTop back to 0
    assert fb.scroll_evals and "scrollTop = 0" in fb.scroll_evals[-1]


def test_a_url_not_open_is_opened_and_widths_are_the_callers():
    fb = FakeBrowser()
    out = browser.inspect_page(url="http://localhost:3000/settings", widths=[390], screenshot=False, port=fb.port)
    assert out["ok"] is True and [v["width"] for v in out["viewports"]] == [390]
    assert "Page.navigate" in fb.calls and out["png_base64"] == ""


def test_no_browser_says_how_to_start_one():
    s = socket.socket()
    s.bind(("127.0.0.1", 0))
    port = s.getsockname()[1]
    s.close()
    out = browser.inspect_page(port=port)
    assert out["ok"] is False and f"--remote-debugging-port={port}" in out["content"]


def test_the_tool_verb_dispatches_to_the_browser(tmp_path, monkeypatch):
    fb = FakeBrowser()
    monkeypatch.setenv("WEBBEE_CDP_PORT", str(fb.port))
    out = LocalToolExecutor(str(tmp_path))._t_inspect_page({"tab": "T1", "widths": [1024], "screenshot": False})
    assert out["ok"] is True and out["viewports"][0]["width"] == 1024


def test_inspect_page_overview_includes_section_map():
    sections = [
        {"tag": "header", "id": "", "heading": "", "y": 0, "height": 64},
        {"tag": "section", "id": "hero", "heading": "AI Managed Hosting", "y": 64, "height": 620},
        {"tag": "section", "id": "plans-and-pricing", "heading": "Plans & Pricing", "y": 8946, "height": 1569},
        {"tag": "footer", "id": "", "heading": "WebHostMost", "y": 14100, "height": 980},
    ]
    fb = FakeBrowser(scroll_height=15080, sections=sections)
    out = browser.inspect_page(tab="Home", port=fb.port)
    assert out["ok"] is True, out
    assert out["sections"] == sections
    assert "Sections (1440px, total 15080px):" in out["content"]
    assert 'y=8946..10515 (1569px) section#plans-and-pricing "Plans & Pricing"' in out["content"]
    assert all(cfg.get("collectSections") is True for cfg in fb.collect_cfgs)


def test_inspect_page_focused_region_defaults_to_1440_and_clips_band():
    fb = FakeBrowser(scroll_height=15080)
    out = browser.inspect_page(
        url="http://localhost:3000/",
        region={"y": 8946, "height": 1569},
        port=fb.port,
    )
    assert out["ok"] is True, out
    assert [v["width"] for v in out["viewports"]] == [1440]
    assert "Page.reload" not in fb.calls
    assert fb.collect_cfgs[-1]["region"] == {"y": 8946, "height": 1569}
    assert fb.collect_cfgs[-1]["collectSections"] is False
    assert "sections" not in out
    assert "[region y=8946..10515 (1569px)]" in out["content"]
    assert len(out["images"]) == 1
    assert fb.shot_params[0]["clip"]["y"] == 8946.0
    assert fb.shot_params[0]["clip"]["height"] == 1569.0
    assert "область" in out["images"][0]["label"]


def test_inspect_page_focused_selector_with_custom_width_and_inner_scroller():
    fb = FakeBrowser(
        scroll_height=900,
        inner_scroller={"tag": "div", "id": "app", "scroll_height": 15080, "client_height": 900},
        focus_box={"y": 8946, "height": 1569},
    )
    out = browser.inspect_page(
        tab="Home",
        width=1024,
        selector="#plans-and-pricing",
        port=fb.port,
    )
    assert out["ok"] is True, out
    assert [v["width"] for v in out["viewports"]] == [1024]
    assert fb.collect_cfgs[-1]["selector"] == "#plans-and-pricing"
    assert fb.collect_cfgs[-1]["region"] is None
    assert "[selector #plans-and-pricing y=8946..10515 (1569px)]" in out["content"]
    assert len(out["images"]) == 2
    assert all("selector #plans-and-pricing" in im["label"] for im in out["images"])
    assert any("scrollTop = 8946" in ev for ev in fb.scroll_evals)
    assert "scrollTop = 0" in fb.scroll_evals[-1]


def test_inspect_page_focused_selector_not_found_returns_error_and_clears_emulation():
    fb = FakeBrowser(focus_error='selector "#nope" matched no visible element')
    out = browser.inspect_page(tab="Home", selector="#nope", port=fb.port)
    assert out["ok"] is False
    assert "#nope" in out["content"]
    assert fb.calls[-1] == "Emulation.clearDeviceMetricsOverride"


def test_inspect_page_rejects_invalid_region_and_forwards_focus_via_tool_verb(tmp_path, monkeypatch):
    bad = browser.inspect_page(tab="Home", region={"y": -5, "height": 0})
    assert bad["ok"] is False and "region" in bad["content"]

    fb = FakeBrowser(scroll_height=12000, focus_box={"y": 4000, "height": 800})
    monkeypatch.setenv("WEBBEE_CDP_PORT", str(fb.port))
    ex = LocalToolExecutor(str(tmp_path))
    bad_w = ex._t_inspect_page({"tab": "T1", "width": "wide"})
    assert bad_w["ok"] is False and "invalid width" in bad_w["content"]

    ok = ex._t_inspect_page({
        "tab": "T1",
        "width": 1280,
        "region": {"y": 4000, "height": 800},
        "screenshot": False,
    })
    assert ok["ok"] is True
    assert [v["width"] for v in ok["viewports"]] == [1280]
    assert fb.collect_cfgs[-1]["region"] == {"y": 4000, "height": 800}
