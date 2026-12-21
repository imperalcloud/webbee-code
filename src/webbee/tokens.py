"""Serialized token acquisition for every webbee gateway call.

Delegates canonical zero-trust refresh, cross-process locking, 409 conflict
retries, and sibling-rotation adoption to ``imperal_mcp.auth`` /
``imperal_sdk.auth.session.TokenManager``.

Adds three thin process-local guarantees on top of any ``auth`` module:
  * a per-event-loop ``asyncio.Lock`` (safe across ephemeral/bridged loops);
  * tracks ``last_issued`` access token and forwards it as ``stale_access_token``
    on ``force_refresh()`` so concurrent 401 handlers adopt a token already
    rotated on disk instead of double-rotating the refresh chain;
  * never retries confirmed ``TerminalAuthError`` / ``NotLoggedInError``
    verdicts (while preserving one short retry for transient/legacy errors).
"""
from __future__ import annotations

import asyncio
import inspect

_RETRY_DELAY_S = 0.6

_loop_locks: dict[int, asyncio.Lock] = {}


def _get_loop_lock() -> asyncio.Lock:
    loop = asyncio.get_running_loop()
    lid = id(loop)
    lock = _loop_locks.get(lid)
    if lock is None:
        if len(_loop_locks) > 16:
            _loop_locks.clear()
        lock = asyncio.Lock()
        _loop_locks[lid] = lock
    return lock


def _is_terminal_auth_error(exc: BaseException) -> bool:
    name = type(exc).__name__
    return name in ("NotLoggedInError", "TerminalAuthError")


def make_token_provider(cfg, auth):
    """The ONE token_provider factory the REPL/marathon paths share."""
    params = inspect.signature(auth.ensure_access_token).parameters
    _has_force = "force" in params
    _has_stale = "stale_access_token" in params
    last_issued: dict[str, str | None] = {"token": None}

    async def token_provider() -> str:
        async with _get_loop_lock():
            try:
                tok = await auth.ensure_access_token(cfg)
            except Exception as exc:
                if _is_terminal_auth_error(exc):
                    raise
                await asyncio.sleep(_RETRY_DELAY_S)
                tok = await auth.ensure_access_token(cfg)
            last_issued["token"] = tok
            return tok

    async def force_refresh(stale_access_token: str | None = None) -> str:
        """ONE serialized forced refresh — the stream/tool 401 path.

        Passes ``stale_access_token`` so ``imperal_sdk.auth.session.TokenManager``
        adopts an already-rotated sibling token on disk instead of forcing a
        redundant rotation that triggers 409/reuse-detection.
        """
        async with _get_loop_lock():
            stale = stale_access_token if stale_access_token is not None else last_issued["token"]
            if _has_force and _has_stale:
                tok = await auth.ensure_access_token(cfg, force=True, stale_access_token=stale)
            elif _has_force:
                tok = await auth.ensure_access_token(cfg, force=True)
            else:
                tok = await auth.ensure_access_token(cfg)
            last_issued["token"] = tok
            return tok

    token_provider.force_refresh = force_refresh
    return token_provider
