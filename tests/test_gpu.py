"""The graphics chip. There is no chip in the test, so a stand-in for ffmpeg changes the commands to the CPU."""
import os, shutil, stat, sys, time

import pytest

from app import gpu
from app.config import CAMERA
from app.video import Output, Session

FAKE = """#!{python} -I
import os, sys
a, out, bad = sys.argv[1:], [], os.environ.get("BAD", "")
open({log!r}, "a").write(" ".join(a) + "\\n")
if "-vaapi_device" in a and (bad == "driver" or bad == "low" and "-low_power" in a):
    sys.exit("Failed to initialise VAAPI connection: -1")
if "-hwaccel" in a:
    print("[AVHWDeviceContext @ 0x1] libva: /usr/lib/dri/iHD_drv_video.so init failed", file=sys.stderr)      # normal on an older chip
    if bad == "decode":
        print("[h264 @ 0x1] Failed setup for format vaapi: hwaccel initialisation returned error.", file=sys.stderr)
    sys.stderr.flush()
i = 0
while i < len(a):
    if a[i] in ("-vaapi_device", "-hwaccel", "-hwaccel_device", "-low_power", "-rc_mode", "-async_depth", "-sei"):
        i += 2
        continue
    v = a[i].replace("format=nv12,hwupload", "format=yuv420p").replace("scale_vaapi=w=640:h=360", "scale=640:360")
    if v == "h264_vaapi":
        out += ["libx264", "-preset", "ultrafast", "-tune", "zerolatency", "-x264-params", "sliced-threads=%d:slices=%d" % ((1, 4) if bad == "slices" else (0, 1))]
        if bad == "green":
            out += ["-vf", "lutyuv=u=60"]
    else:
        out.append(v)
    i += 1
os.execv({real!r}, ["ffmpeg", *out])
"""


@pytest.fixture
def chip(tmp_path, monkeypatch):
    log = tmp_path / "log"
    f = tmp_path / "bin" / "ffmpeg"
    f.parent.mkdir()
    f.write_text(FAKE.format(python=sys.executable, log=str(log), real=shutil.which("ffmpeg")))
    f.chmod(f.stat().st_mode | stat.S_IXUSR)
    (tmp_path / "renderD128").touch()
    monkeypatch.setenv("PATH", f"{f.parent}:{os.environ['PATH']}")
    monkeypatch.setenv("GPU_DEVICES", str(tmp_path / "renderD*"))
    for k, v in (("found", None), ("fails", 0), ("enabled", True)):
        monkeypatch.setattr(gpu, k, v)
    return log


def test_checks(chip, monkeypatch):
    """Use the chip only if its video is correct."""
    got = gpu.chip()
    assert "-sei 0" in chip.read_text()
    assert got["mode"] == gpu.MODES[0] and got["decode"] and gpu.status()["works"]
    for bad, works in (("low", True), ("decode", True), ("slices", False), ("green", False), ("driver", False)):
        monkeypatch.setenv("BAD", bad)
        gpu.found = None
        assert bool(gpu.chip()) is works, bad
        assert gpu.status()["works"] is works
        if works:
            assert gpu.found["mode"] == gpu.MODES[bad == "low"] and gpu.found["decode"] is (bad != "decode")
    monkeypatch.setenv("GPU_DEVICES", "/none*")
    gpu.found = None
    assert gpu.chip() is None and "Not found" in gpu.status()["text"]


def test_output(chip, tmp_path, monkeypatch):
    """The encoder uses the chip. After three stops, or if the user turns it off, it uses the CPU."""
    real, cmds = Output._cmd, []

    def cmd(self, audio=None, chip=None):
        c = real(self, audio, chip)
        while "rtsp" in c:
            i = c.index("rtsp")
            c[i - 1:i + 4] = ["-f", "null", "-"]
        cmds.append(chip)
        return ["false"] if chip and len(cmds) < 4 else c                            # the first three stop
    monkeypatch.setattr(Output, "_cmd", cmd)
    out = Output({**CAMERA, "_w": 640, "height": 360, "name": "x", "protocol": "unifi", "sound": False}, "x", lambda z: None)

    def until(ok, limit=20):
        end = time.time() + limit
        while not ok():
            assert time.time() < end, cmds
            time.sleep(.05)
    try:
        until(lambda: len(cmds) == 4)
        assert all(cmds[:3]) and cmds[3] is None and "stopped" in gpu.status()["text"]
        gpu.found, gpu.fails = {"dev": "/x", "mode": gpu.MODES[1], "decode": True, "text": ""}, 0
        until(lambda: len(cmds) == 5)
        assert cmds[4]
        gpu.enabled = False
        until(lambda: len(cmds) == 6)
        assert cmds[5] is None and gpu.fails == 0                                   # a change by the user is no fault
    finally:
        out.close()


