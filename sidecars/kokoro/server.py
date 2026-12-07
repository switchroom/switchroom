#!/usr/bin/env python3
"""
Local GPU speech sidecar — STT (PR-B2) + TTS (PR-C1).

A tiny HTTP server that wraps `faster-whisper` (CTranslate2) for local,
on-GPU speech-to-text AND `kokoro-onnx` (Kokoro) for local
text-to-speech. It exists so the fleet can transcribe inbound voice
notes and synthesize spoken replies WITHOUT a third-party API key
(vision #3 subscription-honest) and WITHOUT depending on cloud
reachability (vision #4 always-available), WHEN the host has a usable
GPU (the PR-B1 `engine='local'` verdict).

One sidecar, two endpoints, one port (8126). STT and TTS each get their
OWN concurrency lane so a synth never serializes behind a transcribe.

English G2P (heteronyms)
------------------------
By default (VOICE_TTS_G2P=misaki) the TTS path runs misaki's POS-aware
English grapheme→phoneme conversion in-process and feeds the resulting
phoneme string to Kokoro with is_phonemes=True. This fixes English
heteronyms Kokoro's built-in espeak phonemizer mispronounces because
espeak is not part-of-speech aware — e.g. the verb "live" /lˈɪv/ vs the
adjective "live" /lˈaɪv/, or "read" present /ɹˈid/ vs past /ɹˈɛd/. It is
NOT a blanket heteronym fix: "lead" is a KNOWN GAP (#4270) — misaki's
lexicon holds it as a plain string /lˈid/ (not a POS-keyed entry), so
the metal ("made of lead", should be /lˈɛd/) comes out as "leed" in every
sense, and no POS model can split it (the metal and the leed-nouns "took
the lead" are both NN). Pinned explicitly in the Dockerfile.voice build
guard and test_g2p.py's xfail. It is
a strict ENHANCEMENT: misaki is loaded in its own try/except beside the
Kokoro model, and any failure (or VOICE_TTS_G2P=espeak, or a non-English
locale) leaves _g2p None so synthesis degrades to today's espeak path
with the sidecar fully healthy. VOICE_TTS_G2P=espeak is the rollback
lever — no image rebuild. See _load_tts / _phonemize_piece / _run_synthesis.
misaki also accepts a per-word phoneme override via `[word](/phonemes/)`
markup, and THAT IS NOW WIRED: docker/voice-sidecar/overrides.json is a
reviewed table of words misaki gets wrong for this fleet (Postgres, Redis,
…), validated against Kokoro's vocabulary at load and applied inside
_phonemize_piece — i.e. downstream of everything the gateway does, so no
gateway pass can strip it. See _load_tts / text_normalize.apply_overrides.

Token normalisation (Stage B)
-----------------------------
The sidecar — not the gateway — decides how a token is SPOKEN: "90s" →
"ninety seconds", "$1.6M" → "one point six million dollars", "#4661" →
"hash 4661". That lives in text_normalize.py and runs in _run_synthesis
immediately before the text is split into pieces, so every caller of
POST /tts gets it, including callers that never went through the gateway.
The HTTP boundary is unchanged and byte-preserving: callers send the text
they mean, digits and all. VOICE_TTS_NORMALIZE=0 is the kill switch
(byte-identical passthrough); it is INDEPENDENT of VOICE_TTS_G2P=espeak,
which is the phonemizer rollback lever.

HTTP contract
-------------
  POST /stt   multipart: audio=<bytes>, optional language=<iso-639-1>
              header:    X-Voice-Token: <shared secret>
              → 200 { ok: true,  text, language?, durationMs, audioSeconds }
              → 4xx/5xx { ok: false, reason, detail }
  POST /tts   json: { text: str (ANY length), voice?: str, speed?: float, format?: "ogg"|"pcm" }
              speed is clamped to 0.5–2.0; absent/invalid → 1.0 (today's default).
              header:    X-Voice-Token: <shared secret>
              → 200 audio/ogg  (ONE continuous OGG/Opus stream, mono — ready
                for Telegram sendVoice, which REQUIRES OGG/Opus). Text of any
                length is chunked to VOICE_TTS_MAX_CHARS pieces internally,
                then each piece's PHONEME string is chunked to
                VOICE_TTS_MAX_PHONEMES so Kokoro never hard-slices it,
                each synthesized on the GPU, and re-joined into a SINGLE file.
                Response headers: X-Voice-Duration-Ms, X-Voice-Audio-Seconds,
                X-Voice-Voice, and the #4695 degradation counters
                X-Voice-Hard-Cuts / X-Voice-Unchunked-Pieces — both ALWAYS
                sent, "0" on a clean run, so an absent header means an old
                sidecar rather than a clean request.
              → 200 audio/pcm (format "pcm"): raw 24kHz int16 little-endian
                mono, chunked transfer, one block per synthesized phoneme
                batch as soon as it renders, so playback can start before
                the rest of the text is synthesized. Same pieces, voice and
                speed as the OGG path. Headers X-Voice-Sample-Rate and
                X-Voice-Voice; the degradation counters are not known until
                the end, so they stay in the log. A failure after the first
                block ends the body without the closing chunk (the client
                sees a truncated read, never a clean short reply).
              → 4xx/5xx { ok: false, reason, detail }
  GET  /tts/unknown-words?days=7&limit=25
              header:    X-Voice-Token: <shared secret>
              → 200 { ok: true, days, since, distinctWords, fallbacks,
                      words: [{ word, count }] } — the words misaki sent to
                its espeak fallback most often (unknown_words.py). Words and
                counts only; the reply text is never stored.
              → 404 { ok: false, reason: "unknown-words-off" } when disabled
  GET  /healthz
              → 200 { ok: true, status: "ready", stt: true, tts: true,
                      formats: ["ogg", "pcm"], pcmSampleRate: 24000 }
                only once BOTH models are fully loaded (cold-load can
                take 30-90s; the compose healthcheck start_period is
                generous to match). 503 until both are ready.

Design constraints (reviewed):
  * Auth — every /stt and /tts call must carry the X-Voice-Token shared
    secret (injected by the host overlay). A missing/wrong
    token is 401. /healthz is unauthenticated (it leaks nothing).
  * GPU serialization — concurrent fleet requests must not thrash / OOM
    the GPU. STT (VOICE_STT_CONCURRENCY) and TTS (VOICE_TTS_CONCURRENCY)
    each have their own bounded semaphore, default 1; queued callers
    wait. Separate lanes so a synth doesn't block behind a transcribe.
  * Per-request timeout — a single request can't pin the GPU forever
    (VOICE_STT_REQUEST_TIMEOUT_S / VOICE_TTS_REQUEST_TIMEOUT_S) → 503.
  * Input normalization — Telegram voice is OGG/Opus; uploaded audio
    varies. ffmpeg transcodes everything to 16kHz mono WAV before
    whisper so the decoder never has to guess. On the TTS side Kokoro
    emits 24kHz float PCM, which ffmpeg transcodes to mono OGG/Opus.
  * Model weights are fetched ONCE on first boot into a named volume
    (VOICE_MODEL_CACHE), never baked into the image (size + weight-
    redistribution licensing — Kokoro's weights are Apache-2.0 and
    redistributable, but we still fetch-on-boot to keep the image
    lean). Model ids are pinned; if a SHA256 of the downloaded weights
    is configured it is verified fail-closed.
"""

from __future__ import annotations

import hashlib
import hmac
import json
import os
import subprocess
import sys
import tempfile
import threading
import time
import urllib.request
import wave
from concurrent.futures import TimeoutError as FutureTimeout
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from worker_lane import WorkLane, LaneBusy
import unknown_words as _unknown_words

# ── config (env-driven; compose injects these) ─────────────────────────
MODEL_ID = os.environ.get("VOICE_STT_MODEL", "Systran/faster-whisper-base")
MODEL_CACHE = os.environ.get("VOICE_MODEL_CACHE", "/models")
MODEL_SHA256 = os.environ.get("VOICE_STT_MODEL_SHA256", "").strip()
DEVICE = os.environ.get("VOICE_STT_DEVICE", "cuda")
COMPUTE_TYPE = os.environ.get("VOICE_STT_COMPUTE_TYPE", "float16")
CONCURRENCY = max(1, int(os.environ.get("VOICE_STT_CONCURRENCY", "1")))
REQUEST_TIMEOUT_S = float(os.environ.get("VOICE_STT_REQUEST_TIMEOUT_S", "60"))
LISTEN_PORT = int(os.environ.get("VOICE_STT_PORT", "8126"))
SHARED_TOKEN = os.environ.get("VOICE_SIDECAR_TOKEN", "")
# Reject inputs larger than this BEFORE transcoding (the gateway already
# guards the Telegram 20MB cap; this is defence in depth).
MAX_BYTES = int(os.environ.get("VOICE_STT_MAX_BYTES", str(25 * 1024 * 1024)))

