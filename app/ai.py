"""Runs the AI models: on an NVIDIA chip in the image with the tag "nvidia", or on the CPU.

The chip work is done by a separate program (nvidia/gpu_worker.py), because old chips need an old ONNX Runtime with an old
Python. If the chip fails or gives a wrong result, the CPU does the work, and the app tries the chip again later.
"""
import json, logging, os, select, struct, subprocess, threading, time

import numpy as np

log = logging.getLogger("ai")
WAIT = 90                                                     # seconds for one answer. The first one loads the CUDA libraries
AGAIN = 300                                                   # seconds until the next try
OPTIONS = {"arena_extend_strategy": "kSameAsRequested", "cudnn_conv_algo_search": "HEURISTIC", "cudnn_conv_use_max_workspace": "0"}   # use less video memory
lock = threading.Lock()                                       # one question at a time
worker = None
state = {}                                                    # model: "" = on the chip, or why not


def command():
    return os.environ.get("AI_GPU_WORKER", "").split()


class Worker:
    def __init__(self):
        env = {k: v for k, v in os.environ.items() if k not in ("PYTHONPATH", "PYTHONHOME")}
        env["LD_LIBRARY_PATH"] = os.environ.get("AI_GPU_LIBS", "")
        self.p = subprocess.Popen(command(), stdin=subprocess.PIPE, stdout=subprocess.PIPE, env=env, bufsize=0)
        self.close = []                                       # models that the program can forget

    def _read(self, size, end):
        data, n = bytearray(size), 0
        while n < size:
            left = end - time.monotonic()
            if left <= 0 or not select.select([self.p.stdout], [], [], left)[0]:
                raise TimeoutError("no answer in time")
            got = self.p.stdout.readinto(memoryview(data)[n:])
            if not got:
                raise RuntimeError("the program for the chip stopped")
            n += got
        return data

    def _write(self, data):
        data = memoryview(data)
        while len(data):
            data = data[self.p.stdin.write(data):]

    def ask(self, head, feed=()):
        feed = {k: np.ascontiguousarray(v) for k, v in dict(feed).items()}
        head = json.dumps({**head, "close": self.close, "tensors": [{"name": k, "dtype": a.dtype.str, "shape": a.shape, "size": a.nbytes} for k, a in feed.items()]}).encode()
        self.close = []
        try:
            self._write(struct.pack("<I", len(head)) + head)
            for a in feed.values():
                self._write(a.tobytes())
            end = time.monotonic() + WAIT
            reply = json.loads(bytes(self._read(struct.unpack("<I", self._read(4, end))[0], end)))
            out = [np.frombuffer(self._read(t["size"], end), t["dtype"]).reshape(t["shape"]) for t in reply["tensors"]]
        except BaseException:                                 # a part of an answer can be left: this program is of no more use
            self.p.kill()
            self.p.wait()
            raise
        if "error" in reply:
            raise RuntimeError(reply["error"])
        return reply, out


class Chip:
    """One model on the chip."""

    def __init__(self, path):
        global worker
        with lock:
            if worker is None or worker.p.poll() is not None:
                worker = Worker()
            self.worker = worker
            self.id = worker.ask({"op": "load", "path": os.path.abspath(path), "threads": 1,
                                  "providers": ["CUDAExecutionProvider", "CPUExecutionProvider"], "options": [OPTIONS, {}]})[0]["session"]

    def run(self, names, feed):
        with lock:
            if self.worker.p.poll() is not None:
                raise RuntimeError("the program for the chip stopped")
            return self.worker.ask({"op": "run", "session": self.id, "outputs": names}, feed)[1]


def same(a, b):
    return all(x.shape == y.shape and np.isfinite(x).all() and np.abs(x - y).max() <= 0.02 * max(1e-3, np.abs(y).max()) for x, y in zip(a, b))


class Net:
    """Has the functions of onnxruntime.InferenceSession that the app uses."""

    def __init__(self, path, threads):
        import onnxruntime as ort
        o = ort.SessionOptions()
        o.log_severity_level, o.intra_op_num_threads = 3, threads
        self.name, self.path = os.path.basename(path).removesuffix(".onnx"), path
        self.cpu = ort.InferenceSession(path, o, providers=["CPUExecutionProvider"])
        self.inputs, self.outputs = self.cpu.get_inputs(), self.cpu.get_outputs()
        self.names = [x.name for x in self.outputs]
        self.chip, self.next = None, 0

    def get_inputs(self):
        return self.inputs

    def get_outputs(self):
        return self.outputs

    def run(self, names, feed):
        names = names or self.names
        if command() and self.chip is None and time.monotonic() >= self.next:
            try:                                              # the first picture goes to both, to see if the chip is correct
                self.chip, want = Chip(self.path), self.cpu.run(names, feed)
                if not same(self.chip.run(names, feed), want):
                    raise RuntimeError("the result of the chip is not correct")
                state[self.name] = ""
                log.info("%s: runs on the NVIDIA chip", self.name)
                return want
            except Exception as e:
                self._off(e)
        if self.chip:
            try:
                out = self.chip.run(names, feed)
                if all(np.isfinite(x).all() for x in out):
                    return out
                raise RuntimeError("the result of the chip is not correct")
            except Exception as e:
                self._off(e)
        return self.cpu.run(names, feed)

    def _off(self, e):
        if self.chip:
            self.chip.worker.close.append(self.chip.id)
        self.chip, self.next = None, time.monotonic() + AGAIN
        state[self.name] = (str(e).strip().splitlines() or [type(e).__name__])[0][:200]
        log.warning("%s: the CPU does the work, next try in %s s: %s", self.name, AGAIN, state[self.name])


def status():
    if not command():
        return {"works": False, "text": "AI: on the CPU. For an NVIDIA chip, use the image with the tag \"nvidia\"."}
    bad = next((v for v in state.values() if v), "")
    if bad:
        return {"works": False, "text": f"AI: the NVIDIA chip failed ({bad}). The CPU does the work."}
    return {"works": bool(state), "text": "AI: works on the NVIDIA chip (" + ", ".join(sorted(state)) + ")." if state else "AI: NVIDIA chip, no picture checked yet."}
