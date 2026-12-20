"""Interactive TUI Modal Dialogs & System Native Controls for Webbee Code.

Enterprise Grade Multi-OS popups with:
- True dynamic responsive layout (macOS, Linux, Windows, BSD, small/wide terminals)
- Ultra-responsive, mutual-exclusive Mouse Hover on dialog buttons (never sticky)
- Cross-platform Audio Recording, Playback and Speech-To-Text (AVFoundation, PulseAudio/ALSA, DirectShow)
- Native OS File Picker integration (Finder on macOS, Zenity/Kdialog on Linux, PowerShell on Windows)
- Clean square bracket [ Button ] styling with hover and focus highlights
- In-terminal image and media rendering integration
"""
from __future__ import annotations

import atexit
import itertools
import os
import re
import shutil
import subprocess
import sys
import tempfile
import time
from typing import Callable, Optional, Tuple, List

from prompt_toolkit.widgets import Dialog, Label, TextArea
from prompt_toolkit.layout.containers import HSplit, VSplit, Window, Container
from prompt_toolkit.layout.controls import FormattedTextControl
from prompt_toolkit.layout.dimension import Dimension
from prompt_toolkit.mouse_events import MouseEvent, MouseEventType
from prompt_toolkit.formatted_text import StyleAndTextTuples
from prompt_toolkit.key_binding import KeyBindings
from prompt_toolkit.utils import get_cwidth
from prompt_toolkit.application import get_app_or_none

from webbee.media import play_audio_file, render_image_in_terminal


