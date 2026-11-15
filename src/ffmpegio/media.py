from __future__ import annotations

import logging
from collections.abc import Sequence
from fractions import Fraction

from . import configure, ffmpegprocess, utils
from ._typing import (
    DTypeString,
    FFmpegOptionDict,
    FFmpegUrlString,
    InputInfoDict,
    InputPipeInfoDict,
    MediaType,
    OutputInfoDict,
    OutputPipeInfoDict,
    ProgressCallable,
    RawDataBlob,
    RawOutputInfoDict,
    ShapeTuple,
    Unpack,
)
from .configure import (
    FFmpegArgs,
    FFmpegInputOptionTuple,
    FFmpegInputUrlEx,
    FFmpegNoPipeInputOptionTuple,
    FFmpegNoPipeOutputOptionTuple,
    FFmpegOutputUrlEx,
)
from .errors import FFmpegError
from .filtergraph.abc import FilterGraphObject
from .threading import LoggerThread
from .utils import RawStreamDef

logger = logging.getLogger("ffmpegio")

__all__ = ["read", "write", "filter"]


def _runner(
    args: FFmpegArgs,
    input_info: list[InputInfoDict],
    output_info: list[OutputInfoDict],
    show_log: bool | None,
    progress: ProgressCallable | None,
    sp_kwargs: dict | None,
    overwrite: bool | None = None,
) -> tuple[
    ffmpegprocess.Popen, dict[int, InputPipeInfoDict], dict[int, OutputPipeInfoDict]
]:

    # configure named pipes
    input_pipes: dict[int, InputPipeInfoDict] = {}
    output_pipes: dict[int, OutputPipeInfoDict] = {}
    if len(input_info):
        input_pipes, sp_kwargs = configure.assign_input_pipes(args, input_info, False)
    if len(output_info):
        output_pipes, sp_kwargs = configure.assign_output_pipes(
            args, output_info, False
        )
    stack = configure.init_named_pipes(
        input_pipes, output_pipes, input_info, output_info, queue_size=0
    )

    def on_exit(rc):
        stack.close()

    # convert show_log to capture_log
    logger = LoggerThread(None, bool(show_log))

    # run the FFmpeg
    try:
        proc = ffmpegprocess.Popen(
            args,
            overwrite=overwrite,
            progress=progress,
            capture_log=True,
            sp_kwargs=sp_kwargs,
            on_exit=on_exit,
        )

    except:
        # if Popen failed to start FFmpeg process, need to call the callback
        stack.close()
        raise

    # connect stderr output of ffmpeg to the logger
    logger.stderr = proc.stderr
    logger.start()

    # wait for the FFmpeg to finish processing
    proc.wait()

    logger.join()  # will wait until stderr is closed

    # throw error if failed
    if proc.returncode:
        raise FFmpegError("\n".join(logger.logs), show_log)

    return proc, input_pipes, output_pipes


def _gather_outputs(
    output_info: list[RawOutputInfoDict],
    pipe_info: dict[int, OutputPipeInfoDict],
) -> tuple[dict[str, int | Fraction], dict[str, RawDataBlob]]:
    rates = {}
    data = {}
    for i, pinfo in pipe_info.items():
        info = output_info[i]
        if "media_type" not in info:
            continue

        spec = info["user_map"]
        b = pinfo["reader"].read()
        dtype, shape, rate = info["raw_info"]

        data[spec] = info["bytes2data"](
            b=b, dtype=dtype, shape=shape, squeeze=info["squeeze"]
        )
        rates[spec] = rate

    return rates, data


