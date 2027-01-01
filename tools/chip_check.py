"""Shows why an NVIDIA chip stops: the video command of the app, in steps, on the real chip. It does not touch the cameras. Use:
curl -fsSL https://raw.githubusercontent.com/daviied/wyze-protect-bridge/main/tools/chip_check.py | sudo docker exec -i wyze-protect-bridge python -"""
import json, os, struct, subprocess as sp, sys, threading, time
from types import SimpleNamespace
sys.path.insert(0, "/srv")
import numpy as np
from app import gpu
from app.config import HEIGHTS, second
from app.video import Output

print("version", os.environ.get("REVISION", "")[:7], "| AVX2", "avx2" in open("/proc/cpuinfo").read(), "|", sp.run(["ffmpeg", "-version"], capture_output=True, text=True).stdout.split("\n")[0][:40])
chip = gpu.test("/dev/nvidia0", "nvidia")
print("test of the app:", chip)
if not chip.get("dev"):
    sys.exit()
cams = [c for c in json.load(open(os.environ.get("CFG", "/data/config.json")))["cameras"] if c.get("enabled", True)]
c = cams[0] if cams else {"height": 1080, "fps": 20, "bitrate": 4000, "small": 720}
w, h = HEIGHTS[c["height"]], c["height"]
frames = [np.random.default_rng(i).integers(60, 180, w * h * 3 // 2, np.uint8).tobytes() for i in range(4)]


def go(name, fps, clean=True, sound=True, real=False, seconds=6):
    o = SimpleNamespace(sub=second(c), fps=fps, rate=c["bitrate"], w=w, h=h, preset="superfast", url="x")
    hear, say = os.pipe() if sound else (None, None)
    cmd = Output._cmd(o, hear, chip)
    for s in ("main", "sub"):                                 # no network: only count the result
        i = cmd.index(f"x/{s}"); cmd[i - 3:i + 1] = ["null", "-"]
    if not clean:
        cmd = [x if x != gpu.CLEAN else "null" for x in cmd]
    cmd[cmd.index("-v") + 1] = "warning"
    p = sp.Popen(cmd, stdin=sp.PIPE, stdout=sp.DEVNULL, stderr=sp.PIPE, pass_fds=(hear,) if sound else ())
    err = []; t = threading.Thread(target=lambda: err.extend(p.stderr.read().decode(errors="replace").splitlines())); t.start()
    guard = threading.Timer(seconds + 12, p.kill); guard.start()
    if sound:
        os.close(hear); os.set_blocking(say, False)
    begin, n, slow, heard = time.monotonic(), 0, 0, 0
    try:
        p.stdin.write(struct.pack("<4sHH4sHHIIQ", b"DKIF", 0, 32, b"I420", w, h, fps, 1, 0))
        while time.monotonic() - begin < seconds:
            k = int((time.monotonic() - begin) * fps) if real else n
            if sound:
                want = 16000 * (k + 1) // fps                 # sound for the same time as the pictures
                try: heard += os.write(say, bytes(2 * (want - heard))) // 2
                except BlockingIOError: pass
            a = time.monotonic(); p.stdin.write(struct.pack("<IQ", w * h * 3 // 2, k)); p.stdin.write(frames[n % 4]); slow = max(slow, time.monotonic() - a); n += 1
            time.sleep(max(0, 1 / 20 - (time.monotonic() - a)))
        p.stdin.close()
        end = ""
    except OSError as e: end = f"STOPPED after {n} pictures ({type(e).__name__})"
    if sound: os.close(say)
    try: p.wait(10)
    except sp.TimeoutExpired: p.kill(); end += " does not end"
    guard.cancel(); t.join(5)
    print(f"{name}: {end or 'good'}, {n} pictures, code {p.returncode}, slowest {slow * 1000:.0f} ms", *[x[:200] for x in dict.fromkeys(err) if 'Guessed' not in x and 'queue blocking' not in x][:6], sep="\n    ")


go("as in the app", c["fps"], real=True)
go("20 pictures/s", 20)
go("no sound", c["fps"], sound=False)
go("timing data stays", c["fps"], clean=False)
print(sp.run(["nvidia-smi", "--query-gpu=name,memory.used,memory.total,encoder.stats.sessionCount,temperature.gpu", "--format=csv,noheader"], capture_output=True, text=True).stdout)
