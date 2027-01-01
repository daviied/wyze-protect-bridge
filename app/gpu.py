"""Video work on an Intel (VAAPI) or NVIDIA (NVENC) graphics chip. The chip must pass a test first. If not, the CPU does all the work."""
import glob, logging, os, re, subprocess, threading

import numpy as np

log = logging.getLogger("gpu")
W, H, N = 1920, 1080, 20                                      # size and number of the test pictures
# Not each chip has each mode. Use the first one that works. The low-power encoder leaves the most room for other programs.
MODES = (("-low_power", "1", "-rc_mode", "VBR"), ("-rc_mode", "VBR"), ("-low_power", "1", "-rc_mode", "CBR"), ("-rc_mode", "CBR"))
# NVIDIA: the profile, and who makes the small picture. Not each ffmpeg and driver has all of it.
# "baseline" has a lower quality, but no player waits for a picture that comes out of order.
NVIDIA = tuple(("-profile:v", p, *aq, "scale", s) for p in ("main", "baseline") for aq, s in ((("-spatial-aq", "1"), "chip"), ((), "chip"), ((), "cpu")))

# ffmpeg always puts timing data (SEI) before each picture of an NVIDIA chip. The live view of Protect then does not load.
CLEAN = "filter_units=remove_types=6|9"

lock = threading.Lock()
enabled = True                                                # the setting of the user
found = None                                                  # {"dev", "kind", "mode", "decode", "text"} after the test
fails = 0


def nvidia(chip):
    return chip.get("kind") == "nvidia"


def device(chip):
    return [] if nvidia(chip) else ["-vaapi_device", chip["dev"]]


def split(chip, w, h):
    if nvidia(chip):
        if chip["mode"][-1] == "chip":
            return f"[0:v]format=nv12,hwupload_cuda,split[a][b];[b]scale_cuda=w={w}:h={h}[c]"
        return f"[0:v]split[a][b];[b]scale={w}:{h}:flags=fast_bilinear[c]"
    return f"[0:v]format=nv12,hwupload,split[a][b];[b]scale_vaapi=w={w}:h={h}[c]"


def encoder(chip, fps, rate):
    mode = chip["mode"]
    if nvidia(chip):
        # Not CBR: with it, ffmpeg tells the player to collect video before it starts.
        return ["-c:v", "h264_nvenc", "-preset", "p4", "-tune", "ull", *mode[:-2], "-g", str(fps), "-bf", "0", "-delay", "0", "-zerolatency", "1", "-rc", "vbr",
                "-b:v", f"{rate * 4 // 5}k", "-maxrate", f"{rate}k", "-bufsize", f"{rate}k",
                "-bsf:v", CLEAN]
    cbr = "CBR" in mode
    return ["-c:v", "h264_vaapi", *mode, "-profile:v", "main", "-g", str(fps), "-bf", "0", "-async_depth", "1",      # no delay
            "-sei", "0",                                      # if not, it tells the player to collect 0.75 s of video before it starts
            "-b:v", f"{rate if cbr else rate * 4 // 5}k", "-maxrate", f"{rate}k", "-bufsize", f"{rate}k"]


def _pictures(n):
    """A grey ramp with a white bar that moves."""
    y = np.tile(np.linspace(40, 200, W, dtype=np.uint8), (H, 1))
    for i in range(n):
        p = y.copy()
        p[300:600, 100 + 40 * i:300 + 40 * i] = 235
        yield p


def _run(cmd, data):
    return subprocess.run(["ffmpeg", "-v", "error", *cmd], input=data, stdout=subprocess.PIPE, stderr=subprocess.PIPE, timeout=20)


