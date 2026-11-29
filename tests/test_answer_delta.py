"""Tests for live answer_delta streaming in session.py, frames.py, render.py, and output_pane.py."""
import asyncio

from prompt_toolkit.formatted_text import to_formatted_text

from webbee.events import TurnSink
from webbee.frames import clear_answer_delta, show_answer_delta
from webbee.output_pane import OutputPane
from webbee.render import RichSink


def _pane_text(pane: OutputPane) -> str:
    return "".join(text for _, text in to_formatted_text(pane._formatted()))


def _run_stream(monkeypatch, frames, sink, *, marathon: bool = False):
    import httpx
    import imperal_mcp.client as ic
    import webbee.session as S
    import webbee.stream as ST
    import webbee.tools as T

    monkeypatch.setattr(S, "build_coding_context", lambda root, intel=None: {
        "cwd": root, "git": "", "tree": "", "repo_key": "x", "repo_root": root,
    })

    class _FakeImperalClient:
        def __init__(self, cfg, token_provider):
            pass

        async def whoami(self):
            return "user-1"

    monkeypatch.setattr(ic, "ImperalClient", _FakeImperalClient)

    class _NoExecutor:
        def __init__(self, root, indexer=None, shadow=None, client_factory=None):
            pass

        def run(self, tool, args):
            raise AssertionError("no tools expected in this test")

    monkeypatch.setattr(T, "LocalToolExecutor", _NoExecutor)

    async def _fake_stream(client, session_id, headers_provider, *, start_id="0-0", **_kw):
        for f in frames:
            if isinstance(f, BaseException):
                raise f
            yield f

    monkeypatch.setattr(ST, "stream_frames", _fake_stream)

    class _SessResp:
        status_code = 200

        def raise_for_status(self):
            pass

        def json(self):
            return {"session_id": "sid-ad", "last_id": "0-0", "task_id": "OURS"}

    class _FakeCfg:
        api_url = "https://gw.test"

    class _FakeAsyncClient:
        def __init__(self, *a, **kw):
            pass

        async def __aenter__(self):
            return self

        async def __aexit__(self, *a):
            return False

        async def post(self, path, headers=None, **kw):
            return _SessResp()

    monkeypatch.setattr(httpx, "AsyncClient", _FakeAsyncClient)

    async def _token_provider():
        return "tok"

    sess = S.AgentSession(cfg=_FakeCfg(), token_provider=_token_provider, workspace_root=".")
    return asyncio.run(sess.run("hello", sink, marathon=marathon))


class _RecordingSink:
    def __init__(self):
        self.deltas: list[str] = []
        self.cleared = 0
        self.notes: list[str] = []

    def tool_start(self, tool, args): ...
    def tool_result(self, tool, ok, summary): ...
    async def ask_consent(self, app_id, tool, args): return "y"
    def panel_release(self, panel_url, summary): ...
    def progress(self, text): ...
    def usage(self, tokens, credits): ...
    def plan_blocked(self, tool): ...
    def user_echo(self, text): ...

    def answer_delta(self, text: str) -> None:
        self.deltas.append(text)

    def clear_answer_delta(self) -> None:
        self.cleared += 1

    def note(self, msg: str) -> None:
        self.notes.append(msg)


def test_answer_deltas_arrive_in_order_and_respect_turn_seq(monkeypatch):
    sink = _RecordingSink()
    assert isinstance(sink, TurnSink)
    frames = [
        {"type": "answer_delta", "text": "Сейчас гляну...\n", "turn_seq": 2},
        {"type": "answer_delta", "text": "Ответ: ", "turn_seq": 2},
        {"type": "answer_delta", "text": "устаревшее", "turn_seq": 1},  # lower seq ignored
        {"type": "answer_delta", "text": "готово.", "turn_seq": 2},
        {"type": "answer_delta", "text": "чужое", "task_id": "OTHER", "turn_seq": 2},
        {"type": "final", "task_id": "OURS", "text": "Ответ: готово."},
    ]
    final_text = _run_stream(monkeypatch, frames, sink)
    assert sink.deltas == ["Сейчас гляну...\n", "Ответ: ", "готово."]
    assert final_text == "Ответ: готово."
    assert sink.cleared == 0


def test_answer_delta_turn_seq_advance_resets_tail(monkeypatch):
    pane = OutputPane(width=80)
    sink = RichSink(console=pane.console, live_enabled=False,
                    input_fn=lambda p: "", clock=lambda: 0.0, on_output=pane.notify)
    sink.begin_turn()
    frames = [
        {"type": "answer_delta", "text": "черновик первого хода", "turn_seq": 1},
        {"type": "answer_delta", "text": "свежий хвост", "turn_seq": 2},
        {"type": "final", "task_id": "OURS", "text": "свежий итог"},
    ]
    final_text = _run_stream(monkeypatch, frames, sink)
    assert pane.live_tail == "свежий хвост"
    assert "черновик первого хода" not in _pane_text(pane)
    assert "свежий хвост" in _pane_text(pane)
    sink.end_turn(final_text)
    assert pane.live_tail == ""
    assert "свежий хвост" not in _pane_text(pane)
    assert _pane_text(pane).count("свежий итог") == 1


