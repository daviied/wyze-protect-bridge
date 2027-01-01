"""AI on an NVIDIA chip: the real worker program, with the CPU in place of the chip."""
import importlib.util, os, sys

import numpy as np
import pytest

from app import ai

MODEL = os.environ.get("AI_MODEL", "")
FAKE = """
import os, sys
import onnxruntime as ort
Real, bad = ort.InferenceSession, os.environ.get("BAD", "")
class Fake:
    def __init__(self, path, o, providers, provider_options):
        self.r, self.n = Real(path, o, providers=["CPUExecutionProvider"]), 0
    def get_providers(self): return ["CPUExecutionProvider"] if bad == "driver" else ["CUDAExecutionProvider", "CPUExecutionProvider"]
    def disable_fallback(self): pass
    def run(self, *a):
        self.n += 1
        if bad == "crash" and self.n == 2: os._exit(1)
        return [x * (1.5 if bad == "wrong" else 1) for x in self.r.run(*a)]
    def __getattr__(self, k): return getattr(self.r, k)
ort.InferenceSession = Fake
sys.path.insert(0, {folder!r})
import gpu_worker
gpu_worker.main()
"""


@pytest.mark.skipif(not (MODEL and importlib.util.find_spec("onnxruntime")), reason="needs AI_MODEL")
def test_chip(tmp_path, monkeypatch):
    f = tmp_path / "fake.py"
    f.write_text(FAKE.format(folder=os.path.join(os.path.dirname(os.path.dirname(os.path.abspath(__file__))), "nvidia")))
    x = {"images": np.random.default_rng(1).random((1, 3, 416, 416), np.float32) * 255}
    monkeypatch.setattr(ai, "state", {})
    assert "on the CPU" in ai.status()["text"]
    net = ai.Net(MODEL, 2)
    want = net.run(None, x)[0]
    assert net.chip is None                                   # the normal image
    monkeypatch.setenv("AI_GPU_WORKER", f"{sys.executable} {f}")
    for bad in ("", "driver", "wrong", "crash"):
        monkeypatch.setenv("BAD", bad)
        monkeypatch.setattr(ai, "worker", None)
        monkeypatch.setattr(ai, "state", {})
        net = ai.Net(MODEL, 2)
        for i in range(3):                                    # the result is always correct, whatever the chip does
            assert np.allclose(net.run(None, x)[0], want, rtol=1e-3, atol=1e-2), (bad, i)
        assert bool(net.chip) is (bad == "") and ai.status()["works"] is (bad == ""), (bad, ai.status())
        if bad:
            assert "failed" in ai.status()["text"]
            monkeypatch.setenv("BAD", "")
            ai.worker.p.kill()
            ai.worker.p.wait()
            net.next = 0                                      # later, the chip works again
            net.run(None, x)
            assert net.chip and ai.status()["works"] and not ai.worker.close
        ai.worker.p.kill()
