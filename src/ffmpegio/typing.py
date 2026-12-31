"""type hint definition for external use"""

from __future__ import annotations

from ._typing import (
    AudioFilterGraphInfoDict,
    CountDataCallable,
    DTypeString,
    EncodedInputInfoDict,
    EncodedOutputInfoDict,
    FFmpegInputType,
    FFmpegMediaType,
    FFmpegOptionDict,
    FFmpegOutputType,
    FFmpegUrlString,
    FileObjEncodedInputInfoDict,
    FileObjEncodedOutputInfoDict,
    FilterGraphInfoDict,
    FromBytesCallable,
    GetInfoCallable,
    InputInfoDict,
    InputPipeInfoDict,
    IsEmptyCallable,
    MediaType,
    OutputInfoDict,
    OutputPipeInfoDict,
    PipedEncodedInputInfoDict,
    PipeReader,
    PipeWriter,
    ProgressCallable,
    RawDataBlob,
    RawDirectOutputInfoDict,
    RawFilteredOutputInfoDict,
    RawInputInfoDict,
    RawOutputInfoDict,
    RawStreamDef,
    RawStreamInfoTuple,
    ShapeTuple,
    ToBytesCallable,
    UrlEncodedInputInfoDict,
    UrlOrPipedEncodedOutputInfoDict,
    VideoFilterGraphInfoDict,
)
)
from .filtergraph.abc import FilterGraphObject
from .plugins.rawdata_bytes import BytesRawDataBlob
from .probe import VideoStreamInfoDict
from .stream_spec import StreamSpecDict, StreamSpecStreamType
from .probe import VideoStreamInfoDict
from .utils import FFmpegInputUrlEx, FFmpegOutputUrlEx
