"""Read/write bytes-like Python :py:type:`dict <ffmpegio.typing.BytesRawDataBlob>` objects (video & audio)"""

from __future__ import annotations

from typing import TypedDict

from pluggy import HookimplMarker

from .._typing import DTypeString, ShapeTuple
from .._utils import get_samplesize

__all__ = [
    "BytesRawDataBlob",
    "audio_bytes",
    "audio_info",
    "audio_samples",
    "bytes_to_audio",
    "bytes_to_video",
    "video_bytes",
    "video_frames",
    "video_info",
]

hookimpl = HookimplMarker("ffmpegio")


class BytesRawDataBlob(TypedDict):
    """Data blob representation of media data frame supported by the built-in raw data I/O plugin."""

    buffer: memoryview
    """Raw binary data object (typically :code:`bytes` or :code:`bytearray`)"""

    dtype: DTypeString
    """Numpy-style data type string"""

    shape: ShapeTuple
    """Media data frame shape"""


@hookimpl
def video_info(obj: BytesRawDataBlob) -> tuple[ShapeTuple, DTypeString]:
    """get video frame info

    :param obj: dict containing video frame data with arbitrary number of frames
    :return shape: shape (height,width,components)
    :return dtype: data type in numpy dtype str expression
    """

    try:
        shape = obj["shape"]
        dtype = obj["dtype"]
    except:  # noqa: E722
        return None

    ndim = len(shape)
    if ndim == 2:
        shape = (*shape, 1)
    elif ndim == 3 and shape[-1] > 4:
        shape = (*shape[1:], 1)
    else:
        shape = shape[-3:]

    return shape, dtype


@hookimpl
def audio_info(obj: BytesRawDataBlob) -> tuple[ShapeTuple, DTypeString]:
    """get audio sample info

    :param obj: dict containing audio data (with interleaving channels) with arbitrary number of samples
    :return ac: number of channels
    :return dtype: sample data type in numpy dtype str expression
    """
    try:
        return obj["shape"][-1:], obj["dtype"]
    except:  # noqa: E722
        return None


@hookimpl
def video_bytes(obj: BytesRawDataBlob) -> memoryview:
    """return bytes-like object of packed video pixels, associated with :py:func:`video_info()`

    :param obj: dict containing video frame data with arbitrary number of frames
    :return: packed bytes of video frames
    """

    try:
        return obj["buffer"]
    except:  # noqa: E722
        return None


@hookimpl
def audio_bytes(obj: BytesRawDataBlob) -> memoryview:
    """return bytes-like object of packed audio samples

    :param obj: dict containing audio data (with interleaving channels) with arbitrary number of samples
    :return: packed bytes of audio samples
    """

    try:
        return obj["buffer"]
    except:  # noqa: E722
        return None


@hookimpl
def video_frames(obj: BytesRawDataBlob) -> int:
    """get number of video frames in obj

    :param obj: object containing video frame data with arbitrary number of frames
    :return: number of video frames in obj

    Note: if blob is squeezed, the returned value may not be accurate.
    """

    try:
        shape = obj["shape"]
    except:  # noqa: E722
        return None

    ndim = len(shape)
    if ndim > 3:
        return shape[0]
    elif ndim < 3:
        return 1
    else:
        # ndim==3, single frame if the last dim is likely number of components (1-4)
        return shape[0] if shape[-1] > 4 else 1


@hookimpl
def audio_samples(obj: BytesRawDataBlob) -> int:
    """get audio sample info

    :param obj: object containing audio data (with interleaving channels) with arbitrary number of samples
    :return: number of samples in obj

    Note: assumes a blob of audio samples always consists of more one time sample.
    """

    try:
        shape = obj["shape"]
    except:  # noqa: E722
        return None
    else:
        return shape[0]


@hookimpl
def bytes_to_video(
    b: bytes, dtype: DTypeString, shape: ShapeTuple, squeeze: bool
) -> BytesRawDataBlob:
    """convert bytes to rawvideo object

    :param b: byte data of arbitrary number of video frames
    :param dtype: data type numpy dtype string (e.g., '|u1', '<f4')
    :param size: frame dimension in pixels and number of color components (height, width, components)
    :param squeeze: True to remove all the singular dimensions
    :return: dict holding the rawvideo frame data
    """

    sh = (len(b) // get_samplesize(shape, dtype), *shape)

    try:
        return {
            "buffer": b,
            "dtype": dtype,
            "shape": tuple(i for i in sh if i != 1) if squeeze else sh,
        }
    except:  # noqa: E722
        return None


@hookimpl
def bytes_to_audio(
    b: bytes, dtype: DTypeString, shape: ShapeTuple, squeeze: bool
) -> BytesRawDataBlob:
    """convert bytes to rawaudio object

    :param b: byte data of arbitrary number of video frames
    :param dtype: numpy dtype string of the bytes (e.g., '<s2', '<f4')
    :param shape: number of interleaved audio channels (1-element tuple)
    :param squeeze: True to remove all the singular dimensions
    :return: dict to hold the raw audio samples
    """

    try:
        sh = (len(b) // get_samplesize(shape, dtype), *shape)

        return {
            "buffer": b,
            "dtype": dtype,
            "shape": tuple(i for i in sh if i != 1) if squeeze else sh,
        }
    except:  # noqa: E722
        return None


@hookimpl
def is_empty(obj: BytesRawDataBlob) -> bool:
    """:code:`True` if data blob object has no data

    :param obj: object containing media data
    """
    return not bool(obj["buffer"])
