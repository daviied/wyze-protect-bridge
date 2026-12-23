"""Finds people, vehicles and animals in the live pictures. Model: YOLOX (Apache-2.0), on the CPU."""
import http.client, json, logging, os, threading, time

import numpy as np

log = logging.getLogger("detect")
MODEL = os.environ.get("AI_MODEL", "/opt/models/yolox_tiny.onnx")
SIZE = 416
KINDS = {0: "person", **dict.fromkeys((1, 2, 3, 5, 7), "vehicle"), **dict.fromkeys(range(14, 24), "animal")}   # COCO classes
MIN_BOX = 12            # smaller boxes (of 1000) are usually errors


def shrink(frame, w, h):
    """I420 picture -> model input (BGR, 0 to 255, grey border) and its scale."""
    from PIL import Image
    r = min(SIZE / w, SIZE / h)
    tw, th = int(w * r), int(h * r)
    a = np.frombuffer(frame, np.uint8)
    n, c = w * h, w * h // 4
    small = [np.asarray(Image.fromarray(p).resize((tw, th), Image.BILINEAR), np.float32)
             for p in (a[:n].reshape(h, w), a[n:n + c].reshape(h // 2, w // 2), a[n + c:].reshape(h // 2, w // 2))]
    y, u, v = (small[0] - 16) * 1.164, small[1] - 128, small[2] - 128
    out = np.full((1, 3, SIZE, SIZE), 114, np.float32)
    out[0, :, :th, :tw] = np.clip([y + 2.018 * u, y - 0.391 * u - 0.813 * v, y + 1.596 * v], 0, 255)
    return out, r


def grid():
    cells = []
    for s in (8, 16, 32):
        n = SIZE // s
        y, x = np.mgrid[:n, :n]
        cells.append(np.stack([x.ravel(), y.ravel(), np.full(n * n, s)], 1))
    return np.concatenate(cells).astype(np.float32)


def iou(a, b):
    x, y = max(a[0], b[0]), max(a[1], b[1])
    w, h = min(a[0] + a[2], b[0] + b[2]) - x, min(a[1] + a[3], b[1] + b[3]) - y
    if w <= 0 or h <= 0:
        return 0
    return w * h / (a[2] * a[3] + b[2] * b[3] - w * h)


class Model:
    def __init__(self, path=MODEL):
        import onnxruntime as ort
        o = ort.SessionOptions()
        o.intra_op_num_threads = min(4, max(1, (os.cpu_count() or 2) // 2))
        self.net, self.cells = ort.InferenceSession(path, o, providers=["CPUExecutionProvider"]), grid()

    def __call__(self, frame, w, h, least=0.5):
        """List of {type, confidence, coord}. coord = x, y, width, height from 0 to 1000, as Protect uses it."""
        x, r = shrink(frame, w, h)
        p = self.net.run(None, {self.net.get_inputs()[0].name: x})[0][0]
        score = p[:, 4:5] * p[:, 5:]
        cls = score.argmax(1)
        best = score[np.arange(len(p)), cls]
        out = []
        for i in np.argsort(-best):
            if best[i] < least or len(out) >= 20:
                break
            kind = KINDS.get(int(cls[i]))
            if not kind:
                continue
            s = self.cells[i, 2]
            cx, cy = (p[i, :2] + self.cells[i, :2]) * s / r
            bw, bh = np.exp(p[i, 2:4]) * s / r
            x0, y0 = max(0, (cx - bw / 2) / w * 1000), max(0, (cy - bh / 2) / h * 1000)
            x1, y1 = min(1000, (cx + bw / 2) / w * 1000), min(1000, (cy + bh / 2) / h * 1000)
            box = [int(x0), int(y0), int(x1 - x0), int(y1 - y0)]
            if min(box[2:]) >= MIN_BOX and all(k["type"] != kind or iou(k["coord"], box) < 0.45 for k in out):
                out.append({"type": kind, "confidence": round(float(best[i]), 3), "coord": box})
        return out


WHOLE = [0, 0, 1000, 1000]


class Tracker:
    """Gives each object a stable number, and hides things that do not move (a parked car)."""

    def __init__(self):
        self.tracks, self.n = [], 0

    def update(self, boxes, now):
        self.tracks = [t for t in self.tracks if now - t["seen"] < 4]
        free, out = list(self.tracks), []
        for b in boxes:
            cx, cy = b["coord"][0] + b["coord"][2] / 2, b["coord"][1] + b["coord"][3] / 2

            def near(t):
                o = t["coord"]
                far = np.hypot(cx - o[0] - o[2] / 2, cy - o[1] - o[3] / 2) / (max(*o[2:], *b["coord"][2:]) or 1)
                return max(iou(o, b["coord"]), 0.4 - far * 0.4)
            t = max((t for t in free if t["type"] == b["type"]), key=near, default=None)
            if t and near(t) > 0.05:
                free.remove(t)
            else:
                self.n = self.n % 1_000_000 + 1
                t = {"id": self.n, "type": b["type"], "from": (cx, cy), "hits": 0, "moves": 0, "on": False}
                self.tracks.append(t)
            t.update(coord=b["coord"], seen=now)
            t["hits"] += 1
            moved = np.hypot(cx - t["from"][0], cy - t["from"][1]) > max(15, min(b["coord"][2:]) * 0.25)
            t["moves"] = t["moves"] + 1 if moved else 0
            # One bad result is not an event: a person must be there two times, and other things must move.
            t["on"] = t["on"] or (t["hits"] >= 2 if b["type"] == "person" else t["moves"] >= 2)
            if t["on"]:
                out.append({**b, "track_id": t["id"]})
        return out


def post(port, path, body):
    c = http.client.HTTPConnection("127.0.0.1", port, timeout=2)
    try:
        c.request("POST", path, json.dumps(body), {"Content-Type": "application/json"})
        return c.getresponse().status == 200
    except OSError:                                          # the connection to Protect starts again
        return False
    finally:
        c.close()


def number(v):
    return v if isinstance(v, (int, float)) and not isinstance(v, bool) and 0 <= v <= 100 else None


def motion_zones(port):
    """The motion zones that the user drew in Protect: {id: (points, sensitivity)}. None = not known now."""
    c = http.client.HTTPConnection("127.0.0.1", port, timeout=2)
    try:
        c.request("GET", "/settings")
        conf = json.loads(c.getresponse().read()).get("ChangeSmartMotionSettings")
        if conf is None:
            return None
        out = {}
        for z, v in (conf.get("zones") or {}).items():
            at = v.get("coord") or [] if isinstance(v, dict) else None
            if at is not None:                                # a zone with no points is the full picture
                points = tuple(zip(at[::2], at[1::2])) if len(at) >= 6 else ((0, 0), (1000, 0), (1000, 1000), (0, 1000))
                own = number(v.get("sensitivity"))
                out[str(z)] = (points, number(conf.get("sensitivity")) if own is None else own)
        return out
    except (OSError, ValueError, AttributeError, TypeError):
        return None
    finally:
        c.close()


class Worker:
    """One thread for all cameras. cams() gives (camera, sink port) pairs."""

    PERIOD = 0.1

    def __init__(self, cams):
        self.cams, self.models, self.run, self.error = cams, {}, True, ""
        self.state = {}                                       # camera: [tracker, frame time, motion post time, motion zones, settings time]
        self.thread = threading.Thread(target=self._run, daemon=True)
        self.thread.start()

    def _run(self):
        while self.run:
            start = time.monotonic()
            cams = self.cams()
            self.state = {k: v for k, v in self.state.items() if any(k is c for c, _ in cams)}
            for cam, port in cams:
                try:
                    self._one(cam, port, self.state.setdefault(cam, [Tracker(), 0, 0, [], 0]))
                except Exception as e:                        # one bad picture must not stop the others
                    if self.error != str(e):
                        log.exception("detection")
                    self.error = str(e)
            time.sleep(max(0.02, self.PERIOD - (time.monotonic() - start)))

    def _one(self, cam, port, st):
        now = time.time()
        if now - st[4] > 3:
            st[4], zones = now, motion_zones(port)
            if zones is not None and zones != cam.zones:
                log.info("%s: %s motion zones from Protect", cam.c["name"], len(zones))
                cam.set_zones(zones)
        on = cam.active_zones()
        if on != st[3] or on and now - st[2] > 1:
            post(port, "/motion", {"zones": on})
            st[2], st[3] = now, on
        out, frame, t = cam.out, cam.out.full, cam.out.t
        if cam.c["ai_source"] == "wyze":
            return self._told(cam, port, st, now)
        if cam.c["ai_source"] == "motion" and not cam.flag:
            return
        # No type selected: the model does not run. The small tolerance keeps the rate correct for the 0.1 s steps.
        if not cam.c["ai_types"] or frame is None or t - st[1] < 1 / cam.c["ai_rate"] - 0.05 or not out.live:
            return
        st[1] = t
        truth = getattr(out.source, "truth", None)            # the virtual camera knows where its person is
        if truth:
            boxes = [{**b, "coord": out.look.box(b["coord"])} for b in truth()]
        else:
            size = cam.c["ai_model"]
            if size not in self.models:
                self.models[size] = Model(MODEL.replace("tiny", size))
            boxes = self.models[size](frame, out.w, out.h, cam.c["ai_confidence"] / 100)
        boxes = [b for b in boxes if b["type"] in cam.c["ai_types"]]
        self.error = ""
        boxes = st[0].update(boxes, now)
        if boxes:
            cam.found = (now, boxes[0]["type"])
        cam.follow(boxes)
        # The zones need the place in the full picture. Protect draws the box on the zoomed picture.
        post(port, "/detections", {"frameWallMs": int(t * 1000), "boxes": [{**b, "shown": out.zoom.box(b["coord"])} for b in boxes]})

    def _told(self, cam, port, st, now):
        """The AI of Wyze gives no position, so the box is the full picture. No model runs here."""
        kinds = [k for k in cam.c["ai_types"] if cam.told.get(k, 0) > now]
        if kinds and cam.out.live and now - st[1] >= 1:
            st[1] = now
            self.error, cam.found = "", (now, kinds[0])
            post(port, "/detections", {"frameWallMs": int(cam.out.t * 1000), "boxes": [
                {"type": k, "confidence": 0.9, "coord": WHOLE, "track_id": 2_000_000 + i} for i, k in enumerate(kinds)]})

    def close(self):
        self.run = False
