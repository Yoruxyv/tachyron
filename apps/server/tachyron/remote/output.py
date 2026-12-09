# Copyright (c) 2026 Hans Valerie
"""Validate remote output before the local coordinator exposes it."""

from pathlib import Path

import grpc
from PIL import Image, UnidentifiedImageError

from tachyron.processing import TransformConfig
from tachyron.remote.wire import RejectedError


def validate_output(path: Path, config: TransformConfig) -> None:
    """Require a decodable single-frame PNG of the requested shape."""
    try:
        with Image.open(path, formats=("PNG",)) as image:
            if (
                image.mode != config.output_mode
                or image.size != (config.width, config.height)
                or getattr(image, "n_frames", 1) != 1
            ):
                raise RejectedError(
                    grpc.StatusCode.DATA_LOSS, "Output shape or format differs"
                )
            image.load()
    except (
        UnidentifiedImageError,
        Image.DecompressionBombError,
        OSError,
        ValueError,
    ) as error:
        if isinstance(error, RejectedError):
            raise
        raise RejectedError(
            grpc.StatusCode.DATA_LOSS, "Output PNG is invalid"
        ) from error
