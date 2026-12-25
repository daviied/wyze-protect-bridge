"""Tells who is in the picture. Models: YuNet (MIT) finds faces, SFace (Apache-2.0) compares them. All on this computer.

Saved: the people that the user named (numbers that describe the face, and one small picture for each person).
Not saved: who came by, and unknown faces. They stay in memory, and go away at a restart.
"""
import base64, io, json, logging, os, secrets, threading, time

import numpy as np

from .detect import yield_cpu

log = logging.getLogger("faces")
FOLDER = os.environ.get("FACE_MODELS", "/opt/models")
SIZE = 640
EYES = np.array([[38.2946, 51.6963], [73.5318, 51.5014], [56.0252, 71.7366], [41.5493, 92.3655], [70.7299, 92.2041]])   # SFace: eyes, nose, mouth
SAME = 0.40             # similarity (-1 to 1) for the same person. OpenCV uses 0.363
SMALL = 32              # pixels. Smaller faces do not have sufficient detail
VISIT, KEEP, MOST = 60, 40, 12


def picture(frame, w, h):
    from PIL import Image
    a, n = np.frombuffer(frame, np.uint8), w * h
    y, u, v = (Image.fromarray(p) for p in (a[:n].reshape(h, w), a[n:n * 5 // 4].reshape(h // 2, w // 2), a[n * 5 // 4:].reshape(h // 2, w // 2)))
    return Image.merge("YCbCr", [y, u.resize(y.size), v.resize(y.size)]).convert("RGB")


class Models:
    def __init__(self, folder=FOLDER):
        import onnxruntime as ort
        o = ort.SessionOptions()
        o.log_severity_level = 3
        o.intra_op_num_threads = min(2, os.cpu_count() or 1)
        self.find, self.code = (ort.InferenceSession(f"{folder}/{n}.onnx", o, providers=["CPUExecutionProvider"]) for n in ("yunet", "sface"))

    def faces(self, im, least=0.8):
        """List of (score, box, five points) in pixels, the best first."""
        r = min(SIZE / im.width, SIZE / im.height, 2)
        tw, th = int(im.width * r), int(im.height * r)
        x = np.zeros((1, 3, SIZE, SIZE), np.float32)
        x[0, :, :th, :tw] = np.asarray(im.resize((tw, th)), np.float32)[:, :, ::-1].transpose(2, 0, 1)
        names = [o.name for o in self.find.get_outputs()]
        d = dict(zip(names, self.find.run(None, {self.find.get_inputs()[0].name: x})))
        found = []
        for s in (8, 16, 32):
            n = SIZE // s
            score = np.sqrt(np.clip(d[f"cls_{s}"].ravel(), 0, 1) * np.clip(d[f"obj_{s}"].ravel(), 0, 1))
            box, points = d[f"bbox_{s}"].reshape(-1, 4), d[f"kps_{s}"].reshape(-1, 5, 2)
            for i in np.flatnonzero(score > least):
                cell = np.array([i % n, i // n])
                (cx, cy), (bw, bh) = (box[i, :2] + cell) * s / r, np.exp(box[i, 2:]) * s / r
                found.append((float(score[i]), (cx - bw / 2, cy - bh / 2, bw, bh), (points[i] + cell) * s / r))
        out = []
        for f in sorted(found, key=lambda f: -f[0]):
            if all(self._apart(f[1], o[1]) for o in out):
                out.append(f)
        return out

    @staticmethod
    def _apart(a, b):
        from .detect import iou
        return iou(a, b) < 0.3

    def vector(self, im, points):
        """Turn the face to the standard position, then describe it with 128 numbers."""
        from PIL import Image
        # The standard position -> the picture, with one scale and one angle: x = a*u - b*v + c, y = b*u + a*v + d
        u, v, one, zero = EYES[:, 0], EYES[:, 1], np.ones(5), np.zeros(5)
        m = np.concatenate([np.stack([u, -v, one, zero], 1), np.stack([v, u, zero, one], 1)])
        a, b, c, d = np.linalg.lstsq(m, np.concatenate([points[:, 0], points[:, 1]]), rcond=None)[0]
        k = max(1, int(np.hypot(a, b)))                       # a big face: first make a bigger copy, so no detail is skipped
        t = im.transform((112 * k, 112 * k), Image.AFFINE, (a / k, -b / k, c, b / k, a / k, d), Image.BILINEAR)
        x = np.asarray(t.resize((112, 112), Image.BOX), np.float32).transpose(2, 0, 1)[None]
        e = self.code.run(None, {self.code.get_inputs()[0].name: x})[0][0]
        return e / (np.linalg.norm(e) or 1)


def small(im, box):
    x, y, w, h = box
    m = 0.35 * max(w, h)
    b = io.BytesIO()
    c = im.crop((int(max(0, x - m)), int(max(0, y - m)), int(min(im.width, x + w + m)), int(min(im.height, y + h + m))))
    c.thumbnail((160, 160))
    c.save(b, "JPEG", quality=85)
    return b.getvalue()


class Faces:
    def __init__(self, path, cams, on=False):
        self.path, self.cams, self.on = path, cams, on
        self.people, self.seen, self.times = {}, [], {}
        self.models, self.error, self.run = None, "", True
        self.lock, self.load = threading.RLock(), threading.Lock()
        try:
            with open(path) as f:
                self.people = json.load(f)
        except FileNotFoundError:
            pass
        except ValueError:
            log.error("the list of people is damaged")
        self.wake = threading.Event()
        threading.Thread(target=self._run, daemon=True).start()

    def _models(self):
        with self.load:
            self.models = self.models or Models()
            return self.models

    # ---- people
    def _save(self):
        os.makedirs(os.path.dirname(self.path), mode=0o700, exist_ok=True)
        with os.fdopen(os.open(self.path + ".new", os.O_WRONLY | os.O_CREAT | os.O_TRUNC, 0o600), "w") as f:
            json.dump(self.people, f)
        os.replace(self.path + ".new", self.path)

    def _add(self, name, vector, img):
        name = " ".join(str(name).split())[:40]
        if not name:
            raise ValueError("Type a name")
        pid = next((i for i, p in self.people.items() if p["name"].lower() == name.lower()), None)
        if not pid:
            pid = secrets.token_hex(6)
            self.people[pid] = {"name": name, "vectors": [], "img": base64.b64encode(img).decode()}
        p = self.people[pid]
        p["vectors"] = (p["vectors"] + [[round(float(x), 5) for x in vector]])[-MOST:]
        self._save()
        for s in self.seen:                                   # this can also be the person in earlier pictures
            if not s["who"]:
                s["who"] = self.who(s["vector"])
        return pid

    def photo(self, name, data):
        from PIL import Image, ImageOps
        if not " ".join(str(name).split()):
            raise ValueError("Type a name")
        try:
            Image.MAX_IMAGE_PIXELS = 50_000_000
            im = ImageOps.exif_transpose(Image.open(io.BytesIO(data), formats=("JPEG", "PNG", "WEBP"))).convert("RGB")
        except Exception:
            raise ValueError("This file is not a picture that the app can read")
        im.thumbnail((1920, 1920))
        m = self._models()
        f = [x for x in m.faces(im) if x[1][2] >= SMALL]
        if len(f) != 1:
            raise ValueError("There is no clear face in this picture" if not f else "There is more than one face. Use a picture of one person")
        v = m.vector(im, f[0][2])
        with self.lock:
            return self._add(name, v, small(im, f[0][1]))

    def name(self, sid, name):
        with self.lock:
            s = next((s for s in self.seen if s["id"] == sid), None)
            if not s:
                raise ValueError("This picture is no longer in the list")
            s["who"] = self._add(name, s["vector"], s["img"])

    def forget(self, pid=None):
        """Delete one person, or all face data."""
        with self.lock:
            if pid:
                self.people.pop(pid, None)
                self._save()
                self.seen = [s for s in self.seen if s["who"] != pid]
            else:
                self.people, self.seen = {}, []
                if os.path.exists(self.path):
                    os.remove(self.path)

    def image(self, i):
        with self.lock:
            if i in self.people:
                return base64.b64decode(self.people[i]["img"])
            return next((s["img"] for s in self.seen if s["id"] == i), None)

    def state(self):
        with self.lock:
            return {"on": self.on, "error": self.error,
                    "people": [{"id": i, "name": p["name"], "photos": len(p["vectors"])} for i, p in sorted(self.people.items(), key=lambda x: x[1]["name"].lower())],
                    "seen": [{"id": s["id"], "time": int(s["last"]), "camera": s["camera"], "name": self.people[s["who"]]["name"] if s["who"] in self.people else ""}
                             for s in reversed(self.seen) if s["hits"] >= 2]}

    def who(self, v):
        best = max(((float(np.dot(v, w)), i) for i, p in self.people.items() for w in p["vectors"]), default=(0, None))
        return best[1] if best[0] >= SAME else None

    # ---- cameras
    def look(self, camera, frame, w, h, now=None):
        now, m, im = now or time.time(), self._models(), picture(frame, w, h)
        for score, box, points in m.faces(im)[:5]:
            if min(box[2:]) < SMALL:
                continue
            v = m.vector(im, points)
            with self.lock:
                who = self.who(v)
                # The same visit: the same person, or a face that looks the same. A face that turns away does not become a stranger.
                s = next((s for s in reversed(self.seen) if s["camera"] == camera and now - s["last"] < VISIT
                          and (who and s["who"] == who or np.dot(v, s["vector"]) >= SAME - 0.05)), None)
                worth = score * min(box[2:])
                if not s:
                    s = {"id": secrets.token_hex(6), "camera": camera, "who": who, "hits": 0, "worth": 0}
                    self.seen = (self.seen + [s])[-KEEP:]
                s["hits"] += 1                                # one bad result is not a visit: the list shows two or more
                s["last"], s["who"] = now, who or s["who"]
                if worth > s["worth"]:
                    s.update(worth=worth, vector=v, img=small(im, box))
                if s["hits"] == 2:
                    log.info("%s: %s face", camera, "a known" if s["who"] else "an unknown")     # no names in the log

    def _run(self):
        yield_cpu()
        while self.run:
            self.wake.wait(0.5)
            if not self.on:
                continue
            for cam in list(self.cams()):
                out, frame, t = cam.out, cam.out.full, cam.out.t
                busy = cam.flag or time.time() - cam.found[0] < 5         # only while something occurs
                if not (cam.c["faces"] and busy and frame and out.live) or t - self.times.get(cam.c["id"], 0) < 0.5:
                    continue
                self.times[cam.c["id"]] = t
                try:
                    self.look(cam.c["name"], frame, out.w, out.h)
                    self.error = ""
                except Exception as e:                        # one bad picture must not stop the others
                    if not self.error:
                        log.exception("faces")
                    self.error = f"Faces: {type(e).__name__}"

    def close(self):
        self.run = False
        self.wake.set()
