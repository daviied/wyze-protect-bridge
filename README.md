# Wyze Protect Bridge

Shows Wyze and Blink cameras in UniFi Protect. Made for the Solar Cam Pan (`ME_WCO3`), which can sleep on solar power. Other Wyze
cameras and a virtual test camera also work with it.

## Status

- Tested: the app, all modes, RTSP, ONVIF, motion flags, AI events, and camera IP addresses, with **simulated** cameras, a simulated Wyze
  cloud and a simulated Protect.
- Not tested: real cameras and a real UniFi Protect. Wyze has no public API for this. Wyze can change it at any time.

## How it works

`Camera → video path → bridge → H.264 RTSP + ONVIF → Protect`

- Protect always gets a stream. The picture is **black** while the camera sleeps.
- The app selects the video path for each model. You can change it in the camera settings.
- **Sound** is off at first. Turn it on in the camera settings. It works for Blink, for Wyze and for the virtual camera (a beep).
  Sound from the Solar Cam Pan, Pan v4 and OG (Agora path) is not tested with a real camera. There is no two-way talk.
  In the UniFi AI mode with sound off, the app sends silence, because the browser player of Protect needs a sound track.

| Video path | Cameras |
|---|---|
| Local (LAN, go2rtc) | Cam v2, v3, v3 Pro, v4, Pan v2, Pan v3, Pan Pro, Floodlight, Outdoor, Doorbell v2. v1 and Pan v1 only if the firmware has DTLS |
| Internet (WebRTC, go2rtc) | Bulb Cam, Doorbell Pro, Duo Cam Doorbell, Duo Cam Pan, OG Telephoto, Floodlight Pro, Floodlight v2, v4 with new firmware |
| Internet (Agora) | Solar Cam Pan, Pan v4, OG (Wyze can require a subscription) |
| Internet (Blink) | Blink cameras, Minis and doorbells. Old models with `rtsps` streams do not work |
| None known | Battery Cam Pro, Window Cam |

Pan/tilt works for the Solar Cam Pan, the Pan v4, v3, v2, v1, the Pan Pro and the virtual camera. Not for the Duo Cam Pan.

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
   Keep the lines `mac_address` and `priority`: without them, Docker makes a new MAC address at each start, and the router lists a new device.
5. If the image is private, first run `docker login ghcr.io` with a GitHub token that has `read:packages`.
   As an alternative, make the package public (GitHub → Packages → Package settings).
6. Open `http://SERVER:8480`. Make a password. Add the Wyze or Blink account.
7. Add each camera. It gets its IP address from your router (DHCP). As an alternative, type a free address that your router does not give to
   other devices. For a third-party (ONVIF) camera, a typed address or a fixed address in the router is better, because Protect saves it.

To install the app on a phone or laptop, open it through HTTPS (for example, a reverse proxy), then select "Install".
Do not open the app to the internet without a VPN or an HTTPS proxy.

## Cameras in another network (VLAN)

1. In UniFi, allow this server (its own address, and the LAN address of the app) to connect to the security VLAN. Answers must come back also.
2. In **Settings → Server → Camera network**, type the network, for example `192.168.20.0/24`. Push **Save and scan**.
3. Push **Add** for each camera. The app uses the address that it found. If a camera stops, the app searches this network again.

The scan finds only Wyze cameras of your account with the **Local** video path. It sends a small message to each address (UDP 32761 and
46656). The most is 1024 addresses.

## Blink

1. Log in at **Settings → Accounts**. Blink sends a code. Type it in the app. The app keeps a token, not the password.
2. Add the cameras. They use the same modes as the Wyze cameras.

- **Motion comes late.** Blink shows an event to other apps only after it saved the clip. The app looks for clips each 10
  seconds, or 30 seconds for USB storage. Thus the start of the motion is not in Protect.
- Motion needs a Blink subscription, or a Sync Module with USB storage. The camera must be armed in Blink.
- Blink ends a live view after some minutes. The app then opens a new one, with a short black gap.
- If Blink loses data (usually weak Wi-Fi), the app holds the last good picture for up to 5 seconds and does not show a smeared one.
  The camera page shows how many pictures were damaged.
