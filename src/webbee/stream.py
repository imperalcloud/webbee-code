"""Reconnecting SSE frame iterator (U0). The gateway serves the durable
down-stream with SSE ids; on any transport drop we reconnect and resume from
the last seen id — no frame is ever lost (server keeps 24h of stream). The
caller breaks the async-for on its terminal frame (final)."""
import asyncio
import json
import time

import httpx
from httpx_sse import aconnect_sse

_BACKOFF_BASE = 1.0
_BACKOFF_MAX = 15.0

# 2026-10-30 review M7: a response the server ENDED cleanly (no error) was
# reconnected at once, again and again -- a finished session got hammered in a
# tight loop. A clean close now waits too, doubling up to the cap; a frame
# resets it (the stream is alive again).
_CLEAN_CLOSE_BASE = 0.5
_CLEAN_CLOSE_MAX = 10.0

# Silence watchdog (2026-12-02): gateway stream_router sends ": heartbeat\n\n" every 25s
# (_HEARTBEAT_SECONDS = 25). 75s = 3 missed heartbeat intervals -> half-open/dead socket.
_SILENCE_LIMIT_S = 75.0
_WAKE_CHECK_S = 2.0


class StreamAuthError(Exception):
    """Raised for 401 (post-refresh) and every OTHER 4xx except 408/429 — the
    gateway's deterministic client-error verdicts (expired token that
    survived a forced refresh, ownership 403, not-found 404, and now
    400/402/405/413/422/... too): none of these are fixed by retrying, so
    they must surface immediately instead of hammering the endpoint forever.
    Distinct from httpx.HTTPError so it is NOT caught by the reconnect
    except-clause below — it propagates to the caller (repl.py's `except
    Exception` surfaces it). Everything else (5xx/408/429, transport drops)
    retries with Last-Event-ID resume — nothing is lost: the server keeps
    24h of stream."""


def _parse_frame(sse):
    """Parse one SSE event's data as JSON; skip (return None) a malformed/empty
    frame instead of letting JSONDecodeError abort the whole turn."""
    try:
        return sse.json()
    except (json.JSONDecodeError, ValueError):
        return None


_TRANSIENT_4XX = (408, 429)   # request-timeout / rate-limited — retry, not a verdict

_transient_auth_types: list[type[BaseException]] = []
try:
    from imperal_mcp.auth import TransientAuthError as _McpTransientAuth
    _transient_auth_types.append(_McpTransientAuth)
except ImportError:
    pass
try:
    from imperal_sdk.auth import TransientAuthError as _SdkTransientAuth
    if _SdkTransientAuth not in _transient_auth_types:
        _transient_auth_types.append(_SdkTransientAuth)
except ImportError:
    pass
_TransientAuth: tuple[type[BaseException], ...] = tuple(_transient_auth_types)


class _TransientStatus(Exception):
    """A retryable HTTP status on the stream connect (5xx/408/429): the edge
    proxy during a deploy, saturation. Distinct type so the retry clause
    catches it without catching StreamAuthError."""


def _extract_bearer(headers: dict | None) -> str | None:
    for k, v in (headers or {}).items():
        if str(k).lower() == "authorization" and isinstance(v, str) and v.lower().startswith("bearer "):
            tok = v[7:].strip()
            return tok or None
    return None


async def _invoke_force_refresh(force_refresh, stale_token: str | None) -> None:
    if stale_token is not None:
        try:
            await force_refresh(stale_token)
            return
        except TypeError:
            pass
    await force_refresh()


def _is_waf_html_403(resp, body_bytes: bytes | None) -> bool:
    """Distinguish a transient edge/Cloudflare HTML WAF 403 challenge from a real gateway 403 verdict."""
    hdrs = getattr(resp, "headers", None)
    if hdrs is not None:
        try:
            if hdrs.get("cf-mitigated"):
                return True
            ctype = str(hdrs.get("content-type") or "").lower()
            if "text/html" in ctype:
                return True
        except Exception:
            pass
    if body_bytes:
        head = body_bytes[:512].lstrip().lower()
        if head.startswith(b"<!doctype html") or head.startswith(b"<html") or b"just a moment" in head:
            return True
    return False


async def _close_response(resp) -> None:
    aclose = getattr(resp, "aclose", None)
    if callable(aclose):
        try:
            await aclose()
        except Exception:
            pass


