"""`configure` module

This module is used by all batch and streaming functions of `ffmpegio` to
process their input arguments and to generate FFmpeg arguments (`FFmpegArgs`)
and lists of input and output information (`InputInfoDict` and `OutputInfoDict`).

There are four primary functions for the four operation types supported by
`ffmpegio`:

========================  ================================
`init_media_read()`       encoded data to raw media data
`init_media_write()`      raw media data to encoded data
`init_media_filter()`     raw media data to raw media data
`init_media_transcode()`  encoded data to encoded data
========================  ================================

These functions call ffprobe to get raw media information best it could.

The above functions do not initialize the pipes and IO threads.

- `assign_input_pipes()`
- `assign_output_pipes()`
- `init_named_pipes()`

"""

from __future__ import annotations

import logging
import subprocess as fp
from collections import defaultdict
from collections.abc import Sequence
from contextlib import ExitStack
from functools import cache
from itertools import count, cycle

from namedpipe import NPopen

from . import filtergraph as fgb
from . import plugins, utils
from ._typing import (
    Any,
    Buffer,
    Callable,
    CountDataCallable,
    DTypeString,
    EncodedInputInfoDict,
    EncodedOutputInfoDict,
    FFmpegOptionDict,
    FFmpegUrlType,
    FilterGraphInfoDict,
    FromBytesCallable,
    InputInfoDict,
    InputPipeInfoDict,
    IsEmptyCallable,
    Literal,
    MediaType,
    NotRequired,
    OutputInfoDict,
    OutputPipeInfoDict,
    RawDataBlob,
    RawInputInfoDict,
    RawOutputInfoDict,
    RawStreamInfoTuple,
    ShapeTuple,
    ToBytesCallable,
    TypedDict,
    cast,
)
from .errors import (
    FFmpegError,
    FFmpegioError,
    FFmpegioInsufficientInputData,
    FFmpegioNoPipeAllowed,
)
from .filtergraph.abc import FilterGraphObject
from .stream_spec import parse_map_option
from .threading import CopyFileObjThread, ReaderThread, WriterThread
from .utils import (
    FFmpegInputUrlComposite,
    FFmpegInputUrlNoPipe,
    FFmpegOutputUrlComposite,
    FFmpegOutputUrlNoPipe,
)
from .utils.concat import FFConcat  # for typing

logger = logging.getLogger("ffmpegio")

#################################
## module types

UrlType = Literal["input", "output"]

FFmpegInputOptionTuple = tuple[FFmpegInputUrlComposite, FFmpegOptionDict]
"""tuple pair of FFmpeg input url compatible objects and its option dict

Supported input url objects:

- `str`
- `os.Path`
- `urllib.UrlParseResult`
- `FFConcat`
- `FilterGraphObject`
- `IO` 
- `Buffer`
"""

FFmpegOutputOptionTuple = tuple[FFmpegOutputUrlComposite, FFmpegOptionDict]
"""tuple pair of FFmpeg output url compatible objects and its option dict

Supported output url objects:

- `str`
- `IO`
- `Buffer`
"""

FFmpegNoPipeInputOptionTuple = tuple[FFmpegInputUrlNoPipe, FFmpegOptionDict]
"""tuple pair of FFmpeg input non-pipe url compatible objects and its option dict

Supported input url objects:

- `str`
- `FFConcat`
- `FilterGraphObject`
"""

FFmpegNoPipeOutputOptionTuple = tuple[FFmpegOutputUrlNoPipe, FFmpegOptionDict]
"""tuple pair of FFmpeg output non-pipe url compatible objects and its option dict
"""


raw_formats = ("rawvideo", *(formats for _, formats in utils.audio_codecs.values()))


class FFmpegArgs(TypedDict):
    """FFmpeg arguments"""

    inputs: list[FFmpegInputOptionTuple]
    # list of input definitions (pairs of url and options)
    outputs: list[FFmpegOutputOptionTuple]
    # list of output definitions (pairs of url and options)
    global_options: dict  # FFmpeg global options


InitMediaOutputsCallable = Callable[
    [
        FFmpegArgs,
        list[RawInputInfoDict | EncodedInputInfoDict],
        Any,
        list[list[RawDataBlob] | bytes],
    ],
    list[RawOutputInfoDict],
]
"""function to finalize the media output initialization

    init_media_xxx_outputs(ffmpeg_args, input_info, output_options)

    Inputs:

    args            - partial FFmpeg arguments (to be modified)
    input_info      - list of input information
    output_args     - output arguments
    deferred_inputs - list of input data 

    Outputs:

    output_info    - list of output information

    The callback may return True to cancel the FFmpeg execution.
"""


#################################
## module functions

###############################################################################
### compatible typed dicts for media initializer function keyword arguments ###
###############################################################################


class MediaReadKwsDict(TypedDict):
    input_urls: Sequence[
        FFmpegInputUrlComposite
        | tuple[FFmpegInputUrlComposite, FFmpegOptionDict | None]
    ]
    output_streams: Sequence[FFmpegOptionDict] | dict[str, FFmpegOptionDict] | None
    options: FFmpegOptionDict
    squeeze: bool
    extra_outputs: Sequence[FFmpegOutputUrlComposite | FFmpegOutputOptionTuple] | None


class MediaWriteKwsDict(TypedDict):
    output_urls: Sequence[FFmpegOutputOptionTuple]
    input_options: Sequence[FFmpegOptionDict]
    options: FFmpegOptionDict
    extra_inputs: NotRequired[
        Sequence[FFmpegInputUrlComposite | FFmpegInputOptionTuple] | None
    ]
    input_data: NotRequired[Sequence[RawDataBlob | None] | None]
    input_dtypes: NotRequired[Sequence[DTypeString | None] | None]
    input_shapes: NotRequired[Sequence[ShapeTuple | None] | None]


class MediaFilterKwsDict(TypedDict):
    input_options: Sequence[Literal["a", "v"]]
    output_streams: Sequence[FFmpegOptionDict] | dict[str, FFmpegOptionDict] | None
    options: FFmpegOptionDict
    extra_inputs: NotRequired[
        Sequence[FFmpegInputUrlComposite | FFmpegInputOptionTuple] | None
    ]
    extra_outputs: NotRequired[
        Sequence[FFmpegOutputUrlComposite | FFmpegOutputOptionTuple] | None
    ]
    input_data: NotRequired[
        Sequence[tuple[RawDataBlob | None, FFmpegOptionDict]] | None
    ]
    input_dtypes: NotRequired[Sequence[DTypeString] | None]
    input_shapes: NotRequired[Sequence[ShapeTuple] | None]
    squeeze: bool


class MediaTranscoderKwsDict(TypedDict):
    input_urls: Sequence[
        FFmpegInputUrlComposite
        | tuple[FFmpegInputUrlComposite, FFmpegOptionDict | None]
    ]
    output_urls: list[FFmpegOutputOptionTuple]
    options: FFmpegOptionDict


FFmpegMediaKwsDict = (
    MediaReadKwsDict | MediaWriteKwsDict | MediaFilterKwsDict | MediaTranscoderKwsDict
)

####################R###
### I/O initializers ###
########################


