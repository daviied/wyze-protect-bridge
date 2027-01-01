"""GPU worker: runs ONNX models on an old NVIDIA GPU for the AI of the bridge.

It runs in its own Python 3.10 with ONNX Runtime 1.14.1, the last release that
has kernels for compute capability 5.0 (Maxwell, such as Quadro M1200).
app/ai.py talks to it through stdin and stdout.

Message format: 4-byte header length, JSON header, then the raw tensor bytes.
"""

import json
import os
import struct
import sys


def read_exact(stream, size):
    data = bytearray(size)
    view = memoryview(data)
    done = 0
    while done < size:
        count = stream.readinto(view[done:])
        if not count:
            raise EOFError
        done += count
    return data


def read_message(stream):
    header = json.loads(bytes(read_exact(stream, struct.unpack("<I", read_exact(stream, 4))[0])))
    return header, [read_exact(stream, t["size"]) for t in header.get("tensors", ())]


def write_message(stream, header, arrays=()):
    header["tensors"] = [
        {"name": name, "dtype": a.dtype.str, "shape": list(a.shape), "size": a.nbytes} for name, a in arrays
    ]
    raw = json.dumps(header).encode()
    stream.write(struct.pack("<I", len(raw)) + raw)
    for _name, array in arrays:
        stream.write(array.tobytes())
    stream.flush()


def describe(nodes):
    return [{"name": n.name, "type": n.type, "shape": list(n.shape or [])} for n in nodes]


def main():
    # Libraries can print to stdout. Keep the message channel separate from them.
    out = os.fdopen(os.dup(1), "wb")
    os.dup2(2, 1)
    source = os.fdopen(0, "rb")

    import numpy as np
    import onnxruntime as ort

    if os.environ.get("ORT_CUDA_UNAVAILABLE"):
        print("gpu_worker: the CUDA libraries did not load", file=sys.stderr, flush=True)
    sessions = {}

    def load(header):
        options = ort.SessionOptions()
        options.intra_op_num_threads = int(header["threads"])
        options.inter_op_num_threads = 1
        options.log_severity_level = 3
        session = ort.InferenceSession(
            header["path"], options, providers=header["providers"], provider_options=header["options"]
        )
        # ONNX Runtime can change to the CPU without an error. The app must know.
        active = session.get_providers()
        if active[0] != header["providers"][0]:
            raise RuntimeError("%s did not start; active: %s" % (header["providers"][0], active))
        session.disable_fallback()
        key = max(sessions, default=0) + 1
        sessions[key] = session
        return {"session": key, "providers": active, "inputs": describe(session.get_inputs()),
                "outputs": describe(session.get_outputs())}

    while True:
        try:
            header, blobs = read_message(source)
        except EOFError:
            return
        arrays = []
        try:
            for key in header.get("close", ()):
                sessions.pop(key, None)
            if header["op"] == "load":
                reply = load(header)
            elif header["op"] == "run":
                session = sessions[header["session"]]
                feed = {
                    t["name"]: np.frombuffer(blob, dtype=t["dtype"]).reshape(t["shape"])
                    for t, blob in zip(header["tensors"], blobs)
                }
                names = header["outputs"] or [o.name for o in session.get_outputs()]
                arrays = list(zip(names, session.run(names, feed)))
                reply = {}
            else:
                raise ValueError("unknown operation %r" % header["op"])
        except Exception as exc:
            arrays, reply = [], {"error": "%s: %s" % (type(exc).__name__, exc)}
        write_message(out, reply, arrays)


if __name__ == "__main__":
    sys.exit(main())