class HoverButton:
    """Enterprise-grade Button with clean styling and active Hover support."""

    _active_hover_btn: "HoverButton | None" = None

    @classmethod
    def clear_hover(cls, *, invalidate: bool = True) -> None:
        if cls._active_hover_btn is not None:
            cls._active_hover_btn = None
            if invalidate:
                app = get_app_or_none()
                if app is not None:
                    app.invalidate()

    def __init__(
        self,
        text: str,
        handler: Optional[Callable[[], None]] = None,
        width: Optional[int] = None,
        left_symbol: str = "[",
        right_symbol: str = "]",
    ) -> None:
        self.text = text
        self.handler = handler
        self.left_symbol = left_symbol
        self.right_symbol = right_symbol

        cwidth = get_cwidth(text) + get_cwidth(left_symbol) + get_cwidth(right_symbol) + 2
        self.width = width if width is not None else max(10, cwidth)

        kb = KeyBindings()

        @kb.add(" ")
        @kb.add("enter")
        def _click(event):
            if self.handler is not None:
                self.handler()

        self.control = FormattedTextControl(
            self._get_text_fragments,
            key_bindings=kb,
            focusable=True,
        )

        self.window = Window(
            self.control,
            height=1,
            width=self.width,
            style=self._get_style,
            dont_extend_width=False,
            dont_extend_height=True,
        )
        def _on_mouse(mouse_event: MouseEvent):
            return self._mouse_handler(mouse_event)
        _on_mouse._is_hover_btn = True  # type: ignore[attr-defined]
        self._on_mouse = _on_mouse

    @property
    def is_hovered(self) -> bool:
        return HoverButton._active_hover_btn is self

    def _get_style(self) -> str:
        if HoverButton._active_hover_btn is self:
            return "class:button.hover"
        app = get_app_or_none()
        if app is not None and app.layout.has_focus(self):
            return "class:button.focused"
        return "class:button"

    def _mouse_handler(self, mouse_event: MouseEvent):
        app = get_app_or_none()
        if mouse_event.event_type == MouseEventType.MOUSE_MOVE:
            if HoverButton._active_hover_btn is not self:
                HoverButton._active_hover_btn = self
                if app is not None:
                    app.invalidate()
            return None
        elif mouse_event.event_type == MouseEventType.MOUSE_UP:
            HoverButton._active_hover_btn = None
            if self.handler is not None:
                self.handler()
            if app is not None:
                app.invalidate()
            return None
        return NotImplemented

    def _get_text_fragments(self) -> StyleAndTextTuples:
        text_w = get_cwidth(self.text)
        left_w = get_cwidth(self.left_symbol)
        right_w = get_cwidth(self.right_symbol)
        padding = max(0, self.width - (text_w + left_w + right_w))
        pad_l = " " * (padding // 2)
        pad_r = " " * (padding - len(pad_l))

        full_text = f"{self.left_symbol}{pad_l}{self.text}{pad_r}{self.right_symbol}"
        return [("", full_text, self._on_mouse)]

    def __pt_container__(self) -> Container:
        return self.window


class _HoverClearContainer(Container):
    """Wrap a modal container so MOUSE_MOVE over non-button areas clears button hover."""

    def __init__(self, inner) -> None:
        from prompt_toolkit.layout.containers import to_container

        self.inner = to_container(inner)

    def reset(self) -> None:
        self.inner.reset()

    def preferred_width(self, max_available_width: int):
        return self.inner.preferred_width(max_available_width)

    def preferred_height(self, width: int, max_available_height: int):
        return self.inner.preferred_height(width, max_available_height)

    def write_to_screen(self, screen, mouse_handlers, write_position, parent_style, erase_bg, z_index) -> None:
        self.inner.write_to_screen(screen, mouse_handlers, write_position, parent_style, erase_bg, z_index)
        x0 = write_position.xpos
        x1 = x0 + write_position.width
        y0 = write_position.ypos
        y1 = y0 + write_position.height
        table = mouse_handlers.mouse_handlers
        for y in range(y0, y1):
            row = table.get(y)
            if row is None:
                row = {}
                table[y] = row
            for x in range(x0, x1):
                prev = row.get(x)
                if getattr(prev, "_is_hover_btn", False) or getattr(prev, "_clears_hover", False):
                    continue
                def _wrapped(ev, _orig=prev):
                    if ev.event_type == MouseEventType.MOUSE_MOVE:
                        HoverButton.clear_hover()
                    if _orig is not None:
                        return _orig(ev)
                    return NotImplemented
                _wrapped._clears_hover = True  # type: ignore[attr-defined]
                row[x] = _wrapped

    def is_modal(self) -> bool:
        return self.inner.is_modal()

    def get_key_bindings(self):
        return self.inner.get_key_bindings()

    def get_children(self):
        return [self.inner]


def make_clean_button(
    text: str,
    handler: Optional[Callable[[], None]] = None,
    width: Optional[int] = None,
) -> HoverButton:
    """Create a clean button with square brackets [ Button ] and interactive hover highlight."""
    return HoverButton(text=text, handler=handler, width=width)


def open_native_file_picker() -> Optional[str]:
    """Launch native OS file picker window across macOS, Linux, and Windows."""
    if sys.platform == "darwin":
        script = 'POSIX path of (choose file with prompt "Select file to attach to Webbee Code:")'
        try:
            res = subprocess.run(["osascript", "-e", script], capture_output=True, text=True, timeout=120)
            if res.returncode == 0:
                chosen = res.stdout.strip()
                if chosen and os.path.exists(chosen):
                    return chosen
        except Exception:
            pass

    elif sys.platform.startswith("linux"):
        if shutil.which("zenity"):
            try:
                res = subprocess.run(
                    ["zenity", "--file-selection", "--title=Select file to attach to Webbee Code"],
                    capture_output=True, text=True, timeout=120
                )
                if res.returncode == 0 and res.stdout.strip():
                    return res.stdout.strip()
            except Exception:
                pass
        elif shutil.which("kdialog"):
            try:
                res = subprocess.run(
                    ["kdialog", "--getopenfilename", ".", "All Files (*)"],
                    capture_output=True, text=True, timeout=120
                )
                if res.returncode == 0 and res.stdout.strip():
                    return res.stdout.strip()
            except Exception:
                pass

    elif sys.platform in ("win32", "cygwin"):
        ps_cmd = (
            'Add-Type -AssemblyName System.Windows.Forms; '
            '$f = New-Object System.Windows.Forms.OpenFileDialog; '
            '$f.Title = "Select file to attach to Webbee Code"; '
            'if ($f.ShowDialog() -eq [System.Windows.Forms.DialogResult]::OK) { Write-Output $f.FileName }'
        )
        try:
            res = subprocess.run(
                ["powershell", "-NoProfile", "-Command", ps_cmd],
                capture_output=True, text=True, timeout=120
            )
            if res.returncode == 0 and res.stdout.strip():
                return res.stdout.strip()
        except Exception:
            pass

    return None


def get_macos_builtin_audio_device() -> str:
    """Discover the built-in microphone device index on macOS for AVFoundation.
    Prioritizes built-in MacBook / internal microphone over remote devices (iPhone Continuity).
    """
    try:
        proc = subprocess.run(
            ["ffmpeg", "-f", "avfoundation", "-list_devices", "true", "-i", '""'],
            capture_output=True, text=True, timeout=5
        )
        out = proc.stderr
        in_audio = False
        candidates = []
        for line in out.splitlines():
            if "AVFoundation audio devices:" in line:
                in_audio = True
                continue
            if in_audio:
                m = re.search(r"\[(\d+)\]\s+(.*)", line)
                if m:
                    idx, name = m.group(1), m.group(2).strip()
                    candidates.append((idx, name))

        # 1. Match MacBook / Built-in / Internal explicitly first
        for idx, name in candidates:
            nl = name.lower()
            if "macbook" in nl or "built-in" in nl or "internal" in nl:
                return f":{idx}"

        # 2. Match any non-iPhone microphone
        for idx, name in candidates:
            nl = name.lower()
            if "iphone" not in nl and ("microphone" in nl or "mic" in nl or "audio" in nl):
                return f":{idx}"

        if candidates:
            return f":{candidates[0][0]}"
        return ":none"
    except Exception:
        return ":0"


# A voice note never outlives this, even if every stop path fails: ffmpeg ends itself (-t).
MAX_VOICE_NOTE_SECONDS = 900


def get_system_audio_capture_args(output_path: str) -> List[str]:
    """Build cross-platform FFmpeg audio recording CLI arguments for macOS, Linux, and Windows.

    -nostdin: ffmpeg never reads the terminal (the TUI owns the keys); -t caps the length."""
    if sys.platform == "darwin":
        dev = get_macos_builtin_audio_device()
        src = ["-f", "avfoundation", "-i", dev, "-ar", "16000", "-ac", "1"]
    elif sys.platform.startswith("linux"):
        if shutil.which("pactl"):
            src = ["-f", "pulse", "-i", "default", "-ar", "16000", "-ac", "1"]
        else:
            src = ["-f", "alsa", "-i", "default", "-ar", "16000", "-ac", "1"]
    elif sys.platform in ("win32", "cygwin"):
        src = ["-f", "dshow", "-i", "audio=virtual-audio-device", "-ar", "16000", "-ac", "1"]
    else:
        src = ["-i", "default"]
    return ["ffmpeg", "-nostdin", "-y", *src, "-t", str(MAX_VOICE_NOTE_SECONDS), output_path]


# Every recorder still running; atexit stops them so a quit Webbee leaves no microphone open.
_LIVE_RECORDERS: set = set()


def stop_recorder(proc: Optional[subprocess.Popen]) -> None:
    """Stop one ffmpeg recorder: SIGTERM (ffmpeg finalizes the file), SIGKILL if it hangs."""
    if proc is None:
        return
    _LIVE_RECORDERS.discard(proc)
    try:
        if proc.poll() is None:
            proc.terminate()
            try:
                proc.wait(timeout=2)
            except subprocess.TimeoutExpired:
                proc.kill()
                proc.wait(timeout=2)
    except Exception:
        pass


def stop_all_recorders() -> None:
    for proc in list(_LIVE_RECORDERS):
        stop_recorder(proc)


atexit.register(stop_all_recorders)


# why the last recording gave no words, in plain words ("" -- it gave them, or nothing went wrong on the way)
LAST_VOICE_WHY = ""
_VOICE_STATUS_WHY = {
    401: "you are not signed in (run `webbee login`)",
    402: "there are not enough credits for voice",
    403: "voice is not enabled for your account",
    413: "the recording is too long for the voice service",
    415: "the voice service does not take this audio format",
    502: "the voice service could not recognise the recording",
}


def _voice_token(force: bool = False) -> str:
    """The access token for a voice request, taken the way every other request of the client takes it
    (``imperal_mcp.auth.ensure_access_token``: refreshed when it has expired). Before, the voice path read the token
    out of the credentials file as it lay there -- an expired one was sent, refused, and the refusal swallowed.
    Called from the recorder's worker thread (no event loop runs there). "" when there is no login."""
    try:
        import asyncio
        import inspect
        from imperal_mcp import auth
        from webbee.config import Config
        cfg = Config.from_env()
        if force and "force" in inspect.signature(auth.ensure_access_token).parameters:
            return str(asyncio.run(auth.ensure_access_token(cfg, force=True)) or "")
        return str(asyncio.run(auth.ensure_access_token(cfg)) or "")
    except Exception:
        return ""


def transcribe_audio_file(audio_path: str, api_url: str = "", token: str = "") -> str:
    """Transcribe audio file via Imperal Cloud System Voice STT endpoint (/v1/voice/stt).

    Works on ANY OS (macOS, Linux, Windows) seamlessly without local dependencies.
    """
    global LAST_VOICE_WHY
    LAST_VOICE_WHY = ""
    if not os.path.exists(audio_path) or os.path.getsize(audio_path) < 1000:
        LAST_VOICE_WHY = ("nothing was recorded -- is ffmpeg installed, and may this terminal use the microphone "
                          "(macOS: System Settings > Privacy & Security > Microphone)?")
        return ""

    # 1. Primary: Official Imperal Cloud System STT (/v1/voice/stt)
    try:
        import json, urllib.request, urllib.error, uuid

        own_token = not token
        if own_token:
            token = _voice_token()

        if not api_url:
            from webbee.config import Config
            api_url = Config.from_env().api_url

        api_url = api_url.rstrip("/")
        url = f"{api_url}/v1/voice/stt"

        with open(audio_path, "rb") as f:
            audio_bytes = f.read()

        boundary = uuid.uuid4().hex
        body = (
            f"--{boundary}\r\n"
            f'Content-Disposition: form-data; name="audio"; filename="voice.wav"\r\n'
            f"Content-Type: audio/wav\r\n\r\n"
        ).encode("utf-8") + audio_bytes + f"\r\n--{boundary}--\r\n".encode("utf-8")

        headers = {
            "Content-Type": f"multipart/form-data; boundary={boundary}",
        }

        def _ask(tok: str):
            try:
                from imperal_mcp.pop import auth_headers as _pop_auth_headers
                hdrs = _pop_auth_headers(tok, "POST", "/v1/voice/stt", body, extra=headers)
            except ImportError:
                from webbee.http import bearer_headers
                hdrs = {**headers, **bearer_headers(tok)}
            req = urllib.request.Request(url, data=body, headers=hdrs, method="POST")
            with urllib.request.urlopen(req, timeout=60) as resp:
                return json.loads(resp.read().decode("utf-8"))
        try:
            try:
                res_data = _ask(token)
            except urllib.error.HTTPError as e:
                if e.code != 401 or not own_token:
                    raise
                res_data = _ask(_voice_token(force=True))     # the token was rotated meanwhile: one fresh one
            text = res_data.get("text", "")
            if text and text.strip():
                return text.strip()
        except urllib.error.HTTPError as e:
            LAST_VOICE_WHY = _VOICE_STATUS_WHY.get(e.code, f"the voice service answered {e.code}")
    except Exception as e:
        LAST_VOICE_WHY = f"the voice service could not be reached ({type(e).__name__})"

    # 2. Local Whisper CLI fallback (if available)
    if shutil.which("whisper"):
        try:
            res = subprocess.run(
                ["whisper", audio_path, "--output_format", "txt", "--output_dir", tempfile.gettempdir()],
                capture_output=True, text=True, timeout=60
            )
            base = os.path.splitext(os.path.basename(audio_path))[0]
            txt_file = os.path.join(tempfile.gettempdir(), f"{base}.txt")
            if os.path.exists(txt_file):
                t = open(txt_file, encoding="utf-8").read().strip()
                if t:
                    return t
        except Exception:
            pass

    return ""


def create_file_picker_dialog(
    workspace_path: str,
    on_attach: Callable[[str], None],
    on_close: Callable[[], None],
) -> Dialog:
    """Create File & Document Picker Dialog with responsive layout and native OS button."""
    items: List[str] = []
    try:
        entries = sorted(os.listdir(workspace_path))
        items = [e for e in entries if not e.startswith(".") and not e.startswith("__")][:15]
    except Exception:
        items = []

    def _pick_item(name: str):
        on_close()
        on_attach(name)

    def _pick_native():
        on_close()
        chosen = open_native_file_picker()
        if chosen:
            on_attach(chosen)

    file_buttons = []
    for item in items:
        ext = os.path.splitext(item)[1].lower()
        if ext in (".pdf",):
            icon = "📄 "
        elif ext in (".png", ".jpg", ".jpeg", ".webp", ".gif"):
            icon = "🖼️ "
        elif ext in (".docx", ".doc", ".xlsx", ".csv", ".txt", ".md", ".py"):
            icon = "📝 "
        else:
            icon = "📎 "
        file_buttons.append(
            make_clean_button(f"{icon}{item}", handler=lambda n=item: _pick_item(n))
        )

    action_buttons = [
        make_clean_button("📂 Browse Native OS Dialog...", handler=_pick_native),
        make_clean_button("✕ Cancel", handler=on_close),
    ]

    all_elements = file_buttons + action_buttons
    app = get_app_or_none()
    cols = app.output.get_size()[1] if (app and app.output) else 80
    dialog_width = Dimension(min=36, max=76, preferred=min(68, max(36, cols - 6)))

    return Dialog(
        title="Attach File / Document",
        body=HSplit(all_elements),
        buttons=[],
        width=dialog_width,
        modal=True,
    )


# what a recogniser returns for a recording with no speech in it (its own filler, not the person's words)
_NO_SPEECH = ("you", "thank you", "silence", ".")


def voice_outcome(text, seconds: int, why: str = "") -> tuple:
    """``(words to send, note for the person)``: the recognised words go to the agent; a recording nothing was
    recognised in is never sent -- the agent would get a message without the person's words (live 2026-11-17
    se268e3: "[Voice note: 7s audio -- audio recorded]" became the task's message). ``text`` None: recognition
    failed."""
    words = str(text or "").strip()
    if words and words.lower() not in _NO_SPEECH:
        return words, ""
    if why:
        return "", f"🎙️ nothing was sent: {why}."
    if text is None:
        return "", f"🎙️ the {seconds}s recording could not be recognised -- nothing was sent. Say it again or type it."
    return "", f"🎙️ no words were heard in the {seconds}s recording -- nothing was sent. Say it again or type it."


def create_mic_dialog(
    on_transcribe: Callable[[str], None],
    on_send_direct: Callable[[str], None],
    on_close: Callable[[], None],
    *,
    api_url: str = "",
    token: str = "",
    voice_dir: str = "",
    on_status: Optional[Callable[[str], None]] = None,
) -> Dialog:
    """Create Voice Recording (STT) dialog matching standard modal design with exactly 2 buttons: [▶ Send] and [✕ Cancel]."""
    import threading
    start_time = time.time()
    if not voice_dir:
        try:
            from webbee.config import Config
            cfg = Config.from_env()
            voice_dir = getattr(cfg, "voice_dir", "") or os.path.expanduser("~/.webbee/voice")
        except Exception:
            voice_dir = os.path.expanduser("~/.webbee/voice")
    os.makedirs(voice_dir, exist_ok=True)
    voice_filename = f"voice_{int(time.time())}.wav"
    voice_path = os.path.join(voice_dir, voice_filename)

    rec_proc: Optional[subprocess.Popen] = None
    sent = False

    try:
        args = get_system_audio_capture_args(voice_path)
        rec_proc = subprocess.Popen(args, stdin=subprocess.DEVNULL,
                                    stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
        _LIVE_RECORDERS.add(rec_proc)
    except Exception:
        pass

    def _anim_text():
        elapsed = max(1, int(time.time() - start_time))
        eqs = [" ▃▅▇▅▃ ", "▃▅▇▅▃ ▃", "▅▇▅▃ ▃▅", "▇▅▃ ▃▅▇", "▅▃ ▃▅▇▅"]
        frame = eqs[elapsed % len(eqs)]
        return [
            ("class:tb.mode.plan", f"\n  🎙️ Recording voice note: [ {frame} ]  Duration: {elapsed}s\n\n"),
            ("class:dialog.body", "  Click [▶ Send Voice Note] to transcribe and send to agent,\n"),
            ("class:dialog.body", "  or [✕ Cancel] to discard recording.\n"),
        ]

    anim_ctrl = FormattedTextControl(_anim_text)

    def _stop_rec() -> int:
        elapsed = max(1, int(time.time() - start_time))
        stop_recorder(rec_proc)
        return elapsed

    def _handle_send():
        nonlocal sent
        sent = True
        rec_seconds = _stop_rec()
        on_close()

        if on_status is not None:
            try:
                on_status("🎙️ transcribing voice note…")
            except Exception:
                pass

        def _worker():
            try:
                text = transcribe_audio_file(voice_path, api_url=api_url, token=token)
                def _apply():
                    if on_status is not None:
                        try:
                            on_status("")
                        except Exception:
                            pass
                    words, note = voice_outcome(text, rec_seconds, LAST_VOICE_WHY)
                    if words:
                        on_send_direct(words)
                    elif on_status is not None:
                        try:
                            on_status(note)
                        except Exception:
                            pass

                app = get_app_or_none()
                if app is not None and hasattr(app, "loop") and app.loop is not None and app.loop.is_running():
                    app.loop.call_soon_threadsafe(_apply)
                else:
                    _apply()
            except Exception:
                app = get_app_or_none()
                def _fail():
                    if on_status is not None:
                        try:
                            on_status(voice_outcome(None, rec_seconds)[1])
                        except Exception:
                            pass
                if app is not None and hasattr(app, "loop") and app.loop is not None and app.loop.is_running():
                    app.loop.call_soon_threadsafe(_fail)
                else:
                    _fail()
            finally:
                try:
                    if os.path.exists(voice_path):
                        os.remove(voice_path)
                except Exception:
                    pass

        t = threading.Thread(target=_worker, daemon=True)
        t.start()

    def _discard():
        if sent:
            return
        _stop_rec()
        try:
            if os.path.exists(voice_path):
                os.remove(voice_path)
        except Exception:
            pass

    def _handle_cancel():
        _discard()
        on_close()

    # EXACTLY TWO BUTTONS: Send and Cancel matching all other dialog layouts
    buttons = [
        make_clean_button("▶ Send Voice Note", handler=_handle_send),
        make_clean_button("✕ Cancel", handler=_handle_cancel),
    ]

    all_elements = [
        Window(anim_ctrl, height=4),
        HSplit(buttons),
    ]

    app = get_app_or_none()
    cols = app.output.get_size()[1] if (app and app.output) else 80
    dialog_width = Dimension(min=36, max=76, preferred=min(68, max(36, cols - 6)))

    dialog = Dialog(
        title="Voice Recording (STT)",
        body=HSplit(all_elements),
        buttons=[],
        width=dialog_width,
        modal=True,
    )
    # The host calls dispose() whenever the dialog goes away (Esc, another modal) -- not only
    # via the two buttons -- so the microphone is never left recording.
    dialog.dispose = _discard
    return dialog


def create_session_menu_dialog(
    current_remote: str,
    on_set_remote: Callable[[str], None],
    on_reset_conversation: Callable[[], None],
    on_close: Callable[[], None],
) -> Dialog:
    """Create Session Actions & Remote Routing dialog with full responsive layout."""
    rem = (current_remote or "off").lower()
    t_tg = "● Telegram (Active)" if rem == "tg" else "○ Route to Telegram"
    t_pan = "● Web Panel (Active)" if rem == "panel" else "○ Route to Web Panel"
    t_both = "● Both (TG + Panel)" if rem == "both" else "○ Route to Both (TG + Panel)"
    t_off = "● Off (Terminal Only)" if rem == "off" else "○ Disable Remote (Local Only)"

    def _do_rem(mode: str):
        on_close()
        on_set_remote(mode)

    buttons = [
        make_clean_button(t_tg, handler=lambda: _do_rem("tg")),
        make_clean_button(t_pan, handler=lambda: _do_rem("panel")),
        make_clean_button(t_both, handler=lambda: _do_rem("both")),
        make_clean_button(t_off, handler=lambda: _do_rem("off")),
        make_clean_button("🔄 Reset Conversation Context", handler=on_reset_conversation),
        make_clean_button("✕ Close Menu", handler=on_close),
    ]

    app = get_app_or_none()
    cols = app.output.get_size()[1] if (app and app.output) else 80
    dialog_width = Dimension(min=36, max=76, preferred=min(68, max(36, cols - 6)))

    return Dialog(
        title="Session Actions & Remote Routing",
        body=HSplit(buttons),
        buttons=[],
        width=dialog_width,
        modal=True,
    )

def create_telegram_connect_dialog(
    current_remote: str = "off",
    on_set_remote: Optional[Callable[[str], None]] = None,
    on_reset_conversation: Optional[Callable[[], None]] = None,
    on_close: Optional[Callable[[], None]] = None,
) -> Dialog:
    """Create Telegram connect alias dialog for backwards compatibility."""
    return create_session_menu_dialog(
        current_remote=current_remote,
        on_set_remote=on_set_remote or (lambda m: None),
        on_reset_conversation=on_reset_conversation or (lambda: None),
        on_close=on_close or (lambda: None),
    )


def create_room_dialog(
    state,
    *,
    on_join: Callable[[str, str], None],
    on_leave: Callable[[str], None],
    on_create: Callable[[str, str], None],
    on_close: Callable[[], None],
    on_refresh: Optional[Callable[[], None]] = None,
    lang: Optional[str] = None,
) -> Dialog:
    """Create Tandem Rooms management dialog (open / join with role / leave).

    Security invariant (team-work-spec-v2 §12.13.1):
        Buttons invoke human UI callbacks only; nothing here is exposed as a model tool.
    """
    from prompt_toolkit.layout.containers import DynamicContainer
    from webbee.i18n import t
    from webbee.rooms import ROOM_ROLES, role_label

    view = {"mode": "list", "err": ""}
    name_field = TextArea(multiline=False, height=1, style="class:dialog.body")
    goal_field = TextArea(multiline=False, height=1, style="class:dialog.body")
    # Cache built containers by state snapshot so prompt_toolkit's renderer and
    # walk_through_modal_area() see the EXACT SAME Window/HoverButton instances.
    # Rebuilding widgets inside DynamicContainer on every call caused clicks to
    # miss the modal window set and return NotImplemented.
    _cache: dict = {"list_key": None, "list_box": None, "create_key": None, "create_box": None}

    def _invalidate():
        app = get_app_or_none()
        if app is not None:
            app.invalidate()

    def _focus_first_in(container) -> None:
        app = get_app_or_none()
        if app is not None:
            try:
                app.layout.focus(container)
            except Exception:
                pass
            app.invalidate()

    def _do_join(room_id: str, role: str):
        on_close()
        on_join(room_id, role)

    def _do_leave(room_id: str):
        on_close()
        on_leave(room_id)

    def _do_refresh():
        if on_refresh is not None:
            on_refresh()
        _invalidate()

    def _open_create():
        view["mode"] = "create"
        view["err"] = ""
        name_field.text = ""
        goal_field.text = ""
        _focus_first_in(name_field)

    def _back_to_list():
        view["mode"] = "list"
        view["err"] = ""
        _focus_first_in(_get_list_body())

    def _submit_create():
        from webbee.rooms import sanitize_room_id
        room_name = (name_field.text or "").strip()
        room_goal = (goal_field.text or "").strip()
        if not room_name or not sanitize_room_id(room_name):
            view["err"] = t("room_name_label", lang=lang)
            _invalidate()
            return
        on_close()
        on_create(room_name, room_goal)

    def _list_snapshot_key():
        rooms = getattr(state, "rooms", None) or []
        in_rooms = getattr(state, "in_rooms", None) or []
        return (
            getattr(state, "available", None),
            int(getattr(state, "version", 0) or 0),
            str(getattr(state, "error", "") or ""),
            tuple((str(r.get("id") or ""), str(r.get("name") or ""), str(r.get("goal") or "")) for r in rooms[:10]),
            tuple((str(r.get("room") or ""), str(r.get("role") or "")) for r in in_rooms),
            lang,
        )

    def _get_list_body() -> Container:
        key = _list_snapshot_key()
        if _cache["list_box"] is not None and _cache["list_key"] == key:
            return _cache["list_box"]

        rows: List[Container] = []
        err = str(getattr(state, "error", "") or "").strip()
        if err:
            rows.append(Label(text=f"⚠ {err}", style="class:tb.consent"))

        available = getattr(state, "available", None)
        if available is False:
            rows.append(Label(text=t("room_unavailable", lang=lang), style="class:dialog.body"))
            btns = []
            if on_refresh is not None:
                btns.append(make_clean_button("↻", handler=_do_refresh, width=6))
            btns.append(make_clean_button(t("room_close_btn", lang=lang), handler=on_close))
            rows.append(VSplit(btns, padding=1))
            box = HSplit(rows)
            _cache["list_key"] = key
            _cache["list_box"] = box
            return box

        in_rooms = getattr(state, "in_rooms", None) or []
        in_by_room = {
            str(r.get("room") or ""): str(r.get("role") or "")
            for r in in_rooms
        }
        rooms = list(getattr(state, "rooms", None) or [])

        if not rooms:
            msg_key = "room_loading" if available is None else "room_empty_list"
            rows.append(Label(text=t(msg_key, lang=lang), style="class:dialog.body"))
        else:
            for rm in rooms[:10]:
                rid = str(rm.get("id") or "")
                rname = str(rm.get("name") or rid or "?")
                rgoal = str(rm.get("goal") or "").strip()
                cur_role = in_by_room.get(rid, "")
                if cur_role:
                    hdr = f"● {rname} ({role_label(cur_role, lang=lang)})"
                else:
                    hdr = f"○ {rname}"
                if rgoal:
                    short_goal = rgoal if len(rgoal) <= 36 else rgoal[:35] + "…"
                    hdr = f"{hdr} — {short_goal}"
                rows.append(Label(text=hdr, style="class:dialog.body"))

                role_btns = []
                for r in ROOM_ROLES:
                    lbl = role_label(r, lang=lang)
                    btn_text = f"● {lbl}" if cur_role == r else lbl
                    role_btns.append(
                        make_clean_button(btn_text, handler=lambda _id=rid, _role=r: _do_join(_id, _role))
                    )
                if cur_role:
                    role_btns.append(
                        make_clean_button(t("room_leave_btn", lang=lang), handler=lambda _id=rid: _do_leave(_id))
                    )
                rows.append(VSplit(role_btns, padding=1))

        footer_btns = [make_clean_button(t("room_new_btn", lang=lang), handler=_open_create)]
        if on_refresh is not None:
            footer_btns.append(make_clean_button("↻", handler=_do_refresh, width=6))
        footer_btns.append(make_clean_button(t("room_close_btn", lang=lang), handler=on_close))
        rows.append(VSplit(footer_btns, padding=1))
        box = HSplit(rows)
        _cache["list_key"] = key
        _cache["list_box"] = box
        return box

    def _get_create_body() -> Container:
        key = (view["err"], lang)
        if _cache["create_box"] is not None and _cache["create_key"] == key:
            return _cache["create_box"]
        rows: List[Container] = [
            Label(text=t("room_create_title", lang=lang), style="class:home.heading"),
            Label(text=t("room_name_label", lang=lang), style="class:dialog.body"),
            name_field,
            Label(text=t("room_goal_label", lang=lang), style="class:dialog.body"),
            goal_field,
        ]
        if view["err"]:
            rows.append(Label(text=f"⚠ {view['err']}", style="class:tb.consent"))
        rows.append(
            VSplit(
                [
                    make_clean_button(t("room_create_btn", lang=lang), handler=_submit_create),
                    make_clean_button(t("room_back_btn", lang=lang), handler=_back_to_list),
                    make_clean_button(t("room_close_btn", lang=lang), handler=on_close),
                ],
                padding=1,
            )
        )
        box = HSplit(rows)
        _cache["create_key"] = key
        _cache["create_box"] = box
        return box

    body = DynamicContainer(lambda: _get_create_body() if view["mode"] == "create" else _get_list_body())

    app = get_app_or_none()
    cols = app.output.get_size()[1] if (app and app.output) else 80
    dialog_width = Dimension(min=42, max=82, preferred=min(74, max(42, cols - 6)))

    dlg = Dialog(
        title=t("room_modal_title", lang=lang),
        body=body,
        buttons=[],
        width=dialog_width,
        modal=True,
    )
    dlg.container = _HoverClearContainer(dlg.container)
    return dlg
