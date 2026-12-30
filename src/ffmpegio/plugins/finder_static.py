"""find FFmpeg and FFprobe installed by `static-ffmpeg <https://github.com/zackees/static_ffmpeg>`_ package"""

from __future__ import annotations

import logging

from pluggy import HookimplMarker
from static_ffmpeg import run

hookimpl = HookimplMarker("ffmpegio")

__all__ = ["finder"]

logger = logging.getLogger("ffmpegio.plugins")


@hookimpl
def finder():
    """find ffmpeg and ffprobe executables"""

    try:
        paths = run.get_or_fetch_platform_executables_else_raise()
    except Exception as e:  # noqa: BLE001
        logger.warn(
            f"""static-ffmpeg binary paths could not be resolved. Error message:
            
              {e}"""
        )
        return None

    return paths