- Live video empties AA batteries quickly. Use **Motion only**.
- **Hide the Blink logo** blurs the top left corner of the picture. The logo is part of the video, so the picture below it is lost.
- There is no motor for pan/tilt, but digital zoom works (see below). Video always goes through the Blink servers.

## Test with no camera

1. Select **Add camera**, then **Virtual camera**. A Wyze account is not necessary.
2. Adopt it in Protect. It sleeps, wakes, turns, and sends motion as a real camera does.
3. When you have the camera, open the virtual camera and use **Replace with a real camera**. The address stays the same, so
   Protect keeps the camera. If the new camera has no pan/tilt, adopt it again to remove the controls from Protect.

## Add to Protect

1. Update Protect to 7.1 or later. Older versions do not show motion from other cameras.
2. Turn on third-party camera discovery in the Protect settings.
3. Adopt each camera. Use the ONVIF user and password from **Settings → UniFi Protect**.
4. To test the motion flag, push **Test motion** in the bridge.

If you change the resolution or frame rate, remove the camera from Protect and adopt it again.

## UniFi AI: people, vehicles and animals

Protect accepts only plain motion from third-party (ONVIF) cameras. With **UniFi camera: motion and AI**, Protect sees the camera as a
UniFi camera with AI (see UniFi model below). The app finds the objects on the server and sends them to Protect.

1. In **Settings → UniFi Protect**, type the IP address of the Protect console.
2. In the camera settings, set **Connection to Protect** to **UniFi camera: motion and AI**.
3. If the camera is already in Protect, remove it there.
4. When the app shows "Ready", adopt the camera in Protect.
5. In Protect, turn on person, vehicle and animal detection for the camera, and draw a smart detection zone.

- **Zones:** draw motion zones and smart detection zones in Protect. The app uses both. A person, vehicle or animal is in a zone if
  the bottom center of its box is in the zone. Motion outside all motion zones is ignored, except motion that comes from the Wyze or
  Blink cloud: it has no place, so it counts for all zones. A sensitivity from Protect replaces the one in the app.
- Packages and license plates are not possible. Faces work in this app only, see below.
- **"Update available" in Protect:** push Update in Protect one time. The app saves the version that Protect asks for, and uses it for all
  cameras of this type. No real update occurs. The message comes back when Ubiquiti releases a newer version: push Update again.
- **UniFi model:** Auto selects the UniFi camera with AI that is most like your camera:

  | Camera | UniFi model |
  |---|---|
  | Wyze Cam v1 to v4, OG, Window Cam, Duo Cam Pan; Blink Mini, Mini 2 | G6 Instant |
  | Wyze Solar Cam Pan, Cam Pan v1 to v3, Pan Pro | G5 PTZ |
  | Wyze Cam Pan v4 | G6 PTZ |
  | Wyze Cam Outdoor, Battery Cam Pro; other Blink cameras | G6 Bullet |
  | Wyze floodlights, Bulb Cam, OG Telephoto | G5 Pro |
  | Doorbells | Doorbell Lite |
  | Virtual camera; unknown cameras | AI PTZ Industrial, or G5 Pro with no pan/tilt |

  A camera that Protect already knows keeps its model. To change it, remove the camera from Protect, push **Adopt again**, then adopt it. You can also
  select one of 57 models (G3 to G6) for each camera. The IDs come from Protect. Only the G5 Pro and the AI PTZ were used with a real Protect. The
  model does not add functions: a doorbell model has no button, and an LPR model does not read plates.
- The G5 Pro and the AI PTZ are 4K models. Protect can still show "4K" as the model data, but the video has the size that you set.
- **Who finds them:** *This server, only during motion* uses much less CPU for a camera that is always live. *Wyze AI* uses the results
  that Wyze gives with its motion events, with no AI load on the server. Turn on AI detection in the Wyze app; some cameras need a Wyze plan.
  There is no box and no exact zone, and results come some seconds late.
- To use less CPU, set fewer **Checks per second**, use the **small** AI model, or select no types (AI off, motion stays on). To select
  one type in place of three gives fewer alerts, but uses the same CPU.
