"""inspect_page: look at a web page in the local browser over the Chrome DevTools Protocol.

One call returns what the kernel needs to MEASURE a screen (truth-loop stage 10): per viewport
width, the visible element boxes with their roles, text, z-index and computed colors (the painted
background behind each, not a guess), the page's scroll width, and one screenshot. The agent no
longer writes its own websocket scripts against port 9222 (live: 56 of 205 shell calls of one
UI task were such scripts).

Stdlib only: a minimal RFC 6455 client (text frames, client masking, ping/pong) -- no new
dependency for a verb most sessions never call.
"""
from __future__ import annotations

import base64
import json
import os
import socket
import struct
import time
import urllib.parse
import urllib.request

DEFAULT_PORT = 9222
DEFAULT_WIDTHS = (375, 768, 1440)
VIEW_HEIGHT = 900
MAX_ELEMENTS = 400
MAX_IMAGES = 4                    # kernel carries up to 4 images per tool result
SCREENSHOT_MAX_BYTES = 250 * 1024  # target per-image raw size (~333 KB base64)
FULL_PAGE_MAX_HEIGHT = 3200       # pages taller than this are sliced into labeled strips
SLICE_HEIGHT = 2400               # readable strip height when slicing very long pages
_PAYLOAD_BUDGET_BYTES = 880 * 1024  # headroom under session._RESULT_MAX_BYTES (960 KB)
_TIMEOUT = 20.0

# the page side: visible boxes worth measuring, in page coordinates, with the painted background
_COLLECT_JS = r"""
(() => {
  const MAX = %d;
  const vw = window.innerWidth, vh = window.innerHeight;
  const sx = window.scrollX, sy = window.scrollY;
  const IMPLICIT = {A: 'link', BUTTON: 'button', INPUT: 'input', SELECT: 'select', TEXTAREA: 'textbox',
                    H1: 'h1', H2: 'h2', H3: 'h3', IMG: 'img', NAV: 'navigation', HEADER: 'banner',
                    FOOTER: 'contentinfo', MAIN: 'main', LABEL: 'label', P: 'text', LI: 'listitem'};
  const painted = (el) => {
    for (let e = el; e && e.nodeType === 1; e = e.parentElement) {
      const c = getComputedStyle(e).backgroundColor;
      if (c && c !== 'transparent' && !/rgba\([^)]*,\s*0\)$/.test(c)) return c;
    }
    return 'rgb(255, 255, 255)';
  };
  const ownText = (el) => Array.from(el.childNodes).filter(n => n.nodeType === 3)
                              .map(n => n.textContent).join(' ').replace(/\s+/g, ' ').trim();
  const out = [];
  let matched = 0;
  const all = document.body ? document.body.querySelectorAll('*') : [];
  for (const el of all) {
    const r = el.getBoundingClientRect();
    if (r.width < 1 || r.height < 1) continue;
    const cs = getComputedStyle(el);
    if (cs.visibility === 'hidden' || cs.display === 'none' || parseFloat(cs.opacity) === 0) continue;
    const role = (el.getAttribute('role') || IMPLICIT[el.tagName] || '').toLowerCase();
    const text = ownText(el);
    const handlers = !!(el.onclick || el.getAttribute('onclick') || cs.cursor === 'pointer');
    if (!role && !text && !handlers) continue;
    matched++;
    if (out.length < MAX) {
      out.push({
        id: el.id || (el.getAttribute('data-testid') || '') || (el.tagName.toLowerCase() + '_' + out.length),
        tag: el.tagName.toLowerCase(), role: role, text: (text || el.getAttribute('aria-label') || el.alt || '').slice(0, 100),
        x: Math.round(r.left + sx), y: Math.round(r.top + sy), w: Math.round(r.width), h: Math.round(r.height),
        z_index: parseInt(cs.zIndex) || 0, color: cs.color, background: painted(el),
        font_size: parseFloat(cs.fontSize) || 0, font_weight: parseInt(cs.fontWeight) || 400,
        has_handlers: handlers,
      });
    }
  }
  const de = document.documentElement, b = document.body;
  const doc_sh = Math.max(de ? de.scrollHeight : 0, b ? b.scrollHeight : 0, vh);
  let inner_scroller = null;
  for (const prev of document.querySelectorAll('[data-webbee-scroller]')) {
    prev.removeAttribute('data-webbee-scroller');
  }
  if (doc_sh <= vh + 100) {
    let bestEl = null, bestSh = 0;
    for (const el of all) {
      const cs = getComputedStyle(el);
      if ((cs.overflowY === 'auto' || cs.overflowY === 'scroll') &&
          el.scrollHeight > el.clientHeight + 200 &&
          el.clientHeight >= vh * 0.5 && el.clientWidth >= vw * 0.5) {
        if (el.scrollHeight > bestSh) {
          bestSh = el.scrollHeight;
          bestEl = el;
        }
      }
    }
    if (bestEl) {
      bestEl.setAttribute('data-webbee-scroller', '1');
      inner_scroller = {
        scroll_height: Math.round(bestEl.scrollHeight),
        client_height: Math.round(bestEl.clientHeight),
        id: bestEl.id || '',
      };
    }
  }
  return JSON.stringify({width: vw, height: vh, scroll_width: document.documentElement.scrollWidth,
                         scroll_height: Math.round(doc_sh), elements_total: matched,
                         inner_scroller: inner_scroller,
                         title: document.title, url: location.href, elements: out});
})()
""" % MAX_ELEMENTS


