"""Loaded by Python via pipeline.sh's PYTHONPATH to support GPU UUIDs in vLLM."""

import os

from vllm.platforms.interface import Platform
from vllm.third_party import pynvml


@classmethod
def device_id_to_physical_device_id(cls, device_id):
    visible = os.environ.get(cls.device_control_env_var)
    value = visible.split(",")[device_id] if visible else str(device_id)
    if not value.startswith("GPU-"):
        return int(value)
    pynvml.nvmlInit()
    try:
        for index in range(pynvml.nvmlDeviceGetCount()):
            handle = pynvml.nvmlDeviceGetHandleByIndex(index)
            uuid = pynvml.nvmlDeviceGetUUID(handle)
            if isinstance(uuid, bytes):
                uuid = uuid.decode()
            if uuid == value:
                return index
        raise RuntimeError(f"Allocated GPU not visible to NVML: {value}")
    finally:
        pynvml.nvmlShutdown()


Platform.device_id_to_physical_device_id = device_id_to_physical_device_id
