"""Loads ONNX Runtime's CUDA provider and its NVIDIA libraries. Needs no GPU."""

import ctypes
import os
from pathlib import Path

import onnxruntime

assert onnxruntime.__version__ == "1.14.1", onnxruntime.__version__
assert "ORT_CUDA_UNAVAILABLE" not in os.environ, "a CUDA library is missing"
capi = Path(onnxruntime.__file__).parent / "capi"
ctypes.CDLL(str(capi / "libonnxruntime_providers_shared.so"), mode=ctypes.RTLD_GLOBAL)
# RTLD_NOW: all symbols must resolve.
ctypes.CDLL(str(capi / "libonnxruntime_providers_cuda.so"), mode=os.RTLD_NOW)
for name in ("libcudnn_cnn_infer.so.8", "libcudnn_ops_infer.so.8"):
    ctypes.CDLL(name, mode=os.RTLD_NOW)
print("The CUDA provider and its libraries load.")