# ── TTS config (Kokoro / kokoro-onnx; PR-C1) ───────────────────────────
# kokoro-onnx is the ONNX runtime path: it avoids torch entirely (it pulls
# onnxruntime + phonemizer-fork + espeakng-loader, the latter bundling the
# espeak-ng shared lib + data so no apt `espeak-ng` package is required) —
# materially lighter than the torch-based `kokoro` package for a CPU/GPU
# sidecar that only needs inference.
#
# Weights are two files from the pinned Apache-2.0 release, fetched once on
# first boot into VOICE_MODEL_CACHE (never baked into the image):
#   VOICE_TTS_MODEL  — the .onnx graph
#   VOICE_TTS_VOICES — the voice-style pack (.bin)
# Each has an optional fail-closed SHA256 pin (VOICE_TTS_*_SHA256).
_KOKORO_RELEASE = (
    "https://github.com/thewh1teagle/kokoro-onnx/releases/download/model-files-v1.0"
)
TTS_MODEL = os.environ.get("VOICE_TTS_MODEL", "kokoro-v1.0.onnx")
TTS_MODEL_URL = os.environ.get("VOICE_TTS_MODEL_URL", f"{_KOKORO_RELEASE}/kokoro-v1.0.onnx")
TTS_MODEL_SHA256 = os.environ.get("VOICE_TTS_MODEL_SHA256", "").strip()
TTS_VOICES = os.environ.get("VOICE_TTS_VOICES", "voices-v1.0.bin")
TTS_VOICES_URL = os.environ.get("VOICE_TTS_VOICES_URL", f"{_KOKORO_RELEASE}/voices-v1.0.bin")
TTS_VOICES_SHA256 = os.environ.get("VOICE_TTS_VOICES_SHA256", "").strip()
# af_heart is a clear, natural Kokoro US-English voice — a sensible default.
TTS_VOICE = os.environ.get("VOICE_TTS_VOICE", "af_heart")
TTS_LANG = os.environ.get("VOICE_TTS_LANG", "en-us")
# ── G2P engine selection (grapheme→phoneme) ────────────────────────────
# "misaki" (default) runs misaki's POS-aware English G2P in-process and hands
# the resulting phoneme string to Kokoro with is_phonemes=True. That fixes
# English heteronyms Kokoro's built-in espeak phonemizer gets wrong because
# espeak is NOT part-of-speech aware — e.g. the verb "live" /lˈɪv/ vs the
# adjective "live" /lˈaɪv/, or "read" present /ɹˈid/ vs past /ɹˈɛd/. misaki is
# applied ONLY to the English locales (en-us / en-gb); every other TTS_LANG
# keeps the espeak path. Set VOICE_TTS_G2P=espeak to restore the espeak-only
# path fleet-wide — the rollback lever, no image rebuild required.
TTS_G2P = os.environ.get("VOICE_TTS_G2P", "misaki").lower()
# ── pronunciation feedback loop (unknown_words.py) ─────────────────────
# Words misaki sends to its espeak fallback are counted per UTC day (words
# only, never the reply text) so the worst guesses can be fixed in
# overrides.json. GET /tts/unknown-words reads the top list. The counts live
# in the model cache volume so they survive a recreate; an empty path keeps
# them in memory only. VOICE_TTS_UNKNOWN_WORDS=0 turns counting off.
TTS_UNKNOWN_WORDS = os.environ.get("VOICE_TTS_UNKNOWN_WORDS", "1").strip().lower() not in (
    "0", "false", "no", "off",
)
TTS_UNKNOWN_WORDS_PATH = os.environ.get(
    "VOICE_TTS_UNKNOWN_WORDS_PATH",
    os.path.join(MODEL_CACHE, "pronunciation", "unknown-words.json"),
).strip()
TTS_UNKNOWN_WORDS_RETENTION_DAYS = int(os.environ.get("VOICE_TTS_UNKNOWN_WORDS_RETENTION_DAYS", "35"))
# Only OGG/Opus is wired (Telegram sendVoice requires it); the env exists so
# a future format can be added without a contract change.
TTS_FORMAT = os.environ.get("VOICE_TTS_FORMAT", "ogg").lower()
TTS_CONCURRENCY = max(1, int(os.environ.get("VOICE_TTS_CONCURRENCY", "1")))
TTS_REQUEST_TIMEOUT_S = float(os.environ.get("VOICE_TTS_REQUEST_TIMEOUT_S", "60"))
TTS_MAX_CHARS = int(os.environ.get("VOICE_TTS_MAX_CHARS", "1200"))
# ── phoneme-length chunking (#4695) ────────────────────────────────────
# TTS_MAX_CHARS alone is NOT a correctness bound: kokoro-onnx synthesizes in
# units of PHONEMES and hard-slices any single batch longer than its
# MAX_PHONEME_LENGTH = 510 (kokoro_onnx/__init__.py:97-101, verified against the
# 0.5.0 wheel installed in this image). Kokoro does re-batch a long phoneme
# string first (Kokoro._split_phonemes), but that splitter breaks ONLY on
# `.,!?;` — so any punctuation-free run over 510 phonemes still overflows.
#
# And the overflow does not merely truncate. Two lines after the slice,
# `voice = voice[len(tokens)]` (kokoro_onnx/__init__.py:108) indexes a voices
# array of exactly 510 rows, so a batch that slices to 510 IN-VOCAB phonemes
# indexes one past the end and RAISES — the whole /tts request 500s and the
# user gets no voice message at all:
#     IndexError: index 510 is out of bounds for axis 0 with size 510
# Reproduced against the real model on a real corpus message (1,545-phoneme
# batch). All 16 over-510 batches in a 1,679-message production corpus land on
# that raise, not on a partial read — 15 messages, 0.9%, failing outright.
#
# kokoro-onnx 0.6 fixed both on its side (its splitter cuts at word breaks and
# the style index is clamped), but we keep our own chunking: it decides where
# the seams fall, and it is what lets the PCM stream send each batch as soon as
# it is rendered.
#
# So we chunk on the thing that actually overflows: after G2P we split the
# phoneme string ourselves to <= TTS_MAX_PHONEMES and hand Kokoro one
# already-safe batch at a time. Characters remain the COARSE pass (it bounds
# G2P work and keeps sentence-aware seams); phonemes are the correctness pass.
#
# 500, not 510: Kokoro._split_phonemes compares with `>=` MAX_PHONEME_LENGTH,
# so a break-free chunk of 509 or more makes it emit a leading EMPTY batch
# (which then synthesizes as a stray blip). 508 is the highest safe value and
# is enforced as the ceiling regardless of what the env asks for; 500 is the
# default because a little headroom costs nothing measurable (+1.5% batches on
# the production corpus) and keeps the seam choice ours.
#
# The clamp is silent-by-value but not silent-by-log: an operator who sets 600
# (or 0) would otherwise never learn the value did not take. main() warns —
# see _max_phonemes_clamp_warning.
TTS_MAX_PHONEMES_CEILING = 508
TTS_MAX_PHONEMES_REQUESTED = int(os.environ.get("VOICE_TTS_MAX_PHONEMES", "500"))
TTS_MAX_PHONEMES = max(1, min(TTS_MAX_PHONEMES_CEILING, TTS_MAX_PHONEMES_REQUESTED))
# Defence-in-depth ceiling on the raw JSON body (text is otherwise unbounded,
# chunked internally). 256KB ≈ ~40k chars of UTF-8 — far above any real reply.
TTS_MAX_BODY_BYTES = int(os.environ.get("VOICE_TTS_MAX_BODY_BYTES", str(256 * 1024)))
TTS_SAMPLE_RATE = 24000  # Kokoro always emits 24kHz mono float PCM.
# ── GPU memory for the TTS onnxruntime session ─────────────────────────
# Kokoro's decoder allocates tensors sized by each batch's audio length, so
# every request asks the CUDA arena for different-sized buffers. With ORT's
# defaults (kNextPowerOfTwo extension, no shrinkage) the arena keeps its
# high-water mark forever and fragments: on the 8 GB card the sidecar grew to
# ~7.5 GiB in a day and then failed 63-190 MB decoder allocations, which 500s
# the whole /tts request and drops the voice reply.
#
# kSameAsRequested extends by exactly what a batch needs, and the per-run
# `memory.enable_memory_arena_shrinkage=gpu:0` hands unused arena chunks back
# to CUDA after every batch, so idle VRAM returns to the post-load footprint
# (measured: 594 MiB idle vs a baseline that only climbs; +~5% TTS latency;
# audio same length and within the decoder's own run-to-run noise).
# VOICE_TTS_ARENA_SHRINK=0 restores the old behaviour.
#
# VOICE_TTS_GPU_MEM_LIMIT_MB caps the TTS arena so it can never take the card
# from STT or other GPU users. One <=500-phoneme batch peaks at ~1.3 GiB of
# arena (weights included), so 3072 leaves >2x margin. 0 = no cap.
TTS_ARENA_SHRINK = os.environ.get("VOICE_TTS_ARENA_SHRINK", "1").strip().lower() not in (
    "0", "false", "no", "off", ""
)
_TTS_GPU_MEM_LIMIT_DEFAULT_MB = 3072


def _parse_tts_gpu_mem_limit_mb(raw: str | None) -> int:
    """A typo here must not stop the voice sidecar starting: fall back to the
    default cap. Negative values mean "no cap", like 0."""
    if raw is None or not raw.strip():
        return _TTS_GPU_MEM_LIMIT_DEFAULT_MB
    try:
        return max(0, int(raw.strip()))
    except ValueError:
        print(
            f"voice-sidecar: VOICE_TTS_GPU_MEM_LIMIT_MB={raw!r} is not an integer; "
            f"using {_TTS_GPU_MEM_LIMIT_DEFAULT_MB}",
            file=sys.stderr, flush=True,
        )
        return _TTS_GPU_MEM_LIMIT_DEFAULT_MB


TTS_GPU_MEM_LIMIT_MB = _parse_tts_gpu_mem_limit_mb(os.environ.get("VOICE_TTS_GPU_MEM_LIMIT_MB"))

# Watch the physical operation in each lane, independently of HTTP timeouts.
# A full/expired queue never counts as a native-call wedge. A physical call
# exceeding MAX_TIMEOUTS times its request timeout starts bounded process exit;
# Docker's restart policy can then replace the process and its GPU context.
VOICE_WATCHDOG_MAX_TIMEOUTS = max(1, int(os.environ.get("VOICE_WATCHDOG_MAX_TIMEOUTS", "3")))
VOICE_WATCHDOG_RESTART_GRACE_S = float(os.environ.get("VOICE_WATCHDOG_RESTART_GRACE_S", "5"))
import math
if not math.isfinite(VOICE_WATCHDOG_RESTART_GRACE_S) or not 0 < VOICE_WATCHDOG_RESTART_GRACE_S <= 60:
    raise ValueError("VOICE_WATCHDOG_RESTART_GRACE_S must be within (0, 60]")
