"""Pretrained encoder loader used by the PCB Dinomaly experiments."""

import logging
import os
import sys

import torch
from torch.hub import HASH_REGEX, download_url_to_file, urlparse


_logger = logging.getLogger(__name__)
# The platform passes its configured weights folder through the environment.
DEFAULT_WEIGHTS_DIR = os.path.abspath(
    os.environ.get("DINOMALY_WEIGHTS_DIR")
    or os.path.join(os.path.dirname(__file__), "..", "backbones", "weights")
)


def load(name, WEIGHTS_DIR=None):
    """Load a pretrained encoder used by the PCB Dinomaly workflow."""
    if WEIGHTS_DIR is None:
        WEIGHTS_DIR = DEFAULT_WEIGHTS_DIR
    os.makedirs(WEIGHTS_DIR, exist_ok=True)

    if "dinov3" in name.lower():
        dinov3_parent = os.path.abspath(os.path.join(os.path.dirname(__file__), ".."))
        if dinov3_parent not in sys.path:
            sys.path.insert(0, dinov3_parent)
        arch, patchsize = name.split("_")[-2], name.split("_")[-1]
        from dinov3.hub.backbones import dinov3_vits16, dinov3_vitb16, dinov3_vitl16

        if arch == "base":
            model = dinov3_vitb16(pretrained=True,
                                  weights=os.path.join(WEIGHTS_DIR,
                                                       'dinov3_vitb16_pretrain_lvd1689m-73cec8be.pth'),
                                  )
        elif arch == "small":
            model = dinov3_vits16(pretrained=True,
                                  weights=os.path.join(WEIGHTS_DIR,
                                                       'dinov3_vitb16_pretrain_lvd1689m-73cec8be.pth'),
                                  )
        elif arch == "large":
            model = dinov3_vitl16(pretrained=True,
                                  weights=os.path.join(WEIGHTS_DIR,
                                                       'dinov3_vitl16_pretrain_lvd1689m-8aa4cbdd.pth'),
                                  )
        else:
            raise ValueError("Invalid type of architecture. It must be either 'small' or 'base' or 'large.")

        model.num_register_tokens = model.n_storage_tokens
        return model

    if not name.startswith("dinov2"):
        raise ValueError(
            f"Unsupported backbone '{name}'. Use a DINOv2 name such as "
            "dinov2reg_vit_small_14."
        )

    arch, patchsize = name.split("_")[-2], name.split("_")[-1]
    if arch not in {"small", "base", "large"}:
        raise ValueError("DINOv2 architecture must be small, base, or large")

    # Import lazily so importing the rest of Dinomaly does not initialize the
    # large backbone implementation until an encoder is actually requested.
    from ..dinov2.models import vision_transformer as vision_transformer_dinov2

    kwargs = {
        "patch_size": int(patchsize),
        "img_size": 518,
        "block_chunks": 0,
        "init_values": 1e-8,
        "interpolate_antialias": False,
        "interpolate_offset": 0.1,
    }
    if "reg" in name:
        kwargs["num_register_tokens"] = 4
        suffix = "_reg4_pretrain.pth"
    else:
        suffix = "_pretrain.pth"

    model = vision_transformer_dinov2.__dict__[f"vit_{arch}"](**kwargs)
    prefix = {"small": "s", "base": "b", "large": "l"}[arch]
    ckpt_pth = download_cached_file(
        f"https://dl.fbaipublicfiles.com/dinov2/dinov2_vit{prefix}{patchsize}/"
        f"dinov2_vit{prefix}{patchsize}{suffix}",
        WEIGHTS_DIR=WEIGHTS_DIR,
    )
    state_dict = torch.load(ckpt_pth, map_location="cpu")
    model.load_state_dict(state_dict, strict=False)
    return model


def download_cached_file(
    url, check_hash=True, progress=True, WEIGHTS_DIR=DEFAULT_WEIGHTS_DIR
):
    """Download a pretrained weight file once into the project cache."""
    if isinstance(url, (list, tuple)):
        url, filename = url
    else:
        parts = urlparse(url)
        filename = os.path.basename(parts.path)
    cached_file = os.path.join(WEIGHTS_DIR, filename)
    if not os.path.exists(cached_file):
        _logger.info('Downloading: "%s" to %s', url, cached_file)
        hash_prefix = None
        if check_hash:
            match = HASH_REGEX.search(filename)
            hash_prefix = match.group(1) if match else None
        download_url_to_file(url, cached_file, hash_prefix, progress=progress)
    return cached_file