class CDPError(Exception):
    pass


class _WebSocket:
    """A minimal websocket client: enough for CDP (text frames in, text frames out)."""

    def __init__(self, url: str, timeout: float = _TIMEOUT):
        u = urllib.parse.urlparse(url)
        self.sock = socket.create_connection((u.hostname, u.port or 80), timeout=timeout)
        key = base64.b64encode(os.urandom(16)).decode()
        path = u.path + (f"?{u.query}" if u.query else "")
        self.sock.sendall((f"GET {path} HTTP/1.1\r\nHost: {u.hostname}:{u.port}\r\nUpgrade: websocket\r\n"
                           f"Connection: Upgrade\r\nSec-WebSocket-Key: {key}\r\nSec-WebSocket-Version: 13\r\n\r\n")
                          .encode())
        head = b""
        while b"\r\n\r\n" not in head:
            chunk = self.sock.recv(4096)
            if not chunk:
                raise CDPError("the browser closed the connection during the handshake")
            head += chunk
        status = head.split(b"\r\n", 1)[0].decode(errors="replace")
        if " 101 " not in status:
            raise CDPError(f"websocket handshake refused: {status}")
        self.buf = head.split(b"\r\n\r\n", 1)[1]

    def _recv_exact(self, n: int) -> bytes:
        while len(self.buf) < n:
            chunk = self.sock.recv(max(65536, n - len(self.buf)))
            if not chunk:
                raise CDPError("the browser closed the connection")
            self.buf += chunk
        out, self.buf = self.buf[:n], self.buf[n:]
        return out

    def send(self, text: str) -> None:
        data = text.encode()
        head = bytearray([0x81])
        n = len(data)
        if n < 126:
            head.append(0x80 | n)
        elif n < 65536:
            head += bytes([0x80 | 126]) + struct.pack(">H", n)
        else:
            head += bytes([0x80 | 127]) + struct.pack(">Q", n)
        mask = os.urandom(4)
        self.sock.sendall(bytes(head) + mask + bytes(b ^ mask[i % 4] for i, b in enumerate(data)))

    def _send_control(self, opcode: int, payload: bytes = b"") -> None:
        mask = os.urandom(4)
        self.sock.sendall(bytes([0x80 | opcode, 0x80 | len(payload)]) + mask
                          + bytes(b ^ mask[i % 4] for i, b in enumerate(payload)))

    def recv(self) -> str:
        parts = []
        while True:
            b1, b2 = self._recv_exact(2)
            opcode, n = b1 & 0x0F, b2 & 0x7F
            if n == 126:
                n = struct.unpack(">H", self._recv_exact(2))[0]
            elif n == 127:
                n = struct.unpack(">Q", self._recv_exact(8))[0]
            mask = self._recv_exact(4) if b2 & 0x80 else b""
            data = self._recv_exact(n)
            if mask:
                data = bytes(b ^ mask[i % 4] for i, b in enumerate(data))
            if opcode == 0x9:
                self._send_control(0xA, data)
                continue
            if opcode == 0x8:
                raise CDPError("the browser closed the page connection")
            if opcode in (0x1, 0x2, 0x0):
                parts.append(data)
                if b1 & 0x80:
                    return b"".join(parts).decode(errors="replace")

    def close(self) -> None:
        try:
            self._send_control(0x8)
            self.sock.close()
        except OSError:
            pass