_watchdog_lock = threading.Lock()
_wedged = False


def _request_recovery(lane: str) -> None:
    """Exit despite blocked native threads; health alone cannot restart Docker."""
    global _wedged
    with _watchdog_lock:
        if _wedged:
            return
        _wedged = True
        # Hard exit is intentional: normal Python shutdown joins worker threads
        # and could wait forever on the very native call being recovered.
        timer = threading.Timer(VOICE_WATCHDOG_RESTART_GRACE_S, lambda: os._exit(70))
        timer.daemon = True
        timer.start()
    _log(f"watchdog: {lane} physical call stalled; process exit scheduled")


def _is_wedged() -> bool:
    with _watchdog_lock:
        return _wedged


# ── model state (loaded once, in a background thread at boot) ───────────
_model = None
_model_lock = threading.Lock()
_model_error: str | None = None
# Bounds concurrent GPU inference so the fleet can't OOM/thrash the card.
_gpu_sem = threading.Semaphore(CONCURRENCY)
# A small pool so a per-request timeout can abandon a slow inference
# without blocking the HTTP handler thread forever.
_pool = WorkLane("stt", workers=CONCURRENCY, pending=max(1, CONCURRENCY * 2),
                 on_stalled=_request_recovery, stall_multiplier=VOICE_WATCHDOG_MAX_TIMEOUTS)

# ── TTS (Kokoro) state — its OWN lane so a synth never serializes behind
# an STT transcribe on the shared _gpu_sem above. ───────────────────────
_tts = None
_tts_lock = threading.Lock()
_tts_error: str | None = None
_tts_sem = threading.Semaphore(TTS_CONCURRENCY)
_tts_pool = WorkLane("tts", workers=TTS_CONCURRENCY, pending=max(1, TTS_CONCURRENCY * 2),
                     on_stalled=_request_recovery, stall_multiplier=VOICE_WATCHDOG_MAX_TIMEOUTS)
# misaki English G2P handle (POS-aware phonemizer), loaded alongside _tts in
# _load_tts when TTS_G2P == "misaki" and TTS_LANG is English. None otherwise or
# if its (optional) load fails — synthesis then degrades to Kokoro's espeak
# phonemization. Guarded by _tts_lock (same lane as _tts).
_g2p = None
# A phonemize failure is logged ONCE (not per request) so a persistent misaki
# fault degrades quietly to the espeak path instead of flooding the log.
_g2p_warned = False

# ── Stage B: token normalisation (text_normalize.py) ────────────────────
# Imported at module scope but NOT allowed to take the service down: if the
# module or its num2words dependency is missing (a mis-built image), voice
# still works — it just speaks raw tokens, i.e. the pre-Stage-B behaviour —
# and /healthz says so. VOICE_TTS_NORMALIZE=0 is the SUPPORTED way to turn
# normalisation off; this branch is for the image being wrong.
try:
    import text_normalize as _norm

    _norm_error: str | None = None
except Exception as exc:  # noqa: BLE001 — degrade, never fail the sidecar
    _norm = None  # type: ignore[assignment]
    _norm_error = f"{type(exc).__name__}: {exc}"
# Pronunciation overrides (overrides.json), validated against Kokoro's real
# vocabulary in _load_tts — an out-of-vocab phoneme is dropped SILENTLY by
# kokoro-onnx's tokenizer, so an unvalidated table deletes words from the
# audio. Guarded by _tts_lock (same lane as _tts/_g2p).
_tts_overrides: list = []
_tts_overrides_rejected: list = []
# A normalise failure is logged ONCE, same reasoning as _g2p_warned.
_norm_warned = False
# Counter for words misaki hands to the espeak fallback. Created in main()
# (so importing the module for tests writes nothing) and wrapped around the
# fallback in _load_tts. None when counting is off.
_unknown_counter: "_unknown_words.UnknownWords | None" = None


def _log(msg: str) -> None:
    sys.stderr.write(f"voice-sidecar: {msg}\n")
    sys.stderr.flush()


def _dir_sha256(path: str) -> str:
    """Stable SHA256 over a directory's file contents (sorted by relpath).
    Used to pin the fetched model weights fail-closed."""
    h = hashlib.sha256()
    for root, _dirs, files in sorted(os.walk(path)):
        for name in sorted(files):
            fp = os.path.join(root, name)
            rel = os.path.relpath(fp, path)
            h.update(rel.encode("utf-8"))
            with open(fp, "rb") as fh:
                for chunk in iter(lambda: fh.read(1 << 20), b""):
                    h.update(chunk)
    return h.hexdigest()


def _load_model() -> None:
    """Fetch-once + load the whisper model. Runs in a background thread so
    /healthz can report 'not ready' during the (slow) cold load."""
    global _model, _model_error
    try:
        os.makedirs(MODEL_CACHE, exist_ok=True)
        # faster-whisper downloads to download_root on first use and reuses
        # the cached snapshot thereafter (the named volume persists it).
        from faster_whisper import WhisperModel  # heavy import, deferred

        _log(f"loading model {MODEL_ID} (device={DEVICE}, compute={COMPUTE_TYPE}) …")
        model = WhisperModel(
            MODEL_ID,
            device=DEVICE,
            compute_type=COMPUTE_TYPE,
            download_root=MODEL_CACHE,
        )

        # Fail-closed checksum: if a pin is configured, verify the cached
        # snapshot matches it. A mismatch means tampered / wrong weights —
        # refuse to serve rather than transcribe with an unknown model.
        if MODEL_SHA256:
            snap_root = os.path.join(
                MODEL_CACHE,
                "models--" + MODEL_ID.replace("/", "--"),
                "snapshots",
            )
            if os.path.isdir(snap_root):
                snaps = [
                    os.path.join(snap_root, d) for d in os.listdir(snap_root)
                ]
                target = snaps[0] if snaps else MODEL_CACHE
            else:
                target = MODEL_CACHE
            got = _dir_sha256(target)
            if not hmac.compare_digest(got, MODEL_SHA256):
                raise RuntimeError(
                    f"model checksum mismatch: expected {MODEL_SHA256}, got {got}"
                )
            _log(f"model checksum verified ({got})")

        with _model_lock:
            _model = model
        _log("model ready")
    except Exception as exc:  # noqa: BLE001 — fail closed, report on /healthz
        _model_error = f"{type(exc).__name__}: {exc}"
        _log(f"model load FAILED: {_model_error}")


def _transcode_to_wav(raw: bytes) -> bytes:
    """Normalize arbitrary audio (OGG/Opus, mp3, m4a, …) to 16kHz mono WAV
    via ffmpeg so whisper's decoder gets a known format."""
    with tempfile.NamedTemporaryFile(suffix=".in") as src:
        src.write(raw)
        src.flush()
        out_path = src.name + ".wav"
        try:
            subprocess.run(
                [
                    "ffmpeg", "-nostdin", "-hide_banner", "-loglevel", "error",
                    "-i", src.name,
                    "-ac", "1", "-ar", "16000", "-f", "wav", out_path,
                ],
                check=True,
                timeout=30,
            )
            with open(out_path, "rb") as fh:
                return fh.read()
        finally:
            try:
                os.unlink(out_path)
            except OSError:
                pass


def _run_inference(wav: bytes, language: str | None) -> dict:
    """The GPU-serialized inference. Acquires the concurrency semaphore so
    only CONCURRENCY transcriptions touch the GPU at once."""
    with _gpu_sem:
        with tempfile.NamedTemporaryFile(suffix=".wav") as tf:
            tf.write(wav)
            tf.flush()
            started = time.time()
            segments, info = _model.transcribe(  # type: ignore[union-attr]
                tf.name,
                language=language or None,
                vad_filter=True,
            )
            text = "".join(seg.text for seg in segments).strip()
            return {
                "text": text,
                "language": getattr(info, "language", None),
                "audioSeconds": float(getattr(info, "duration", 0.0)),
                "durationMs": int((time.time() - started) * 1000),
            }


def _file_sha256(path: str) -> str:
    h = hashlib.sha256()
    with open(path, "rb") as fh:
        for chunk in iter(lambda: fh.read(1 << 20), b""):
            h.update(chunk)
    return h.hexdigest()


def _fetch_weight(url: str, dest: str, expect_sha: str) -> None:
    """Fetch-once a single weight file into the model cache, fail-closed on
    a configured SHA256 pin. Already-present files are reused (and re-checked
    against the pin if one is set) — the named volume persists them."""
    if os.path.exists(dest):
        if expect_sha:
            got = _file_sha256(dest)
            if not hmac.compare_digest(got, expect_sha):
                raise RuntimeError(
                    f"cached {os.path.basename(dest)} checksum mismatch: "
                    f"expected {expect_sha}, got {got}"
                )
        return
    _log(f"fetching TTS weight {url} → {dest} …")
    tmp = dest + ".part"
    urllib.request.urlretrieve(url, tmp)  # noqa: S310 — pinned github release URL
    if expect_sha:
        got = _file_sha256(tmp)
        if not hmac.compare_digest(got, expect_sha):
            os.unlink(tmp)
            raise RuntimeError(
                f"downloaded {os.path.basename(dest)} checksum mismatch: "
                f"expected {expect_sha}, got {got}"
            )
    os.replace(tmp, dest)


def _tts_cuda_provider_options() -> dict:
    """CUDAExecutionProvider options for the TTS session (see
    TTS_ARENA_SHRINK / TTS_GPU_MEM_LIMIT_MB above). Values are strings, the
    form onnxruntime documents for provider options."""
    opts = {"arena_extend_strategy": "kSameAsRequested"}
    if TTS_GPU_MEM_LIMIT_MB:
        opts["gpu_mem_limit"] = str(TTS_GPU_MEM_LIMIT_MB * 1024 * 1024)
    return opts


