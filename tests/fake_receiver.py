"""Test stand-in for the Agora receiver: H.265 test video in the same record format."""
import json, os, struct, subprocess, sys, threading, time
info, lock = json.loads(sys.stdin.readline()), threading.Lock()
print("[receiver] fake", file=sys.stderr, flush=True)
p = subprocess.Popen(["ffmpeg", "-v", "error", "-re", "-f", "lavfi", "-i", "testsrc2=size=1280x720:rate=20", "-c:v", "libx265",
                      "-preset", "ultrafast", "-x265-params", "log-level=error:keyint=20:bframes=0", "-f", "hevc", "-"],
                     stdout=subprocess.PIPE, stdin=subprocess.DEVNULL, bufsize=0)
def cmds():
    for line in sys.stdin:
        if os.environ.get("FAKE_LOG"):
            open(os.environ["FAKE_LOG"], "a").write(line)
    p.kill()
threading.Thread(target=cmds, daemon=True).start()
def put(kind, b):
    with lock:
        sys.stdout.buffer.write(struct.pack(">BI", kind, len(b)) + b)
        sys.stdout.buffer.flush()
def tone():
    b = b"".join(struct.pack("<h", 6000 if i // 8 % 2 else -6000) for i in range(1600))      # 1 kHz, 0.1 s
    nxt = time.monotonic()
    while True:
        put(1, b)
        nxt += 0.1
        time.sleep(max(0, nxt - time.monotonic()))
if info["sound"]:
    threading.Thread(target=tone, daemon=True).start()
while b := p.stdout.read(60000):
    put(3, b)