def read(
    url: (
        FFmpegInputUrlEx
        | FFmpegInputOptionTuple
        | list[FFmpegInputUrlEx | FFmpegInputOptionTuple]
    ),
    *streams: tuple[str | FFmpegOptionDict],
    extra_outputs: (
        Sequence[FFmpegOutputUrlEx | FFmpegOutputOptionTuple] | None
    ) = None,
    squeeze: bool = False,
    show_log: bool | None = None,
    progress: ProgressCallable | None = None,
    sp_kwargs: dict | None = None,
    **options: Unpack[FFmpegOptionDict],
) -> tuple[dict[str, Fraction | int], dict[str, RawDataBlob]]:
    """Read multiple raw media data from multiple media files

    .. warning::

       The input arguments have been changed on :py:mod:`ffmpegio` v0.13.0.

       - v0.12.0 and earlier : :code:`urls` were specified as variable positional
         arguments and :code:`streams` was a keyword input
       - v0.13.0 and later : the first :code:`url` argument can be a sequence to
         specify multiple urls (like :py:func:`ffmpegio.video.read()) while
         variable positional arguments :code:`streams` sets either the map specifier
         or output stream options of each raw output.

    :param url: one or more URLs of media files to read. Each url may be
                accompanied by its own input options (a tuple pair). These options
                supersede the input options given with keyword arguments with `'_in'`
                suffix.
    :param streams: an optional tuple of FFmpeg output stream map options. If additional
        per-stream output options must be set, an FFmpeg option :py:class:`dict` may be
        specified instead. Such :py:class:`dict` must have a :code:`map` key. If no
        stream is specified, all available streams will be chosen. That is, if no complex
        filtergraph is specified, all streams of the input urls; and if a complex
        filtergraph is specified, all output streams of the filtergraph.
    :param extra_outputs: list of additional encoded output sources, defaults to
        None. Each destination may be a url string or a pair of
        a url string and an option dict.
    :type extra_outputs: Sequence[FFmpegOutputUrlEx | FFmpegOutputOptionTuple] | None
    :param squeeze: False to return 4D data for video and 2D data for audio. True
        eliminates any dimensions which only has the length of one.
    :param progress: progress callback function, defaults to :code:`None`
    :type progress: ProgressCallable | None
    :param show_log: True to show FFmpeg log messages on the console,
        defaults to :code:`None`  (no show/capture)
        Ignored if stream format must be retrieved automatically.
    :param options: FFmpeg options, append '_in[input_url_id]' for input option names for specific
        input url or '_in' to be applied to all inputs. The url-specific option gets the
        preference (see :ref:`options` for custom options)
    :type options: :py:type:`FFmpegOptionDict <ffmpegio.typing.FFmpegOptionDict>`
    :return: a tuple containing two dicts, both keyed by requested stream specifiers

        - (dict[str, :py:class:`Fraction <fractions.Fraction>` | int]) a dict of frame/sampling rates
        - (dict[str, :py:type:`RawDataBlob <ffmpegio.typing.RawDataBlob>`]]) a dict of raw media data

    :rtype: tuple

    Note: Only pass in multiple urls to implement complex filtergraph. It's significantly faster to run
          :py:func:`ffmpegio.video.read()` for each url.

    Specify the streams to return by :code:`map` output option:: python

        map = ['0:v:0','1:a:3'] # pick 1st file's 1st video stream and 2nd file's 4th audio stream

    """

    if len(streams) == 0 and "map" in options:
        map_opt = options.pop("map")
        streams = (
            [{"map": map_opt}]
            if isinstance(map_opt, str)
            else [{"map": opt} for opt in map_opt]
        )

    args, input_info, output_info = configure.init_media_read(
        url,
        [
            (st, {})
            if st in ("a", "v")
            else (None, st if isinstance(st, dict) else {"map": st})
            for st in streams
        ],
        options,
        extra_outputs,
        squeeze,
    )

    # run FFmpeg
    proc, input_pipes, output_pipes = _runner(
        args, input_info, output_info, show_log, progress, sp_kwargs
    )

    # gather and return output
    return _gather_outputs(output_info, output_pipes)


def write(
    urls: (
        FFmpegOutputUrlEx
        | list[FFmpegOutputUrlEx | tuple[FFmpegOutputUrlEx, FFmpegOptionDict]]
    ),
    stream_types: Sequence[MediaType],
    *stream_args: tuple[RawStreamDef, ...],
    extra_inputs: Sequence[str | tuple[str, FFmpegOptionDict]] | None = None,
    stream_dtypes: list[DTypeString | None] | None = None,
    stream_shapes: list[ShapeTuple | None] | None = None,
    overwrite: bool | None = None,
    show_log: bool | None = None,
    progress: ProgressCallable | None = None,
    sp_kwargs: dict | None = None,
    **options: Unpack[FFmpegOptionDict],
):
    """Write multiple raw media streams to a url/file

    :param urls: output urls
    :type urls: FFmpegOutputUrlEx | list[FFmpegOutputUrlEx | tuple[FFmpegOutputUrlEx, FFmpegOptionDict]]
    :param stream_types: list/string of input stream media types, each element
        is either :code:`'a'` (audio) or :code:`'v'` (video)
    :type stream_types: Sequence[MediaType]
    :param stream_args: raw input stream data arguments, each input stream is
        either a tuple of a sample rate (audio) or frame rate
        (video) followed by a data blob, or a tuple of a data
        blob and a dict of input options. The option dict must
        include :code:`'ar'` (audio) or :code:`'r'` (video) to specify the
        rate.
    :type stream_args: tuple[RawStreamDef, ...]
    :param extra_inputs: list of additional input sources, defaults to :code:`None` .
        Each source may be url string or a pair of a url string
        and an option dict.
    :type extra_inputs: Sequence[str | tuple[str, FFmpegOptionDict]] | None
    :param stream_dtypes: list of numpy-style data type strings of input samples
        or frames of input media streams, defaults to :code:`None`
        (auto-detect).
    :type stream_dtypes: list[DTypeString | None]
    :param stream_shapes: list of shapes of input samples or frames of input
        media streams, defaults to :code:`None` (auto-detect).
    :type stream_shapes: list[ShapeTuple | None]
    :param overwrite: True to overwrite if output url exists, defaults to :code:`None`  (auto-select)
    :param show_log: True to show FFmpeg log messages on the console, defaults to :code:`None`  (no show/capture)
    :param progress: progress callback function, defaults to :code:`None`
    :type progress: ProgressCallable | None
    :param sp_kwargs: dictionary with keywords passed to :py:func:`subprocess.run()` or :py:class:`subprocess.Popen` call
        used to run the FFmpeg, defaults to :code:`None`
    :param options: FFmpeg options, append '_in' for input option names (see :ref:`options`). Input options
        will be applied to all input streams unless the option has been already defined in :code:`stream_data`
    :type options: :py:type:`FFmpegOptionDict <ffmpegio.typing.FFmpegOptionDict>`

    TIPS
    ----

    * All the input streams will be added to the output file by default, unless :code:`map` option is specified
    * If the input streams are of different durations, use :code:`shortest=ffmpegio.FLAG` option to trim all streams to the shortest.
    * Using merge_audio_streams:
      - adds a :code:`filter_complex` global option
      - merged input streams are removed from the :code:`map` option and replaced by the merged stream

    """

    input_options, input_data = utils.raw_input_options(stream_types, stream_args)

    args, input_info, output_info = configure.init_media_write(
        urls,
        input_options,
        extra_inputs,
        options,
        input_data,
        stream_dtypes,
        stream_shapes,
    )

    # run FFmpeg
    _runner(args, input_info, output_info, show_log, progress, sp_kwargs, overwrite)

    # gather output
    data = {}
    for i, info in enumerate(output_info):
        if info["dst_type"] == "buffer":
            data[i] = info["reader"].read_all()

    return data if len(data) else None