def test_final_replaces_live_tail_in_output_pane_without_duplication(monkeypatch):
    pane = OutputPane(width=80)
    sink = RichSink(console=pane.console, live_enabled=False,
                    input_fn=lambda p: "", clock=lambda: 0.0, on_output=pane.notify)
    sink.begin_turn()

    observed_during_stream: list[str] = []
    orig_delta = sink.answer_delta

    def _spy_delta(text: str) -> None:
        orig_delta(text)
        observed_during_stream.append(_pane_text(pane))

    sink.answer_delta = _spy_delta

    frames = [
        {"type": "answer_delta", "text": "Сейчас гляну почту. ", "turn_seq": 5},
        {"type": "answer_delta", "text": "Новых писем: 3.", "turn_seq": 5},
        {"type": "final", "task_id": "OURS", "text": "Новых писем: 3."},
    ]
    final_text = _run_stream(monkeypatch, frames, sink)

    # While streaming, each delta grew the live tail in order without touching permanent dump
    assert len(observed_during_stream) == 2
    assert "Сейчас гляну почту." in observed_during_stream[0]
    assert "Сейчас гляну почту. Новых писем: 3." in observed_during_stream[1]
    assert "Сейчас гляну почту." not in pane.dump()
    assert pane.live_tail == "Сейчас гляну почту. Новых писем: 3."

    # end_turn clears live tail and writes the final answer exactly once
    sink.end_turn(final_text)
    rendered = _pane_text(pane)
    assert pane.live_tail == ""
    assert sink._live_answer == ""
    assert "Сейчас гляну почту." not in rendered
    assert "Сейчас гляну почту." not in pane.dump()
    assert rendered.count("Новых писем: 3.") == 1


def test_deltas_without_final_stream_eof_leave_no_garbage(monkeypatch):
    pane = OutputPane(width=80)
    sink = RichSink(console=pane.console, live_enabled=False,
                    input_fn=lambda p: "", clock=lambda: 0.0, on_output=pane.notify)
    sink.begin_turn()

    frames = [
        {"type": "answer_delta", "text": "Сейчас гляну... ", "turn_seq": 7},
        {"type": "answer_delta", "text": "обрыв на полуслове", "turn_seq": 7},
        # Stream ends cleanly (EOF) without any final frame
    ]
    result = _run_stream(monkeypatch, frames, sink)
    assert result == ""
    assert pane.live_tail == ""
    assert sink._live_answer == ""
    assert "Сейчас гляну" not in _pane_text(pane)
    assert "обрыв на полуслове" not in _pane_text(pane)
    assert "обрыв на полуслове" not in pane.dump()


def test_deltas_without_final_on_stream_exception_and_abort_leave_no_garbage(monkeypatch):
    pane = OutputPane(width=80)
    sink = RichSink(console=pane.console, live_enabled=False,
                    input_fn=lambda p: "", clock=lambda: 0.0, on_output=pane.notify)
    sink.begin_turn()

    frames = [
        {"type": "answer_delta", "text": "частичный хвост", "turn_seq": 8},
        RuntimeError("stream disconnected"),
    ]
    try:
        _run_stream(monkeypatch, frames, sink)
        assert False, "expected RuntimeError"
    except RuntimeError:
        pass

    assert pane.live_tail == ""
    assert sink._live_answer == ""
    assert "частичный хвост" not in _pane_text(pane)
    assert "частичный хвост" not in pane.dump()

    # Direct abort() also clears any live tail
    sink.begin_turn()
    sink.answer_delta("прерванный текст")
    assert "прерванный текст" in _pane_text(pane)
    sink.abort()
    assert pane.live_tail == ""
    assert "прерванный текст" not in _pane_text(pane)


def test_unknown_frame_types_and_malformed_deltas_do_not_break_stream(monkeypatch):
    pane = OutputPane(width=80)
    sink = RichSink(console=pane.console, live_enabled=False,
                    input_fn=lambda p: "", clock=lambda: 0.0, on_output=pane.notify)
    sink.begin_turn()

    frames = [
        {"type": "completely_unknown_future_frame", "payload": {"k": [1, 2]}},
        {"type": "answer_delta", "text": None, "turn_seq": 3},
        {"type": "answer_delta", "text": 123, "turn_seq": 3},
        {"type": "answer_delta", "text": "", "turn_seq": 3},
        {"type": "answer_delta", "text": "Нормальный\x1b[31m текст", "turn_seq": 3},
        {"type": "another_mystery_event"},
        {"type": "final", "task_id": "OURS", "text": "Итоговый ответ"},
    ]
    final_text = _run_stream(monkeypatch, frames, sink)
    assert final_text == "Итоговый ответ"
    assert pane.live_tail == "Нормальный текст"
    assert "\x1b" not in pane.live_tail
    sink.end_turn(final_text)
    assert pane.live_tail == ""
    assert _pane_text(pane).count("Итоговый ответ") == 1


def test_old_kernel_without_answer_delta_behaves_unchanged(monkeypatch):
    pane = OutputPane(width=80)
    sink = RichSink(console=pane.console, live_enabled=False,
                    input_fn=lambda p: "", clock=lambda: 0.0, on_output=pane.notify)
    sink.begin_turn()
    frames = [
        {"type": "final", "task_id": "OURS", "text": "Обычный ответ старого ядра"},
    ]
    final_text = _run_stream(monkeypatch, frames, sink)
    assert final_text == "Обычный ответ старого ядра"
    assert pane.live_tail == ""
    sink.end_turn(final_text)
    assert _pane_text(pane).count("Обычный ответ старого ядра") == 1


def test_helpers_tolerate_minimal_sink_without_answer_delta_hooks():
    class _MinimalSink:
        pass

    s = _MinimalSink()
    show_answer_delta(s, {"type": "answer_delta", "text": "hi"})
    clear_answer_delta(s)