class _Page:
    def __init__(self, ws_url: str):
        self.ws = _WebSocket(ws_url)
        self.n = 0

    def call(self, method: str, params: dict | None = None, timeout: float = _TIMEOUT) -> dict:
        self.n += 1
        mid = self.n
        self.ws.send(json.dumps({"id": mid, "method": method, "params": params or {}}))
        end = time.monotonic() + timeout
        while time.monotonic() < end:
            msg = json.loads(self.ws.recv())
            if msg.get("id") == mid:
                if "error" in msg:
                    raise CDPError(f"{method}: {msg['error'].get('message')}")
                return msg.get("result") or {}
        raise CDPError(f"{method}: no answer in {timeout:.0f}s")

    def evaluate(self, expr: str):
        res = self.call("Runtime.evaluate", {"expression": expr, "returnByValue": True, "awaitPromise": True})
        if res.get("exceptionDetails"):
            raise CDPError(f"page script failed: {res['exceptionDetails'].get('text')}")
        return (res.get("result") or {}).get("value")

    def wait_loaded(self, timeout: float = 15.0) -> None:
        end = time.monotonic() + timeout
        while time.monotonic() < end:
            if self.evaluate("document.readyState") == "complete":
                return
            time.sleep(0.25)


def _http_json(port: int, path: str, method: str = "GET"):
    req = urllib.request.Request(f"http://127.0.0.1:{port}{path}", method=method)
    with urllib.request.urlopen(req, timeout=5) as r:
        return json.loads(r.read().decode() or "null")


def _pick_tab(port: int, url: str, tab: str) -> dict:
    tabs = [t for t in _http_json(port, "/json/list") or [] if t.get("type") == "page"]
    if tab:
        for t in tabs:
            if tab in (t.get("id"), ) or tab in str(t.get("url") or "") or tab in str(t.get("title") or ""):
                return t
        raise CDPError(f"no open tab matches {tab!r} (open: {', '.join(str(t.get('url'))[:60] for t in tabs[:8])})")
    if url:
        for t in tabs:
            if str(t.get("url") or "").rstrip("/") == url.rstrip("/"):
                return t
        quoted = urllib.parse.quote(url, safe=":/?&=#%")
        try:
            return _http_json(port, f"/json/new?{quoted}", method="PUT")
        except Exception:
            return _http_json(port, f"/json/new?{quoted}")
    if not tabs:
        raise CDPError("the browser has no open page; pass url")
    return tabs[0]


def _fit_screenshot_bytes(raw: bytes, max_bytes: int) -> bytes:
    """Re-encode/downscale a JPEG screenshot under ``max_bytes`` via the single-door decoder."""
    if len(raw) <= max_bytes:
        return raw
    try:
        from webbee.tools import shrink_image
        shrunk = shrink_image(raw, max_bytes)
        if shrunk is not None:
            return shrunk[0]
    except Exception:
        pass
    return raw


