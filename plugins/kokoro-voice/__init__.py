"""Hermes bundled providers for the local Kokoro and faster-whisper sidecar.

Two sidecars are supported, chosen by HERMES_KOKORO_SIDECAR_URL:

* the Fleet Kokoro sidecar (``http://voice:8126``): ``/tts``, ``/stt`` and
  ``/healthz`` with an ``X-Voice-Token`` header; speech and transcription;
* an OpenAI-compatible Kokoro server such as the CPU build of Kokoro-FastAPI,
  named by a URL ending in ``/v1`` (``http://voice:8880/v1``):
  ``/v1/audio/speech`` with a bearer token and ``/health``; speech only, so
  transcription reports itself unavailable instead of falling back anywhere.

Streaming speech: a Fleet sidecar whose ``/healthz`` lists ``"pcm"`` in
``formats`` streams raw 24 kHz PCM from ``/tts``, so Hermes' streaming voice
path (CLI/TUI speaker, desktop read-aloud) starts speaking on the first
rendered batch. An older sidecar, or an OpenAI-compatible server, leaves
``streams_pcm`` false and Hermes keeps whole-file ``synthesize()``.

Reply audio (opt-in): the official Hermes apps have no per-message play button, and Hermes
never speaks ``voice.auto_tts`` for an app chat. With
``plugins.config.kokoro-voice.reply_audio.enabled: true`` a ``transform_llm_output`` hook
(registered without ``hold_stream``, so text still streams) appends a Kokoro clip of the
reply as a bare ``MEDIA:<path>`` line. See ``README.md``.
"""
from __future__ import annotations

import http.client
import json
import logging
import mimetypes
import os
import re
import threading
import time
import uuid
import urllib.error
import urllib.parse
import urllib.request
from pathlib import Path
from typing import Any, Dict, Iterator, List, Optional

from hermes_sdk import HookContext, ModelOutput, Plugin
from hermes_sdk.hooks import model
from hermes_sdk.platform import is_silent, strip_silence_marker
from hermes_sdk.providers import TranscriptionProvider, TTSProvider

plugin = Plugin()

DEFAULT_VOICE = "af_heart"
DEFAULT_SPEED = 1.1
PCM_SAMPLE_RATE = 24000
# How long a /healthz answer about PCM support is trusted. Hermes reads
# streams_pcm each time a reply starts; this keeps that to one probe a minute.
_CAPABILITY_TTL_S = 60.0
# The sidecar runs one synthesis at a time with a short queue, and Hermes
# prefetches up to three sentences, so a "busy" answer is retried briefly.
_BUSY_RETRY_DELAYS_S = (0.25, 0.5, 1.0, 2.0)
logger = logging.getLogger(__name__)
_capability_lock = threading.Lock()
_capability: Dict[str, Any] = {"key": None, "at": 0.0, "pcm": False}


def _base_url() -> str:
    raw = os.environ.get("HERMES_KOKORO_SIDECAR_URL", "").strip()
    if not raw:
        raise RuntimeError("HERMES_KOKORO_SIDECAR_URL is not set")
    parsed = urllib.parse.urlparse(raw)
    if (
        parsed.scheme not in {"http", "https"}
        or not parsed.hostname
        or parsed.username
        or parsed.password
    ):
        raise RuntimeError("HERMES_KOKORO_SIDECAR_URL must be an http(s) host URL")
    return raw.rstrip("/")


def _openai_compatible() -> bool:
    """An OpenAI-compatible Kokoro server is named by a URL ending in /v1."""
    return urllib.parse.urlparse(_base_url()).path.rstrip("/").endswith("/v1")


def _token() -> str:
    token = os.environ.get("HERMES_KOKORO_SIDECAR_TOKEN", "").strip()
    if not token:
        raise RuntimeError("HERMES_KOKORO_SIDECAR_TOKEN is not loaded")
    return token