- AI works only while the camera sends live video. It does not see through the black picture.
- A parked car is hidden until it moves. A person must be in two pictures.
- Protect must be able to connect to the camera address on TCP 443 and UDP 10001. `NET_MODE=shared` does not work with this.
- This is not an official function. A Protect update can stop it. Ubiquiti does not support it.
- If the camera does not connect again, remove it from Protect, push **Adopt again**, and adopt it.

## Face identification

Off at first. Turn it on in **Faces**. Add people with a picture, or give a name to a face that the app saw. The page shows who came near which
camera. You can turn it off for one camera in the camera settings.

- Protect does not get the names: there is no known way to send them.
- All work is done on the server. Saved in `/data/faces`: the people that you named. Unknown faces and visits are only in memory.
- The app looks for faces only while there is motion. The face must be about 45 pixels wide in a 1080p picture, so the person must be near.
- It can make errors. Do not use it for a lock or an alarm. In some places, the law requires that people agree to face identification.

## Text on the video, privacy zones, microphone

- **Overlay:** name, date and time, logo and stats, as on a UniFi camera. Use the overlay settings in Protect (UniFi mode) or in this app. The last
  change is used. The time zone is `TZ` in the compose file. The logo is the mark of this app. While the camera sleeps, the picture stays black.
- **Privacy zones:** draw boxes in the camera settings. The app makes these parts black before live view, recording, AI and faces. Protect cannot set
  them. On a pan/tilt camera, the box does not move with the camera.
- **Microphone:** Protect can set the volume, or turn it off. First turn on Sound in this app.
- **Restart in Protect** makes a new connection to the camera.
- If Protect sends a setting that this app does not know, the log shows its name as `New from Protect`. Texts and secrets are not in the log.

## Light, battery, saved positions and talk (Wyze)

For the Solar Cam Pan. Some parts also work on other models. The commands come from other open source projects. They were not tested here on a real camera.

- **Light:** use the buttons in the app, or the light action in the Alarm Manager of Protect. The light turns off by itself (1 minute from the app, at
  most 15 minutes from Protect), because it empties the battery.
- **Floodlight in Protect:** with the UniFi AI connection, the light is also a device of its own, "UP FloodLight". Adopt it after the camera,
  then select the camera in the settings of the light. Protect can turn it on and off, keep it on, or turn it on with motion of the linked camera
  (always, or only when dark). Dark = the sun times from Settings, or the day times of the camera. If you link it, the default of Protect is "on
  motion" at all times. Brightness and the motion sensor of a real floodlight are not possible. On a battery, the light stays on for 15 minutes at
  most. A plugged-in camera (mode "Always live") has no limit. If you remove the light from Protect, it is ready for adoption again.
  To turn this off, use "Show the light in Protect as a floodlight" in the camera settings.
- **Color night vision:** as in Protect, each motion in the dark turns on the light for 5 to 900 seconds. Turn it on in Protect or in the camera
  settings of this app. Dark = the sun times from Settings, or the day times of the camera. The camera itself decides when the picture has color: no
  command for the night mode of the Solar Cam Pan is known, so set Night Vision in the Wyze app. The light command goes through Wyze, so the light
  comes a little late.
- **Address of the floodlight:** normally the same as the camera, with a different port. You can give it its own address, from the router or typed.
- **Battery level** is on the camera page. The app asks Wyze each 15 minutes.
- **Saved positions:** save them in the Wyze app. They show as buttons here.
- **Two-way talk (test):** off at first. It adds the talk button in Protect and sends your voice to the camera. It is not known if the camera plays it.

## CPU use

Each live camera needs a decoder and an encoder. Measured at 1080p and 15 fps on the test computer, as a part of **one** CPU core:

| Step | CPU |
|---|---|
| Encoder, live | 45 % (70 % with **Video compression: Better**) |
| Encoder, camera asleep (black picture) | 23 % |
| Decoder, 1080p / 2K H.264 / 2K H.265 | 17 % / 28 % / 44 % |
| Each AI check, with small persons | 0.1 to 0.15 s |