def init_media_read(
    input_urls: FFmpegInputUrlComposite
    | tuple[FFmpegInputUrlComposite, FFmpegOptionDict]
    | Sequence[
        FFmpegInputUrlComposite | tuple[FFmpegInputUrlComposite, FFmpegOptionDict]
    ],
    output_streams: Sequence[tuple[Literal["a", "v"] | None, FFmpegOptionDict]],
    options: FFmpegOptionDict | None,
    extra_outputs: (
        Sequence[FFmpegOutputUrlNoPipe | FFmpegNoPipeOutputOptionTuple] | None
    ),
    squeeze: bool,
) -> tuple[FFmpegArgs, list[EncodedInputInfoDict], list[RawOutputInfoDict]]:
    """Initialize FFmpeg arguments for media read

    :param urls: URLs of the media files to read.
    :param output_streams: output stream mappings and optional per-stream options:

        - ``None`` to map all filtergraph outputs
        - (str) output map option string
        - (dict) output ffmpeg options with the required ``'map'`` option
        - (Sequence) a sequence of output map option string or ffmpeg option
          dict with a ``'map'`` key.

    :param options: FFmpeg options, append '_in[input_url_id]' for input option names for specific
                    input url or '_in' to be applied to all inputs. The url-specific option gets the
                    preference (see :doc:`options` for custom options)
    :param extra_outputs: list of additional output destinations, defaults to None.
                          Each source may be url string or a pair of a url string
                          and an option dict.
    :param squeeze: True to remove length-1 dimensions from the output shape
    :return ffmpeg_args: FFmpeg argument dict (partial)
    :return input_info: input stream information
    :return output_info: output stream information, None if outputs not initialized

    Note: Only pass in multiple urls to implement complex filtergraph. It's significantly faster to run
          `ffmpegio.video.read()` for each url.

    Specify the streams to return by `map` output option:

        map = ['0:v:0','1:a:3'] # pick 1st file's 1st video stream and 2nd file's 4th audio stream

    Unlike :py:mod:`video` and :py:mod:`image`, video pixel formats are not autodetected. If output
    'pix_fmt' option is not explicitly set, 'rgb24' is used.
    """

    options = {} if options is None else {**options}

    if "n" in options:
        raise ValueError("Cannot have an `n` option set to output to named pipes.")

    # separate the options
    inopts_default = utils.pop_extra_options(options, "_in")

    # create a new FFmpeg dict
    args = empty(utils.pop_global_options(options))
    gopts = args["global_options"]  # global options dict
    gopts["y"] = None

    # assign inputs
    input_info = process_url_inputs(args, input_urls, inopts_default)

    ninputs = len(args["inputs"])
    if not ninputs:
        raise ValueError("At least one URL must be given.")

    # assign outputs
    try:
        output_info = process_raw_outputs(
            args, input_info, output_streams, options, squeeze, extra_outputs
        )
    except FFmpegError as e:
        raise FFmpegioInsufficientInputData(
            "Failed to retrieve input stream information."
        ) from e

    return args, input_info, output_info


def init_media_write(
    output_urls: FFmpegOutputUrlComposite
    | FFmpegOutputOptionTuple
    | list[FFmpegOutputUrlComposite | FFmpegOutputOptionTuple],
    input_options: Sequence[FFmpegOptionDict],
    extra_inputs: (
        Sequence[
            FFmpegInputUrlComposite | tuple[FFmpegInputUrlComposite, FFmpegOptionDict]
        ]
        | None
    ),
    options: FFmpegOptionDict | None,
    input_data: Sequence[RawDataBlob | None] | None = None,
    input_dtypes: list[DTypeString | None] | None = None,
    input_shapes: list[ShapeTuple | None] | None = None,
) -> tuple[
    FFmpegArgs,
    list[RawInputInfoDict | EncodedInputInfoDict],
    list[EncodedOutputInfoDict],
]:
    """write multiple streams to a url/file

    :param output_url: output url
    :param input_options: list of input option dicts. Each must include either
                          ``'ar'`` (audio) or ``'r'`` (video) to specify the
                          media type and rate.
    :param extra_inputs: list of additional input sources, defaults to None. Each source may be url
                         string or a pair of a url string and an option dict.
    :param options: FFmpeg options, append '_in' for input option names (see :doc:`options`). Input options
                      will be applied to all input streams unless the option has been already defined in `stream_data`
    :param input_data: list of input data to be written in a batch-mode (or ``None``
                       if streaming), defaults to no data.
    :param input_dtypes: list of numpy-style data type strings of input samples or frames
                   of input media streams, defaults to `None` (auto-detect).
    :param input_shapes: list of shapes of input samples or frames of input media streams,
                   defaults to `None` (auto-detect).
    :return ffmpeg_args: FFmpeg argument dict (partial)
    :return input_info: input stream information
    :return input_ready: Element is True if corresponding input is ready (known dtype and shape)
    :return output_info: output stream information, None if outputs not initialized
    :return output_options: output options, None if outputs already initialized

    TIPS
    ----

    * All the input streams will be added to the output file by default, unless `map` option is specified
    * If the input streams are of different durations, use `shortest=ffmpegio.FLAG` option to trim all streams to the shortest.
    * Using merge_audio_streams:
      - adds a `filter_complex` global option
      - merged input streams are removed from the `map` option and replaced by the merged stream

    """

    output_urls = (
        [output_urls]
        if utils.is_valid_output_url(output_urls) or isinstance(output_urls, tuple)
        else output_urls
    )

    options = {} if options is None else {**options}

    # separate the options
    inopts_default = utils.pop_extra_options(options, "_in")

    # create a new FFmpeg dict
    args = empty(utils.pop_global_options(options))

    # analyze and assign inputs
    input_info = process_raw_inputs(
        args, input_options, inopts_default, input_data, input_dtypes, input_shapes
    )

    # append extra (not-piped) inputs
    if extra_inputs is not None:
        try:
            input_info.extend(process_url_inputs(args, extra_inputs, {}, no_pipe=True))
        except FFmpegioNoPipeAllowed as e:
            raise FFmpegioError("extra_inputs cannot be piped in.") from e

    # analyze and assign outputs
    output_info = process_url_outputs(args, input_info, output_urls, options)

    # if output is piped, it must have the -f option specified
    for url, opts in args["outputs"]:
        if url is None and "f" not in opts:
            raise FFmpegioError(
                'all piped encoded output stream must have its format (`"f"`) defined in its option dict'
            )

    return args, input_info, output_info


def init_media_filter(
    input_options: Sequence[FFmpegOptionDict],
    extra_inputs: Sequence[FFmpegInputUrlNoPipe | FFmpegNoPipeInputOptionTuple] | None,
    output_streams: Sequence[tuple[Literal["a", "v"] | None, FFmpegOptionDict]],
    extra_outputs: (
        Sequence[FFmpegOutputUrlNoPipe | FFmpegNoPipeOutputOptionTuple] | None
    ),
    options: FFmpegOptionDict | None,
    squeeze: bool,
    input_data: list[RawDataBlob | None] | None = None,
    input_dtypes: list[DTypeString | None] | None = None,
    input_shapes: list[ShapeTuple | None] | None = None,
) -> tuple[FFmpegArgs, list[RawInputInfoDict], list[RawOutputInfoDict]]:
    """Prepare FFmpeg arguments for media read

    :param input_options: list of input option dicts. Each must include either
                          ``'ar'`` (audio) or ``'r'`` (video) to specify the
                          media type and rate.
    :param extra_inputs: list of additional input sources, defaults to None. Each source may be url
                         string or a pair of a url string and an option dict.
    :param output_streams: output stream mappings and optional per-stream options:

        - ``None`` to map all filtergraph outputs
        - (str) output map option string
        - (dict) output ffmpeg options with the required ``'map'`` option
        - (Sequence) a sequence of output map option string or ffmpeg option
          dict with a ``'map'`` key.

    :param extra_outputs: list of additional output destinations, defaults to None.
                          Each source may be url string or a pair of a url string
                          and an option dict.
    :param options: FFmpeg options, append '_in' for input option names (see :doc:`options`). Input options
                    will be applied to all input streams unless the option has been already defined in `stream_data`
    :param squeeze: True to squeeze output data blob shape
    :param input_data: list of input data to be written in a batch-mode (or ``None``
                       if streaming), defaults to no data.
    :param input_dtypes: list of numpy-style data type strings of input samples or frames
                         of input media streams, use `None` to auto-detect.
    :param input_shapes: list of shapes of input samples or frames of input media streams,
                         use `None` to auto-detect.
    :return ffmpeg_args: FFmpeg argument dict (partial)
    :return input_info: input stream information
    :return output_info: output stream information, None if outputs not initialized

    """

    options = {} if options is None else {**options}

    if "n" in options:
        raise ValueError("Cannot have an `n` option set to output to named pipes.")

    # separate the options
    inopts_default = utils.pop_extra_options(options, "_in")

    # create a new FFmpeg dict
    args = empty(utils.pop_global_options(options))
    gopts = args["global_options"]  # global options dict
    gopts["y"] = None

    # analyze and assign inputs
    input_info = process_raw_inputs(
        args, input_options, inopts_default, input_data, input_dtypes, input_shapes
    )

    if extra_inputs is not None:
        try:
            input_info.extend(process_url_inputs(args, extra_inputs, {}, no_pipe=True))
        except FFmpegioNoPipeAllowed:
            raise FFmpegioError("extra_inputs cannot be piped in.")

    # analyze and assign outputs

    try:
        output_info = process_raw_outputs(
            args, input_info, output_streams, options, squeeze, extra_outputs
        )
    except FFmpegError as e:
        raise FFmpegioInsufficientInputData(
            "Failed to retrieve input stream information."
        ) from e

    return args, input_info, output_info