def _health() -> Dict[str, Any]:
    """Sidecar health as the Fleet sidecar reports it: ``ok``, ``tts`` and ``stt``."""
    if _openai_compatible():
        root = _base_url()[: -len("/v1")]
        with urllib.request.urlopen(root + "/health", timeout=3) as response:
            healthy = json.loads(response.read().decode("utf-8")).get("status") == "healthy"
        return {"ok": healthy, "tts": healthy, "stt": False}
    with urllib.request.urlopen(_base_url() + "/healthz", timeout=3) as response:
        return json.loads(response.read().decode("utf-8"))


def _request(path: str, body: bytes, content_type: str) -> urllib.request.Request:
    return urllib.request.Request(
        _base_url() + path,
        data=body,
        method="POST",
        headers={"Content-Type": content_type,
                 **({"Authorization": "Bearer " + _token()} if _openai_compatible() else {"X-Voice-Token": _token()})},
    )


def _post(path: str, body: bytes, content_type: str, timeout: float = 90.0) -> tuple[int, bytes]:
    with urllib.request.urlopen(_request(path, body, content_type), timeout=timeout) as response:
        return response.status, response.read()


def _sidecar_streams_pcm() -> bool:
    """Whether the configured Fleet sidecar advertises PCM on ``/healthz``.

    Cached per sidecar URL for a minute and safe to call from any thread. Any
    failure reads as "no": Hermes then keeps whole-file synthesis.
    """
    try:
        if _openai_compatible():
            return False
        key = _base_url()
    except Exception:
        return False
    now = time.monotonic()
    with _capability_lock:
        if _capability["key"] == key and now - _capability["at"] < _CAPABILITY_TTL_S:
            return bool(_capability["pcm"])
    try:
        health = _health()
        formats = health.get("formats")
        pcm = bool(
            health.get("ok") and health.get("tts")
            and isinstance(formats, list) and "pcm" in formats
            and health.get("pcmSampleRate", PCM_SAMPLE_RATE) == PCM_SAMPLE_RATE
        )
    except Exception:
        pcm = False
    with _capability_lock:
        _capability.update(key=key, at=now, pcm=pcm)
    return pcm


def _forget_capability() -> None:
    with _capability_lock:
        _capability.update(key=None, at=0.0, pcm=False)


def _error_reason(exc: urllib.error.HTTPError) -> str:
    try:
        return str(json.loads(exc.read().decode("utf-8", errors="replace")).get("reason") or "")
    except Exception:
        return ""