def _shrink_arena_after_run(sess, shrink_options) -> None:
    """Make every `sess.run` hand unused CUDA arena chunks back after it ends.

    kokoro-onnx calls `self.sess.run(None, inputs)` with no RunOptions, so the
    shrink option is attached here, on the session instance, and applies to
    every call path (OGG and PCM stream alike). An explicit caller-supplied
    RunOptions is respected unchanged."""
    shrink_options.add_run_config_entry("memory.enable_memory_arena_shrinkage", "gpu:0")
    plain_run = sess.run

    def run(output_names, input_feed, run_options=None, **kwargs):
        return plain_run(output_names, input_feed, run_options or shrink_options, **kwargs)

    sess.run = run


def _build_tts_session(model_path: str):
    """Build the Kokoro onnxruntime InferenceSession, preferring the GPU.

    kokoro-onnx 0.5.0's own provider selection defaults to CPU (its
    `find_spec("onnxruntime-gpu")` probe uses the dashed dist name, which is
    never importable, so it silently stays on CPUExecutionProvider even when
    onnxruntime-gpu IS installed). We therefore build the session ourselves
    with an explicit CUDA->CPU provider preference list and hand it to
    `Kokoro.from_session`, so the TTS path actually lands on the GPU.

    Graceful fallback: if CUDA init raises (missing driver, cuDNN mismatch,
    no --gpus), we retry CPU-only rather than failing the whole sidecar. The
    active providers are logged so it's unambiguous which lane won.
    """
    import onnxruntime as rt  # heavy import, deferred

    available = rt.get_available_providers()
    _log(f"onnxruntime {rt.__version__} available providers: {available}")

    want = [p for p in ("CUDAExecutionProvider", "CPUExecutionProvider")
            if p in available]
    if "CUDAExecutionProvider" in want:
        cuda_opts = _tts_cuda_provider_options()
        providers = [
            ("CUDAExecutionProvider", cuda_opts) if p == "CUDAExecutionProvider" else p
            for p in want
        ]
        try:
            sess = rt.InferenceSession(model_path, providers=providers)
            active = sess.get_providers()
            if "CUDAExecutionProvider" in active:
                _log(f"TTS onnxruntime session ACTIVE on GPU (providers={active})")
                _log(
                    f"TTS CUDA arena: options={cuda_opts}, "
                    f"shrink-after-run={'ON' if TTS_ARENA_SHRINK else 'OFF'}"
                )
                if TTS_ARENA_SHRINK:
                    _shrink_arena_after_run(sess, rt.RunOptions())
                return sess
            _log(
                "TTS CUDAExecutionProvider requested but not active "
                f"(providers={active}); falling back to CPU"
            )
        except Exception as exc:  # noqa: BLE001 — degrade to CPU, don't die
            _log(f"TTS CUDA session init FAILED ({type(exc).__name__}: {exc}); "
                 "falling back to CPU")

    sess = rt.InferenceSession(model_path, providers=["CPUExecutionProvider"])
    _log(f"TTS onnxruntime session ACTIVE on CPU (providers={sess.get_providers()})")
    return sess


def _kokoro_vocab(kokoro) -> "set[str] | None":
    """Kokoro's phoneme vocabulary, for validating the override table.

    kokoro-onnx builds its tokenizer from a fixed vocab; a symbol outside it
    is dropped WITHOUT ERROR (kokoro_onnx/tokenizer.py), so an override
    carrying one silently deletes that word from the audio. Reads the live
    tokenizer first and falls back to the packaged default; returns None if
    neither is reachable (validation is then skipped, and said so in the log).
    """
    try:
        vocab = getattr(getattr(kokoro, "tokenizer", None), "vocab", None)
        if vocab:
            return set(vocab)
    except Exception:  # noqa: BLE001 — fall through to the packaged default
        pass
    try:
        from kokoro_onnx.config import DEFAULT_VOCAB

        return set(DEFAULT_VOCAB)
    except Exception:  # noqa: BLE001
        return None


def _load_overrides(kokoro) -> None:
    """Load overrides.json and validate every phoneme against Kokoro's vocab.

    Rejected entries are DROPPED and logged loudly (and surfaced on /healthz)
    rather than shipped — a bad entry is worse than no entry, because the
    failure mode is a missing word, not a wrong one.
    """
    global _tts_overrides, _tts_overrides_rejected
    if _norm is None:
        return
    vocab = _kokoro_vocab(kokoro)
    if vocab is None:
        _log("TTS overrides: Kokoro vocab unavailable — loading table UNVALIDATED")
    accepted, rejected = _norm.load_overrides(vocab=vocab)
    with _tts_lock:
        _tts_overrides = accepted
        _tts_overrides_rejected = rejected
    _log(f"TTS pronunciation overrides: {len(accepted)} active, {len(rejected)} rejected")
    for match, reason in rejected:
        _log(f"TTS override REJECTED {match!r}: {reason}")


def _load_tts() -> None:
    """Fetch-once + load the Kokoro ONNX model. Runs in a background thread
    (like _load_model) so /healthz reports 'not ready' during the cold load
    and the server doesn't block on boot."""
    global _tts, _tts_error, _g2p
    try:
        os.makedirs(MODEL_CACHE, exist_ok=True)
        model_path = os.path.join(MODEL_CACHE, TTS_MODEL)
        voices_path = os.path.join(MODEL_CACHE, TTS_VOICES)
        _fetch_weight(TTS_MODEL_URL, model_path, TTS_MODEL_SHA256)
        _fetch_weight(TTS_VOICES_URL, voices_path, TTS_VOICES_SHA256)

        from kokoro_onnx import Kokoro  # heavy import, deferred

        _log(f"loading TTS model {TTS_MODEL} (voice={TTS_VOICE}) …")
        session = _build_tts_session(model_path)
        # from_session lets us drive the provider selection (GPU-first) rather
        # than kokoro-onnx's CPU-defaulting constructor.
        kokoro = Kokoro.from_session(session, voices_path)
        with _tts_lock:
            _tts = kokoro
        _log("TTS model ready")
    except Exception as exc:  # noqa: BLE001 — fail closed, report on /healthz
        _tts_error = f"{type(exc).__name__}: {exc}"
        _log(f"TTS model load FAILED: {_tts_error}")
        return

    # Overrides get their OWN try/except, deliberately OUTSIDE the model load
    # above: that block `return`s on failure, so an override-loading raise there
    # would silently skip misaki G2P init below and leave the container serving
    # DEGRADED audio for its whole lifetime while /healthz still reports ready.
    # load_overrides() itself is written not to raise, but _kokoro_vocab() reads
    # kokoro-onnx internals and a future version bump can change their shape.
    # Overrides are an enhancement: losing them must never cost us the G2P.
    try:
        _load_overrides(kokoro)
    except Exception as exc:  # noqa: BLE001 — enhancement; degrade gracefully
        _log(
            f"TTS override load FAILED ({type(exc).__name__}: {exc}); "
            "continuing without pronunciation overrides"
        )

    # Build the misaki English G2P in its OWN try/except: it is an ENHANCEMENT
    # (heteronym-correct phonemes), NOT a requirement. If anything here fails —
    # misaki not installed, spaCy model missing, espeak fallback init error —
    # the sidecar stays fully healthy (_tts is already set, /healthz untouched)
    # and synthesis degrades to Kokoro's built-in espeak phonemizer, i.e.
    # exactly today's behavior. Only the English locales use it.
    if TTS_G2P == "misaki" and TTS_LANG in ("en-us", "en-gb"):
        try:
            from misaki import en, espeak  # heavy import, deferred

            british = TTS_LANG == "en-gb"
            fallback = espeak.EspeakFallback(british=british)
            if _unknown_counter is not None:
                # Count each out-of-lexicon word (the word only) before espeak
                # guesses it; the phonemes returned are unchanged.
                fallback = _unknown_words.CountingFallback(fallback, _unknown_counter)
            g2p = en.G2P(
                trf=False,  # torch-free path (no spacy-curated-transformers)
                british=british,
                fallback=fallback,
            )
            with _tts_lock:
                _g2p = g2p
            _log(f"misaki G2P ready (lang={TTS_LANG}, british={british})")
        except Exception as exc:  # noqa: BLE001 — enhancement; degrade gracefully
            _log(
                f"misaki G2P load FAILED ({type(exc).__name__}: {exc}); "
                "falling back to espeak phonemization"
            )


def _pcm_to_wav_bytes(samples, sample_rate: int) -> bytes:
    """Pack Kokoro's float32 PCM (-1..1) into a 16-bit mono WAV container so
    ffmpeg can read it from a known format."""
    import numpy as np  # local — only TTS needs numpy

    pcm16 = np.clip(np.asarray(samples, dtype=np.float32), -1.0, 1.0)
    pcm16 = (pcm16 * 32767.0).astype("<i2")
    buf = tempfile.SpooledTemporaryFile()
    with wave.open(buf, "wb") as wf:
        wf.setnchannels(1)
        wf.setsampwidth(2)
        wf.setframerate(sample_rate)
        wf.writeframes(pcm16.tobytes())
    buf.seek(0)
    return buf.read()


def _wav_to_ogg_opus(wav: bytes) -> bytes:
    """Transcode WAV → mono OGG/Opus via ffmpeg. Telegram sendVoice REQUIRES
    OGG/Opus, so this is the only supported output container."""
    with tempfile.NamedTemporaryFile(suffix=".wav") as src:
        src.write(wav)
        src.flush()
        out_path = src.name + ".ogg"
        try:
            subprocess.run(
                [
                    "ffmpeg", "-nostdin", "-hide_banner", "-loglevel", "error",
                    "-i", src.name,
                    "-ac", "1", "-c:a", "libopus", "-f", "ogg", out_path,
                ],
                check=True,
                timeout=30,
            )
            with open(out_path, "rb") as fh:
                return fh.read()
        finally:
            try:
                os.unlink(out_path)
            except OSError:
                pass