def test_decoder(chip, monkeypatch):
    """The decoder uses the chip. If it gives no picture, the CPU does it."""
    rx = ("import sys,struct,subprocess,time,re\n"
          "v=subprocess.run(['ffmpeg','-v','error','-f','lavfi','-i','testsrc2=size=640x360:rate=20:duration=8','-c:v','libx264','-preset','ultrafast','-tune','zerolatency',"
          "'-g','20','-x264-params','sliced-threads=0:slices=1:aud=1','-pix_fmt','yuv420p','-f','h264','-'],stdout=subprocess.PIPE).stdout\n"
          "for p in v.split(b'\\0\\0\\0\\1\\x09')[1:]:\n"
          "    p=b'\\0\\0\\0\\1\\x09'+p; sys.stdout.buffer.write(struct.pack('>BI',2,len(p))+p); sys.stdout.buffer.flush(); time.sleep(.02)\n"
          "time.sleep(2)")
    monkeypatch.setattr("app.video.RECEIVER", [sys.executable, "-c", rx])
    for broken in ((), ("-discard", "all"), ("-skip_frame", "all")):               # works, stops, gives no picture
        gpu.found = {"dev": "/dev/null", "mode": gpu.MODES[0], "decode": True, "text": ""}
        if broken:
            monkeypatch.setattr(gpu, "decoder", lambda chip, b=broken: list(b))
        got = []
        s = Session({}, 640, 360, lambda ses, f: got.append(time.time()))
        end = time.time() + 12
        while not s.dead and len(got) < 40 and time.time() < end:
            time.sleep(.05)
        s.close()
        assert len(got) >= 40 and gpu.found["decode"] is not bool(broken)
        assert ("-hwaccel vaapi" in chip.read_text()) or broken


FAKE_NV = """#!{python} -I
import os, sys
a, out, bad = sys.argv[1:], [], os.environ.get("BAD", "")
open({log!r}, "a").write(" ".join(a) + "\\n")
if "h264_nvenc" in a and (bad == "driver" or bad == "aq" and "-spatial-aq" in a or bad == "scale" and "scale_cuda" in " ".join(a)):
    sys.exit("[h264_nvenc @ 0x1] Cannot load libnvidia-encode.so.1" if bad == "driver" else "no")
i = 0
while i < len(a):
    if a[i] in ("-hwaccel", "-tune", "-delay", "-zerolatency", "-rc", "-spatial-aq", "-preset") and "libx264" not in a:
        i += 2
        continue
    v = a[i].replace("format=nv12,hwupload_cuda", "format=yuv420p").replace("scale_cuda=w=640:h=360", "scale=640:360")
    if v == "h264_nvenc":
        x = "sliced-threads=0:slices=1:nal-hrd=vbr:pic-struct=1"      # timing data before each picture, as the real chip
        out += ["libx264", "-preset", "ultrafast", "-x264-params", x] + ([] if bad == "waits" else ["-tune", "zerolatency"])
    elif v == "-bf" and bad == "waits" and "main" in a:       # a header that permits pictures out of order
        out += ["-bf", "2"]
        i += 1
    else:
        out.append(v)
    i += 1
os.execv({real!r}, ["ffmpeg", *out])
"""


def test_nvidia(tmp_path, monkeypatch):
    log = tmp_path / "log"
    f = tmp_path / "bin" / "ffmpeg"
    f.parent.mkdir()
    f.write_text(FAKE_NV.format(python=sys.executable, log=str(log), real=shutil.which("ffmpeg")))
    f.chmod(f.stat().st_mode | stat.S_IXUSR)
    (tmp_path / "nvidia0").touch()
    (tmp_path / "nvidiactl").touch()
    monkeypatch.setenv("PATH", f"{f.parent}:{os.environ['PATH']}")
    monkeypatch.setenv("NVIDIA_DEVICES", str(tmp_path / "nvidia[0-9]*"))
    monkeypatch.setenv("GPU_DEVICES", "/none*")
    monkeypatch.setattr(gpu, "enabled", True)
    for bad, mode in (("", 0), ("aq", 1), ("scale", 2), ("waits", 3), ("driver", None)):
        monkeypatch.setenv("BAD", bad)
        monkeypatch.setattr(gpu, "found", None)
        got = gpu.chip()
        if mode is None:
            assert got is None and "no NVIDIA driver" in gpu.status()["text"]
            continue
        assert got and got["mode"] == gpu.NVIDIA[mode] and got["decode"], (bad, gpu.found)
        assert "NVIDIA encoder and decoder" in gpu.status()["text"]
        out = Output.__new__(Output)
        out.url, out.w, out.h, out.fps, out.rate, out.sub = "rtsp://x", 1920, 1080, 15, 3000, (1280, 720, 1500)
        cmd = " ".join(out._cmd(None, got))
        assert cmd.count("h264_nvenc") == 2 and "vaapi" not in cmd and ("scale_cuda=w=1280:h=720" in cmd) is (bad != "scale")
        assert cmd.count(gpu.CLEAN) == 2
    assert "-hwaccel cuda" in log.read_text()
    monkeypatch.setenv("BAD", "")                             # with the timing data, Protect does not show the live view
    monkeypatch.setattr(gpu, "found", None)
    monkeypatch.setattr(gpu, "CLEAN", "null")
    assert gpu.chip() is None and "Protect does not accept" in gpu.status()["text"]
