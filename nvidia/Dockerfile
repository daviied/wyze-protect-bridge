# The normal image, plus the AI on an NVIDIA chip. Made for Maxwell chips (Quadro M1200), which new AI libraries do not support.
ARG BASE=ghcr.io/daviied/wyze-protect-bridge:latest
FROM ghcr.io/astral-sh/uv:0.9.18 AS uv
FROM ${BASE}
COPY nvidia/requirements.txt nvidia/clear_execstack.py nvidia/check_libs.py nvidia/gpu_worker.py /opt/ai/
COPY --from=uv /uv /usr/local/bin/uv
RUN export UV_PYTHON_INSTALL_DIR=/opt/python UV_NO_CACHE=1 \
    && uv venv --python 3.10 /opt/ai/venv \
    && uv pip install --python /opt/ai/venv/bin/python --only-binary :all: -r /opt/ai/requirements.txt \
    && python /opt/ai/clear_execstack.py /opt/ai/venv \
    && rm /usr/local/bin/uv
ENV AI_GPU_WORKER="/opt/ai/venv/bin/python /opt/ai/gpu_worker.py" \
    AI_GPU_LIBS=/opt/ai/venv/lib/python3.10/site-packages/nvidia/cudnn/lib:/opt/ai/venv/lib/python3.10/site-packages/nvidia/cublas/lib:/opt/ai/venv/lib/python3.10/site-packages/nvidia/cufft/lib:/opt/ai/venv/lib/python3.10/site-packages/nvidia/curand/lib:/opt/ai/venv/lib/python3.10/site-packages/nvidia/cuda_runtime/lib
# Stop the build if the libraries do not load together. This needs no chip.
RUN env -u PYTHONPATH LD_LIBRARY_PATH="$AI_GPU_LIBS" /opt/ai/venv/bin/python /opt/ai/check_libs.py