_SENTENCE_RE = None


def _split_text(text: str, max_chars: int) -> list[str]:
    """Split arbitrarily-long text into pieces ≤ max_chars, preferring
    paragraph then sentence then whitespace boundaries so a synthesized chunk
    never cuts mid-word (which would click / mispronounce). Each returned piece
    is non-empty and ≤ max_chars (a single token longer than max_chars is
    emitted whole rather than sliced mid-character)."""
    import re

    global _SENTENCE_RE
    if _SENTENCE_RE is None:
        # Split AFTER sentence-final punctuation (kept) or on a blank line.
        _SENTENCE_RE = re.compile(r"(?<=[.!?…])\s+|\n{2,}")

    text = text.strip()
    if len(text) <= max_chars:
        return [text] if text else []

    units = [u.strip() for u in _SENTENCE_RE.split(text) if u.strip()]
    pieces: list[str] = []
    cur = ""
    for unit in units:
        # A single unit longer than max_chars must itself be broken on
        # whitespace so no piece exceeds the cap.
        if len(unit) > max_chars:
            if cur:
                pieces.append(cur)
                cur = ""
            sub = ""
            for w in unit.split(" "):
                cand = (sub + " " + w).strip()
                if len(cand) > max_chars and sub:
                    pieces.append(sub)
                    sub = w
                else:
                    sub = cand
            if sub:
                cur = sub
            continue
        cand = (cur + " " + unit).strip()
        if len(cand) > max_chars and cur:
            pieces.append(cur)
            cur = unit
        else:
            cur = cand
    if cur:
        pieces.append(cur)
    return [p for p in pieces if p]


# Kokoro's own phoneme batcher breaks on exactly this set; matching it keeps our
# seams where Kokoro would have put them when it could.
_PHONEME_BREAKS = ".,!?;"


def _normalize_phonemes(phonemes: str) -> str:
    """Rebuild a phoneme string exactly the way Kokoro._split_phonemes rebuilds
    it: every clause stripped, break chars kept flush against the clause they
    end, a single space between runs.

    Kokoro runs that rebuild on whatever we hand it and it can make the string
    LONGER — `a,b` comes back as `a, b` — so `len(chunk)` here and the length
    Kokoro measures are not the same number unless we normalise first (measured:
    a 500-phoneme chunk re-expanding to 749 on the production corpus, which
    Kokoro then re-split into 508 + 241).

    That growth cannot by itself cause truncation — it only ever happens at a
    break char, and break chars are exactly where Kokoro re-batches. What it
    does cause is Kokoro silently re-splitting chunks we already sized, putting
    seams somewhere we did not choose and making `batches` in the response meta
    a lie. Normalising makes Kokoro's rebuild a fixed point: our chunk is the
    batch, one for one."""
    import re

    out = ""
    for part in re.split(r"([.,!?;])", phonemes):
        part = part.strip()
        if not part:
            continue
        if part in _PHONEME_BREAKS:
            out += part
        else:
            out = (out + " " + part) if out else part
    return out


def _split_phonemes(phonemes: str, max_phonemes: int) -> tuple[list[str], int]:
    """Split a phoneme string into chunks of at most `max_phonemes`, preferring
    Kokoro's own break characters (`.,!?;`) then whitespace, so a chunk boundary
    lands where a clause or word already ends.

    LOSSLESS by construction: every phoneme of the input appears in exactly one
    chunk (whitespace between chunks is the only thing normalised away). This is
    the whole point of #4695 — hand Kokoro an over-long run and it discards the
    tail or (usually) raises; this keeps the tail into the next chunk instead.

    Returns (chunks, hard_cuts). `hard_cuts` counts boundaries that had to land
    MID-WORD because a single run of `max_phonemes` phonemes contained no space
    and no break char. Those are audible seams, not lost audio, and are rare
    enough that the caller logs them loudly rather than swallowing them.

    Pure — no Kokoro, no misaki, no globals. Directly unit-testable."""
    phonemes = _normalize_phonemes(phonemes)
    if not phonemes:
        return [], 0
    if len(phonemes) <= max_phonemes:
        return [phonemes], 0

    # Units = clauses, each keeping its trailing break char. Concatenating the
    # units reproduces the input exactly.
    units: list[str] = []
    cur = ""
    for ch in phonemes:
        cur += ch
        if ch in _PHONEME_BREAKS:
            units.append(cur)
            cur = ""
    if cur:
        units.append(cur)

    chunks: list[str] = []
    hard_cuts = 0

    def _emit(unit: str) -> None:
        """Append one unit as one or more chunks, breaking on whitespace, and
        only mid-word when a run leaves no other option."""
        nonlocal hard_cuts
        unit = unit.strip()
        while unit:
            if len(unit) <= max_phonemes:
                chunks.append(unit)
                return
            head = unit[:max_phonemes]
            cut = head.rfind(" ")
            if cut <= 0:
                # An unbreakable run longer than the cap. Cut it, but keep the
                # remainder — Kokoro would have thrown the remainder away.
                chunks.append(head)
                unit = unit[max_phonemes:].strip()
                hard_cuts += 1
                continue
            chunks.append(head[:cut].strip())
            unit = unit[cut:].strip()

    for unit in units:
        stripped = unit.strip()
        if not stripped:
            continue
        # Pack back-to-back clauses into one chunk while they fit, so we do not
        # emit more synthesis batches than necessary. The separator has to match
        # Kokoro's rebuild exactly or the chunk stops being a fixed point of it:
        # Kokoro appends a break char FLUSH ("a" + ";") and space-joins anything
        # else. Adjacent breaks (";." "?!" ",,") are the case that differs.
        sep = "" if stripped[0] in _PHONEME_BREAKS else " "
        if chunks and len(chunks[-1]) + len(sep) + len(stripped) <= max_phonemes:
            chunks[-1] = (chunks[-1] + sep + stripped).strip()
            continue
        _emit(unit)

    return [c for c in chunks if c], hard_cuts


TTS_SPEED_MIN = 0.5
TTS_SPEED_MAX = 2.0
TTS_SPEED_DEFAULT = 1.0


def _clamp_speed(value: object) -> float:
    """Coerce an incoming speed to a float in [TTS_SPEED_MIN, TTS_SPEED_MAX].

    Absent / non-numeric / NaN → TTS_SPEED_DEFAULT (1.0), i.e. today's
    behavior. Out-of-range numbers are clamped to the nearest bound."""
    if isinstance(value, bool) or not isinstance(value, (int, float)):
        return TTS_SPEED_DEFAULT
    speed = float(value)
    if speed != speed:  # NaN
        return TTS_SPEED_DEFAULT
    return max(TTS_SPEED_MIN, min(TTS_SPEED_MAX, speed))


def _phonemize_piece(piece: str) -> tuple[str, bool]:
    """Convert one text piece to a Kokoro phoneme string via misaki's POS-aware
    English G2P.

    Returns (phonemes, True) on success — the caller then hands `phonemes` to
    Kokoro with is_phonemes=True, which is what makes heteronyms come out right.
    Returns (piece, False) — the raw TEXT, unchanged — when misaki is not in
    play (VOICE_TTS_G2P=espeak, a non-English locale, or a failed G2P load left
    _g2p None) OR when the misaki call itself raises / yields nothing; the
    caller then passes the text to Kokoro and gets today's espeak
    phonemization. A phonemize failure is logged ONCE, never per request.

    Pure and stub-testable WITHOUT misaki installed: the G2P handle is read from
    the module global, so a test can inject a fake (or None) and exercise both
    branches. Never raises — a phoneme miss must never fail a synthesis."""
    global _g2p_warned
    with _tts_lock:
        g2p = _g2p
        overrides = _tts_overrides
    if g2p is None:
        return piece, False
    try:
        # Pronunciation overrides are misaki-specific markup, so they are
        # applied HERE and nowhere earlier: on the espeak fallback path (g2p
        # is None, above) the `[word](/…/)` markup would be read out as
        # punctuation. Marked-up text is kept in its own local for exactly
        # that reason — every failure return below hands back the ORIGINAL
        # piece, never the markup.
        marked = piece
        if overrides and _norm is not None:
            marked = _norm.apply_overrides(piece, overrides)
        phonemes, _tokens = g2p(marked)
        if not phonemes:
            return piece, False
        return phonemes, True
    except Exception as exc:  # noqa: BLE001 — degrade to the espeak text path
        if not _g2p_warned:
            _g2p_warned = True
            _log(
                f"misaki phonemize failed ({type(exc).__name__}: {exc}); "
                "falling back to espeak text path (logged once)"
            )
        return piece, False


def _normalize_text(text: str) -> str:
    """Stage B — rewrite the request text into its spoken form.

    Runs BEFORE _split_text so the splitter sees final text (a rule that
    lengthens a piece, e.g. "$1.6M" → five words, must not push a piece past
    TTS_MAX_CHARS after the split). Never raises: a normaliser bug degrades
    to the raw text — today's behaviour — instead of failing the synthesis,
    and is logged once.
    """
    global _norm_warned
    if _norm is None:
        return text
    try:
        return _norm.normalize(text)
    except Exception as exc:  # noqa: BLE001 — degrade to raw text
        if not _norm_warned:
            _norm_warned = True
            _log(
                f"text normalisation failed ({type(exc).__name__}: {exc}); "
                "speaking raw text (logged once)"
            )
        return text


_espeak_phonemize_warned = False


