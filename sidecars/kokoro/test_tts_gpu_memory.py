"""The TTS onnxruntime session must not let its CUDA arena keep growing.

Pins the provider options and the per-run arena shrinkage that
_build_tts_session applies (TTS_ARENA_SHRINK / TTS_GPU_MEM_LIMIT_MB). Runs
without onnxruntime: a fake module records what the server asks for.

Run: python3 -m unittest discover -s sidecars/kokoro -p 'test_*.py'
"""

from __future__ import annotations

import sys
import types
import unittest
from unittest import mock

import server


class _FakeRunOptions:
    def __init__(self) -> None:
        self.entries: dict[str, str] = {}

    def add_run_config_entry(self, key: str, value: str) -> None:
        self.entries[key] = value


class _FakeSession:
    def __init__(self, model_path, providers, active) -> None:  # noqa: ANN001
        self.model_path = model_path
        self.providers = providers
        self._active = active
        self.run_calls: list = []

    def get_providers(self):
        return list(self._active)

    def run(self, output_names, input_feed, run_options=None):  # noqa: ANN001
        self.run_calls.append(run_options)
        return ["audio"]


def _fake_rt(available, active_on_cuda=True):
    rt = types.ModuleType("onnxruntime")
    rt.__version__ = "fake"
    rt.sessions = []
    rt.get_available_providers = lambda: list(available)
    rt.RunOptions = _FakeRunOptions

    def make(model_path, providers):
        names = [p[0] if isinstance(p, tuple) else p for p in providers]
        active = names if active_on_cuda else ["CPUExecutionProvider"]
        sess = _FakeSession(model_path, providers, active)
        rt.sessions.append(sess)
        return sess

    rt.InferenceSession = make
    return rt


class TtsGpuMemoryTests(unittest.TestCase):
    def setUp(self) -> None:
        self._log = mock.patch.object(server, "_log", lambda *_a, **_k: None)
        self._log.start()

    def tearDown(self) -> None:
        self._log.stop()

    def _build(self, rt, shrink=True, limit_mb=3072):
        with mock.patch.dict(sys.modules, {"onnxruntime": rt}), \
                mock.patch.object(server, "TTS_ARENA_SHRINK", shrink), \
                mock.patch.object(server, "TTS_GPU_MEM_LIMIT_MB", limit_mb):
            return server._build_tts_session("/models/kokoro.onnx")

    def test_cuda_provider_gets_same_as_requested_and_limit(self) -> None:
        rt = _fake_rt(["CUDAExecutionProvider", "CPUExecutionProvider"])
        sess = self._build(rt)
        cuda = sess.providers[0]
        self.assertEqual(cuda[0], "CUDAExecutionProvider")
        self.assertEqual(cuda[1]["arena_extend_strategy"], "kSameAsRequested")
        self.assertEqual(cuda[1]["gpu_mem_limit"], str(3072 * 1024 * 1024))
        self.assertEqual(sess.providers[1], "CPUExecutionProvider")

    def test_limit_zero_means_no_cap(self) -> None:
        rt = _fake_rt(["CUDAExecutionProvider", "CPUExecutionProvider"])
        sess = self._build(rt, limit_mb=0)
        self.assertNotIn("gpu_mem_limit", sess.providers[0][1])
        self.assertEqual(sess.providers[0][1]["arena_extend_strategy"], "kSameAsRequested")

    def test_every_run_shrinks_the_gpu_arena(self) -> None:
        rt = _fake_rt(["CUDAExecutionProvider", "CPUExecutionProvider"])
        sess = self._build(rt)
        # Exactly how kokoro-onnx calls it: no RunOptions.
        self.assertEqual(sess.run(None, {"tokens": [0]}), ["audio"])
        sess.run(None, {"tokens": [0]})
        self.assertEqual(len(rt.sessions[0].run_calls), 2)
        for ro in rt.sessions[0].run_calls:
            self.assertEqual(ro.entries, {"memory.enable_memory_arena_shrinkage": "gpu:0"})

    def test_explicit_run_options_are_respected(self) -> None:
        rt = _fake_rt(["CUDAExecutionProvider", "CPUExecutionProvider"])
        sess = self._build(rt)
        mine = _FakeRunOptions()
        sess.run(None, {}, mine)
        self.assertIs(rt.sessions[0].run_calls[0], mine)

    def test_keyword_run_options_are_respected(self) -> None:
        rt = _fake_rt(["CUDAExecutionProvider", "CPUExecutionProvider"])
        sess = self._build(rt)
        mine = _FakeRunOptions()
        sess.run(None, {}, run_options=mine)
        self.assertIs(rt.sessions[0].run_calls[0], mine)

    def test_bad_limit_env_falls_back_to_default(self) -> None:
        with mock.patch("sys.stderr"):
            self.assertEqual(server._parse_tts_gpu_mem_limit_mb("3g"), 3072)
        self.assertEqual(server._parse_tts_gpu_mem_limit_mb(None), 3072)
        self.assertEqual(server._parse_tts_gpu_mem_limit_mb(" "), 3072)
        self.assertEqual(server._parse_tts_gpu_mem_limit_mb("0"), 0)
        self.assertEqual(server._parse_tts_gpu_mem_limit_mb("-5"), 0)
        self.assertEqual(server._parse_tts_gpu_mem_limit_mb(" 2048 "), 2048)

    def test_shrink_off_leaves_run_untouched(self) -> None:
        rt = _fake_rt(["CUDAExecutionProvider", "CPUExecutionProvider"])
        sess = self._build(rt, shrink=False)
        sess.run(None, {})
        self.assertEqual(rt.sessions[0].run_calls, [None])

    def test_cpu_fallback_gets_no_cuda_options_or_shrink(self) -> None:
        rt = _fake_rt(["CUDAExecutionProvider", "CPUExecutionProvider"], active_on_cuda=False)
        sess = self._build(rt)
        self.assertEqual(sess.providers, ["CPUExecutionProvider"])
        sess.run(None, {})
        self.assertEqual(sess.run_calls, [None])

    def test_cpu_only_host_is_unchanged(self) -> None:
        rt = _fake_rt(["CPUExecutionProvider"])
        sess = self._build(rt)
        self.assertEqual(len(rt.sessions), 1)
        self.assertEqual(sess.providers, ["CPUExecutionProvider"])


if __name__ == "__main__":
    unittest.main()