def filter(
    expr: str | FilterGraphObject | Sequence[str | FilterGraphObject],
    input_types: Sequence[Literal["a", "v"]],
    *input_args: tuple[RawStreamDef, ...],
    output_options: Sequence[FFmpegOptionDict] | None = None,
    extra_inputs: (
        list[FFmpegInputUrlNoPipe | FFmpegNoPipeInputOptionTuple] | None
    ) = None,
    extra_outputs: (
        list[FFmpegUrlString | FFmpegNoPipeOutputOptionTuple] | None
    ) = None,
    squeeze: bool = False,
    progress: ProgressCallable | None = None,
    show_log: bool | None = None,
    sp_kwargs: dict | None = None,
    **options: Unpack[FFmpegOptionDict],
) -> tuple[dict[str, Fraction | int], dict[str, RawDataBlob]]:
    """Filter multiple raw media streams

    :param expr: complex filtergraph expression or a list of expressions for
        the :code:`"filter_complex"` global option.
    :param input_types: list/string of input stream media types, each element is
        either :code:`'a'` (audio) or :code:`'v'` (video)
    :type input_types: Sequence[MediaType]
    :param input_args: raw input stream data arguments, each input stream is
        either a tuple of a sample rate (audio) or frame rate
        (video) followed by a data blob or a tuple of a data blob
        and a dict of input options. The option dict must include
        :code:`'ar'` (audio) or :code:`'r'` (video) to specify the rate.
    :param output_options: per-stream output options, keyed by the filtergraph
        output labels, defaults to :code:`None`. The outputs that are not specified
        in this dict will still be output with the default options.
    :param extra_inputs: list of additional input sources, defaults to :code:`None` .
        Each source may be url string or a pair of a url string and an option dict.
    :param extra_outputs: list of additional encoded output sources, defaults to
                          None. Each destination may be a url string or a pair of
                          a url string and an option dict.
    :param progress: progress callback function, defaults to None
    :param overwrite: True to overwrite if output url exists, defaults to None (auto-select)
    :param show_log: True to show FFmpeg log messages on the console, defaults to None (no show/capture)
    :param sp_kwargs: dictionary with keywords passed to `subprocess.run()` or `subprocess.Popen()` call
                      used to run the FFmpeg, defaults to None
    :param options: FFmpeg options, append '_in' for input option names (see 
        :doc:`options`). Input options will be applied to all input streams 
        unless the option has been already defined in `stream_data`. Note that 
        :code:`options["filter_complex"]` if present will be overwritten by the 
        :code:`expr` argument.

    TIPS
    ----

    * Unlike :py:func:`media.read()` all filtergraph outputs are always captured. The output
      options specified as keyword arguments for all outputs, and :code:`output_options`
      argument can be used to specify additional (overriding) FFmpeg output options
      for some outputs as needed.

    """

    options["filter_complex"] = expr

    input_options, input_data = utils.raw_input_options(input_types, input_args)

    # initialize FFmpeg argument dict and get input & output information
    args, input_info, output_info = configure.init_media_filter(
        input_options,
        extra_inputs,
        [] if output_options is None else [(None, opts) for opts in output_options],
        extra_outputs,
        options,
        squeeze,
        input_data,
    )

    if output_info is None:
        raise RuntimeError("Something went wrong in setting up filter operation...")

    # run FFmpeg
    proc, input_pipes, output_pipes = _runner(
        args, input_info, output_info, show_log, progress, sp_kwargs
    )

    # gather and return output
    return _gather_outputs(output_info, output_pipes)