def _espeak_phonemize(piece: str) -> tuple[str, bool]:
    """Phonemize one text piece with Kokoro's OWN espeak tokenizer, i.e. exactly
    the call `Kokoro.create()` would make internally for `is_phonemes=False`.

    Doing it here rather than inside create() is what lets the espeak path be
    phoneme-chunked too (#4695) — otherwise that path keeps chunking on
    characters and keeps overflowing. The output is identical to what create()
    would have computed, so this is a batching change, not a voice change.

    Returns (phonemes, True) on success, or (piece, False) when the tokenizer is
    not reachable (a stub _tts in tests, an unexpected kokoro-onnx layout) or
    raises — in which case the caller falls back to handing Kokoro raw text and
    accepts today's character-bounded behaviour. Logged ONCE. Never raises."""
    global _espeak_phonemize_warned
    with _tts_lock:
        tts = _tts
    tokenizer = getattr(tts, "tokenizer", None)
    phonemize = getattr(tokenizer, "phonemize", None)
    if phonemize is None:
        return piece, False
    try:
        phonemes = phonemize(piece, TTS_LANG)
        if not phonemes:
            return piece, False
        return phonemes, True
    except Exception as exc:  # noqa: BLE001 — degrade to the raw-text path
        if not _espeak_phonemize_warned:
            _espeak_phonemize_warned = True
            _log(
                f"espeak phonemize failed ({type(exc).__name__}: {exc}); "
                "falling back to Kokoro's internal text path — a clause past "
                "510 phonemes will be truncated or fail the request "
                "(logged once)"
            )
        return piece, False


def _synthesize(text: str, voice: str, speed: float, emit) -> dict:
    """Render `text` to 24kHz float32 PCM, handing each block to `emit` in
    playback order, and return the request meta. The caller holds _tts_sem.

    Accepts text of ANY length: it is split into pieces ≤ TTS_MAX_CHARS on
    sentence/paragraph boundaries, each piece's PHONEME string is then split to
    ≤ TTS_MAX_PHONEMES (#4695 — a batch past 510 phonemes is truncated by
    Kokoro or, in practice, raises and fails the whole request), and each
    phoneme chunk is synthesized on the GPU and emitted as soon as it exists,
    with a short pad between pieces so joins sound natural and never click.
    The OGG path collects every block before one opus encode; the PCM path
    sends each block as it arrives."""
    import numpy as np  # local — only TTS needs numpy

    started = time.time()
    text = _normalize_text(text)
    pieces = _split_text(text, TTS_MAX_CHARS)
    if not pieces:
        pieces = [text]

    # ~120ms of silence between pieces at 24kHz mono — keeps the cadence
    # natural across a sentence join without a jarring click. Applied at
    # PIECE seams only: phoneme chunks inside one piece are joined flush,
    # exactly where Kokoro's internal batcher used to join them.
    pad = np.zeros(int(TTS_SAMPLE_RATE * 0.12), dtype=np.float32)

    total_samples = 0
    sample_rate = TTS_SAMPLE_RATE
    batches = 0
    hard_cuts = 0
    unchunked_pieces = 0
    for i, piece in enumerate(pieces):
        # misaki's POS-aware G2P runs here, INSIDE _tts_sem — so with
        # VOICE_TTS_CONCURRENCY defaulting to 1, spaCy is never called
        # concurrently. On a hit we hand Kokoro the phoneme string
        # (is_phonemes=True — the heteronym fix); on a miss we fall back to
        # Kokoro's own espeak tokenizer, still as PHONEMES, so the piece can
        # be phoneme-chunked either way. Only if that also fails do we hand
        # Kokoro raw TEXT and inherit its 510-phoneme truncation. A
        # regression must never route a phoneme string through the espeak
        # text path, so the branches are kept explicit. See
        # _phonemize_piece / _espeak_phonemize / VOICE_TTS_G2P=espeak.
        content, is_phonemes = _phonemize_piece(piece)
        if not is_phonemes:
            content, is_phonemes = _espeak_phonemize(piece)

        if is_phonemes:
            piece_chunks, piece_cuts = _split_phonemes(content, TTS_MAX_PHONEMES)
            hard_cuts += piece_cuts
        else:
            # Last resort: no phoneme string available for this piece, so it
            # goes to Kokoro as text and Kokoro may slice it. Log HERE, not
            # after the loop: the very case this warning exists to report is
            # the one where Kokoro raises inside the loop (IndexError at
            # kokoro_onnx/__init__.py:108), and a post-loop log would never
            # run — the request would 500 as silently as it did pre-#4695.
            piece_chunks = []
            unchunked_pieces += 1
            # Once per REQUEST, not once per piece: both G2P engines being
            # down is a whole-sidecar condition, and a 40k-char request is
            # ~34 pieces. Same volume as the post-loop line it replaces,
            # matching the log-once idiom of _g2p_warned /
            # _espeak_phonemize_warned. The count still lands in the meta.
            if unchunked_pieces == 1:
                _log(
                    f"WARNING: TTS could not phonemize piece {i + 1}/"
                    f"{len(pieces)} ({len(piece)} chars) of a "
                    f"{len(text)}-char request; handing it to Kokoro as "
                    "TEXT, so a clause past 510 phonemes is truncated or "
                    "fails the whole request (IndexError at "
                    "kokoro_onnx/__init__.py:108). Further unphonemizable "
                    "pieces in this request are counted in the response "
                    "meta (unchunkedPieces), not logged."
                )

        # `piece_chunks` can also be empty with is_phonemes=True when the
        # piece phonemises to nothing but punctuation/whitespace. That falls
        # through to the text path below WITHOUT counting an unchunked
        # piece: there is no speech to lose, so it is not a degradation.

        if i > 0:
            emit(pad)
            total_samples += len(pad)

        if not piece_chunks:
            samples, sample_rate = _tts.create(  # type: ignore[union-attr]
                piece, voice=voice, speed=speed, lang=TTS_LANG
            )
            audio = np.asarray(samples, dtype=np.float32)
            emit(audio)
            total_samples += len(audio)
            batches += 1
            continue

        for phoneme_chunk in piece_chunks:
            samples, sample_rate = _tts.create(  # type: ignore[union-attr]
                phoneme_chunk, voice=voice, speed=speed, is_phonemes=True
            )
            audio = np.asarray(samples, dtype=np.float32)
            emit(audio)
            total_samples += len(audio)
            batches += 1

    elapsed_ms = int((time.time() - started) * 1000)
    audio_seconds = round(total_samples / float(sample_rate), 3)
    meta = {
        "audioSeconds": audio_seconds,
        "durationMs": elapsed_ms,
        "voice": voice,
        "speed": speed,
        "pieces": len(pieces),
        "batches": batches,
        "chars": len(text),
        # Non-zero => audio quality was degraded on this request. Emitted
        # by _handle_tts as the X-Voice-Hard-Cuts /
        # X-Voice-Unchunked-Pieces response headers (always, including 0)
        # so a caller can act on it, not only in the log.
        "hardCuts": hard_cuts,
        "unchunkedPieces": unchunked_pieces,
        "sampleRate": sample_rate,
    }
    _log(
        f"synth: {len(text)} chars -> {len(pieces)} piece(s) -> "
        f"{batches} batch(es) -> {audio_seconds:.2f}s audio in {elapsed_ms}ms"
    )
    # #4695: the failure mode this replaced surfaced only as a voice
    # message that never arrived (a 500 from the IndexError) or, where the
    # slice landed on an out-of-vocab phoneme, audio that stopped
    # mid-sentence. Both residual degradation paths now shout, at WARN
    # volume, with enough context to find the offending message. The
    # unphonemizable-piece warning is emitted in the loop above, where it
    # still fires if Kokoro then raises on that very piece.
    if hard_cuts:
        _log(
            f"WARNING: TTS split {hard_cuts} unbreakable phoneme run(s) "
            f"mid-word (> {TTS_MAX_PHONEMES} phonemes with no space or "
            f"clause break) for a {len(text)}-char request; audio is "
            "complete but has an audible seam"
        )
    return meta


def _run_synthesis(text: str, voice: str, speed: float = TTS_SPEED_DEFAULT) -> tuple[bytes, dict]:
    """The TTS-serialized OGG synthesis. Acquires the TTS semaphore so only
    TTS_CONCURRENCY synths run at once — a separate lane from STT.

    The raw PCM blocks from _synthesize are concatenated into ONE stream before
    a SINGLE opus encode, so the caller always gets one valid, continuous
    Ogg/Opus file."""
    import numpy as np  # local — only TTS needs numpy

    with _tts_sem:
        blocks: list = []
        meta = _synthesize(text, voice, speed, blocks.append)
        all_samples = (
            np.concatenate(blocks) if blocks else np.zeros(0, dtype=np.float32)
        )
        wav = _pcm_to_wav_bytes(all_samples, meta["sampleRate"])
        return _wav_to_ogg_opus(wav), meta


class StreamCancelled(Exception):
    """The PCM reader went away; stop synthesizing at the next block."""


class PcmStream:
    """Hands PCM blocks from the TTS lane to the HTTP handler thread.

    The queue is unbounded on purpose: Kokoro renders far faster than real
    time, and a client that reads at playback pace must not hold the single
    TTS lane hostage. A whole reply is ~48KB per second of audio.
    """

    _DONE = object()

    def __init__(self) -> None:
        import queue

        self._queue = queue.Queue()
        self._cancelled = threading.Event()

    def cancel(self) -> None:
        self._cancelled.set()

    @property
    def cancelled(self) -> bool:
        return self._cancelled.is_set()

    def emit(self, samples) -> None:
        if self._cancelled.is_set():
            raise StreamCancelled()
        pcm = _float_to_pcm16(samples)
        if pcm:
            self._queue.put(pcm)

    def finish(self, meta: dict) -> None:
        self._queue.put((self._DONE, meta))

    def fail(self, exc: BaseException) -> None:
        self._queue.put(exc)

    def next(self, timeout: float):
        """The next PCM block (bytes), a (DONE, meta) tuple, or the exception
        that stopped synthesis. Raises queue.Empty on timeout."""
        return self._queue.get(timeout=max(0.0, timeout))