async def stream_frames(client, session_id: str, headers_provider, *,
                        start_id: str = "0-0", force_refresh=None, on_retry=None,
                        silence_limit: float = _SILENCE_LIMIT_S,
                        wake_interval: float = _WAKE_CHECK_S,
                        _wall=None, _mono=None):
    from webbee.http import WakeDetector, close_idle_connections
    wall_fn = _wall or time.time
    mono_fn = _mono or time.monotonic
    woke = WakeDetector(wall=wall_fn, mono=mono_fn)
    last_id = start_id or "0-0"
    backoff = _BACKOFF_BASE
    attempt = 0
    auth_retried = False   # ONE forced refresh per outage window
    clean_delay = _CLEAN_CLOSE_BASE
    while True:
        try:
            headers = await headers_provider()          # refresh inside try
            headers["Last-Event-ID"] = last_id
            sse_kw = {}
            if isinstance(client, httpx.AsyncClient) and getattr(client.timeout, "read", None) is not None:
                sse_kw["timeout"] = httpx.Timeout(connect=10.0, read=None, write=10.0, pool=10.0)
            abort_reason = {"why": ""}
            async with aconnect_sse(
                client, "GET", f"/v1/agent/sessions/{session_id}/stream",
                headers=headers, **sse_kw,
            ) as event_source:
                resp = getattr(event_source, "response", None)
                status = getattr(resp, "status_code", 0) if resp is not None else 0
                if status >= 400:
                    err_body = await resp.aread()
                    # FIX3: every 4xx EXCEPT 408/429 is a deterministic verdict
                    # (401 keeps its one-refresh chance first) -- 403/404 and
                    # now 400/402/405/413/422/... too must surface immediately
                    # instead of looping as if they were transient.
                    if 400 <= status < 500 and status not in _TRANSIENT_4XX:
                        if status == 401 and force_refresh is not None and not auth_retried:
                            # Budget is consumed only by a COMPLETED refresh: if
                            # force_refresh itself fails transiently (gateway
                            # deploy mid-rotation), the retry clause below
                            # handles it and the one-per-window budget survives.
                            # A real logout raises NotLoggedInError here and
                            # propagates (verdict).
                            await _invoke_force_refresh(force_refresh, _extract_bearer(headers))
                            auth_retried = True
                            continue
                        if status == 403 and _is_waf_html_403(resp, err_body if isinstance(err_body, (bytes, bytearray)) else None):
                            raise _TransientStatus("403-waf")
                        raise StreamAuthError(f"stream {status}")
                    raise _TransientStatus(str(status))  # 5xx/408/429 → patient retry
                # FIX4: the connect SUCCEEDED (status check passed) -- transport
                # AND auth are confirmed back right here, not on the first frame.
                # Fire the online signal / reset state BEFORE entering the frame
                # loop so the toolbar drops "⟳ reconnecting" the instant the
                # connection is back, and a long frameless brain step is never
                # mistaken for a still-down stream (the >300s outage note must
                # measure the OUTAGE, not time-to-next-frame).
                if attempt and on_retry is not None:
                    try:
                        on_retry(0, 0.0)                 # back online
                    except Exception:
                        pass
                backoff, attempt, auth_retried = _BACKOFF_BASE, 0, False
                last_rx = [mono_fn()]
                if resp is not None and hasattr(resp, "aiter_text"):
                    _orig_aiter_text = resp.aiter_text

                    async def _tracked_aiter_text(*a, **kw):
                        async for chunk in _orig_aiter_text(*a, **kw):
                            last_rx[0] = mono_fn()
                            yield chunk

                    try:
                        resp.aiter_text = _tracked_aiter_text
                    except Exception:
                        pass
                aiter = event_source.aiter_sse()
                anext_task = None
                try:
                    while True:
                        if anext_task is None:
                            anext_task = asyncio.ensure_future(aiter.__anext__())
                        wait_s = wake_interval
                        if silence_limit and silence_limit > 0:
                            rem = silence_limit - (mono_fn() - last_rx[0])
                            if rem <= 0:
                                abort_reason["why"] = "silence"
                                await _close_response(resp)
                                break
                            wait_s = min(wake_interval, rem)
                        done, _ = await asyncio.wait({anext_task}, timeout=wait_s)
                        if not done:
                            if woke.check():
                                abort_reason["why"] = "wake"
                                await _close_response(resp)
                                break
                            if silence_limit and silence_limit > 0 and (mono_fn() - last_rx[0]) >= silence_limit:
                                abort_reason["why"] = "silence"
                                await _close_response(resp)
                                break
                            continue
                        task, anext_task = anext_task, None
                        try:
                            sse = task.result()
                        except StopAsyncIteration:
                            break
                        last_rx[0] = mono_fn()
                        if sse.id:
                            last_id = sse.id
                        frame = _parse_frame(sse)
                        if frame is not None:
                            if sse.id and isinstance(frame, dict):
                                frame.setdefault("_sse_id", sse.id)   # K2: names a late final ("final.<id>")
                            clean_delay = _CLEAN_CLOSE_BASE
                            yield frame
                            if frame.get("type") == "superseded":
                                return
                finally:
                    if anext_task is not None:
                        if not anext_task.done():
                            anext_task.cancel()
                        try:
                            await anext_task
                        except (asyncio.CancelledError, StopAsyncIteration, Exception):
                            pass
                    aclose_gen = getattr(aiter, "aclose", None)
                    if callable(aclose_gen):
                        try:
                            await aclose_gen()
                        except Exception:
                            pass
            if abort_reason["why"] == "wake":
                await close_idle_connections(client)
                backoff, clean_delay = _BACKOFF_BASE, _CLEAN_CLOSE_BASE
                continue
            if abort_reason["why"] == "silence":
                await close_idle_connections(client)
                raise httpx.ReadTimeout(f"SSE stream silent for {silence_limit:.0f}s")
            # the server ended the response cleanly: wait before reconnecting
            await asyncio.sleep(clean_delay)
            clean_delay = min(clean_delay * 2, _CLEAN_CLOSE_MAX)
        except (httpx.HTTPError, OSError, _TransientStatus) + (
            _TransientAuth if isinstance(_TransientAuth, tuple) else (_TransientAuth,)
        ):
            attempt += 1
            if woke.check():
                await close_idle_connections(client)
                backoff = _BACKOFF_BASE      # the machine slept: reconnect now, not after the old backoff
            delay = min(backoff, _BACKOFF_MAX)
            if on_retry is not None:
                try:
                    on_retry(attempt, delay)
                except Exception:
                    pass
            await asyncio.sleep(delay)
            backoff = min(backoff * 2, _BACKOFF_MAX)