class KokoroProvider(TTSProvider):
    @property
    def name(self) -> str:
        return "kokoro"

    @property
    def display_name(self) -> str:
        return "Kokoro + Misaki (local sidecar)"

    @property
    def voice_compatible(self) -> bool:
        return True

    def is_available(self) -> bool:
        try:
            health = _health()
            return bool(health.get("ok") and health.get("tts"))
        except Exception:
            return False

    def list_voices(self) -> List[Dict[str, Any]]:
        return [
            {"id": "af_heart", "display": "Heart (US female)", "language": "en-US", "gender": "female"},
            {"id": "af_bella", "display": "Bella (US female)", "language": "en-US", "gender": "female"},
            {"id": "am_michael", "display": "Michael (US male)", "language": "en-US", "gender": "male"},
            {"id": "bf_emma", "display": "Emma (UK female)", "language": "en-GB", "gender": "female"},
            {"id": "bm_george", "display": "George (UK male)", "language": "en-GB", "gender": "male"},
        ]

    def default_voice(self) -> Optional[str]:
        return os.environ.get("HERMES_KOKORO_VOICE", DEFAULT_VOICE)

    def get_setup_schema(self) -> Dict[str, Any]:
        return {"name": self.display_name, "badge": "local", "tag": "Hermes-owned Kokoro ONNX service", "env_vars": []}

    @property
    def streams_pcm(self) -> bool:
        return _sidecar_streams_pcm()

    @property
    def stream_sample_rate(self) -> Optional[int]:
        return PCM_SAMPLE_RATE if _sidecar_streams_pcm() else None

    def _voice_and_rate(self, voice: Optional[str], speed: Optional[float]) -> tuple[str, float]:
        chosen = voice or self.default_voice() or DEFAULT_VOICE
        return chosen, max(0.5, min(2.0, float(DEFAULT_SPEED if speed is None else speed)))

    def stream(self, text: str, *, voice: Optional[str] = None, model: Optional[str] = None,
               format: str = "opus", speed: Optional[float] = None, **_: Any) -> Iterator[bytes]:
        """Yield raw 24 kHz int16 little-endian mono PCM as the sidecar renders it.

        Thread-safe: every call opens its own connection, and the only shared
        state is the locked capability cache. Raises on any failure, including
        a body cut short mid-reply, so Hermes never plays a silently truncated
        sentence as if it were whole.
        """
        if format != "pcm" or _openai_compatible():
            raise NotImplementedError("the Kokoro sidecar streams raw PCM only")
        chosen, rate = self._voice_and_rate(voice, speed)
        body = json.dumps({"text": text, "voice": chosen, "speed": rate, "format": "pcm"}).encode()
        response = None
        for delay in (*_BUSY_RETRY_DELAYS_S, None):
            try:
                response = urllib.request.urlopen(_request("/tts", body, "application/json"), timeout=90.0)
                break
            except urllib.error.HTTPError as exc:
                reason = _error_reason(exc)
                exc.close()
                if exc.code == 503 and reason == "busy" and delay is not None:
                    time.sleep(delay)
                    continue
                if exc.code == 400 and reason == "unsupported-format":
                    # The sidecar was swapped for one without PCM; stop
                    # offering streaming until /healthz says otherwise.
                    _forget_capability()
                raise RuntimeError(f"Kokoro sidecar refused PCM speech ({exc.code} {reason or 'error'})") from None
        with response:
            content_type = response.headers.get("Content-Type", "")
            sample_rate = response.headers.get("X-Voice-Sample-Rate", "")
            if response.status != 200 or not content_type.startswith("audio/pcm") or sample_rate != str(PCM_SAMPLE_RATE):
                _forget_capability()
                raise RuntimeError("Kokoro sidecar returned no 24 kHz PCM stream")
            carry = b""
            try:
                while True:
                    block = response.read1(65536)
                    if not block:
                        break
                    block = carry + block
                    # int16 samples: never hand Hermes half a sample.
                    cut = len(block) - (len(block) % 2)
                    carry = block[cut:]
                    if cut:
                        yield block[:cut]
            except http.client.IncompleteRead:
                raise RuntimeError("Kokoro sidecar PCM stream ended early") from None
            if carry:
                raise RuntimeError("Kokoro sidecar PCM stream ended mid-sample")

    def render_ogg(self, text: str, *, voice: Optional[str] = None, speed: Optional[float] = None,
                   timeout: float = 90.0) -> bytes:
        """Ogg/Opus bytes for ``text`` from the configured sidecar (raises on any failure)."""
        chosen, rate = self._voice_and_rate(voice, speed)
        if _openai_compatible():
            # "opus" is Ogg Opus, which Telegram voice notes require.
            body = json.dumps({"model": "kokoro", "input": text, "voice": chosen, "speed": rate,
                               "response_format": "opus"}).encode()
            status, audio = _post("/audio/speech", body, "application/json", timeout=timeout)
        else:
            body = json.dumps({"text": text, "voice": chosen, "speed": rate, "format": "ogg"}).encode()
            status, audio = _post("/tts", body, "application/json", timeout=timeout)
        if status != 200 or not audio.startswith(b"OggS"):
            raise RuntimeError("Kokoro sidecar returned invalid audio")
        return audio

    def synthesize(self, text: str, output_path: str, *, voice: Optional[str] = None, speed: Optional[float] = None, **_: Any) -> str:
        audio = self.render_ogg(text, voice=voice, speed=speed)
        target = Path(output_path).with_suffix(".ogg")
        target.parent.mkdir(parents=True, exist_ok=True)
        target.write_bytes(audio)
        return str(target)