def _float_to_pcm16(samples) -> bytes:
    """Kokoro's float32 PCM (-1..1) as raw int16 little-endian mono bytes —
    the same conversion _pcm_to_wav_bytes applies before the opus encode."""
    import numpy as np  # local — only TTS needs numpy

    pcm16 = np.clip(np.asarray(samples, dtype=np.float32), -1.0, 1.0)
    return (pcm16 * 32767.0).astype("<i2").tobytes()


def _run_pcm_stream(text: str, voice: str, speed: float, stream: PcmStream) -> None:
    """The TTS-serialized PCM synthesis: same lane, same semaphore and same
    pieces as the OGG path, but every block leaves as soon as it is rendered.
    Failures go to the reader through `stream`, never raised into the lane."""
    try:
        with _tts_sem:
            if stream.cancelled:
                return
            meta = _synthesize(text, voice, speed, stream.emit)
    except StreamCancelled:
        _log("synth: PCM reader went away; stopped early")
        return
    except BaseException as exc:  # noqa: BLE001 — handed to the HTTP thread
        stream.fail(exc)
        return
    stream.finish(meta)


def _synthesis_error(exc: BaseException) -> tuple[int, dict]:
    """The JSON error response for a failed synthesis, shared by both formats.

    kokoro-onnx rejects an unknown voice or a bad speed with AssertionError up
    to 0.5 and with ValueError from 0.6; both stay a caller error (400)."""
    from worker_lane import DeadlineExpired

    if isinstance(exc, (FutureTimeout, DeadlineExpired)):
        return 503, {"ok": False, "reason": "timeout"}
    if isinstance(exc, subprocess.TimeoutExpired):
        return 503, {"ok": False, "reason": "transcode-timeout"}
    if isinstance(exc, (AssertionError, ValueError)):
        return 400, {"ok": False, "reason": "synthesis-rejected", "detail": str(exc)[:200]}
    return 500, {"ok": False, "reason": "synthesis-failed", "detail": str(exc)[:200]}


class Handler(BaseHTTPRequestHandler):
    def log_message(self, *_args) -> None:  # silence default access logging
        pass

    def _send_json(self, status: int, body: dict) -> None:
        payload = json.dumps(body).encode("utf-8")
        self.send_response(status)
        self.send_header("Content-Type", "application/json")
        self.send_header("Content-Length", str(len(payload)))
        self.end_headers()
        self.wfile.write(payload)

    def _send_bytes(self, status: int, content_type: str, payload: bytes) -> None:
        self.send_response(status)
        self.send_header("Content-Type", content_type)
        self.send_header("Content-Length", str(len(payload)))
        self.end_headers()
        self.wfile.write(payload)

    def _authed(self) -> bool:
        # Constant-time compare of the shared secret. A sidecar with no token
        # configured refuses every call (fail closed).
        token = self.headers.get("X-Voice-Token", "")
        if not SHARED_TOKEN or not hmac.compare_digest(token, SHARED_TOKEN):
            self._send_json(401, {"ok": False, "reason": "unauthorized"})
            return False
        return True

    def _handle_unknown_words(self) -> None:
        """GET /tts/unknown-words?days=7&limit=25 — the words misaki sent to
        the espeak fallback most often (words and counts only). Authenticated
        like /tts: the list is derived from what the fleet said."""
        if not self._authed():
            return
        counter = _unknown_counter
        if counter is None:
            self._send_json(404, {"ok": False, "reason": "unknown-words-off"})
            return
        from urllib.parse import parse_qs, urlsplit

        query = parse_qs(urlsplit(self.path).query)
        try:
            days = int(query.get("days", ["7"])[0])
            limit = int(query.get("limit", ["25"])[0])
        except ValueError:
            self._send_json(400, {"ok": False, "reason": "bad-query"})
            return
        body = {"ok": True, **counter.top(days=days, limit=limit)}
        self._send_json(200, body)

    def do_GET(self) -> None:  # noqa: N802 (stdlib naming)
        if self.path.split("?")[0] == "/tts/unknown-words":
            self._handle_unknown_words()
            return
        if self.path.split("?")[0] != "/healthz":
            self._send_json(404, {"ok": False, "reason": "not-found"})
            return
        with _model_lock:
            stt_ready = _model is not None
        with _tts_lock:
            tts_ready = _tts is not None
            overrides_active = list(_tts_overrides)
            overrides_rejected = list(_tts_overrides_rejected)
        # A physical-call wedge stays unhealthy until the scheduled hard exit.
        # Docker restarts the exited process; healthcheck failures alone do not.
        if _is_wedged():
            self._send_json(
                503,
                {
                    "ok": False,
                    "reason": "wedged",
                    "stt": stt_ready,
                    "tts": tts_ready,
                    "detail": "consecutive GPU timeouts — restarting to recover",
                },
            )
        elif stt_ready and tts_ready:
            body = {
                "ok": True,
                "status": "ready",
                "stt": True,
                "tts": True,
                "normalize": _norm is not None and _norm.normalize_enabled(),
                "overrides": len(overrides_active),
                "unknownWords": _unknown_counter is not None,
                # Clients use this to opt into streaming; an older sidecar
                # omits it and they keep the whole-file OGG path.
                "formats": ["ogg", "pcm"],
                "pcmSampleRate": TTS_SAMPLE_RATE,
            }
            # A rejected override is a word that will be MISSING from the
            # audio if anyone re-adds it unvalidated, so it is surfaced here
            # (degraded, not unhealthy — the rest of the table still works).
            if overrides_rejected or _norm_error:
                degraded: dict = {}
                if overrides_rejected:
                    degraded["overridesRejected"] = [
                        {"match": m, "reason": r} for m, r in overrides_rejected
                    ]
                if _norm_error:
                    degraded["normalize"] = _norm_error
                body["degraded"] = degraded
            self._send_json(200, body)
        else:
            self._send_json(
                503,
                {
                    "ok": False,
                    "reason": "loading",
                    "stt": stt_ready,
                    "tts": tts_ready,
                    "detail": {"stt": _model_error, "tts": _tts_error},
                },
            )

    def do_POST(self) -> None:  # noqa: N802
        route = self.path.split("?")[0]
        if route == "/stt":
            self._handle_stt()
        elif route == "/tts":
            self._handle_tts()
        else:
            self._send_json(404, {"ok": False, "reason": "not-found"})

    def _handle_stt(self) -> None:
        if not self._authed():
            return
        if _is_wedged():
            self._send_json(503, {"ok": False, "reason": "restarting"})
            return

        with _model_lock:
            ready = _model is not None
        if not ready:
            self._send_json(
                503, {"ok": False, "reason": "model-not-ready", "detail": _model_error}
            )
            return

        try:
            length = int(self.headers.get("Content-Length", "0"))
        except ValueError:
            length = 0
        if length <= 0:
            self._send_json(400, {"ok": False, "reason": "empty-body"})
            return
        if length > MAX_BYTES + (1 << 20):  # +1MB multipart slack
            self._send_json(
                413, {"ok": False, "reason": "audio-too-large", "detail": str(length)}
            )
            return

        body = self.rfile.read(length)
        audio, language = _parse_multipart(body, self.headers.get("Content-Type", ""))
        if audio is None or len(audio) == 0:
            self._send_json(400, {"ok": False, "reason": "no-audio-part"})
            return
        if len(audio) > MAX_BYTES:
            self._send_json(
                413, {"ok": False, "reason": "audio-too-large", "detail": str(len(audio))}
            )
            return

        try:
            wav = _transcode_to_wav(audio)
        except subprocess.TimeoutExpired:
            self._send_json(503, {"ok": False, "reason": "transcode-timeout"})
            return
        except Exception as exc:  # noqa: BLE001
            self._send_json(
                400, {"ok": False, "reason": "transcode-failed", "detail": str(exc)[:200]}
            )
            return

        # Run inference with a hard server-side timeout so a wedged GPU
        # call can't pin the worker forever.
        try:
            future = _pool.submit(_run_inference, wav, language, timeout=REQUEST_TIMEOUT_S)
        except LaneBusy:
            self._send_json(503, {"ok": False, "reason": "busy"})
            return
        try:
            result = future.result(timeout=REQUEST_TIMEOUT_S)
        except FutureTimeout:
            # Cancel queued work; active native work retains its physical watchdog.
            future.cancel()
            self._send_json(503, {"ok": False, "reason": "timeout"})
            return
        except Exception as exc:  # noqa: BLE001
            self._send_json(
                500, {"ok": False, "reason": "inference-failed", "detail": str(exc)[:200]}
            )
            return

        self._send_json(200, {"ok": True, **result})

    def _handle_tts(self) -> None:
        if not self._authed():
            return
        if _is_wedged():
            self._send_json(503, {"ok": False, "reason": "restarting"})
            return

        with _tts_lock:
            ready = _tts is not None
        if not ready:
            self._send_json(
                503, {"ok": False, "reason": "model-not-ready", "detail": _tts_error}
            )
            return

        if TTS_FORMAT != "ogg":
            self._send_json(
                500, {"ok": False, "reason": "unsupported-format", "detail": TTS_FORMAT}
            )
            return

        try:
            length = int(self.headers.get("Content-Length", "0"))
        except ValueError:
            length = 0
        if length <= 0:
            self._send_json(400, {"ok": False, "reason": "empty-body"})
            return
        # /tts accepts text of ANY length (chunked internally to TTS_MAX_CHARS
        # and re-joined into one file), but a hard byte ceiling still guards
        # against an abusive multi-MB body.
        if length > TTS_MAX_BODY_BYTES:
            self._send_json(413, {"ok": False, "reason": "body-too-large"})
            return

        raw = self.rfile.read(length)
        try:
            payload = json.loads(raw.decode("utf-8"))
        except (ValueError, UnicodeDecodeError):
            self._send_json(400, {"ok": False, "reason": "invalid-json"})
            return
        if not isinstance(payload, dict):
            self._send_json(400, {"ok": False, "reason": "invalid-json"})
            return

        text = payload.get("text")
        if not isinstance(text, str) or not text.strip():
            self._send_json(400, {"ok": False, "reason": "empty-text"})
            return
        # No length cap here: text of ANY length is accepted and chunked
        # internally to TTS_MAX_CHARS-sized pieces, then re-joined into ONE
        # ogg/opus stream (see _run_synthesis). The byte-length guard above is
        # the only ceiling.
        text = text.strip()

        fmt = payload.get("format", TTS_FORMAT)
        if fmt not in (None, "ogg", "pcm"):
            self._send_json(
                400, {"ok": False, "reason": "unsupported-format", "detail": str(fmt)}
            )
            return

        voice = payload.get("voice")
        if voice is not None and not isinstance(voice, str):
            self._send_json(400, {"ok": False, "reason": "invalid-voice"})
            return
        voice = (voice or TTS_VOICE).strip() or TTS_VOICE

        # Optional playback speed. Clamp to [0.5, 2.0]; absent/invalid → 1.0
        # (exactly today's behavior).
        speed = _clamp_speed(payload.get("speed"))

        if fmt == "pcm":
            self._stream_pcm(text, voice, speed)
            return

        # Run synthesis with a hard server-side timeout so a wedged synth
        # can't pin the worker forever (its own TTS pool/lane).
        try:
            future = _tts_pool.submit(_run_synthesis, text, voice, speed, timeout=TTS_REQUEST_TIMEOUT_S)
        except LaneBusy:
            self._send_json(503, {"ok": False, "reason": "busy"})
            return
        try:
            ogg, meta = future.result(timeout=TTS_REQUEST_TIMEOUT_S)
        except FutureTimeout:
            # Cancel queued work; active native work retains its physical watchdog.
            future.cancel()
            self._send_json(503, {"ok": False, "reason": "timeout"})
            return
        except Exception as exc:  # noqa: BLE001
            self._send_json(*_synthesis_error(exc))
            return

        # Telegram sendVoice consumes these bytes directly: OGG/Opus, mono.
        self.send_response(200)
        self.send_header("Content-Type", "audio/ogg")
        self.send_header("Content-Length", str(len(ogg)))
        self.send_header("X-Voice-Duration-Ms", str(meta["durationMs"]))
        self.send_header("X-Voice-Audio-Seconds", str(meta["audioSeconds"]))
        self.send_header("X-Voice-Voice", meta["voice"])
        # Degradation counters (#4695). Emitted ALWAYS, including as "0":
        # only-when-non-zero would make an absent header ambiguous between
        # "this request was clean" and "this sidecar is too old to report it",
        # which is exactly the signal a caller needs to act on.
        self.send_header("X-Voice-Hard-Cuts", str(meta["hardCuts"]))
        self.send_header("X-Voice-Unchunked-Pieces", str(meta["unchunkedPieces"]))
        self.end_headers()
        self.wfile.write(ogg)

    def _stream_pcm(self, text: str, voice: str, speed: float) -> None:
        """POST /tts with format "pcm": raw 24kHz int16 LE mono, sent block by
        block as Kokoro renders it, so the first audio leaves before the rest
        of the text is synthesized.

        Errors before the first block get the same JSON responses as the OGG
        path. After the 200 is out a failure can no longer change the status,
        so the response ends WITHOUT the closing zero-length chunk: an HTTP
        client reads that as a truncated body (IncompleteRead), never as a
        clean short reply. The request deadline is the OGG one, applied to
        synthesis progress, not to how fast the client reads."""
        import queue

        stream = PcmStream()
        deadline = time.monotonic() + TTS_REQUEST_TIMEOUT_S
        try:
            future = _tts_pool.submit(
                _run_pcm_stream, text, voice, speed, stream, timeout=TTS_REQUEST_TIMEOUT_S
            )
        except LaneBusy:
            self._send_json(503, {"ok": False, "reason": "busy"})
            return

        def _next():
            # A queued job that expires never runs, so it can never fill the
            # stream; surface the lane's own verdict instead of waiting out
            # the deadline.
            while True:
                try:
                    return stream.next(min(0.25, max(0.0, deadline - time.monotonic())))
                except queue.Empty:
                    if future.done() and future.exception() is not None:
                        return future.exception()
                    if time.monotonic() >= deadline:
                        return FutureTimeout()

        first = _next()
        if isinstance(first, BaseException):
            stream.cancel()
            future.cancel()
            self._send_json(*_synthesis_error(first))
            return

        # Chunked transfer needs HTTP/1.1 on this response only; the server
        # stays HTTP/1.0 (one request per connection) everywhere else.
        self.protocol_version = "HTTP/1.1"
        self.close_connection = True
        self.send_response(200)
        self.send_header("Content-Type", f"audio/pcm;rate={TTS_SAMPLE_RATE};encoding=s16le;channels=1")
        self.send_header("Transfer-Encoding", "chunked")
        self.send_header("Connection", "close")
        self.send_header("X-Voice-Sample-Rate", str(TTS_SAMPLE_RATE))
        self.send_header("X-Voice-Voice", voice)
        self.end_headers()
        item = first
        try:
            # A reader that stops reading must not pin this thread forever.
            self.connection.settimeout(max(30.0, TTS_REQUEST_TIMEOUT_S))
            while True:
                if isinstance(item, BaseException):
                    _log(f"synth: PCM stream failed mid-reply ({type(item).__name__}: {str(item)[:200]})")
                    stream.cancel()
                    return  # no closing chunk: the client sees a truncated body
                if isinstance(item, tuple):
                    self.wfile.write(b"0\r\n\r\n")
                    self.wfile.flush()
                    return
                self.wfile.write(b"%x\r\n" % len(item) + item + b"\r\n")
                self.wfile.flush()
                item = _next()
        except OSError:
            stream.cancel()  # client went away; stop at the next block


