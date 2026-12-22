"""Test stand-in for the Agora receiver: H.265 test video in the same record format."""
import json, os, struct, subprocess, sys, threading
json.loads(sys.stdin.readline())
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
while b := p.stdout.read(60000):
    sys.stdout.buffer.write(struct.pack(">BI", 3, len(b)) + b)
    sys.stdout.buffer.flush()
