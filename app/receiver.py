"""Child process: joins one Agora channel and writes the camera's encoded video to stdout.

stdin : line 1 = session JSON. Later lines = JSON messages for the camera data channel.
stdout: records of <1 byte codec><4 byte length><frame>. Codec: 2 = H.264, 3 = H.265, 1 = sound (16 kHz mono, 16 bit).
It is a separate process because the native SDK allows one instance for each process, and
so that an SDK crash cannot stop the other cameras.
"""
import base64, json, os, struct, sys, threading, time

CODECS = {2: 2, 7: 2, 3: 3}


def shape(data):
    """The names in a message, and the values only of a position: the log must not contain private data."""
    try:
        d = json.loads(data)
    except ValueError:
        return f"{'text' if data[:1].isalnum() else 'data'}, not JSON"
    out = []

    def walk(x, path):
        if isinstance(x, dict):
            for k, v in x.items():
                walk(v, f"{path}.{str(k)[:40]}")
        elif isinstance(x, list):
            for v in x[:5]:
                walk(v, path)
        elif path.endswith((".cmd", ".action", ".event")):
            out.append(f"{path[1:]}={str(x)[:60]}")
        else:
            out.append(path[1:])
    walk(d, "")
    return " ".join(dict.fromkeys(out))[:300]