def _parse_multipart(body: bytes, content_type: str):
    """Minimal multipart/form-data parser — extracts the `audio` part bytes
    and an optional `language` field. Avoids a framework dependency."""
    if "multipart/form-data" not in content_type:
        return None, None
    marker = "boundary="
    idx = content_type.find(marker)
    if idx < 0:
        return None, None
    boundary = content_type[idx + len(marker):].strip().strip('"')
    delim = ("--" + boundary).encode("utf-8")
    audio = None
    language = None
    for part in body.split(delim):
        if not part or part in (b"--\r\n", b"--", b"\r\n"):
            continue
        header_end = part.find(b"\r\n\r\n")
        if header_end < 0:
            continue
        headers = part[:header_end].decode("utf-8", "replace")
        data = part[header_end + 4:]
        if data.endswith(b"\r\n"):
            data = data[:-2]
        disp = next((l for l in headers.splitlines() if "content-disposition" in l.lower()), "")
        if 'name="audio"' in disp:
            audio = data
        elif 'name="language"' in disp:
            language = data.decode("utf-8", "replace").strip() or None
    return audio, language


def _max_phonemes_clamp_warning() -> str | None:
    """The warning to emit when VOICE_TTS_MAX_PHONEMES did not take as set, or
    None when it did. Split out so the message is testable without a boot."""
    if TTS_MAX_PHONEMES == TTS_MAX_PHONEMES_REQUESTED:
        return None
    return (
        f"WARNING: VOICE_TTS_MAX_PHONEMES={TTS_MAX_PHONEMES_REQUESTED} is out "
        f"of range and was clamped to {TTS_MAX_PHONEMES}; the ceiling is "
        f"{TTS_MAX_PHONEMES_CEILING} because kokoro-onnx flushes a batch at "
        ">= MAX_PHONEME_LENGTH (510) and the floor is 1"
    )


def _init_unknown_words() -> None:
    """Create the unknown-word counter (before _load_tts wraps the fallback)
    and a daemon that flushes it, so at most a minute of counts is lost when
    the container stops. Never fatal: voice works without the counter."""
    global _unknown_counter
    if not TTS_UNKNOWN_WORDS:
        _log("unknown-word counting OFF (VOICE_TTS_UNKNOWN_WORDS=0)")
        return
    try:
        counter = _unknown_words.UnknownWords(
            TTS_UNKNOWN_WORDS_PATH or None,
            retention_days=TTS_UNKNOWN_WORDS_RETENTION_DAYS,
            log=_log,
        )
    except Exception as exc:  # noqa: BLE001 — enhancement; degrade gracefully
        _log(f"unknown-word counter init FAILED ({type(exc).__name__}: {exc})")
        return
    _unknown_counter = counter

    def _flusher() -> None:
        while True:
            time.sleep(max(5.0, counter.flush_interval_s))
            counter.flush()

    threading.Thread(target=_flusher, name="unknown-words-flush", daemon=True).start()
    where = TTS_UNKNOWN_WORDS_PATH or "memory only"
    _log(f"unknown-word counting ON ({where})")


def main() -> int:
    if not SHARED_TOKEN:
        _log("WARNING: VOICE_SIDECAR_TOKEN is empty — every /stt and /tts call will 401")
    _clamp_warning = _max_phonemes_clamp_warning()
    if _clamp_warning:
        _log(_clamp_warning)
    _init_unknown_words()
    threading.Thread(target=_load_model, daemon=True).start()
    threading.Thread(target=_load_tts, daemon=True).start()
    server = ThreadingHTTPServer(("0.0.0.0", LISTEN_PORT), Handler)
    _log(
        f"listening on :{LISTEN_PORT} "
        f"(stt-concurrency={CONCURRENCY}, tts-concurrency={TTS_CONCURRENCY})"
    )
    try:
        server.serve_forever()
    except KeyboardInterrupt:
        pass
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