class KokoroSidecarSTTProvider(TranscriptionProvider):
    @property
    def name(self) -> str:
        return "kokoro_sidecar"

    @property
    def display_name(self) -> str:
        return "Faster-Whisper (local voice sidecar)"

    def is_available(self) -> bool:
        try:
            return bool(_health().get("ok") and _health().get("stt"))
        except Exception:
            return False

    def list_models(self) -> List[Dict[str, Any]]:
        return [{"id": "faster-whisper-base", "display": "Faster-Whisper Base (local GPU)", "languages": ["en"]}]

    def default_model(self) -> Optional[str]:
        return "faster-whisper-base"

    def get_setup_schema(self) -> Dict[str, Any]:
        return {"name": self.display_name, "badge": "local", "tag": "GPU faster-whisper via Hermes voice sidecar", "env_vars": []}

    def transcribe(self, file_path: str, *, language: Optional[str] = None, **_: Any) -> Dict[str, Any]:
        try:
            if _openai_compatible():
                return {"success": False, "transcript": "", "provider": self.name,
                        "error": "this Kokoro server has no transcription; use the Fleet Kokoro sidecar"}
            source = Path(file_path)
            audio = source.read_bytes()
            if not audio:
                return {"success": False, "transcript": "", "provider": self.name, "error": "Audio file is empty"}
            boundary = "----HermesKokoro" + uuid.uuid4().hex
            mime = mimetypes.guess_type(source.name)[0] or "application/octet-stream"
            filename = Path(source.name).name.replace('"', "").replace("\r", "").replace("\n", "") or "audio"
            parts = [
                f"--{boundary}\r\nContent-Disposition: form-data; name=\"audio\"; filename=\"{filename}\"\r\nContent-Type: {mime}\r\n\r\n".encode(),
                audio,
            ]
            if language:
                parts.append(f"\r\n--{boundary}\r\nContent-Disposition: form-data; name=\"language\"\r\n\r\n{language}".encode())
            parts.append(f"\r\n--{boundary}--\r\n".encode())
            status, payload = _post("/stt", b"".join(parts), f"multipart/form-data; boundary={boundary}", timeout=120)
            data = json.loads(payload.decode("utf-8", errors="replace"))
            transcript = str(data.get("text") or "").strip()
            if status != 200 or not transcript:
                return {"success": False, "transcript": "", "provider": self.name, "error": str(data.get("error") or "No transcript returned")}
            return {"success": True, "transcript": transcript, "provider": self.name}
        except Exception as exc:
            return {"success": False, "transcript": "", "provider": self.name, "error": f"{type(exc).__name__}: {exc}"}


# --- Reply audio -------------------------------------------------------------------------

PLUGIN_ID = "kokoro-voice"
# Surfaces that are a human app chat. ``agent.platform`` of a Desktop or mobile app session is the
# frozen launch policy's platform, ``desktop``; Telegram, Slack, A2A, cron, Kanban, sub-agents and
# the CLI/TUI carry their own names and are never in this set.
APP_PLATFORMS = frozenset({"desktop"})
DEFAULT_MAX_SECONDS = 60
# Client kinds (``turn_client()["kind"]``, a label the client declares) that get a clip. ``unknown``
# is a client that announced no kind. Hermes Desktop announces ``desktop`` (``webapp`` behind the
# browser bridge) and has its own Read aloud, so it is off by default; the mobile app is on.
CLIENT_KINDS = frozenset({"mobile", "desktop", "webapp", "tui", "unknown"})
DEFAULT_CLIENTS = frozenset({"mobile", "unknown"})
MIN_MAX_SECONDS = 5
MAX_MAX_SECONDS = 120
# Kokoro at the plugin's default speed speaks about two and a half words a second.
WORDS_PER_SECOND = 2.5
# Hard bound on the whole synthesis: the hook never delays the text reply longer than this.
SYNTH_TIMEOUT_S = 20.0
_AUDIO_MEDIA_RE = re.compile(r"MEDIA:\s*\S*\.(?:ogg|opus|mp3|wav|m4a|aac|flac)\b", re.IGNORECASE)
_SENTENCE_END_RE = re.compile(r"[.!?][\"')\]]*(?=\s|$)")


