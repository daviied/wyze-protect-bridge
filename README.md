# Wyze Protect Bridge

Shows Wyze Solar Cam Pan cameras (`ME_WCO3`) in UniFi Protect. The camera can sleep, so solar power is sufficient.

## Status

- Tested: the app, all modes, RTSP, ONVIF, motion flags, and camera IP addresses, with a **simulated** camera and Wyze cloud.
- Not tested: a real camera and a real UniFi Protect. Wyze has no public API for this. Wyze can change it at any time.

## How it works

`Camera → Wyze/Agora cloud → bridge → H.264 RTSP + ONVIF → Protect`

- Protect always gets a stream. The picture is **black** while the camera sleeps.
- Video comes through the internet. This camera has no local stream.
- There is no audio.

| Mode | Live video |
|---|---|
| Motion only | When Wyze reports motion. Best for solar |
| Motion + schedule | On motion, and at the times you set |
| 24/7 in the day, motion at night | All day (set times, or sunrise to sunset). Motion at night |
| Always live | All the time. Plug the camera in |

The camera also wakes when you open live view in Protect, use pan/tilt, or push **Go live**.

## Install (Docker or CasaOS)

1. Get a Wyze API key: <https://developer-api-console.wyze.com/#/apikey/view>
2. Find the network card and router of the server: `ip route | grep default`. The server must use a cable, not Wi-Fi.
3. Change the lines marked `CHANGE` in [`docker-compose.yml`](docker-compose.yml).
4. Paste the file into CasaOS (App Store → Custom Install → Import), or run `docker compose up -d`.
5. If the image is private, first run `docker login ghcr.io` with a GitHub token that has `read:packages`.
   As an alternative, make the package public (GitHub → Packages → Package settings).
6. Open `http://SERVER:8480`. Make a password. Add the Wyze account.
7. Add each camera. Give each one a free IP address that your router does not give to other devices.

To install the app on a phone or laptop, open it through HTTPS (for example, a reverse proxy), then select "Install".
Do not open the app to the internet without a VPN or an HTTPS proxy.

## Add to Protect

1. Update Protect to 7.1 or later. Older versions do not show motion from other cameras.
2. Turn on third-party camera discovery in the Protect settings.
3. Adopt each camera. Use the ONVIF user and password from the bridge **Settings** page.
4. To test the motion flag, push **Test motion** in the bridge.

If you change the resolution or frame rate, remove the camera from Protect and adopt it again.

## Limits

- **Live view wake is a best guess.** Protect does not tell a camera that a person is watching. The bridge wakes the
  camera when Protect opens more connections than usual. If your Protect version does not open one, use **Go live**.
- Usually the first seconds of motion are black, because the camera must wake.
- Wyze can limit how frequently it reports motion if you have no Cam Plus plan. While the camera is live, the bridge finds motion itself.
- Pan/tilt commands come from the Cam Pan v4. They are not confirmed on the Solar Cam Pan.
- Each camera uses CPU all the time for its stream. For less load, use 720p and 10 frames per second.

## Can it work without the cloud?

No. There is no known local video protocol for the Solar Cam Pan. Login, wake, motion while asleep, pan/tilt and video use
the Wyze and Agora servers. If the internet stops, the picture in Protect is black. Recording, the app, and motion
detection while live are local.

## Settings

| Variable | Default | Use |
|---|---|---|
| `TZ` | `UTC` | First time zone. You can change it in the app |
| `LAN_GATEWAY` | – | Router. Necessary if Protect is on a different subnet |
| `RTSP_PORT` | `8554` | RTSP port |
| `LOG_LEVEL` | `INFO` | `DEBUG` also shows Agora SDK messages |
| `NET_MODE` | – | `shared`: no camera IP addresses. ONVIF uses ports 8081, 8082… on `HOST_IP`. Protect then accepts only one camera |

Passwords and keys are in `/data/config.json` (mode 0600).

## Development

```sh
pip install -r requirements.txt pytest
MEDIAMTX=/path/to/mediamtx python -m pytest
```

The image contains the Agora server SDK (its own license) and MediaMTX (MIT). Protocol data comes from
[wyzeapy](https://github.com/SecKatie/wyzeapy) and [docker-wyze-bridge](https://github.com/IDisposable/docker-wyze-bridge).
This project has no connection to Wyze or Ubiquiti.