def init_media_transcode(
    input_urls: FFmpegInputUrlComposite
    | tuple[FFmpegInputUrlComposite, FFmpegOptionDict]
    | Sequence[
        FFmpegInputUrlComposite | tuple[FFmpegInputUrlComposite, FFmpegOptionDict]
    ],
    output_urls: FFmpegOutputUrlComposite
    | FFmpegOutputOptionTuple
    | list[FFmpegOutputUrlComposite | FFmpegOutputOptionTuple],
    options: FFmpegOptionDict | None,
) -> tuple[FFmpegArgs, list[EncodedInputInfoDict], list[EncodedOutputInfoDict]]:
    """initialize media transcoder

    :param inputs: FFmpeg input options of piped inputs
    :param outputs: FFmpeg output options of piped outputs
    :param options: FFmpeg options, append '_in' for input option names (see :doc:`options`). Input options
                    will be applied to all input streams unless the option has been already defined in `stream_data`
    :return ffmpeg_args: FFmpeg argument dict
    :return input_info: list of input stream information
    :return output_info: list of output stream information
    """

    options = {} if options is None else {**options}

    if "n" in options:
        raise ValueError("Cannot have an `n` option set to output to named pipes.")

    # separate the options
    inopts_default = utils.pop_extra_options(options, "_in")

    # create a new FFmpeg dict
    args = empty(utils.pop_global_options(options))

    input_info = process_url_inputs(args, input_urls, inopts_default)

    if not len(input_info):
        raise ValueError("At least one input must be given.")

    output_info = process_url_outputs(
        args, input_info, output_urls, options, skip_automapping=True
    )

    if not len(output_info):
        raise ValueError("At least one output must be given.")

    return args, input_info, output_info


###############################################################


def empty(global_options: FFmpegOptionDict | None = None) -> FFmpegArgs:
    """create empty ffmpeg arg dict

    :param global_options: global options, defaults to None
    :return: ffmpeg arg dict with empty 'inputs','outputs',and 'global_options' entries.
    """
    return {"inputs": [], "outputs": [], "global_options": global_options or {}}


def add_url(
    args: FFmpegArgs,
    type: Literal["input", "output"],
    url: FFmpegUrlType | None,
    opts: FFmpegOptionDict | None = None,
    update: bool = False,
) -> tuple[int, FFmpegInputOptionTuple | FFmpegOutputOptionTuple]:
    """add new or modify existing url to input or output list

    :param args: ffmpeg arg dict (modified in place)
    :param type: input or output (may use None to update later)
    :param url: url of the new entry
    :param opts: FFmpeg options associated with the url, defaults to None
    :param update: True to update existing input of the same url, default to False
    :return: file index and its entry
    """

    # get current list of in/outputs
    filelist = args[f"{type}s"]
    n = len(filelist)

    # if updating, get the existing id
    file_id = (
        next((i for i in range(n) if filelist[i][0] == url), None) if update else None
    )
    if file_id is None:
        # new entry
        file_id = n
        filelist.append((url, {} if opts is None else {**opts}))
    elif opts is not None:
        # update option dict
        filelist[file_id] = (
            url,
            (
                opts
                if filelist[file_id][1] is None
                else (
                    filelist[file_id][1]
                    if opts is None
                    else {**filelist[file_id][1], **opts}
                )
            ),
        )
    return file_id, filelist[file_id]


def find_filtergraph_option(
    args: FFmpegArgs, stream: int = -1, media_type: MediaType | None = None
) -> (
    Literal[
        "filter_complex",
        "/filter_complex",
        "lavfi",
        "/lavfi",
        "filter_complex_script",
        "filter",
        "/filter",
        "af",
        "/af",
        "filter:a",
        "/filter:a",
        "vf",
        "/vf",
        "filter:v",
        "/filter:v",
    ]
    | None
):
    """True if FFmpeg arguments specify a filter graph

    :param args: FFmpeg argument dict
    :param stream: output stream index, by default -1 to check global complex filtergraphs
    :param media_type: for output stream filter, specify to check a particular
                       media type, defaults to checking both types of filters
    :return: FFmpeg option name if filter graph is specified else None
    """

    if stream < 0:  # global filtergraph
        return utils.find_filter_complex_option(args["global_options"])
    else:
        return utils.find_filter_simple_option(args["outputs"][stream], media_type)


def gather_video_read_opts(
    options: FFmpegOptionDict,
    skip_rate: bool = False,
    args: FFmpegArgs | None = None,
    input_info: list[RawInputInfoDict | EncodedInputInfoDict] = [],
    fg_info: dict[str, FilterGraphInfoDict] | None = None,
) -> tuple[RawStreamInfoTuple, FFmpegOptionDict | None]:
    """Gathering raw video read output options

    :param options: option dict for this output. To run input/fg analysis, it
                    must contain a `'map'` item.
    :param skip_rate: True to skip requiring the frame rate information, defaults
                      to False
    :param args: FFmpeg argument dict populated `inputs` and `global_options`
                 items or None to skip input & filtergraph analysis, defaults to
                 None to skip the analysis
    :param input_info: list of input information, only required if `args` is given
    :param fg_info: filtergraph output info if available.
    :return raw_info: tuple of (dtype, shape, r) where shape is a video shape
                      tuple (height, width, nb_components)
    :return additional_options: additional output options or None if `raw_info`
                                is not complete

    The output `pix_fmt` must be a raw-data compatible format (i.e., grayscales
    and RGBs, and byte-aligned alternate formats).

    If `args is None`, `options` must contain items with `s`, `pix_fmt`, and `r`
    (the latter only if `skip_rate=False`) to be successful.

    If `args` is provided, `options['map']` must be present. Also, if `options['map']`
    is a link label, `fg_info` must be provided to be successful.

    The input/fg analysis code path may raise an exception if necessary information
    is not provided.

    """

    # required options
    req_opts = ("pix_fmt", "s", "r")

    # use the output option by default
    opt_vals = [options.get(o, None) for o in req_opts]

    if opt_vals[0] is None:
        dtype = None
        ncomp = 0
    else:
        dtype, ncomp = utils.get_pixel_format(opt_vals[0])

    pix_fmt, s, r = opt_vals
    outopts = {}

    scaled_s = bool(s) and all(
        si > 0 for si in s
    )  # true if output size requires input size

    if (
        scaled_s or not all(opt_vals[:-1] if skip_rate else opt_vals)
    ) and args is not None:
        # run input analysis
        try:
            map_spec = options["map"]
        except KeyError as e:
            raise FFmpegioError('`options["map"]` is missing') from e
        map_fields = parse_map_option(map_spec, input_file_id=0)

        # get the options of the input/filtergraph output
        if linklabel := map_fields.get("linklabel", None):
            try:
                info = fg_info[linklabel]
            except (AttributeError, KeyError) as e:
                raise KeyError(f"`fg_info[{linklabel}]` is missing.") from e
            try:
                pix_fmt_in = info["pix_fmt"]
                s_in = info["s"]
                r_in = info["r"]
            except KeyError as e:
                raise KeyError(
                    f'`fg_info[{linklabel}]` is missing at least one of the required video attributes ("s", "pix_fmt", "r")'
                ) from e
        else:
            # insert basic video filter if specified
            # build_basic_vf(args, False, ofile)

            ifile = map_fields["input_file_id"]

            # get input option values
            r_in, pix_fmt_in, s_in = utils.analyze_video_stream(
                map_fields["stream_specifier"],
                *args["inputs"][ifile],
                input_info[ifile],
            )

            if (vf := (options.get("vf") or options.get("filter:v"))) or scaled_s:
                # analyze output simple filter
                r_in, pix_fmt_in, s_in = utils.analyze_output_video_filter(
                    vf, r_in, pix_fmt_in, s_in, s if scaled_s else None
                )

        # pixel format must be specified
        if pix_fmt is None:
            # use the analyzed value, falling back to 'rgb24'
            if pix_fmt_in == "unknown":
                raise FFmpegioError(
                    "input pixel format unknown. Please specify output pix_fmt"
                )

            # deduce output pixel format from the input pixel format
            pix_fmt, ncomp, dtype, _ = utils.get_pixel_config(pix_fmt_in)
            outopts["pix_fmt"] = pix_fmt

        elif pix_fmt_in is None:
            # make sure assigned pix_fmt is valid (shouldn't get here)
            try:
                dtype, ncomp = utils.get_pixel_format(pix_fmt)
            except Exception as e:
                raise FFmpegioError(
                    "could not resolve output pixel format. Please specify output `'pix_fmt'` option"
                ) from e

        if s is None:
            s = s_in

        if r is None:
            r = r_in

    # get shape tuple if resolved
    shape = (*s[::-1], ncomp) if s is not None and ncomp != 0 else None
    raw_info = (dtype, shape, r)

    # if any raw info is missing, return
    if any(v is None for v in raw_info):
        return raw_info, None

    # populate the rest of new option dict
    outopts["f"] = "rawvideo"

    return raw_info, outopts