def _plan_strips(total_height: int, strip_height: int, slots: int) -> list[tuple[int, int]]:
    """Plan up to ``slots`` vertical ``(y, h)`` strips covering a tall page without squashing it.

    When ``total_height <= slots * strip_height`` the page is tiled contiguously from top to
    bottom; otherwise ``slots`` strips are placed evenly from top (``y=0``) to bottom
    (``y=total_height - strip_height``) so the top and footer are always visible at full clarity.
    """
    total_h = max(1, int(total_height))
    sh = max(1, min(int(strip_height), total_h))
    n = max(1, int(slots))
    if n == 1 or total_h <= sh:
        return [(0, sh)]
    if total_h <= n * sh:
        strips: list[tuple[int, int]] = []
        y = 0
        while y < total_h and len(strips) < n:
            if y + sh >= total_h:
                strips.append((max(0, total_h - sh), min(sh, total_h)))
                break
            strips.append((y, sh))
            y += sh
        return strips
    max_y = max(0, total_h - sh)
    offsets = [round(max_y * i / (n - 1)) for i in range(n)]
    return [(off, sh) for off in offsets]


def _strip_label(width: int, y: int, h: int, total_h: int, idx: int, count: int) -> str:
    """Human-readable label for a screenshot slice."""
    if count == 1 and y == 0 and h >= total_h:
        return f"{width}px, вся страница"
    end_y = min(total_h, y + h)
    if y == 0:
        return f"{width}px, верх (0-{end_y}px из {total_h}px)"
    if end_y >= total_h:
        return f"{width}px, низ ({y}-{total_h}px из {total_h}px)"
    return f"{width}px, часть {idx + 1}/{count} ({y}-{end_y}px из {total_h}px)"


def _capture_clip(page: _Page, width: int, y: int, h: int, *, beyond_viewport: bool) -> bytes:
    """Capture a JPEG screenshot from CDP (whole page, vertical clip, or current viewport)."""
    params: dict = {"format": "jpeg", "quality": 75}
    if beyond_viewport:
        params["captureBeyondViewport"] = True
        params["clip"] = {"x": 0, "y": float(y), "width": float(width), "height": float(h), "scale": 1}
    try:
        shot = page.call("Page.captureScreenshot", params)
    except CDPError:
        if not beyond_viewport:
            raise
        shot = page.call("Page.captureScreenshot", {"format": "jpeg", "quality": 70})
    b64 = str(shot.get("data") or "")
    return base64.b64decode(b64) if b64 else b""


