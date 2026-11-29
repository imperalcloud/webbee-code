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
MAX_SECTIONS = 30
MAX_IMAGES = 4                    # kernel carries up to 4 images per tool result
SCREENSHOT_MAX_BYTES = 250 * 1024  # target per-image raw size (~333 KB base64)
FULL_PAGE_MAX_HEIGHT = 3200       # pages taller than this are sliced into labeled strips
SLICE_HEIGHT = 2400               # readable strip height when slicing very long pages
_PAYLOAD_BUDGET_BYTES = 880 * 1024  # headroom under session._RESULT_MAX_BYTES (960 KB)
_TIMEOUT = 20.0

# the page side: visible boxes worth measuring, in page coordinates, with the painted background,
# plus major vertical sections (page map) and optional focused region/selector filtering.
_COLLECT_JS = r"""
((cfg) => {
  const MAX = cfg.maxElements;
  const MAX_SEC = cfg.maxSections;
  const reg = cfg.region || null;
  const sel = cfg.selector || '';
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
  const all = document.body ? document.body.querySelectorAll('*') : [];
  const de = document.documentElement, b = document.body;
  const doc_sh = Math.max(de ? de.scrollHeight : 0, b ? b.scrollHeight : 0, vh);
  let inner_scroller = null;
  let scEl = null;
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
      scEl = bestEl;
      inner_scroller = {
        scroll_height: Math.round(bestEl.scrollHeight),
        client_height: Math.round(bestEl.clientHeight),
        id: bestEl.id || '',
      };
    }
  }
  const scRect = scEl ? scEl.getBoundingClientRect() : null;
  const scOff = scEl ? scEl['scroll' + 'Top'] : 0;
  const yOf = (r) => Math.round(scEl ? (r.top - scRect.top + scOff) : (r.top + sy));
  const total_h = inner_scroller ? Math.max(doc_sh, inner_scroller.scroll_height) : doc_sh;

  let focusError = '';
  let focusBox = null;
  let scopeNodes = all;
  let filterY0 = null, filterY1 = null;

  if (sel) {
    let target = null;
    try { target = document.querySelector(sel); } catch (e) { focusError = 'invalid selector: ' + e.message; }
    if (!focusError && !target) {
      focusError = 'selector not found: ' + sel;
    } else if (target) {
      const tr = target.getBoundingClientRect();
      if (tr.width < 1 || tr.height < 1) {
        focusError = 'selector matched hidden/zero-size element: ' + sel;
      } else {
        const fy = Math.max(0, yOf(tr));
        const fh = Math.max(1, Math.round(tr.height));
        focusBox = {y: fy, height: fh, tag: target.tagName.toLowerCase(), id: target.id || '', selector: sel};
        scopeNodes = [target, ...target.querySelectorAll('*')];
      }
    }
  } else if (reg) {
    const ry = Math.max(0, Math.round(Number(reg.y) || 0));
    const rh = Math.max(1, Math.round(Number(reg.height) || vh));
    filterY0 = ry;
    filterY1 = ry + rh;
    focusBox = {y: ry, height: Math.min(rh, Math.max(1, total_h - ry))};
  }

  const out = [];
  let matched = 0;
  if (!focusError) {
    for (const el of scopeNodes) {
      const r = el.getBoundingClientRect();
      if (r.width < 1 || r.height < 1) continue;
      const cs = getComputedStyle(el);
      if (cs.visibility === 'hidden' || cs.display === 'none' || parseFloat(cs.opacity) === 0) continue;
      const elY = yOf(r);
      const elH = Math.round(r.height);
      if (filterY0 !== null && (elY + elH <= filterY0 || elY >= filterY1)) continue;
      const role = (el.getAttribute('role') || IMPLICIT[el.tagName] || '').toLowerCase();
      const text = ownText(el);
      const handlers = !!(el.onclick || el.getAttribute('onclick') || cs.cursor === 'pointer');
      if (!role && !text && !handlers) continue;
      matched++;
      if (out.length < MAX) {
        out.push({
          id: el.id || (el.getAttribute('data-testid') || '') || (el.tagName.toLowerCase() + '_' + out.length),
          tag: el.tagName.toLowerCase(), role: role, text: (text || el.getAttribute('aria-label') || el.alt || '').slice(0, 100),
          x: Math.round(r.left + sx), y: elY, w: Math.round(r.width), h: elH,
          z_index: parseInt(cs.zIndex) || 0, color: cs.color, background: painted(el),
          font_size: parseFloat(cs.fontSize) || 0, font_weight: parseInt(cs.fontWeight) || 400,
          has_handlers: handlers,
        });
      }
    }
  }

  // Page section map (overview mode): major vertical blocks from top to bottom
  const sections = [];
  if (cfg.collectSections) {
    const seen = new Set();
    const cands = [];
    const pushEl = (el, fromMain) => {
      if (!el || seen.has(el)) return;
      const tag = el.tagName.toLowerCase();
      if (tag === 'script' || tag === 'style' || tag === 'noscript' || tag === 'template') return;
      seen.add(el);
      const r = el.getBoundingClientRect();
      if (r.height < 40 || r.width < vw * 0.35) return;
      const cs = getComputedStyle(el);
      if (cs.visibility === 'hidden' || cs.display === 'none' || parseFloat(cs.opacity) === 0) return;
      const y = Math.max(0, yOf(r));
      const h = Math.round(r.height);
      const hEl = el.querySelector('h1, h2, h3');
      const heading = hEl ? (hEl.textContent || '').replace(/\s+/g, ' ').trim().slice(0, 80) : '';
      const aria = (el.getAttribute('aria-label') || '').replace(/\s+/g, ' ').trim().slice(0, 60);
      cands.push({el, tag, id: el.id || '', heading: heading || aria, y, h, fromMain});
    };
    for (const el of document.querySelectorAll('header, section, footer')) pushEl(el, false);
    const mainEl = document.querySelector('main');
    if (mainEl) {
      for (const ch of mainEl.children) pushEl(ch, true);
    }
    if (cands.length === 0 && document.body) {
      for (const ch of document.body.children) pushEl(ch, true);
    }
    if (cands.length === 0 && document.body) {
      for (const ch of document.body.children) pushEl(ch, true);
    }
    // Drop wrapper elements that enclose >=2 other section candidates
    const filtered = cands.filter(c => {
      if (c.tag === 'header' || c.tag === 'footer') return true;
      let innerCount = 0;
      for (const other of cands) {
        if (other !== c && c.el.contains(other.el) && other.h < c.h * 0.92) innerCount++;
      }
      return innerCount < 2;
    });
    filtered.sort((a, b) => (a.y - b.y) || (b.h - a.h));
    for (const c of filtered) {
      const dupIdx = sections.findIndex(s => Math.abs(s.y - c.y) <= 20 && Math.abs(s.h - c.h) <= 40);
      if (dupIdx >= 0) {
        const prev = sections[dupIdx];
        const prevScore = (prev.id ? 4 : 0) + (prev.heading ? 2 : 0) + (prev.tag !== 'div' ? 1 : 0);
        const curScore = (c.id ? 4 : 0) + (c.heading ? 2 : 0) + (c.tag !== 'div' ? 1 : 0);
        if (curScore > prevScore) sections[dupIdx] = {tag: c.tag, id: c.id, heading: c.heading, y: c.y, h: c.h};
        continue;
      }
      sections.push({tag: c.tag, id: c.id, heading: c.heading, y: c.y, h: c.h});
      if (sections.length >= MAX_SEC) break;
    }
  }

  return JSON.stringify({width: vw, height: vh, scroll_width: document.documentElement.scrollWidth,
                         scroll_height: Math.round(doc_sh), elements_total: matched,
                         inner_scroller: inner_scroller, sections: sections,
                         focus: focusBox, focus_error: focusError,
                         title: document.title, url: location.href, elements: out});
})(%s)
"""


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


