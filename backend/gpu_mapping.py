"""Dynamic EGL-to-NVIDIA GPU index mapping.

Detects the mapping between EGL device indices (used by Panda3D) and
nvidia-smi GPU indices by matching PCI bus numbers from /dev/dri/ render
nodes to nvidia-smi query output.
"""

import logging
import os
import re
import subprocess

logger = logging.getLogger(__name__)


def get_egl_to_nvidia_map():
    """Return dict mapping EGL device index -> nvidia-smi GPU index.

    Matches DRI render nodes (/dev/dri/renderD*) to nvidia-smi GPUs by
    PCI bus number proximity (GPU is typically within 1-2 bus numbers of
    its bridge device).
    """
    # nvidia-smi bus IDs
    try:
        result = subprocess.run(
            ['nvidia-smi', '--query-gpu=index,gpu_bus_id', '--format=csv,noheader,nounits'],
            capture_output=True, text=True, timeout=10,
        )
    except (FileNotFoundError, subprocess.TimeoutExpired):
        return {}

    nvidia_gpus = []
    for line in result.stdout.strip().split('\n'):
        if not line.strip():
            continue
        idx, bus_id = line.split(', ')
        bus_id = bus_id.strip().lower()
        m = re.match(r'(?:(\w+):)?(\w{2}):(\w{2})\.(\w)', bus_id)
        if m:
            bus_num = int(m.group(2), 16)
            nvidia_gpus.append((int(idx), bus_num, bus_id))

    # DRI render nodes
    dri_nodes = []
    dri_dir = '/dev/dri/'
    if not os.path.isdir(dri_dir):
        return {}

    for node in sorted(os.listdir(dri_dir)):
        if not node.startswith('renderD'):
            continue
        pci_path = os.path.realpath(f'/sys/class/drm/{node}/device')
        m = re.search(r'(\w{4}):(\w{2}):(\w{2})\.(\w)', pci_path)
        if m:
            bus_num = int(m.group(2), 16)
            render_idx = int(node.replace('renderD', '')) - 128
            dri_nodes.append((render_idx, bus_num, pci_path))

    # Match by closest bus number
    egl_to_nvidia = {}
    for egl_idx, dri_bus, _dri_path in dri_nodes:
        best_match = None
        best_dist = float('inf')
        for nv_idx, nv_bus, _nv_id in nvidia_gpus:
            dist = abs(nv_bus - dri_bus)
            if dist < best_dist:
                best_dist = dist
                best_match = nv_idx
        if best_dist <= 2:
            egl_to_nvidia[egl_idx] = best_match

    return egl_to_nvidia


def get_nvidia_to_egl_map():
    """Return dict mapping nvidia-smi GPU index -> EGL device index."""
    return {v: k for k, v in get_egl_to_nvidia_map().items()}


# Cache the mapping at import time (called once per spawned process)
_nvidia_to_egl = None


def get_egl_index_for_gpu(nvidia_gpu_id):
    """Return the EGL device index for a given nvidia-smi GPU index, or None."""
    global _nvidia_to_egl
    if _nvidia_to_egl is None:
        _nvidia_to_egl = get_nvidia_to_egl_map()
    return _nvidia_to_egl.get(nvidia_gpu_id)