def gather_audio_read_opts(
    options: FFmpegOptionDict,
    skip_rate: bool = False,
    args: FFmpegArgs | None = None,
    input_info: list[RawInputInfoDict | EncodedInputInfoDict] = [],
    fg_info: dict[str, FilterGraphInfoDict] | None = None,
    default_sample_fmt: str = "dbl",
) -> tuple[RawStreamInfoTuple, FFmpegOptionDict | None]:
    """Gathering raw video read output options

    :param options: option dict for this output. To run input/fg analysis, it
                    must contain a `'map'` item.
    :param skip_rate: True to skip requiring the frame rate information, defaults
                      to False
    :param args: FFmpeg argument dict populated `inputs` and `global_options`
                 items or None to skip input & filtergraph analysis, defaults to
                 None to skip the analysis
    :param input_info: list of input information, only required if `args` is given
    :param get_fg_info: function to retrieve filtergraph output info if available.
    :param default_sample_fmt: if the input sample format is incompatible,
                               force this format, defaults to 'dbl'
    :return raw_info: audio shape tuple (nb_channels,)
    :return additional_options: additional output options or None if `raw_info`
                                is not complete

    The output `sample_fmt` must be a raw-data compatible format (i.e., grayscales
    and RGBs, and byte-aligned alternate formats).

    If `args is None`, `options` must contain items with `ac`, `sample_fmt`, and `ar`
    (the latter only if `skip_rate=False`) to be successful.

    If `args` is provided, `options['map']` must be present. Also, if `options['map']`
    is a link label, `fg_info` must be provided to be successful.

    The input/fg analysis code path may raise an exception if necessary information
    is not provided.

    """

    # required options
    req_opts = ("sample_fmt", "ac", "ar")

    # TODO - support channel_layout/ch_layout options as stronger alternative to ac

    # use the output option by default
    sample_fmt, ac, ar = [options.get(o, None) for o in req_opts]

    outopts = {}

    if (
        sample_fmt is None
        or ac is None
        or (not skip_rate and ar is None)
        and args is not None
    ):
        # run input analysis
        try:
            map_spec = options["map"]
        except KeyError as e:
            raise FFmpegioError('`options["map"]` is missing') from e
        map_fields = parse_map_option(map_spec, input_file_id=0)

        # get the options of the input/filtergraph output
        if linklabel := map_fields.get("linklabel", None):
            try:
                info = fg_info[linklabel]
            except (AttributeError, KeyError) as e:
                raise KeyError(f"`fg_info[{linklabel}]` is missing.") from e
            try:
                sample_fmt_in = info["sample_fmt"]
                ac_in = info["ac"]
                ar_in = info["ar"]
            except KeyError as e:
                raise KeyError(
                    f'`fg_info[{linklabel}]` is missing at least one of the required audio attributes ("ac", "sample_fmt", "ar")'
                ) from e
        else:
            # insert basic video filter if specified
            # build_basic_vf(args, False, ofile)

            ifile = map_fields["input_file_id"]

            # get input option values
            ar_in, sample_fmt_in, ac_in = utils.analyze_audio_stream(
                map_fields["stream_specifier"],
                *args["inputs"][ifile],
                input_info[ifile],
            )

            if af := (options.get("af") or options.get("filter:a")):
                # analyze output simple filter
                sample_fmt_in, ar_in, ac_in = utils.analyze_output_audio_filter(
                    af, ar_in, sample_fmt_in, ac_in
                )

        # sample format must be specified
        if sample_fmt is None:
            sample_fmt = sample_fmt_in or default_sample_fmt

        if ac is None:
            ac = ac_in

        if ar is None:
            ar = ar_in

    # planar format is not supported, convert to interleaved format
    if sample_fmt[-1] == "p":
        sample_fmt = sample_fmt[:-1]
        outopts["sample_fmt"] = sample_fmt  # set the format to non-planar

    # sample_fmt must be given
    if sample_fmt is None:
        dtype = None
        shape = ac and (ac,)
    else:
        dtype, shape = utils.get_audio_format(sample_fmt, ac)

    # get shape tuple if resolved
    raw_info = (dtype, shape, ar)

    # if any raw info is missing, return
    if any(v is None for v in raw_info):
        return raw_info, None

    # set output format and codec
    outopts["c:a"], outopts["f"] = utils.get_audio_codec(sample_fmt)

    return raw_info, outopts


################################################################################


def move_global_options(args: FFmpegArgs) -> FFmpegArgs:
    """move global options from the output options dicts

    :param args: FFmpeg arguments
    :returns: FFmpeg arguments (the same object as the input)
    """

    from .caps import options

    _global_options = options("global", name_only=True)

    global_options = args.get("global_options", None) or {}

    # global options may be given as output options
    for _, inopts in args.get("inputs", ()):
        if inopts:
            for k in (*(k for k in inopts.keys() if k in _global_options),):
                global_options[k] = inopts.pop(k)
    for _, outopts in args.get("outputs", ()):
        if outopts:
            for k in (*(k for k in outopts.keys() if k in _global_options),):
                global_options[k] = outopts.pop(k)
    if len(global_options):
        args["global_options"] = global_options

    return args


def config_input_fg(
    expr: str | FilterGraphObject, args: tuple, kwargs: dict
) -> tuple[str | fgb.Filter, float | None, dict]:
    """configure input filtergraph

    :param expr: filtergraph expression
    :param args: input argument sequence, all arguments are intended to be
                 used with the filter. Errors if expr yields a multi-filter
                 filtergraph.
    :param kwargs: input keyword argument dict. Only keys matching the
                   filter's options are consumed. The rest are returned.
    :return expr: original expression or a Filter object
    :return duration: duration in seconds if known and finite
    :return kwargs: kwargs minus the filter options.
    """
    fg = fgb.as_filtergraph_object(expr)
    dopt = None  # duration option

    if not isinstance(fg, fgb.Filter):
        # multi-filter input filtergraph, cannot take arguments
        if len(args):
            raise FFmpegioError(
                "filtergraph input expresion cannot take ordered options."
            )
        return fg, dopt, kwargs

    # single-filter graph, can apply its options given in the arguments
    f = fg
    info = f.info
    if info.inputs is None or len(info.inputs) > 0:
        raise FFmpegioError(f"{f.name} filter is not a source filter")

    # get the full list of filter options
    opts = set()  #
    for o in info.options:
        if not dopt and o.name == "duration":
            dopt = (o.name, o.aliases, o.default)
        opts.add(o.name)
        opts.update(o.aliases)

    # split filter named option and other keyword arguments
    fargs = {i: v for i, v in enumerate(args)}
    oargs = {}
    for k, v in kwargs.items():
        (fargs if k in opts else oargs)[k] = v

    if dopt is not None:
        name, aliases, default = dopt
        val = fargs.get(name, None)
        if val is None:
            for a in aliases:
                val = fargs.get(a, None)
                if val is not None:
                    break
        if val is None:
            val = default

        dopt = utils.parse_time_duration(val)
        if dopt <= 0:
            dopt = None  # infinite

    return f.apply(fargs), dopt, oargs


class RawInputCallablesDict(TypedDict):
    data2bytes: ToBytesCallable
    data_count: CountDataCallable
    data_is_empty: IsEmptyCallable


class RawOutputCallablesDict(TypedDict):
    bytes2data: FromBytesCallable
    data_count: CountDataCallable
    data_is_empty: IsEmptyCallable


def get_raw_output_plugin_callables(
    media_type: MediaType,
) -> RawOutputCallablesDict:
    """get three raw output plugin callbacks"""
    hook = plugins.pm.hook
    is_empty = cast(IsEmptyCallable, hook.is_empty)
    if media_type == "audio":
        return {
            "bytes2data": cast(FromBytesCallable, hook.bytes_to_audio),
            "data_count": cast(CountDataCallable, hook.audio_samples),
            "data_is_empty": is_empty,
        }

    else:
        return {
            "bytes2data": cast(FromBytesCallable, hook.bytes_to_video),
            "data_count": cast(CountDataCallable, hook.video_frames),
            "data_is_empty": is_empty,
        }