def _reply_audio_settings() -> tuple[bool, int, frozenset[str]]:
    """``(enabled, max_seconds, clients)`` from ``plugins.config.kokoro-voice.reply_audio``; off by default.

    SDK gap: ``ctx.services.settings`` reads ``plugins.entries.<id>``, not ``plugins.config.<id>`` where
    this setting lives, so it would read as off. Hermes' own reader is on its supported-import list."""
    try:
        from hermes_cli.config import load_config_readonly

        plugins = (load_config_readonly() or {}).get("plugins") or {}
        block = ((plugins.get("config") or {}).get(PLUGIN_ID) or {}).get("reply_audio")
    except Exception:
        return False, DEFAULT_MAX_SECONDS, DEFAULT_CLIENTS
    if not isinstance(block, dict) or block.get("enabled") is not True:
        return False, DEFAULT_MAX_SECONDS, DEFAULT_CLIENTS
    clients = DEFAULT_CLIENTS
    raw_clients = block.get("clients")
    if isinstance(raw_clients, (list, tuple)):
        named = {str(item).strip().lower() for item in raw_clients} & CLIENT_KINDS
        if named:
            clients = frozenset(named)
    raw = block.get("max_seconds", DEFAULT_MAX_SECONDS)
    if isinstance(raw, bool) or not isinstance(raw, (int, float)):
        return True, DEFAULT_MAX_SECONDS, clients
    return True, int(min(MAX_MAX_SECONDS, max(MIN_MAX_SECONDS, raw))), clients


def _turn_client_kind(ctx: HookContext) -> str:
    """The declared kind of the client that submitted this turn, ``unknown`` when it named none.
    A self-declared label (never authentication); here it only decides whether a clip is useful."""
    try:
        client = ctx.session.turn_client
        kind = str((client.kind if client is not None else "") or "").strip().lower()
        return kind if kind in CLIENT_KINDS else "unknown"
    except Exception:
        return "unknown"


def _is_machinery_turn(ctx: HookContext) -> bool:
    """True when Hermes itself started this turn (a Kanban wake, a background process notice, an async
    delegation result) or core cannot say who did. Core names the producer as ``turn_origin``; a
    turn a person submitted has none. Fails closed: with no answer the reply is left untouched."""
    try:
        return ctx.session.turn_origin is not None
    except Exception:
        return True


def _is_silent_reply(text: str) -> bool:
    """True for a bare silence marker (``[SILENT]``, ``NO_REPLY``) or a reply closed by one: core
    suppresses the first outright and strips the second, and either stops matching once a ``MEDIA:``
    line follows it. Uses core's own detector; fails closed when it is unavailable."""
    try:
        return is_silent(text) or strip_silence_marker(text) != text
    except Exception:
        return True


def _is_voice_turn() -> bool:
    """True when the executing turn is spoken (voice mode or a live voice call): the app already
    speaks that reply, so a second clip would be a duplicate.

    SDK gap: ``ctx.session`` has no voice flag and its ``surface`` is not ``voice-live`` in a live call,
    so this still reads the turn's surface from a Hermes module that is not on the supported list."""
    try:
        from gateway import session_surface

        committed = session_surface._surface_turn.get() or {}
        return bool(committed.get("voice_turn")) or committed.get("surface") == "voice-live"
    except Exception:
        return False


