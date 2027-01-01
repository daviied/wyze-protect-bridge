FROM bluenviron/mediamtx:1.15.0 AS mtx

# go2rtc 1.11.0 with small additions for the Wyze cameras on the local path: pan/tilt, delay meter, search
FROM --platform=$BUILDPLATFORM golang:1.27-alpine AS go2rtc
ARG TARGETOS TARGETARCH
RUN apk add --no-cache git
COPY go2rtc /patch
RUN GOOS=$TARGETOS GOARCH=$TARGETARCH /patch/build.sh /go2rtc

FROM python:3.13-slim AS agora
ARG TARGETARCH
RUN apt-get update && apt-get install -y --no-install-recommends curl unzip && rm -rf /var/lib/apt/lists/*
# The SDK's own installer turns off TLS checks. Thus, get the native libraries here, with TLS checks on.
RUN set -eux; cd /tmp; \
    pip download --no-cache-dir --no-deps --no-binary :all: agora-python-server-sdk==2.4.11; \
    mkdir -p src /opt/agora; tar xzf agora_python_server_sdk-*.tar.gz -C src --strip-components=1; cp -r src/agora /opt/agora/; \
    B=https://download.agora.io/sdk/release; \
    case "$TARGETARCH" in \
      amd64) U=$B/agora_rtc_sdk.v4.4.33.3_29118_SERVER_20261124_1102_ubuntu14_04_5_1403129_external-20251021_1427-3a.zip ;; \
      arm64) U=$B/Agora-RTC-aarch64-linux-gnu-v4.4.32.174-20260601_142442-1144588.zip ;; \
      *) echo "unsupported: $TARGETARCH"; exit 1 ;; \
    esac; \
    curl -fsSL --retry 3 -o sdk.zip "$U"; unzip -q sdk.zip -d /opt/agora/agora; \
    printf %s "$U" > /opt/agora/agora/version.txt; test -f /opt/agora/agora/agora_sdk/libagora_rtc_sdk.so

FROM python:3.13-slim
RUN apt-get update && apt-get install -y --no-install-recommends ffmpeg fonts-dejavu-core iproute2 netcat-openbsd udhcpc && rm -rf /var/lib/apt/lists/*
# Drivers for Intel graphics chips: iHD (2015 and later) and i965 (older)
ARG TARGETARCH
RUN if [ "$TARGETARCH" = amd64 ]; then set -eux; \
      sed -i 's/^Components: main$/Components: main contrib non-free/' /etc/apt/sources.list.d/debian.sources; \
      apt-get update; apt-get install -y --no-install-recommends intel-media-va-driver-non-free i965-va-driver-shaders vainfo; rm -rf /var/lib/apt/lists/*; \
      test -f /usr/lib/x86_64-linux-gnu/dri/iHD_drv_video.so; test -f /usr/lib/x86_64-linux-gnu/dri/i965_drv_video.so; ffmpeg -v error -encoders | grep h264_vaapi; \
    fi
WORKDIR /srv
COPY requirements*.txt ./
RUN pip install --no-cache-dir -r requirements.txt -r requirements-ai.txt && pip install --no-cache-dir --no-deps -r requirements-bridge.txt
ADD --chmod=644 --checksum=sha256:427cc366d34e27ff7a03e2899b5e3671425c262ea2291f88bb942bc1cc70b0f7 \
    https://github.com/Megvii-BaseDetection/YOLOX/releases/download/0.1.1rc0/yolox_tiny.onnx /opt/models/yolox_tiny.onnx
ADD --chmod=644 --checksum=sha256:c789161ed43c8269fcd4e67c67eeeb4e80c622da2eb296a20bc6007bd18a0b7d \
    https://github.com/Megvii-BaseDetection/YOLOX/releases/download/0.1.1rc0/yolox_nano.onnx /opt/models/yolox_nano.onnx
# Face identification: YuNet (MIT) and SFace (Apache-2.0)
ADD --chmod=644 --checksum=sha256:8f2383e4dd3cfbb4553ea8718107fc0423210dc964f9f4280604804ed2552fa4 \
    https://media.githubusercontent.com/media/opencv/opencv_zoo/48b10fa505aeb51fbd127fc60a5c660040e823b7/models/face_detection_yunet/face_detection_yunet_2023mar.onnx /opt/models/yunet.onnx
ADD --chmod=644 --checksum=sha256:0ba9fbfa01b5270c96627c4ef784da859931e02f04419c829e83484087c34e79 \
    https://media.githubusercontent.com/media/opencv/opencv_zoo/48b10fa505aeb51fbd127fc60a5c660040e823b7/models/face_recognition_sface/face_recognition_sface_2021dec.onnx /opt/models/sface.onnx
# NVIDIA: the driver comes from the server. Only the encoder of ffmpeg must be here.
RUN if [ "$TARGETARCH" = amd64 ]; then ffmpeg -v error -encoders | grep h264_nvenc; ffmpeg -v error -filters | grep -E "hwupload_cuda|scale_cuda" || true; fi
ENV NVIDIA_VISIBLE_DEVICES=all NVIDIA_DRIVER_CAPABILITIES=compute,video,utility
COPY --from=mtx /mediamtx /usr/local/bin/mediamtx
COPY --from=go2rtc /go2rtc /usr/local/bin/go2rtc
COPY --from=agora /opt/agora /opt/agora
ENV PYTHONPATH=/srv:/opt/agora AGORA_LIBS=/opt/agora/agora/agora_sdk DATA_DIR=/data PYTHONUNBUFFERED=1
# Fail the build if go2rtc, the AI model or the SDK cannot load.
RUN go2rtc --version
RUN LD_LIBRARY_PATH=$AGORA_LIBS python -c "from agora.rtc.agora_service import AgoraService; from agora.rtc.rtc_connection import RTCConnection"
COPY app app
RUN command -v udhcpc && test -x app/dhcp.sh
COPY public public
RUN python -c "import app.protect_cam; from app.detect import Model, MODEL; Model(); Model(MODEL.replace('tiny', 'nano')); from app.faces import Models; Models()"
ARG REVISION=
ENV REVISION=$REVISION
VOLUME /data
EXPOSE 8080 8554
HEALTHCHECK --interval=30s --timeout=5s --start-period=15s CMD python -c "import urllib.request as u; u.urlopen('http://127.0.0.1:8080/healthz', timeout=4)"
CMD ["python", "-m", "app.main"]