def main():
    out = os.fdopen(os.dup(1), "wb", buffering=0)
    os.dup2(2, 1)                       # the native SDK prints to stdout: send that to stderr
    s = json.loads(sys.stdin.readline())

    from agora.rtc.agora_service import AgoraService
    from agora.rtc.agora_base import (AgoraServiceConfig, AudioScenarioType, EncryptionConfig, RTCConnConfig,
                                      RtcConnectionPublishConfig, VideoSubscriptionOptions, VideoStreamType)
    from agora.rtc.rtc_connection_observer import IRTCConnectionObserver
    from agora.rtc.video_encoded_frame_observer import IVideoEncodedFrameObserver

    def note(msg):
        print(f"[receiver] {msg}", file=sys.stderr, flush=True)

    stop, joined, lock = threading.Event(), threading.Event(), threading.Lock()
    peers, bad = set(), set()

    class Conn(IRTCConnectionObserver):       # callbacks must not call the SDK, so they only set flags
        def on_connected(self, c, info, reason):
            note("connected")
            joined.set()

        def on_user_joined(self, c, uid):
            note("camera joined")
            peers.add(uid.decode() if isinstance(uid, bytes) else str(uid))
            joined.set()

        def on_user_left(self, c, uid, reason):
            note("camera left")
            stop.set()

        def on_connection_failure(self, c, info, reason):
            note(f"connection failure {reason}")
            stop.set()

        def on_encryption_error(self, c, error_type):
            note(f"encryption error {error_type}")

        def on_token_privilege_did_expire(self, c):
            stop.set()

    def watch():
        """Log each kind of message from the camera one time, to know if it tells its position."""
        from agora.rtc.local_user_observer import IRTCLocalUserObserver
        kinds = set()

        class Mail(IRTCLocalUserObserver):
            def on_stream_message(self, user, uid, stream, data, length):
                try:
                    kind = shape(data)
                    if kind not in kinds and len(kinds) < 20:
                        kinds.add(kind)
                        note(f"message from the camera: {kind}")
                except Exception:                                 # a callback of the native SDK must not fail
                    pass
        conn.register_local_user_observer(Mail())

    class Video(IVideoEncodedFrameObserver):
        def on_encoded_video_frame(self, uid, buf, length, info):
            codec = CODECS.get(int(info.codec_type))
            if not codec:
                if info.codec_type not in bad:
                    bad.add(info.codec_type)
                    note(f"unsupported codec {info.codec_type}")
                return
            try:
                with lock:
                    out.write(struct.pack(">BI", codec, length) + buf)
            except OSError:
                stop.set()

    def listen():
        from agora.rtc.audio_frame_observer import IAudioFrameObserver

        class Ear(IAudioFrameObserver):
            heard = False

            def on_playback_audio_frame_before_mixing(self, user, channel, uid, frame, *vad):
                if not self.heard:
                    self.heard = True
                    note("camera sends sound")
                try:
                    pcm = bytes(frame.buffer)
                    with lock:
                        out.write(struct.pack(">BI", 1, len(pcm)) + pcm)
                except OSError:
                    stop.set()
                return 1
        user = conn.local_user
        results = (user.set_playback_audio_frame_before_mixing_parameters(1, 16000),
                   conn.register_audio_frame_observer(Ear(), 0, None), user.subscribe_all_audio())
        if any(r is not None and r < 0 for r in results):
            note(f"sound is not possible: {results}")

    svc = AgoraService()
    svc.initialize(AgoraServiceConfig(appid=s["app_id"], enable_video=1, enable_audio_processor=int(bool(s.get("sound") or s.get("talk"))),
                                      audio_scenario=AudioScenarioType.AUDIO_SCENARIO_CHORUS,
                                      log_path="/tmp/agora/sdk.log", data_dir="/tmp/agora", config_dir="/tmp/agora"))
    conn = svc.create_rtc_connection(
        RTCConnConfig(auto_subscribe_audio=0, auto_subscribe_video=0),
        RtcConnectionPublishConfig(audio_scenario=AudioScenarioType.AUDIO_SCENARIO_CHORUS,
                                   is_publish_audio=bool(s.get("talk")), is_publish_video=False))
    obs, video = Conn(), Video()
    conn.register_observer(obs)
    conn.register_video_encoded_frame_observer(video)
    conn.local_user.subscribe_all_video(VideoSubscriptionOptions(
        type=VideoStreamType.VIDEO_STREAM_HIGH, encodedFrameOnly=True))
    try:
        watch()
    except Exception as e:                  # the video must continue
        note(f"messages are not possible: {type(e).__name__}")
    if s.get("sound"):
        try:
            listen()
        except Exception as e:              # the video must continue
            note(f"sound is not possible: {type(e).__name__}")
    r = conn.enable_encryption(1, EncryptionConfig(encryption_mode=s["mode"], encryption_key=s["key"],
                                                   encryption_kdf_salt=bytearray(base64.b64decode(s["salt"]))))
    if r != 0:
        note(f"enable_encryption returned {r}")
        os._exit(3)
    r = conn.connect(s["token"], s["channel"], s["uid"])
    if r != 0:
        note(f"connect returned {r}")
        os._exit(4)

    def send(obj):
        r = conn.send_stream_message(json.dumps(obj))
        if r != 0:
            note(f"data message returned {r}")

    def identify():
        # Without check-user, the camera stops its video.
        cmds = [{"cmd": "run_action", "action": "sight-safe::check-user", "params": {"userId": s["user_id"]}},
                {"cmd": "set_property", "props": {"camera::resolution": s["resolution"]}}]
        for c in cmds:
            send([c])

    talking = []

    def speak(part):
        """Sound for the speaker of the camera. An empty part is the end."""
        if part and not talking:
            talking.append(1)
            note(f"talk starts: {conn.publish_audio()}")
        if part:
            r = conn.push_audio_pcm_data(bytearray(base64.b64decode(part)), 16000, 1)      # the SDK needs a writable buffer
            if r is not None and r < 0 and len(talking) < 2:
                talking.append(1)
                note(f"talk sound was refused: {r}")
        elif talking:
            talking.clear()
            time.sleep(0.5)
            conn.unpublish_audio()

    def commands():
        for line in sys.stdin:
            msg = json.loads(line)
            if "speak" in msg:
                if s.get("talk"):
                    try:
                        speak(msg["speak"])
                    except Exception as e:                    # pan/tilt must continue
                        s["talk"] = False
                        note(f"talk is not possible: {type(e).__name__}")
            elif msg.get("resolution"):
                s["resolution"] = msg["resolution"]
                identify()
            else:
                send(msg)
        stop.set()                      # the parent closed the pipe

    threading.Thread(target=commands, daemon=True).start()
    start, last = time.time(), 0
    while not stop.wait(0.2):
        if joined.is_set() or (time.time() - last > 12 and last):
            if joined.is_set():
                time.sleep(0.3)
            joined.clear()
            last = time.time()
            identify()
            for uid in list(peers):
                if time.time() - start < 30:
                    conn.send_intra_request(uid)
        if not last and time.time() - start > 20:
            note("no connection after 20 s")
            break
    try:
        conn.disconnect()
        time.sleep(0.3)
    finally:
        os._exit(0)                     # do not wait for the native SDK threads


if __name__ == "__main__":
    main()