def _good(raw, want):
    """The decoded pictures must be complete and look like the test pictures. A bad driver can give green or black ones."""
    size = W * H * 3 // 2
    if len(raw) != size * N:
        return False
    a = np.frombuffer(raw, np.uint8).reshape(N, size)
    return all(np.abs(a[i][:W * H].reshape(H, W)[::8, ::8].astype(int) - want[i][::8, ::8]).mean() < 6
               and abs(a[i][W * H:].mean() - 128) < 4 for i in (0, N // 2, N - 1))


def _waits(video):
    """The header of the video permits pictures out of order, so a player can hold some pictures back."""
    text = _run(["-v", "info", "-f", "h264", "-i", "-", "-c", "copy", "-bsf:v", "trace_headers", "-frames:v", "1", "-f", "null", "-"], video).stderr.decode(errors="replace")
    get = lambda name: (re.findall(name + r"\s+[01]+ = (\d+)", text) or [None])[0]
    return get("max_num_reorder_frames") != "0" and get("pic_order_cnt_type") != "2" and get("profile_idc") != "66"


def test(dev, kind="intel"):
    """Encode a short video in the same way as for a camera, then check each picture."""
    want, why = list(_pictures(N)), "no answer"
    raw = b"".join(p.tobytes() + b"\x80" * (W * H // 2) for p in want)
    to = ["-f", "rawvideo", "-pix_fmt", "yuv420p", "-"]
    for mode in NVIDIA if kind == "nvidia" else MODES:
        use = {"dev": dev, "kind": kind, "mode": mode}
        try:
            r = _run([*device(use), "-f", "rawvideo", "-pix_fmt", "yuv420p", "-video_size", f"{W}x{H}", "-framerate", "15", "-i", "-",
                      "-filter_complex", split(use, 640, 360), "-map", "[a]", *encoder(use, 15, 6000), "-f", "h264", "-",
                      "-map", "[c]", *encoder(use, 15, 500), "-f", "null", "-"], raw)
            if r.returncode or not r.stdout:
                why = (r.stderr.decode(errors="replace").strip().splitlines() or ["no video"])[0][:150]
                continue
            slices = len(re.findall(b"\0\0\1[\x01\x21\x41\x61\x05\x25\x45\x65]", r.stdout))
            if kind == "nvidia" and re.search(b"\0\0\1[\x06\x09]", r.stdout):
                why = "its video has data that Protect does not accept"
                continue
            if slices != N or not _good(_run(["-f", "h264", "-i", "-", *to], r.stdout).stdout, want):
                why = "the video of the chip is not correct"
                continue
            if kind == "nvidia" and _waits(r.stdout):
                why = "its video makes players wait"
                continue
            d = _run([*decoder(use), "-f", "h264", "-i", "-", *to], r.stdout)
            # ffmpeg writes an error if it must go back to the CPU. A message from libva is normal: it tries the drivers one after the other.
            errors = [x for x in d.stderr.decode(errors="replace").splitlines() if x.strip() and "libva" not in x]
            if errors:
                log.warning("the graphics chip does not decode: %s", errors[0][:200])
            return {**use, "decode": _good(d.stdout, want) and not errors, "text": ""}
        except subprocess.TimeoutExpired:
            return {"text": "The graphics chip did not answer in time."}
        except OSError as e:
            return {"text": str(e)}
    if re.search("libnvidia-encode|nvcuvid|libcuda|load CUDA|CUDA functions", why):
        why = "the container has no NVIDIA driver, see the README"
    return {"text": why}


def decoder(chip):
    return ["-hwaccel", "cuda"] if nvidia(chip) else ["-hwaccel", "vaapi", "-hwaccel_device", chip["dev"]]


def chip():
    """The chip to use, or None = CPU. The first call does the test."""
    global found
    with lock:
        if found is None:
            # An NVIDIA chip is here only if the user gave it to the container, so it is the first choice.
            devs = [(d, "nvidia") for d in sorted(glob.glob(os.environ.get("NVIDIA_DEVICES", "/dev/nvidia[0-9]*")))]
            devs += [(d, "intel") for d in sorted(glob.glob(os.environ.get("GPU_DEVICES", "/dev/dri/renderD*")))]
            found = {"text": "none"}
            old = None
            for d, kind in devs:
                try:
                    found = test(d, kind)
                except Exception as e:                        # never stop the video because of the chip
                    log.exception("graphics chip")
                    found = {"text": type(e).__name__}
                if found.get("dev"):
                    log.info("graphics chip: %s %s", kind, " ".join(found["mode"]))
                    break
                log.warning("graphics chip %s: %s", d, found["text"])
                found = old = old or found                    # show the problem of the first choice
            log.info("graphics chip: %s", status()["text"])
    return found if enabled and found.get("dev") else None


def failed(what):
    """The chip stopped during work. After some times, use the CPU until the app starts again."""
    global fails, found
    with lock:
        if what == "decode":
            found["decode"] = False                           # the same object: the encoder must not start again
            log.warning("the graphics chip cannot decode this video, the CPU does it")
            return
        fails += 1
        if fails >= 3:
            found = {"text": "The graphics chip stopped 3 times."}
            log.warning("the graphics chip stopped 3 times, the CPU does the work")


def status():
    f = found
    if f is None:
        return {"works": False, "text": "The test is not complete."}
    if f.get("dev"):
        return {"works": True, "text": "Works: " + ("NVIDIA " if nvidia(f) else "") + "encoder" + (" and decoder." if f["decode"] else ". The CPU decodes.")}
    return {"works": False, "text": "Not found. The CPU does the work." if f["text"] == "none" else f"Found, but the test failed ({f['text']}). The CPU does the work."}