def _cap_for_speech(text: str, max_seconds: int) -> str:
    """The head of ``text`` that fits ``max_seconds`` of speech, cut at a sentence end when one
    falls in the second half of the budget, else at a word boundary."""
    limit = max(1, int(max_seconds * WORDS_PER_SECOND))
    words = list(re.finditer(r"\S+", text))
    if len(words) <= limit:
        return text.strip()
    head = text[: words[limit - 1].end()]
    ends = [m.end() for m in _SENTENCE_END_RE.finditer(head)]
    if ends and ends[-1] >= len(head) // 2:
        return head[: ends[-1]].strip()
    return head.strip()


def _output_dir() -> Path:
    """The profile's audio output directory, the one ``text_to_speech`` writes into.

    SDK gap: ``ctx.services.media_dir("audio")`` is ``cache/generated/audio``, which Hermes never
    cleans up; here it deletes files older than a day. ``hermes_constants`` is on the supported-import list."""
    from hermes_constants import get_hermes_dir

    return Path(get_hermes_dir("cache/audio", "audio_cache"))


def _render_within(text: str, timeout: float) -> bytes | None:
    """Ogg bytes for ``text`` or None, never taking longer than ``timeout`` seconds in total."""
    outcome: Dict[str, Any] = {}

    def _work() -> None:
        try:
            outcome["audio"] = KokoroProvider().render_ogg(text, timeout=timeout)
        except Exception as exc:
            outcome["error"] = type(exc).__name__

    worker = threading.Thread(target=_work, name="kokoro-reply-audio", daemon=True)
    worker.start()
    worker.join(timeout)
    if worker.is_alive():
        logger.warning("%s: reply audio timed out after %gs; the text reply is unchanged", PLUGIN_ID, timeout)
        return None
    if "error" in outcome:
        logger.warning("%s: reply audio failed (%s); the text reply is unchanged", PLUGIN_ID, outcome["error"])
        return None
    return outcome.get("audio")


# No hold_stream: the text streams as usual and the audio tag is appended after it.
@plugin.on(model.output)
def reply_audio_transform(ctx: HookContext, event: ModelOutput) -> str | None:
    """``transform_llm_output``: append a Kokoro clip of an app chat's reply, or return None.

    A pure append (``response_text`` is the prefix of the result), so the text a client already
    streamed stays valid and only the audio tag follows. Every skip and every failure returns
    None, which leaves the reply untouched.
    """
    try:
        response_text = event.response_text
        enabled, max_seconds, clients = _reply_audio_settings()
        if not enabled or event.platform.strip().lower() not in APP_PLATFORMS:
            return None
        if _is_machinery_turn(ctx):
            return None
        if _turn_client_kind(ctx) not in clients:
            return None
        if not response_text.strip():
            return None
        if _is_silent_reply(response_text):
            return None
        if "[[audio_as_voice]]" in response_text or _AUDIO_MEDIA_RE.search(response_text):
            return None
        if _is_voice_turn():
            return None
        # SDK gap: no public spoken-text clean-up. This is the one ``text_to_speech`` uses.
        from speech.synthesis.text_normalize import prepare_spoken_text

        spoken = _cap_for_speech(prepare_spoken_text(response_text, max_chars=None), max_seconds)
        if not spoken:
            return None
        audio = _render_within(spoken, SYNTH_TIMEOUT_S)
        if not audio:
            return None
        target = _output_dir() / f"reply_{time.strftime('%Y%m%d_%H%M%S')}_{uuid.uuid4().hex[:8]}.ogg"
        target.parent.mkdir(parents=True, exist_ok=True)
        target.write_bytes(audio)
        return f"{response_text}\n\nMEDIA:{target}"
    except Exception as exc:  # a reply is never lost to its audio
        logger.warning("%s: reply audio skipped (%s)", PLUGIN_ID, type(exc).__name__)
        return None


plugin.provider(KokoroProvider())
plugin.provider(KokoroSidecarSTTProvider())