def map_outputs(
    args: FFmpegArgs,
    input_info: list[RawInputInfoDict | EncodedInputInfoDict],
    url_outputs: list[FFmpegOutputOptionTuple] | None,
    raw_outputs: list[tuple[Literal["a", "v"] | None, FFmpegOptionDict]] | None,
) -> tuple[
    list[FFmpegOutputOptionTuple] | None,
    list[FFmpegOptionDict] | None,
    list[dict[str, Any]] | None,
    dict[str, FilterGraphInfoDict] | None,
]:
    """resolve output stream mapping

    :param args: partially completed FFmpeg options with populated
        :code`'inputs'` and :code`'global_options'`.
    :param input_info: input information
    :param url_outputs: pending url (encoded) outputs and their options.
        If no encoded output is requested, set it to :code:`None`.
    :param raw_outputs: media indicators and options of pending
        raw outputs. Its elements are tuples of a media type (:code:`'a'`
        or :code:`'v'`) and output stream options. If the media type
        is not specified (:code:`None`) then the options :code:`dict`
        must contain the :code:`"map"` option. If no raw output is
        requested, set it to :code:`None`. Specify empty list to map
        all inputs/filtergraph outputs.
    :return: a tuple consisting of

        - updated :code:`url_outputs` each with guaranteed map option
        - FFmpeg options of raw output streams
        - raw output stream information
        - filtergraph output information associated with
            :code`'filter_complex'` global option (if exists)

    This function guarantees that each raw output gets one and only
    one stream either from inputs or complex filtergraph output links.

    Mapping rules for :code`url_outputs`
    ------------------------------------

        * None: no url outputs
        * A url is with :code:`'map'` option: no change made
        * A url is without :code:`'map'` option: add all input streams.
            If :code:`'filter_complex'` is specified in :code:`args`,
            only unused output links of the filtergraph are included,
            and only one map-less url is allowed.

    Mapping rules for :code`raw_outputs`
    ------------------------------------

        * None: no raw outputs
        * []: add all input streams or filtergraph output links
        * If :code:`"map"` is specified and the option yields multiple
            streams, the matching streams are assigned in sequentially
            among all output streams of the same map option. Filtergraph
            links cannot be assigned to multiple streams.

    """

    @cache
    def iter_input_streams(
        media_type: Literal["a", "v"] | None,
        map_option: str | None,
        loop: bool,
    ):

        def iter_streams_in_file(file_id, url, opts, info, stream_spec):
            for j, st_spec in utils.input_file_stream_specs(
                url, stream_spec, opts, info
            ).items():
                if media_type is None or st_spec[0] == media_type:
                    yield file_id, info, j, st_spec

        if map_option is None:
            # loop all files
            def iter_all_files():
                for i, ((url, opts), info) in enumerate(
                    zip(args["inputs"], input_info)
                ):
                    yield from iter_streams_in_file(i, url, opts, info, None)

            it = iter_all_files()

        else:
            # loop streams matching the specific map option
            map_d = parse_map_option(map_option)
            if "linklabel" in map_d:
                raise FFmpegioError("%s is an invalid map option.", map_d["linklabel"])
            input_id = map_d["input_file_id"]
            url, inopts = args["inputs"][input_id]
            stream_spec = map_d.get("stream_specifier", None)

            def iter_one_file():
                yield from iter_streams_in_file(
                    input_id, url, inopts, input_info[input_id], stream_spec
                )

            it = iter_one_file()

        return cycle(it) if loop else it

    filter_complex = utils.find_filter_complex_option(args["global_options"])

    if filter_complex:
        if filter_complex in ("/filter_complex", "/lavfi", "filter_complex_script"):
            raise NotImplementedError(
                "filtergraph on a file is not yet supported. All output video streams must have `r`, `s`, and `pix_fmt` options defined."
                "Likewise, all output audio streams mjust have `ar`, `ac`, and `sample_fmt` options defined."
            )

        # get filtergraph output pad info
        # update the filtergraph option as all the I/O filtergraph pads may have not received names
        gopts = args["global_options"]
        gopts[filter_complex], fg_info = utils.analyze_complex_filtergraphs(
            gopts[filter_complex], args["inputs"], input_info
        )

        # gather all the user mapped filter output labels
        linklabelset = set(fg_info)

        if raw_outputs is not None:
            for _, opts in raw_outputs:
                mopt = opts.get("map")
                if isinstance(mopt, str):
                    linklabelset.discard(mopt)
                elif mopt is not None:
                    raise FFmpegioError(
                        "A raw output cannot have multiple map options assigned."
                    )

        if url_outputs is not None:
            for _, opts in url_outputs:
                map_opt = opts.get("map")
                if isinstance(map_opt, str):  # single stream
                    linklabelset.discard(map_opt)
                elif map_opt is not None:  # multiple streams mapped
                    for mopt in map_opt:
                        linklabelset.discard(mopt)
        linklabels = sorted(linklabelset)

        def iter_linklabels(otype: Literal["a", "v"] | None):
            found = -1
            label = ""

            while len(linklabels):
                found, label = next(
                    (i, lab)
                    for i, lab in enumerate(linklabels)
                    if otype is None or fg_info[lab]["media_type"][0] == otype
                )
                linklabels.pop(found)
                yield label
    else:
        fg_info = None

    assert raw_outputs is not None or url_outputs is not None

    stream_outputs = None
    stream_info = None

    if raw_outputs is not None:  # read/filter op, outputting raw data
        stream_outputs = []
        stream_info = []
        if len(raw_outputs):  # user specified the number of outputs
            # keep count the number of times each input stream is mapped
            user_map_counts = defaultdict(count)

            for otype, opts in raw_outputs:
                # pick only one stream matching the given stream spec

                map_opt = opts.get("map", None)

                if map_opt is None and otype is None:
                    raise FFmpegioError(
                        "A raw output stream dict of unknown media type must contain a map item."
                    )

                if filter_complex and (map_opt is None or (map_opt in fg_info)):
                    if map_opt is None:  # auto-map
                        linklabel = next(iter_linklabels(otype))
                    else:  # filtergraph output pad is mapped
                        linklabel = map_opt

                    stream_outputs.append({**opts, "map": linklabel})
                    info = fg_info[linklabel]
                    stream_info.append(
                        {
                            "user_map": linklabel[1:-1],
                            "media_type": info["media_type"],
                            "linklabel": linklabel,
                        }
                    )

                else:  # map input stream
                    try:
                        i, info, j, st_spec = next(
                            iter_input_streams(otype, map_opt, loop=True)
                        )
                    except StopIteration as e:
                        raise FFmpegioError(
                            "map option (%s) does not yield any matching input stream."
                        ) from e

                    stream_outputs.append({**opts, "map": f"{i}:{j}"})
                    user_map = f"{i}:{st_spec}" if map_opt is None else map_opt
                    map_id = next(user_map_counts[user_map])
                    stream_info.append(
                        {
                            "user_map": f"{user_map}({map_id})" if map_id else user_map,
                            "media_type": "audio" if st_spec[0] == "a" else "video",
                            "input_file_id": i,
                            "input_stream_id": j,
                        }
                    )
        elif filter_complex:  # auto-map all output linklabels
            # no streams are defined, auto-map all input streams to be output

            for linklabel in iter_linklabels(None):
                stream_outputs.append({"map": linklabel})
                info = fg_info[linklabel]
                stream_info.append(
                    {
                        "user_map": linklabel[1:-1],
                        "media_type": info["media_type"],
                        "linklabel": linklabel,
                    }
                )
        else:  # auto-map all input streams
            for i, info, j, st_spec in iter_input_streams(None, None, loop=False):
                stream_outputs.append({"map": f"{i}:{j}"})
                stream_info.append(
                    {
                        "user_map": f"{i}:{st_spec}",
                        "media_type": "audio" if st_spec[0] == "a" else "video",
                        "input_file_id": i,
                        "input_stream_id": j,
                    }
                )

    if url_outputs is not None:
        if filter_complex:
            # first url output without map option gets all the filtergraph links

            it = (i for i, (_, opts) in enumerate(url_outputs) if "map" not in opts)

            try:
                i = next(it)
            except StopIteration:
                if raw_outputs is None:  # url output only
                    raise FFmpegioError(
                        "Filtergraph output linklabels %s are dangling.", linklabels
                    )
            try:
                next(it)
            except StopIteration:
                pass
            else:
                raise FFmpegioError(
                    "Every output urls must have at least one filtergraph output with the map option"
                )

            mopt = [link for link in iter_linklabels(None)]
            if not len(mopt):
                FFmpegioError(
                    "No filtergraph linklabel is available to be assigned to %s.",
                    url_outputs[0],
                )

            (url, opts) = url_outputs[i]
            url_outputs[i] = (url, {**opts, "map": mopt})
        else:
            # all url outputs without map option get all streams

            map_opt = [
                f"{i}:{j}"
                for i, info, j, st_spec in iter_input_streams(None, None, loop=False)
            ]
            url_outputs = [(url, {"map": map_opt, **opts}) for url, opts in url_outputs]

    if filter_complex and linklabels:
        # map unspecified pads to raw outputs
        if raw_outputs is None:
            raise FFmpegioError(
                "not all filtergraph output links are consumed by the outputs."
            )

        for linklabel in iter_linklabels(None):
            stream_outputs.append({"map": linklabel})
            info = fg_info[linklabel]
            stream_info.append(
                {
                    "user_map": linklabel[1:-1],
                    "media_type": info["media_type"],
                    "linklabel": linklabel,
                }
            )

    return url_outputs, stream_outputs, stream_info, fg_info