def _capture_width_screenshots(
    page: _Page,
    width: int,
    doc_height: int,
    inner_scroller: dict | None,
    *,
    slots: int,
    max_bytes_per_image: int,
) -> list[dict]:
    """Capture full-page or sliced screenshots for one viewport width."""
    out: list[dict] = []
    use_inner = (
        isinstance(inner_scroller, dict)
        and int(inner_scroller.get("scroll_height") or 0) > int(inner_scroller.get("client_height") or 0) + 200
        and doc_height <= VIEW_HEIGHT + 100
    )
    if use_inner:
        total_h = int(inner_scroller["scroll_height"])
        client_h = max(VIEW_HEIGHT, int(inner_scroller.get("client_height") or VIEW_HEIGHT))
        strips = _plan_strips(total_h, client_h, slots)
        try:
            for idx, (y, h) in enumerate(strips):
                target_y = int(y)
                if target_y > 0:
                    # Set scrollTop with instant behavior and verify it holds:
                    # SPAs (e.g. GSAP/Next.js) often run a debounced resize handler
                    # that snaps scrollTop back to 0 ~200-350ms after viewport resize.
                    for _attempt in range(3):
                        page.evaluate(
                            f"(() => {{ const el = document.querySelector('[data-webbee-scroller=\"1\"]');"
                            f" if (!el) return -1;"
                            f" if (!el.dataset.webbeeOrigScrollBehavior) el.dataset.webbeeOrigScrollBehavior = el.style.scrollBehavior || '';"
                            f" el.style.scrollBehavior = 'auto';"
                            f" el.scrollTop = {target_y};"
                            f" return Math.round(el.scrollTop); }})()"
                        )
                        time.sleep(0.35 if _attempt == 0 else 0.25)
                        cur = page.evaluate(
                            "(() => { const el = document.querySelector('[data-webbee-scroller=\"1\"]');"
                            " return el ? Math.round(el.scrollTop) : -1; })()"
                        )
                        try:
                            cur_i = int(cur)
                        except (TypeError, ValueError):
                            break
                        if cur_i < 0 or cur_i >= max(0, target_y - 100):
                            break
                else:
                    page.evaluate(
                        "(() => { const el = document.querySelector('[data-webbee-scroller=\"1\"]');"
                        " if (el) el.scrollTop = 0; })()"
                    )
                    time.sleep(0.15)
                raw = _capture_clip(page, width, 0, VIEW_HEIGHT, beyond_viewport=False)
                if not raw:
                    continue
                raw = _fit_screenshot_bytes(raw, max_bytes_per_image)
                out.append({
                    "data": base64.b64encode(raw).decode("ascii"),
                    "mime_type": "image/jpeg",
                    "label": _strip_label(width, y, h, total_h, idx, len(strips)),
                })
        finally:
            try:
                page.evaluate(
                    "(() => { const el = document.querySelector('[data-webbee-scroller=\"1\"]');"
                    " if (el) { el.scrollTop = 0;"
                    " if ('webbeeOrigScrollBehavior' in el.dataset) {"
                    " el.style.scrollBehavior = el.dataset.webbeeOrigScrollBehavior;"
                    " delete el.dataset.webbeeOrigScrollBehavior; } } })()"
                )
            except Exception:
                pass
        return out

    total_h = max(VIEW_HEIGHT, int(doc_height))
    if total_h <= FULL_PAGE_MAX_HEIGHT:
        raw = _capture_clip(page, width, 0, total_h, beyond_viewport=True)
        if raw:
            raw = _fit_screenshot_bytes(raw, max_bytes_per_image)
            out.append({
                "data": base64.b64encode(raw).decode("ascii"),
                "mime_type": "image/jpeg",
                "label": _strip_label(width, 0, total_h, total_h, 0, 1),
            })
        return out

    strips = _plan_strips(total_h, SLICE_HEIGHT, slots)
    for idx, (y, h) in enumerate(strips):
        raw = _capture_clip(page, width, y, h, beyond_viewport=True)
        if not raw:
            continue
        raw = _fit_screenshot_bytes(raw, max_bytes_per_image)
        out.append({
            "data": base64.b64encode(raw).decode("ascii"),
            "mime_type": "image/jpeg",
            "label": _strip_label(width, y, h, total_h, idx, len(strips)),
        })
    return out