def _normalize_region(region) -> dict | None:
    """Validate and normalize an optional ``region`` dict (``{"y": int, "height": int}``)."""
    if region is None:
        return None
    if not isinstance(region, dict):
        raise ValueError("region must be an object with 'y' and optional 'height'")
    if "y" not in region and "height" not in region:
        return None
    raw_y = region.get("y", 0)
    raw_h = region.get("height", VIEW_HEIGHT)
    if isinstance(raw_y, bool) or isinstance(raw_h, bool):
        raise ValueError("invalid region coordinates: boolean not allowed")
    try:
        y = int(raw_y)
        h = int(raw_h)
    except (TypeError, ValueError) as e:
        raise ValueError(f"invalid region coordinates: {e}") from e
    if y < 0 or h <= 0:
        raise ValueError(f"invalid region coordinates: y={y} must be >= 0 and height={h} must be > 0")
    return {"y": y, "height": h}


def _scroll_inner_scroller(page: _Page, target_y: int, max_scroll: int) -> int:
    """Scroll the detected inner scroll container to ``target_y`` and verify it holds."""
    clamped = max(0, min(int(target_y), max(0, int(max_scroll))))
    if clamped == 0:
        page.evaluate(
            "(() => { const el = document.querySelector('[data-webbee-scroller=\"1\"]');"
            " if (el) { el.style.scrollBehavior = 'auto'; el.style.scrollSnapType = 'none'; el.scrollTop = 0; } })()"
        )
        time.sleep(0.15)
        return 0
    actual = clamped
    # Set scrollTop with instant behavior and scroll-snap disabled, then verify it holds:
    # SPAs (e.g. GSAP/Next.js) often run debounced resize handlers or CSS scroll-snap
    # that jump scrollTop away from the requested coordinate.
    for _attempt in range(3):
        page.evaluate(
            f"(() => {{ const el = document.querySelector('[data-webbee-scroller=\"1\"]');"
            f" if (!el) return -1;"
            f" if (!('webbeeOrigScrollBehavior' in el.dataset)) el.dataset.webbeeOrigScrollBehavior = el.style.scrollBehavior || '';"
            f" if (!('webbeeOrigScrollSnapType' in el.dataset)) el.dataset.webbeeOrigScrollSnapType = el.style.scrollSnapType || '';"
            f" el.style.scrollBehavior = 'auto';"
            f" el.style.scrollSnapType = 'none';"
            f" el.scrollTop = {clamped};"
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
        if cur_i >= 0:
            actual = cur_i
        if cur_i < 0 or abs(cur_i - clamped) <= 100:
            break
    return actual


def _reset_inner_scroller(page: _Page) -> None:
    """Restore inner scroll container to top and remove temporary scroll overrides."""
    try:
        page.evaluate(
            "(() => { const el = document.querySelector('[data-webbee-scroller=\"1\"]');"
            " if (el) { el.scrollTop = 0;"
            " if ('webbeeOrigScrollBehavior' in el.dataset) {"
            " el.style.scrollBehavior = el.dataset.webbeeOrigScrollBehavior;"
            " delete el.dataset.webbeeOrigScrollBehavior; }"
            " if ('webbeeOrigScrollSnapType' in el.dataset) {"
            " el.style.scrollSnapType = el.dataset.webbeeOrigScrollSnapType;"
            " delete el.dataset.webbeeOrigScrollSnapType; } } })()"
        )
    except Exception:
        pass


def _is_inner_scroller(inner_scroller: dict | None, doc_height: int) -> bool:
    return (
        isinstance(inner_scroller, dict)
        and int(inner_scroller.get("scroll_height") or 0) > int(inner_scroller.get("client_height") or 0) + 200
        and doc_height <= VIEW_HEIGHT + 100
    )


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
    if _is_inner_scroller(inner_scroller, doc_height):
        total_h = int(inner_scroller["scroll_height"])
        client_h = max(VIEW_HEIGHT, int(inner_scroller.get("client_height") or VIEW_HEIGHT))
        max_scroll = max(0, total_h - client_h)
        strips = _plan_strips(total_h, client_h, slots)
        try:
            for idx, (y, h) in enumerate(strips):
                _scroll_inner_scroller(page, int(y), max_scroll)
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
            _reset_inner_scroller(page)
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


def _capture_focus_screenshots(
    page: _Page,
    width: int,
    doc_height: int,
    inner_scroller: dict | None,
    focus_y: int,
    focus_h: int,
    *,
    tag_label: str = "область",
    slots: int,
    max_bytes_per_image: int,
) -> list[dict]:
    """Capture screenshots specifically for a focused ``region`` or ``selector`` vertical band."""
    out: list[dict] = []
    if _is_inner_scroller(inner_scroller, doc_height):
        total_h = int(inner_scroller["scroll_height"])
        client_h = max(VIEW_HEIGHT, int(inner_scroller.get("client_height") or VIEW_HEIGHT))
        max_scroll = max(0, total_h - client_h)
        y0 = max(0, min(int(focus_y), max(0, total_h - 1)))
        fh = max(1, min(int(focus_h), total_h - y0))
        strips = _plan_strips(fh, client_h, slots)
        try:
            for idx, (dy, dh) in enumerate(strips):
                sy = y0 + dy
                actual_y = _scroll_inner_scroller(page, sy, max_scroll)
                raw = _capture_clip(page, width, 0, VIEW_HEIGHT, beyond_viewport=False)
                if not raw:
                    continue
                raw = _fit_screenshot_bytes(raw, max_bytes_per_image)
                end_y = min(total_h, actual_y + client_h)
                part = f" часть {idx + 1}/{len(strips)}" if len(strips) > 1 else ""
                out.append({
                    "data": base64.b64encode(raw).decode("ascii"),
                    "mime_type": "image/jpeg",
                    "label": f"{width}px, {tag_label}{part} ({actual_y}-{end_y}px из {total_h}px)",
                })
        finally:
            _reset_inner_scroller(page)
        return out

    total_h = max(VIEW_HEIGHT, int(doc_height))
    y0 = max(0, min(int(focus_y), max(0, total_h - 1)))
    fh = max(1, min(int(focus_h), total_h - y0))
    if fh <= FULL_PAGE_MAX_HEIGHT:
        raw = _capture_clip(page, width, y0, fh, beyond_viewport=True)
        if raw:
            raw = _fit_screenshot_bytes(raw, max_bytes_per_image)
            end_y = min(total_h, y0 + fh)
            out.append({
                "data": base64.b64encode(raw).decode("ascii"),
                "mime_type": "image/jpeg",
                "label": f"{width}px, {tag_label} ({y0}-{end_y}px из {total_h}px)",
            })
        return out

    strips = _plan_strips(fh, SLICE_HEIGHT, slots)
    for idx, (dy, dh) in enumerate(strips):
        sy = y0 + dy
        raw = _capture_clip(page, width, sy, dh, beyond_viewport=True)
        if not raw:
            continue
        raw = _fit_screenshot_bytes(raw, max_bytes_per_image)
        end_y = min(total_h, sy + dh)
        part = f" часть {idx + 1}/{len(strips)}" if len(strips) > 1 else ""
        out.append({
            "data": base64.b64encode(raw).decode("ascii"),
            "mime_type": "image/jpeg",
            "label": f"{width}px, {tag_label}{part} ({sy}-{end_y}px из {total_h}px)",
        })
    return out


def _format_sections_map(viewports: list[dict]) -> str:
    """Format the vertical page section map from the widest viewport that reported sections."""
    candidates = [v for v in viewports if v.get("sections")]
    if not candidates:
        return ""
    vp = max(candidates, key=lambda v: v["width"])
    total_h = (
        int(vp["inner_scroller"].get("scroll_height") or 0)
        if isinstance(vp.get("inner_scroller"), dict)
        else int(vp.get("scroll_height") or VIEW_HEIGHT)
    )
    lines = [f"Sections ({vp['width']}px, total {total_h}px):"]
    for s in vp["sections"]:
        y0 = int(s.get("y") or 0)
        h = int(s.get("h") if s.get("h") is not None else (s.get("height") or 0))
        tag = str(s.get("tag") or "section")
        sid = str(s.get("id") or "").strip()
        heading = str(s.get("heading") or "").strip()
        ident = f"{tag}#{sid}" if sid else tag
        head_part = f' "{heading}"' if heading else ""
        lines.append(f"  y={y0}..{y0 + h} ({h}px) {ident}{head_part}")
    return "\n".join(lines)


def inspect_page(url: str = "", tab: str = "", widths=None, screenshot: bool = True,
                 port: int = DEFAULT_PORT, *, width: int | None = None,
                 region: dict | None = None, selector: str = "") -> dict:
    """The page's boxes, section map, and full-page/sliced/focused screenshots, or ``ok: False`` with why."""
    try:
        reg = _normalize_region(region)
    except ValueError as e:
        return {"ok": False, "content": f"inspect_page: {e}"}
    sel = str(selector or "").strip()
    focused = bool(sel or reg)

    if widths:
        resolved_widths = [int(w) for w in widths if 200 <= int(w) <= 4000][:5]
    elif width is not None:
        w_int = int(width)
        resolved_widths = [w_int] if 200 <= w_int <= 4000 else []
    elif focused:
        resolved_widths = [1440]
    else:
        resolved_widths = list(DEFAULT_WIDTHS)
    widths = resolved_widths or ([1440] if focused else list(DEFAULT_WIDTHS))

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
        same_url = bool(url and str(target.get("url") or "").rstrip("/") == url.rstrip("/"))
        if url and not same_url:
            page.call("Page.navigate", {"url": url})
            page.wait_loaded()
        elif url and not focused:
            page.call("Page.reload", {"ignoreCache": True})
            time.sleep(0.2)
            page.wait_loaded()
        else:
            page.wait_loaded()
        viewports, images, title, href = [], [], "", url
        widest = max(widths)
        vp_bytes_so_far = 0
        collect_cfg = {
            "maxElements": MAX_ELEMENTS,
            "maxSections": MAX_SECTIONS,
            "region": reg if not sel else None,
            "selector": sel,
            "collectSections": not focused,
        }
        collect_expr = _COLLECT_JS % json.dumps(collect_cfg)
        for idx, w in enumerate(widths):
            if idx > 0:
                # Reset mobile/viewport emulation between widths so Chromium does not
                # carry stale layout/scrollWidth from mobile=True into desktop widths.
                page.call("Emulation.clearDeviceMetricsOverride")
            page.call("Emulation.setDeviceMetricsOverride",
                      {"width": w, "height": VIEW_HEIGHT, "deviceScaleFactor": 1, "mobile": w < 768})
            time.sleep(0.45)         # layout settles (media queries, debounced resize handlers)
            got = json.loads(page.evaluate(collect_expr) or "{}")
            if focused and got.get("focus_error"):
                page.call("Emulation.clearDeviceMetricsOverride")
                return {"ok": False, "content": f"inspect_page: {got['focus_error']}"}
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
            sections = got.get("sections") or []
            focus_box = got.get("focus")
            if focused and not isinstance(focus_box, dict) and reg:
                focus_box = {"y": reg["y"], "height": reg["height"]}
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
            if sections:
                vp_entry["sections"] = sections
            if isinstance(focus_box, dict):
                vp_entry["focus"] = focus_box
            viewports.append(vp_entry)
            vp_bytes_so_far += len(json.dumps(vp_entry, ensure_ascii=False).encode("utf-8"))
            title, href = got.get("title") or "", got.get("url") or url

            if screenshot and len(images) < MAX_IMAGES:
                remaining_widths = len(widths) - 1 - idx
                free_slots = max(1, MAX_IMAGES - len(images) - remaining_widths)
                if len(widths) >= 3 and w != widest:
                    slots = 1
                else:
                    slots = free_slots
                est_vp_total = max(vp_bytes_so_far, vp_bytes_so_far * len(widths) // (idx + 1))
                used_img_b64 = sum(len(im["data"]) for im in images)
                rem_b64 = max(64 * 1024, _PAYLOAD_BUDGET_BYTES - est_vp_total - used_img_b64)
                rem_slots = max(1, min(MAX_IMAGES - len(images), slots + remaining_widths))
                per_img_raw = max(48 * 1024, min(SCREENSHOT_MAX_BYTES, (rem_b64 // rem_slots) * 3 // 4))
                if focused and isinstance(focus_box, dict):
                    tag_label = f"selector {sel}" if sel else "область"
                    captured = _capture_focus_screenshots(
                        page, w, doc_h, inner_scroller,
                        int(focus_box.get("y") or 0),
                        int(focus_box.get("height") or VIEW_HEIGHT),
                        tag_label=tag_label,
                        slots=slots,
                        max_bytes_per_image=per_img_raw,
                    )
                else:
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
        if isinstance(v.get("focus"), dict):
            fy = int(v["focus"].get("y") or 0)
            fh = int(v["focus"].get("height") or 0)
            flbl = f"selector {sel}" if sel else "region"
            seg += f" [{flbl} y={fy}..{fy + fh} ({fh}px)]"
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
    sections_text = _format_sections_map(viewports)
    content = f"inspect_page {href}: {summary}{shot_note}"
    if sections_text:
        content += "\n" + sections_text
    out = {
        "ok": True,
        "content": content,
        "url": href,
        "title": title,
        "viewports": viewports,
        "images": images,
        "png_base64": png,
    }
    widest_vp = max(viewports, key=lambda v: v["width"]) if viewports else {}
    if widest_vp.get("sections"):
        out["sections"] = widest_vp["sections"]
    return out