################################################################################


def process_url_inputs(
    args: FFmpegArgs,
    urls: FFmpegInputUrlComposite
    | tuple[FFmpegInputUrlComposite, FFmpegOptionDict]
    | Sequence[
        FFmpegInputUrlComposite | tuple[FFmpegInputUrlComposite, FFmpegOptionDict]
    ],
    inopts_default: FFmpegOptionDict,
    no_pipe: bool = False,
) -> list[EncodedInputInfoDict]:
    """analyze and process heterogeneous (encoded) input url argument

    :param args: FFmpeg argument dict, `args['inputs']` receives all the new inputs.
                 If input is a buffer, a fileobj, or an FFconcat, the first element
                 of the FFmpeg inputs entry is set to 'None', to be replaced by
                 a pipe expression.
    :param urls: input urls/data or a pair of input url and its options or a list thereof
    :param inopts_default: default input options
    :param no_pipe: True to raise exception if an input is piped without data buffer, defaults to False
    :return: list of input information
    """

    urls = [urls] if utils.is_valid_input(urls) else urls

    if len(urls) == 0:
        raise FFmpegioError("At least one URL must be given.")

    input_info_list = [None] * len(urls)
    for i, url in enumerate(urls):  # add inputs
        # get the option dict
        if utils.is_non_str_sequence(url, (str, FilterGraphObject, Buffer)):
            if len(url) != 2:
                raise ValueError(
                    "url-options pair input must be a tuple of the length 2."
                )
            url, opts = url
            opts = inopts_default if opts is None else {**inopts_default, **opts}
        else:
            # only URL given
            opts = inopts_default

        # check url (must be url and not fileobj)
        is_fg = isinstance(url, FilterGraphObject)
        if is_fg or ("lavfi" == opts.get("f", None) and isinstance(url, str)):
            if is_fg:
                if "f" not in opts:
                    opts["f"] = "lavfi"
                elif opts["f"] != "lavfi":
                    raise ValueError(
                        "input filtergraph must use the `'lavfi'` input format."
                    )

            input_info = {"src_type": "filtergraph"}

        elif utils.is_fileobj(url, readable=True):
            # if not url.seekable():
            #     raise FFmpegioNoPipeAllowed("Fileobj input must be seekable.")
            input_info = {"src_type": "fileobj", "fileobj": url}
            url = None
        elif utils.is_pipe(url):
            if no_pipe:
                raise FFmpegioNoPipeAllowed("No input pipe allowed.")
            input_info = {"src_type": "buffer"}
            url = None
        elif utils.is_url(url):
            input_info = {"src_type": "url"}
        elif isinstance(url, FFConcat):
            # TODO - generalize this to handle an arbitrary Muxer class
            opts["f"] = "concat"
            url0 = url.url
            if url0 in ("-", "unset"):
                input_info = {
                    "src_type": "buffer",
                    "buffer": url.compose().getvalue().encode(),
                }
                url = None
            else:
                input_info = {"src_type": "url"}
                url = url0
        else:
            try:
                buffer = memoryview(url)
            except TypeError as e:
                raise TypeError("Given input URL argument is not supported.") from e
            else:
                input_info = {"src_type": "buffer", "buffer": buffer}
                url = None

        url_opts, input_info_list[i] = (url, opts), input_info

        # leave the URL None if data needs to be piped in
        add_url(args, "input", *url_opts)

    return input_info_list


def process_raw_outputs(
    args: FFmpegArgs,
    input_info: list[RawInputInfoDict | EncodedInputInfoDict],
    streams: Sequence[tuple[Literal["a", "v"] | None, FFmpegOptionDict]],
    options: FFmpegOptionDict,
    squeeze: bool,
    extra_outputs: list[FFmpegOutputUrlComposite | FFmpegOutputOptionTuple]
    | None = None,
) -> list[OutputInfoDict]:
    """analyze and process piped raw outputs

    :param args: FFmpeg argument dict, A new item in`args['outputs']` is
                 appended for each piped output. Output URLs are left `None`.
    :param input_info: list of input information (same length as `args['inputs'])
    :param streams: output stream mappings:

          - `None` to include all input streams OR all filtergraph outputs
          - a sequence of either a map option or an output ffmpeg option
            dict with `'map'` item

    :param options: default output options
    :param squeeze: True to remove shape dimensions with length 1
    :param extra_outputs: additional outputs to urls
    :return output_info: list of output information

    """

    if isinstance(streams, (str, dict)):
        streams = [streams]

    # if no stream definition given, auto-map all input/filtergraph streams
    auto_map = len(streams) == 0
    if auto_map and "map" in options:
        raise FFmpegioError(
            "Default map option cannot be specified when output streams are auto-mapped."
        )

    # map input/filtergraph output links to output streams
    extra_outputs, stream_opts, stream_info, fg_info = map_outputs(
        args,
        input_info,
        extra_outputs
        and [o if utils.is_valid_output_pair(o) else (o, {}) for o in extra_outputs],
        [(st, {**options, **opts}) for st, opts in streams],
    )

    if auto_map:
        # add default options to auto-mapped streams
        stream_opts = [{**options, **opts} for opts in stream_opts]

    # finalize the output configuration

    @cache
    def get_callables(media_type):
        return get_raw_output_plugin_callables(media_type)

    for opts, info in zip(stream_opts, stream_info):
        media_type = info.get("media_type", None)

        # if media_type is unknown (must be a linklabel not yet analyzed)
        if media_type is None:
            pad_info = fg_info[info["linklabel"]]
            info["media_type"] = media_type = pad_info["media_type"]

        # add outputs to FFmpeg arguments

        # append raw_info key to the output info dict
        gather_media_read_opts = (
            gather_audio_read_opts if media_type == "audio" else gather_video_read_opts
        )

        raw_info, more_opts = gather_media_read_opts(
            opts, False, args, input_info, fg_info
        )

        if more_opts is None:
            raise FFmpegioError(
                f'failed to retrieve raw data information for the stream "{info["user_map"]}"'
            )

        info["dst_type"] = "buffer"
        info["raw_info"] = raw_info
        info["item_size"] = utils.get_samplesize(*raw_info[1::-1])

        info["squeeze"] = squeeze
        info.update(get_callables(info["media_type"]))

        # finalize each output streams and identify the output formats
        add_url(args, "output", None, {**opts, **more_opts})

    # if additional (encoded) outputs are specified, append them to ffmpeg args
    # and output info

    if extra_outputs is not None:
        try:
            stream_info.extend(
                process_url_outputs(
                    args,
                    input_info,
                    extra_outputs,
                    {},
                    skip_automapping=True,
                    no_pipe=True,
                )
            )
        except FFmpegioNoPipeAllowed:
            raise FFmpegioError("extra_outputs cannot be piped out.")

    return stream_info


