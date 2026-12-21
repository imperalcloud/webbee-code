from webbee.http import WakeDetector, make_client, socket_options
from webbee.config import Config


def test_a_long_idle_wait_is_not_a_sleep_but_a_clock_drift_is():
    t = {"wall": 1000.0, "mono": 50.0}
    d = WakeDetector(8.0, wall=lambda: t["wall"], mono=lambda: t["mono"])
    t["wall"] += 60; t["mono"] += 60          # 60s idle: both clocks move
    assert d.check() is False
    t["wall"] += 600; t["mono"] += 2          # the laptop slept ~10 minutes
    assert d.check() is True
    t["wall"] += 4; t["mono"] += 4
    assert d.check() is False


def test_the_client_sockets_carry_keepalive():
    import socket
    opts = socket_options()
    assert (socket.SOL_SOCKET, socket.SO_KEEPALIVE, 1) in opts
    client = make_client(Config(api_url="https://api.imperal.io", panel_url="https://panel.imperal.io"))
    assert client.timeout.read == 10.0


def test_close_idle_connections_closes_only_idle_connections_and_keeps_active():
    import asyncio
    import threading
    from webbee.http import close_idle_connections

    class _Conn:
        def __init__(self, idle: bool, *, fail_close: bool = False):
            self._idle = idle
            self._fail_close = fail_close
            self.closed = False

        def is_idle(self):
            return self._idle

        async def aclose(self):
            if self._fail_close:
                raise RuntimeError("close failed")
            self.closed = True

    idle1 = _Conn(True)
    active = _Conn(False)
    idle_err = _Conn(True, fail_close=True)

    class _Pool:
        def __init__(self, conns):
            self._connections = list(conns)
            self._optional_thread_lock = threading.Lock()

    class _Transport:
        def __init__(self, conns):
            self._pool = _Pool(conns)

    mount_idle = _Conn(True)
    client = type("_Client", (), {
        "_transport": _Transport([idle1, active, idle_err]),
        "_mounts": {"https://": _Transport([mount_idle])},
    })()

    closed = asyncio.run(close_idle_connections(client))
    assert closed == 2
    assert idle1.closed is True
    assert mount_idle.closed is True
    assert active.closed is False
    assert client._transport._pool._connections == [active]
    assert client._mounts["https://"]._pool._connections == []


def test_close_idle_connections_handles_none_and_real_httpx_client():
    import asyncio
    from webbee.http import close_idle_connections

    assert asyncio.run(close_idle_connections(None)) == 0

    async def _run():
        client = make_client(Config(api_url="https://api.imperal.io", panel_url="https://panel.imperal.io"))
        async with client:
            return await close_idle_connections(client)

    assert asyncio.run(_run()) == 0


def test_make_client_attaches_canonical_live_agents_metadata_headers(tmp_path, monkeypatch):
    import webbee
    from imperal_mcp import pop as mcp_pop

    monkeypatch.setenv("HOME", str(tmp_path))
    monkeypatch.delenv("IMPERAL_SURFACE", raising=False)
    monkeypatch.delenv("IMPERAL_CLIENT_NAME", raising=False)
    mcp_pop.reset_caches_for_tests()
    try:
        client = make_client(Config(api_url="https://api.imperal.io", panel_url="https://panel.imperal.io"))
        assert client.headers.get("user-agent") == f"webbee/{webbee.__version__}"
        assert client.headers.get("x-surface") == "terminal"
        assert client.headers.get("x-client-name") == f"webbee/{webbee.__version__}"
        assert client.headers.get("x-device-id") == mcp_pop.get_device_id()
        assert client.headers.get("x-device-name")
    finally:
        mcp_pop.reset_caches_for_tests()


