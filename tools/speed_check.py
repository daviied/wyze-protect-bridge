"""Measures the video speed from the camera and to Protect, the CPU, and the AI. It shows no password. Use:
curl -fsSL https://raw.githubusercontent.com/daviied/wyze-protect-bridge/main/tools/speed_check.py | sudo docker exec -i wyze-protect-bridge python -"""
import glob, json, os, re, socket, subprocess as sp, threading, time
from urllib.parse import quote as q
d = json.load(open(os.environ.get("CFG", "/data/config.json"))); o = d["onvif"]
procs = {}
for f in glob.glob("/proc/[0-9]*/cmdline"):
    try: a = open(f).read().split("\0")[:-1]
    except OSError: continue
    if a: procs[f.split("/")[2]] = a
def ticks(p):
    try: s = open(f"/proc/{p}/stat").read().rsplit(")", 1)[1].split(); return int(s[11]) + int(s[12])
    except OSError: return 0
def whole(): return [int(v) for v in open("/proc/stat").readline().split()[1:9]]
def count(name, url):
    p = sp.Popen(["ffmpeg", "-v", "error", "-rtsp_transport", "tcp", "-i", url, "-map", "0:v:0", "-c", "copy", "-flush_packets", "1", "-f", "framecrc", "-"], stdout=sp.PIPE, stderr=sp.DEVNULL, text=True)
    stop = threading.Timer(30, p.kill); stop.start(); t, size, dim = [], [], ""
    for x in p.stdout:
        if x.startswith("#dimensions"): dim = x.split()[-1]
        if x[0] == "#": continue
        t.append(time.time()); size.append(int(x.split(",")[4]))
        if t[-1] - t[0] > 14: break
    p.kill(); stop.cancel()
    k = [i for i, x in enumerate(t) if x - t[0] > 2]                # the first ones arrive in a group
    if len(k) < 3: out.append(f"{name}: no video"); return
    span, gap = t[-1] - t[k[0]], [t[i] - t[i - 1] for i in k[1:]]
    out.append(f"{name}: {dim}, {len(gap) / span:.1f} pictures/s, {sum(size[i] for i in k[1:]) * 8 / span / 1000:.0f} kbit/s, longest pause {max(gap):.2f} s, biggest picture {max(size[i] for i in k) // 1000} kB")
out, jobs = [], []
print("version", os.environ.get("REVISION", "")[:7], "| chip setting", d.get("gpu"), "| cores", os.cpu_count())
for c in d["cameras"]:
    if not c.get("enabled", True): continue
    print(c["name"], {k: c.get(k) for k in ("model", "path", "source", "height", "fps", "bitrate", "small", "encoder", "delay", "ai_rate", "ai_far", "ai_model")})
    ip = c.get("ip") or d.get("leases", {}).get(c.get("vmac"), "")
    for s in ("main", "sub"): jobs.append((f"{c['name']} to Protect, {s}", f"rtsp://{q(o['user'], '')}:{q(o['password'], '')}@{ip}:8554/{c['id']}/{s}"))
src = sorted({x for a in procs.values() for x in a if re.fullmatch(r"rtsp://127\.0\.0\.1:\d+/cam\?video", x)})
jobs += [(f"from the camera {i + 1}", u) for i, u in enumerate(src)]
if not src: print("no local camera path is open (cloud path, or the camera is off)")
enc = [a for a in procs.values() if "-filter_complex" in a]
print("encoder:", sorted({a[i + 1] for a in enc for i, x in enumerate(a) if x == "-c:v"}) or "none")
w0, t0 = whole(), {p: ticks(p) for p in procs}; time.sleep(8); w1 = whole(); hz = os.sysconf("SC_CLK_TCK") * 8
dw = [b - a for a, b in zip(w0, w1)]
print(f"CPU of the VM: {100 * (1 - (dw[3] + dw[4]) / sum(dw)):.0f}% used, {100 * dw[7] / sum(dw):.0f}% taken by other VMs, load", open("/proc/loadavg").read().split()[0])
for u, p in sorted(((100 * (ticks(p) - t0[p]) / hz, p) for p in procs), reverse=True)[:6]:
    a = procs[p]; print(f"  {u:.0f}% of one core:", os.path.basename(a[0]), "encoder" if "-filter_complex" in a else "decoder" if any("/cam?video" in x for x in a) else " ".join(a[1:3])[:30] if "python" in a[0] else "")
def still(name, url):
    """One picture from each side, to compare them by eye."""
    f = f"/data/check-{name}.png"
    try: sp.run(["ffmpeg", "-v", "error", "-y", "-rtsp_transport", "tcp", "-i", url, "-vf", "select=gte(n\\,45)", "-frames:v", "1", f], stderr=sp.DEVNULL, stdin=sp.DEVNULL, timeout=30)
    except sp.TimeoutExpired: pass
    if os.path.exists(f): print("picture saved:", os.path.basename(f))
def queue():
    """Bytes that wait for the console. Many = the video comes late."""
    nvr, most = socket.inet_aton(d["nvr"])[::-1].hex().upper() if d.get("nvr") else "?", {}
    for _ in range(140):
        for x in (x.split() for x in open("/proc/net/tcp").readlines()[1:]):
            if x[2] == nvr + ":1D7E" and x[3] == "01": most.setdefault(x[1], []).append(int(x[4].split(":")[0], 16))
        time.sleep(.1)
    for v in most.values(): out.append(f"video connection to the console: {sum(v) // len(v) // 1000} kB wait on average, {max(v) // 1000} kB at most")
ts = [threading.Thread(target=count, args=j) for j in jobs] + [threading.Thread(target=queue)]
[t.start() for t in ts]; [t.join() for t in ts]
print("\n".join(sorted(out)))
if src: still("from-camera", src[0])
if jobs: still("to-protect", jobs[0][1])
try:
    import sys; sys.path.insert(0, "/srv")
    import numpy as np
    from app.detect import Model
    m, f = Model(), np.zeros(1920 * 1080 * 3 // 2, np.uint8).tobytes(); m(f, 1920, 1080); t = time.time()
    for _ in range(8): m(f, 1920, 1080)
    print(f"AI: {(time.time() - t) * 125:.0f} ms for one picture on", "the chip" if getattr(m.net, "chip", None) else "the CPU")
    from app import ai; print(ai.status()["text"])
except Exception as e: print("AI test:", type(e).__name__, str(e)[:150])
try: print(sp.run(["nvidia-smi", "--query-gpu=utilization.gpu,utilization.encoder,memory.used,clocks.sm,pstate", "--format=csv"], capture_output=True, text=True, timeout=15).stdout)
except Exception as e: print("nvidia-smi:", type(e).__name__)