def process_raw_inputs(
    args: FFmpegArgs,
    stream_options: Sequence[FFmpegOptionDict],
    default_options: FFmpegOptionDict,
    data: Sequence[RawDataBlob | None] | None = None,
    dtypes: list[DTypeString | None] | None = None,
    shapes: list[ShapeTuple | None] | None = None,
) -> list[RawInputInfoDict]:
    """configure input raw media streams

    :param args: FFmpeg argument dict (to be modified)
    :param stream_options: per-stream dict of FFmpeg input options
    :param default_options: dict of FFmpeg input options applied to all streams
    :param data: per-stream data blob to be written when ffmpeg starts, defaults
                 to data
    :param dtypes: per-stream data types (numpy dtype string), defaults to
                   auto-detect
    :param shapes: per-stream data shapes, defaults to auto-detect
    :return: a list of dict containing the provided info
    """

    @cache
    def get_callables(media_type: MediaType) -> RawInputCallablesDict:
        hook = plugins.pm.hook
        return (
            {
                "data2bytes": cast(ToBytesCallable, hook.audio_bytes),
                "data_is_empty": cast(IsEmptyCallable, hook.is_empty),
                "data_count": cast(CountDataCallable, hook.audio_samples),
            }
            if media_type == "audio"
            else {
                "data2bytes": cast(ToBytesCallable, hook.video_bytes),
                "data_is_empty": cast(IsEmptyCallable, hook.is_empty),
                "data_count": cast(CountDataCallable, hook.video_frames),
            }
        )

    nstreams = len(stream_options)
    none_list = [None] * nstreams
    input_info: list[RawInputInfoDict] = []

    for opts, blob, dtype, shape in zip(
        stream_options,
        none_list if data is None else data,
        none_list if dtypes is None else dtypes,
        none_list if shapes is None else shapes,
    ):
        # combine the default & per-stream options
        opts = {**default_options, **opts}
        mtype = "v" if "r" in opts else "a"
        more_opts = None
        shape_dtype = None
        if mtype == "a":  # audio
            if "r" in opts or "ar" not in opts:
                raise ValueError(
                    "audio stream option dict must contain 'ar' option and must not contain 'r' option."
                )
            media_type = "audio"
            opts["ar"] = rate = round(opts["ar"])  # force int sampling rate
            if blob is not None:
                more_opts, shape_dtype = utils.array_to_audio_options(blob)

            elif dtypes and shapes and shape is not None and dtype is not None:
                shape_dtype = (shape, dtype)
                sample_fmt, ac = utils.guess_audio_format(shape, dtype)
                acodec, f = utils.get_audio_codec(sample_fmt)
                more_opts = {"sample_fmt": sample_fmt, "ac": ac, "c:a": acodec, "f": f}

        else:  # video
            if "ar" in opts:
                raise ValueError(
                    "video stream option dict must not contain 'ar' option."
                )
            media_type = "video"
            rate = opts["r"]
            if blob is not None:
                more_opts, shape_dtype = utils.array_to_video_options(blob)
            elif dtype and shape:
                shape_dtype = (shape, dtype)
                pix_fmt, s = utils.guess_video_format(*raw_info)
                more_opts = {
                    "f": "rawvideo",
                    "c:v": "rawvideo",
                    "pix_fmt": pix_fmt,
                    "s": s,
                }

        if shape_dtype is None:
            raise FFmpegioInsufficientInputData(
                "Both input_dtypes and input_shapes must be defined for all raw input streams."
            )

        raw_info = (*shape_dtype, rate)

        if more_opts is not None:
            opts.update(more_opts)

        info = {
            "src_type": "buffer",
            "media_type": media_type,
            "raw_info": (*raw_info, rate),
            "item_size": utils.get_samplesize(*raw_info[:-1]),
            **get_callables(media_type),
        }

        if data is not None:
            info["buffer"] = info["data2bytes"](obj=blob)

        add_url(args, "input", None, opts)
        input_info.append(info)

    return input_info


def process_url_outputs(
    args: FFmpegArgs,
    input_info: list[RawInputInfoDict | EncodedInputInfoDict],
    urls: FFmpegOutputUrlComposite
    | FFmpegOutputOptionTuple
    | list[FFmpegOutputUrlComposite | FFmpegOutputOptionTuple],
    options: FFmpegOptionDict,
    skip_automapping: bool = False,
    no_pipe: bool = False,
) -> list[EncodedOutputInfoDict]:
    """analyze and process url outputs

    :param args: FFmpeg argument dict, A new item in`args['outputs']` is
                 appended for each piped output. Output URLs are left `None`.
    :param input_info: list of input information (same length as `args['inputs'])
    :param urls: output file names and optionally with file-specific options
    :param options: default output options. If `"map"` option is given, it is appended
                    to the per-file `"map"` option in `streams` argument
    :param skip_automapping: True to skip automapping, uses the default mapping,
                             defaults to False
    :param no_pipe: True to raise exception if output is piped without data buffer,
                    defaults to False
    :return output_info: list of output information
    """

    # if a single output given, convert to a list
    urls = [urls] if utils.is_valid_output(urls) else urls

    if len(urls) == 0:
        raise FFmpegioError("At least one URL must be given.")

    # create outputs list of tuples

    outputs = []
    for i, url in enumerate(urls):  # add outputs
        # get the option dict
        if utils.is_valid_output_pair(url):
            url, opts = url
            opts = options if opts is None else {**options, **opts}
        elif utils.is_valid_output_url(url):
            opts = options
        else:
            raise ValueError(f"Invalid URL (or a tuple of URL and option) given: {url}")

        outputs.append((url, opts))

    # map input/filtergraph output links to output streams
    if not skip_automapping:
        # some output file is missing `map` option
        # add all input streams or all complex filter outputs
        outputs = map_outputs(args, input_info, outputs, None)[0]

    output_info_list = []
    for url, opts in outputs:  # add outputs
        # check url (must be url and not fileobj)
        dst_type = utils.get_output_type(url)
        output_info = {"dst_type": dst_type}
        if dst_type == "fileobj":
            output_info["fileobj"] = url
            url = None
        elif dst_type == "buffer":
            if no_pipe:
                raise FFmpegioNoPipeAllowed("No output pipe allowed.")
            # convert to buffer
            url = None
        elif dst_type is None:
            raise TypeError(f"Unknown output {url}.")

        output_info_list.append(output_info)

        # add url (combine per-url and default options)
        add_url(args, "output", url, opts)

    return output_info_list


def assign_input_url(args: FFmpegArgs, ifile: int, url: str):
    """assign a new url to an FFmpeg input

    :param args: FFmpeg arguments (args['inputs'][ifile] to be modified)
    :param ifile: file index
    :param url: new url
    """
    args["inputs"][ifile] = (url, args["inputs"][ifile][1])


def assign_output_url(args: FFmpegArgs, ofile: int, url: str):
    """assign a new url to an FFmpeg output

    :param args: FFmpeg arguments (args['outputs'][ofile] to be modified)
    :param ofile: file index
    :param url: new url
    """
    args["outputs"][ofile] = (url, args["outputs"][ofile][1])


########################################


def assign_output_pipes(
    args: FFmpegArgs,
    output_info: list[OutputInfoDict],
    use_std_pipes: bool = False,
) -> tuple[dict[int, OutputPipeInfoDict], dict]:
    """initialize pipes for write operations with FFmpeg

    :param args: FFmpeg option arguments (modified)
    :param output_info: FFmpeg output information, its length matches that of `args['outputs']` (modified)
    :param use_std_pipes: True to assign the first piped output to stdout
    :param sp_kwargs: the subprocess.Popen keyword arguments for stdout pipe
    :returns pipe_info: output named pipes and their writer threads keyed by output_info index
    :returns sp_kwargs: subprocess keywords with `stdout` if `use_std_pipes=True`
                        and there is at least one piped output
    """

    pipe_info: dict[int, OutputPipeInfoDict] = {}
    sp_kwargs = {}

    if output_info is None:
        return sp_kwargs, sp_kwargs

    # configure output pipes
    use_stdout = False
    has_pipeout = False

    for i, (info, arg) in enumerate(zip(output_info, args["outputs"])):
        if arg[0]:
            # url already configured
            continue

        has_pipeout = True
        if use_std_pipes and not use_stdout:
            use_stdout = True
            pipe_path = "pipe:1"

            dst_type = info["dst_type"]
            if dst_type == "fileobj":
                assert "fileobj" in info
                sp_kwargs["stdout"] = info["fileobj"]
            elif dst_type == "buffer":
                sp_kwargs["stdout"] = fp.PIPE
                pipe_info[i] = {"pipe": "stdout"}
        else:
            # if fileobj or buffer output, use pipe
            pipe = NPopen("r", bufsize=0)
            pipe_path = pipe.path
            pipe_info[i] = {"pipe": pipe}
        assign_output_url(args, i, pipe_path)

    if has_pipeout:
        # if any output is piped, must run in the overwrite mode
        args["global_options"].pop("n", None)
        args["global_options"]["y"] = None

    return pipe_info, sp_kwargs