def inspect_page(url: str = "", tab: str = "", widths=None, screenshot: bool = True,
                 port: int = DEFAULT_PORT) -> dict:
    """The page's boxes and full-page/sliced screenshots per width, or ``ok: False`` with why."""
    widths = [int(w) for w in (widths or DEFAULT_WIDTHS) if 200 <= int(w) <= 4000][:5] or list(DEFAULT_WIDTHS)
    try:
        target = _pick_tab(port, url, tab)
    except (OSError, ValueError) as e:
        return {"ok": False, "content": f"inspect_page: no browser with remote debugging on port {port} ({e}). "
                                        f"Start Chrome/Brave with --remote-debugging-port={port}."}
    except CDPError as e:
        return {"ok": False, "content": f"inspect_page: {e}"}
    page = None
    try:
        page = _Page(target["webSocketDebuggerUrl"])
        page.call("Page.enable")
        if url and str(target.get("url") or "").rstrip("/") != url.rstrip("/"):
            page.call("Page.navigate", {"url": url})
        elif url:
            page.call("Page.reload", {"ignoreCache": True})
        page.wait_loaded()
        viewports, images, title, href = [], [], "", url
        widest = max(widths)
        vp_bytes_so_far = 0
        for idx, w in enumerate(widths):
            if idx > 0:
                # Reset mobile/viewport emulation between widths so Chromium does not
                # carry stale layout/scrollWidth from mobile=True into desktop widths.
                page.call("Emulation.clearDeviceMetricsOverride")
            page.call("Emulation.setDeviceMetricsOverride",
                      {"width": w, "height": VIEW_HEIGHT, "deviceScaleFactor": 1, "mobile": w < 768})
            time.sleep(0.45)         # layout settles (media queries, debounced resize handlers)
            got = json.loads(page.evaluate(_COLLECT_JS) or "{}")
            doc_h = int(got.get("scroll_height") or got.get("height") or VIEW_HEIGHT)
            try:
                metrics = page.call("Page.getLayoutMetrics")
                cs = metrics.get("cssContentSize") or metrics.get("contentSize") or {}
                doc_h = max(doc_h, int(cs.get("height") or 0))
            except Exception:
                pass
            elements = got.get("elements") or []
            elements_total = int(got.get("elements_total") or len(elements))
            inner_scroller = got.get("inner_scroller")
            vp_entry = {
                "width": w,
                "height": got.get("height") or VIEW_HEIGHT,
                "scroll_width": got.get("scroll_width"),
                "scroll_height": doc_h,
                "elements": elements,
            }
            if elements_total != len(elements):
                vp_entry["elements_total"] = elements_total
            if isinstance(inner_scroller, dict):
                vp_entry["inner_scroller"] = inner_scroller
            viewports.append(vp_entry)
            vp_bytes_so_far += len(json.dumps(vp_entry, ensure_ascii=False).encode("utf-8"))
            title, href = got.get("title") or "", got.get("url") or url

            if screenshot and len(images) < MAX_IMAGES:
                remaining_widths = len(widths) - 1 - idx
                free_slots = max(1, MAX_IMAGES - len(images) - remaining_widths)
                # When capturing 3+ widths, reserve any extra slice slot for the widest width
                # unless this width is itself the widest.
                if len(widths) >= 3 and w != widest:
                    slots = 1
                else:
                    slots = free_slots
                # Estimate remaining total payload budget so images + viewports fit the 960 KB door.
                est_vp_total = max(vp_bytes_so_far, vp_bytes_so_far * len(widths) // (idx + 1))
                used_img_b64 = sum(len(im["data"]) for im in images)
                rem_b64 = max(64 * 1024, _PAYLOAD_BUDGET_BYTES - est_vp_total - used_img_b64)
                rem_slots = max(1, min(MAX_IMAGES - len(images), slots + remaining_widths))
                per_img_raw = max(48 * 1024, min(SCREENSHOT_MAX_BYTES, (rem_b64 // rem_slots) * 3 // 4))
                captured = _capture_width_screenshots(
                    page, w, doc_h, inner_scroller,
                    slots=slots, max_bytes_per_image=per_img_raw,
                )
                images.extend(captured[: MAX_IMAGES - len(images)])
        png = ""
        if screenshot and images:
            # Keep legacy png_base64 populated (widest width's top capture) for older kernels.
            widest_prefix = f"{widest}px,"
            legacy = next((im for im in images if im["label"].startswith(widest_prefix)), images[-1])
            png = "data:image/jpeg;base64," + legacy["data"]
        page.call("Emulation.clearDeviceMetricsOverride")
    except (CDPError, OSError, ValueError, KeyError) as e:
        return {"ok": False, "content": f"inspect_page: {e}"}
    finally:
        if page is not None:
            page.ws.close()
    parts = []
    for v in viewports:
        seg = f"{v['width']}px: {len(v['elements'])} boxes"
        if v.get("elements_total", 0) > len(v["elements"]):
            seg += f" (of {v['elements_total']}, {v['elements_total'] - len(v['elements'])} truncated at MAX_ELEMENTS={MAX_ELEMENTS})"
        if (v.get("scroll_width") or 0) > v["width"]:
            seg += f", page {v['scroll_width']}px wide"
        if isinstance(v.get("inner_scroller"), dict):
            seg += f", inner-scroll {v['inner_scroller'].get('scroll_height')}px tall"
        elif (v.get("scroll_height") or 0) > VIEW_HEIGHT:
            seg += f", {v['scroll_height']}px tall"
        parts.append(seg)
    summary = "; ".join(parts)
    shot_note = (
        f"; {len(images)} screenshots ({', '.join(im['label'] for im in images)})"
        if images else ""
    )
    return {
        "ok": True,
        "content": f"inspect_page {href}: {summary}{shot_note}",
        "url": href,
        "title": title,
        "viewports": viewports,
        "images": images,
        "png_base64": png,
    }