### Intel graphics chip

The chip can do the encoding, the smaller second stream, and the decoding of the Solar Cam. Then the CPU has much less to do.

1. On the server, run `ls /dev/dri`. It must show `renderD128`. If it does not, do not do step 2: the container cannot start.
2. Add these lines to the compose file, at the same level as `cap_add:`, then install it again:
   ```yaml
       devices:
         - /dev/dri:/dev/dri
   ```
3. **Settings → Server** in the app shows if it works.

At the start, the app encodes a short test video on the chip and checks each picture. If something is wrong, or if the chip stops later, the CPU does the
work. The image has the drivers for amd64 only. AI (but see NVIDIA), Blink decoding, the local Wyze path, zoom and picture settings stay on the CPU. The
encoder was used with one real chip (Haswell, 2013). Haswell cannot decode H.265, so the CPU does that.

### NVIDIA graphics chip

For chips with an H.264 encoder (NVENC), such as the Quadro M1200. The encoder was used with one real chip (Quadro M1200).

1. The server needs the NVIDIA driver. Maxwell chips (Quadro M1200) need driver 580 or older: newer drivers do not support them. `nvidia-smi` must show the chip.
2. Install the [NVIDIA Container Toolkit](https://docs.nvidia.com/datacenter/cloud-native/container-toolkit/latest/install-guide.html), then run
   `sudo nvidia-ctk runtime configure --runtime=docker` and `sudo systemctl restart docker`.
3. Add this line to the compose file, at the same level as `cap_add:`, then install it again. Without step 2 the container cannot start.
   ```yaml
       runtime: nvidia
   ```
4. **Settings → Server** in the app shows if it works. If the live view of Protect does not load, turn the chip off there.

**AI on the chip:** use the image `ghcr.io/daviied/wyze-protect-bridge:nvidia` in place of `:latest` (amd64, about 2 GB more to download). Objects and faces
then use the chip. **Settings → Server** shows if it works. The app compares the first result with the CPU. If the chip fails, the CPU does
the work, and the app tries the chip again after 5 minutes. It has an old ONNX Runtime (1.14.1), the last one for Maxwell chips. Not tested in this app on a real chip.

Each camera uses two encoder sessions, and NVIDIA limits their number on most chips (8 with driver 550 and later). So four cameras are safe. With more,
the encoder can stop, and then the CPU does the work for all. The M1200 cannot decode H.265, so the CPU does that.

### Without the chip

To use less: lower the Protect resolution (720p has less than half of the pixels) and the frame rate, select HD or SD as the camera quality, and turn off
AI, small persons or tracking where you do not need them.

## Digital zoom

The server cuts out a part of the picture and enlarges it, 4 times at most. This works for each Wyze, Blink and virtual camera.

- **Auto** turns it on for cameras with pan/tilt. For other cameras, select **On**. Then Auto selects a PTZ model as the UniFi model (G5 PTZ for most
  cameras), because Protect shows the zoom control only for PTZ models. Remove the camera from Protect, push **Adopt again**, then adopt it.
- Use the zoom control in Protect or the buttons in the app. A camera with no motor can also pan and tilt in the zoomed picture.
- **Zoom also changes the recordings:** Protect does not record the parts that you do not see. Thus, the full picture comes back after 2 minutes with
  no command. You can change this time. **Home** in Protect does the same immediately.
- Motion and AI use the full picture. If a person is not in the zoomed part, you still get the alert, but the thumbnail shows only the zoomed part.
- Digital zoom adds no detail. Use the highest camera quality and Protect resolution for the best result.
- A third-party (ONVIF) camera has only the buttons in the app.

## Mouse control and person tracking

- **Mouse control:** push the mouse button in the live view of Protect. Click a point to center it, and use the wheel to zoom. This also works on the
  picture in this app (click only). On a camera with no motor, a click zooms in 2 times at that point. The buttons show only for PTZ models.
- **Who follows** (Motion & AI tab): a Wyze camera with pan/tilt follows by itself, with no CPU here. The tracking button in Protect then changes the
  tracking setting of the camera, as in the Wyze app. A change in the Wyze app does not show in Protect. Select **This server** for the function below.
- **Follow a person:** turn it on with the tracking button in Protect, or in the camera settings. The zoomed picture follows the person. A motor turns
  only when the person is near the edge of the full picture. After 8 seconds with no person, the full picture comes back. After 30 seconds, a camera
  with a motor goes to the last preset, or to its home position.
- While tracking is on, this server looks for people all the time, whatever you set in *Who finds them*. It works only while the camera is live, and it
  also changes the recordings.
- The camera page shows if detection works, what it found last, and if Protect ignores people.
- The motor of a cloud camera reacts late, so a fast person can leave the picture. The motor gives no position: set **seconds to turn by one picture
  width** if a click moves it too far or not far enough.
- If you move the camera, tracking stops for 10 seconds. Protect then also turns its own tracking button off.

## Presets

- **In Protect:** open the presets of the camera in live view. Move the camera, then add a preset. **Home** is also a preset.
- **Home:** move the camera, then push **Set this view as home**, or set the home position in Protect. The last change is used in both. With no home
  position, a camera on the local path goes to its own start position, and a Solar Cam Pan to the first position from the Wyze app.
- **Go home after** (Picture tab): the camera goes home if you do not move it for this time. It works while the camera is live.
- **In this app:** push **Save this view as a preset** on the camera page. The two lists are separate.
- A preset saves the digital zoom exactly. The view stays until you move it. After tracking, the camera goes back to the last preset.
- **Cam Pan v3 on the local path:** the camera tells its position, so a preset is exact, also after you move the camera in the Wyze app.
- **Solar Cam Pan and Cam Pan v4:** the motor gives no position. The app goes to the last saved position of the Wyze app, then turns for the same time as before. So first
  save one position in the Wyze app and push its button here, then save presets. With no saved position, small errors add up.
- If you move the camera with the Wyze app, the app here does not know it. Push the button of a saved position before you save a preset.

## Picture settings

Mirror, flip, brightness, contrast, color, hue, sharpness and noise are in the camera settings under **Picture**. The app changes the
video itself, so they work for each camera. In the UniFi AI mode you can also use the image settings in Protect. Protect's HDR/WDR,
infrared, zoom and focus settings have no effect. Sharpness and noise use more CPU.

## Limits

- **Live view wake is a best guess.** Protect does not tell a camera that a person is watching. The bridge wakes the
  camera when Protect opens more connections than usual. If your Protect version does not open one, use **Go live**.
  In the UniFi AI mode, the bridge also uses the setting messages that Protect 7 sends when a viewer joins. The camera then stays
  live for the **Live view time**. A message that comes more than 10 times in an hour is ignored, to save the battery.
- Usually the first seconds of motion are black, because the camera must wake.
- Wyze can limit how frequently it reports motion if you have no Cam Plus plan. While the camera is live, the bridge finds motion itself.
- Pan/tilt works in two ways. Solar Cam Pan and Cam Pan v4 use the commands of the Cam Pan v4. Cam Pan v1, v2, v3 and Pan Pro use the
  local commands from docker-wyze-bridge. Only simulated cameras were tested. The page of a
  camera on the local path has the speed of the motor, 1 to 9, and can pan and tilt at the same time. For a click on the picture, the Cam Pan v3 goes to an exact position. The app learns the direction of these positions from the arrows. The log shows `no position` if a camera does not tell its position.
- If the video of a camera on the local path comes 2 s later than at the start, the app connects again. The camera page shows the delay
  from the camera to the server, by the clock of the camera. A camera with a wrong clock shows a wrong value.
- Protect shows the full stream only at its high quality. Medium and low quality use the **Second stream** (720p, or 360p for less CPU).
- Blink: the app finds the end of each picture in the data and decodes it at once. It does not wait for the next picture.
- Blocks in the picture: look at **From camera** in the status. A low data rate (kbit/s) there is the compression of the camera, and this app cannot repair it. If that rate is good, increase **Bitrate**. The second stream, for medium and low quality in Protect, gets half of it, 3000 kbit/s at most.
- Solar Cam Pan: it does not tell its position. For an exact preset, save a position in the Wyze app, push its button in this app, then save the preset.
- For the smoothest movement, use the same number of pictures per second as the camera. The Quality tab tells you the number.
- The Wi-Fi can bring the pictures in groups. The app then waits up to 0.4 s, so that the movement is regular. If the Wi-Fi is steady,
  it does not wait. **Quality → Delay** changes this: *Lowest delay* never waits, *Smoothest movement* waits up to 1 s.
- **To Protect** on the camera page shows the part between this app and the UniFi console. *Video waits*: the network or the console is
  too slow. *Pictures lost*: the CPU of the server is too busy. The app then leaves out pictures, so that the video stays on time.
- Each camera uses CPU all the time for its stream. For less load, use 720p and 10 frames per second.

## Can it work without the cloud?

Not for the Solar Cam Pan. There is no known local video protocol for it. Login, wake, motion while asleep, pan/tilt and video use
the Wyze and Agora servers. If the internet stops, the picture in Protect is black. Recording, the app, and motion
detection while live are local.

Cameras on the **local** path send video on your LAN only. The app keeps their address and key, so video continues if the
internet stops. Login and Wyze motion events use the cloud.

## Updates

**Settings → Server** shows the version and tells you if there is a new one. To install it, run
`sudo docker pull ghcr.io/daviied/wyze-protect-bridge:latest` (or `:nvidia`, if you use that image), then install the same compose file again and keep the data. The app cannot do
this itself: a container needs access to Docker for it, thus full control of the server.

## UniFi topology

The cameras can show below the server in the topology view of UniFi Network. Install LLDP on the server one time, with the name of
the network card from the compose file (`parent`), here `eno1`:

```sh
sudo apt install -y lldpd
echo 'DAEMON_ARGS="-C eno1 -I eno1"' | sudo tee /etc/default/lldpd
sudo systemctl restart lldpd
```

The app announces each camera, and each light with its own address, with LLDP. You can turn this off in **Settings → UniFi Protect**. UniFi decides how it draws
the view, so this is not certain. UniFi also selects the icons: to change one, open the device in UniFi Network and select its icon.

## Settings

| Variable | Default | Use |
|---|---|---|
| `TZ` | `UTC` | First time zone. You can change it in the app |
| `LAN_GATEWAY` | – | Router. Necessary if Protect is on a different subnet |
| `RTSP_PORT` | `8554` | RTSP port |
| `G5PRO_FIRMWARE`, `AIPTZ_FIRMWARE` | `5.6.29`, `5.6.27` | Firmware version that Protect sees (UniFi AI) |
| `LOG_LEVEL` | `INFO` | `DEBUG` also shows Agora SDK messages |
| `NET_MODE` | – | `shared`: no camera IP addresses. ONVIF uses ports 8081, 8082… on `HOST_IP`. Protect then accepts only one camera |

Passwords and keys are in `/data/config.json` (mode 0600).

## Development

```sh
pip install -r requirements.txt -r requirements-ai.txt pytest && pip install --no-deps -r requirements-bridge.txt
MEDIAMTX=/path/to/mediamtx GO2RTC=/path/to/go2rtc AI_MODEL=/path/to/yolox_tiny.onnx AI_PHOTO=/path/to/dog.jpg python -m pytest
```

The image contains the Agora server SDK (its own license) MediaMTX (MIT) and
[go2rtc](https://github.com/AlexxIT/go2rtc) (MIT), with a small addition for pan/tilt in `go2rtc/`. Blink support uses [blinkpy](https://github.com/fronzbot/blinkpy) (MIT). The UniFi AI
connection is [protect-camera-bridge](https://github.com/smitty078/protect-camera-bridge) (MIT). The AI model is
[YOLOX](https://github.com/Megvii-BaseDetection/YOLOX) (Apache-2.0). Protocol data comes from
[wyzeapy](https://github.com/SecKatie/wyzeapy) and [docker-wyze-bridge](https://github.com/IDisposable/docker-wyze-bridge).
This project has no connection to Wyze, Blink or Ubiquiti.