def assign_input_pipes(
    args: FFmpegArgs,
    input_info: list[InputInfoDict],
    use_std_pipes: bool = False,
    set_sp_kwargs_input: bool = False,
) -> tuple[dict[int, InputPipeInfoDict], dict]:
    """initialize named pipes for write operations with FFmpeg

    :param args: FFmpeg option arguments (modified)
    :param input_info: FFmpeg input information, its length matches that of `args['inputs']` (modified)
    :param use_std_pipes: True to assign the first piped output to stdout
    :param set_sp_kwargs_input: True to assign 'input' instead of 'stdin' for sp_kwargs
    :returns pipe_info: input pipe information keyed by the indices of the
                        `input_info` entries with named pipe
    :returns sp_kwargs: Specify the subprocess.Popen keyword arguments for stdin related arguments

    """

    pipe_info = {}
    sp_kwargs = {}

    if input_info is None:
        return pipe_info, sp_kwargs

    # configure input pipes
    use_stdin = False

    # configure input pipes (if needed)
    for i, (info, arg) in enumerate(zip(input_info, args["inputs"])):
        if arg[0]:
            # url already configured
            continue

        if use_std_pipes and not use_stdin:
            use_stdin = True
            pipe_path = "pipe:0"

            src_type = info["src_type"]
            if src_type == "fileobj":
                assert "fileobj" in info
                sp_kwargs["stdin"] = info["fileobj"]
            elif src_type == "buffer":
                if set_sp_kwargs_input and "buffer" in info:
                    # given data to send to subprocess
                    sp_kwargs["input"] = info["buffer"]
                else:
                    sp_kwargs["stdin"] = fp.PIPE
                pipe_info[i] = {"pipe": "stdin"}
        else:
            pipe = NPopen("w", bufsize=0)
            pipe_path = pipe.path
            pipe_info[i] = {"pipe": pipe}
        assign_input_url(args, i, pipe_path)

    return pipe_info, sp_kwargs


def init_named_pipes(
    inpipe_info: dict[int, InputPipeInfoDict],
    outpipe_info: dict[int, OutputPipeInfoDict],
    input_info: list[InputInfoDict],
    output_info: list[OutputInfoDict],
    ref_stream: int | None = None,
    ref_blocksize: int | None = None,
    enc_blocksize: int | None = None,
    queue_size: int | None = None,
    timeout: float | None = None,
    stack: ExitStack | None = None,
) -> ExitStack:
    """initialize named pipes for read & write operations with FFmpeg

    :param args: FFmpeg option arguments (modified)
    :param input_info: FFmpeg input information, its length matches that of `args['inputs']`
    :param output_info: FFmpeg output information, its length matches that of `args['outputs']` (modified)
    :param ref_stream: index of reference raw media output stream, defaults to 0
                       if raw media stream is present or -1 if only encoded
    :param ref_blocksize: block size of the reference stream, defaults to 1 if video
                          and 1024 for audio
    :param encoded_blocksize: encoded data output block size in bytes, defaults to None (2**20 bytes)
    :param queuesize: the depth of named pipe queues, defaults to 16. For
                      unlimited queue size, specify zero (0).
    :param timeout: Default queue read timeout in seconds, defaults to `None` to
                    wait indefinitely. Note this timeout does not apply to
                    stdout pipe operation.
    :param stack: ExitStack context manager object to handle __exit__() of NOpen and Thread objects
    :returns: a list of indices of the FFmpeg outputs that are raw data streams

    In addition to the retured list, this function modifies the dicts in its arguements.

    - The named pipe paths are assigned to the URLs of FFmpeg outputs (`args['outputs'][][0]`)
    - The reader threads for FFmpeg outputs that are written to buffers (i.e.,
      `output_info[]['dst_type']=='buffer'`) are saved as `output_info[]['reader']`
      so the reader object can be used to retrieve the data.


    if any output is a piped, overwrite flag (-y) is automatically inserted
    """

    if stack is None:
        stack = ExitStack()

    wr_kws = {"queuesize": queue_size, "timeout": timeout}

    # configure output pipes
    if ref_stream is None and len(output_info):
        ref_stream = 0 if "raw_info" in output_info[0] else -1

    ref_rate = 1
    if ref_stream is not None and ref_stream >= 0:
        ref_rate = output_info[ref_stream]["raw_info"][-1]

    for i, pinfo in outpipe_info.items():
        info = output_info[i]

        pipe = pinfo["pipe"]

        if pipe == "stdout":
            continue

        stack.enter_context(pipe)

        dst_type = info["dst_type"]
        if dst_type == "fileobj":
            assert "fileobj" in info
            reader = CopyFileObjThread(pipe, info["fileobj"])
        else:
            assert dst_type == "buffer"
            kws = {**wr_kws}
            if "raw_info" in info:
                kws["itemsize"] = info["item_size"]
                if ref_rate is None:
                    ref_stream = i
                    ref_rate = info["raw_info"][-1]
                    kws["nmin"] = ref_blocksize
                elif i == ref_stream:
                    kws["nmin"] = ref_blocksize
                else:
                    rate = info["raw_info"][-1]
                    kws["nmin"] = round(rate / ref_rate) or 1
                    kws["queuesize"] = 0
                    # secondary stream queue size implicitly controlled by ref_stream
            else:
                # encoded output in bytes
                kws["itemsize"] = 1
                kws["nmin"] = enc_blocksize or 2**16
            reader = ReaderThread(pipe, **kws)

        pinfo["reader"] = reader
        stack.enter_context(reader)  # starts thread & wait for pipe connection

    # configure input pipes
    for i, pinfo in inpipe_info.items():
        info = input_info[i]

        pipe = pinfo["pipe"]
        if pipe == "stdin":
            continue

        stack.enter_context(pipe)

        src_type = info["src_type"]
        if src_type == "fileobj":
            assert "fileobj" in info
            writer = CopyFileObjThread(info["fileobj"], pipe, auto_close=True)
            # starts thread & wait for pipe connection
        else:
            assert src_type == "buffer"
            writer = WriterThread(pipe, **wr_kws)
            # starts thread & wait for pipe connection
            if "buffer" in info:
                # data buffer given, feed the data and terminate
                writer.write(info["buffer"])
                writer.write(None)  # close the writer immediately
            else:
                # if no data given, provide the access to the writer
                pinfo["writer"] = writer
        stack.enter_context(writer)

    return stack


class StdWriter:
    def __init__(self, proc: fp.Popen) -> None:
        self._proc: fp.Popen = proc

    def write(self, data: bytes | None):
        if data is None:
            self.join()
        elif self._proc.stdin:
            self._proc.stdin.write(data)
        else:
            raise FFmpegioError("FFmpeg process does not have an stdin pipe.")

    def join(self):
        # no thread, just close the stdin
        self._proc.stdin.flush()
        self._proc.stdin.close()

    def closed(self) -> bool:
        return self._proc.stdin is not None and self._proc.stdin.closed


class StdReader:
    def __init__(self, proc: fp.Popen, itemsize: int) -> None:
        self._proc: fp.Popen = proc
        self._itemsize: int = itemsize

    def read(self, n: int = -1) -> bytes:
        return (
            self._proc.stdout.read(n if n <= 0 else n * self._itemsize)
            if self._proc.stdout
            else b""
        )

    def full(self) -> bool:
        return False

    def clear(self):
        pass

    def cool_down(self):
        if self._proc.stdout:
            self._proc.stdout.close()

    def join(self):
        pass


def init_std_pipes(
    input_pipes: dict[int, InputPipeInfoDict],
    output_pipes: dict[int, OutputPipeInfoDict],
    output_info: list[OutputInfoDict],
    proc: fp.Popen,
):
    """initialize std pipe reader or writer

    :param input_pipes: _description_
    :param output_pipes: _description_
    :param output_info: FFmpeg output information, its length matches that of `args['outputs']`
    :param proc: _description_
    """
    stdin = next((st for st, p in input_pipes.items() if p["pipe"] == "stdin"), None)
    if stdin is not None:
        input_pipes[stdin]["writer"] = StdWriter(proc)

    stdout = next((st for st, p in output_pipes.items() if p["pipe"] == "stdout"), None)
    if stdout is not None:
        output_pipes[stdout]["reader"] = StdReader(
            proc, output_info[stdout]["item_size"]
        )
