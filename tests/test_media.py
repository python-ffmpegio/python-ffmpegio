from os import path
from pprint import pprint
from tempfile import TemporaryDirectory

import pytest

import ffmpegio as ff

url = "tests/assets/testmulti-1m.mp4"
url1 = "tests/assets/testvideo-1m.mp4"
url2 = "tests/assets/testaudio-1m.mp3"


@pytest.mark.parametrize(
    "urls,streams, kwargs,nout",
    [
        (url, (), {"t": 1, "show_log": True}, 4),
        (url, ("v", "v", "a", "a"), {"t": 1, "show_log": True}, 4),
        ((url1, url2), (), {"t": 1, "show_log": True}, 2),
        (
            url1,
            (),
            {"t": 1, "filter_complex": "[0:0]split[out1][out2]", "show_log": True},
            2,
        ),
    ],
)
def test_media_read(urls, streams, kwargs, nout):
    rates, data = ff.media.read(urls, *streams, **kwargs, timeout=1.0)
    assert len(rates) == nout
    print(rates)
    print([(k, x["shape"], x["dtype"]) for k, x in data.items()])


@pytest.mark.parametrize(
    "streams, options, out_keys",
    [
        ((), {}, ["0:v:0", "0:v:1", "0:a:0", "0:a:1"]),
        (("0:v:1", "0:a:1"), {}, ["0:v:1", "0:a:1"]),
        ((), {"map": ["0:v:1", "0:a:1"]}, ["0:v:1", "0:a:1"]),
        (({"map": "0:v:1"}, {"map": "0:a:1"}), {}, ["0:v:1", "0:a:1"]),
        (("v",), {}, ["0:v:0"]),
        (("v", "v"), {}, ["0:v:0", "0:v:1"]),
        (("v", "v"), {"map": "0:v:0"}, ["0:v:0", "0:v:0(1)"]),
    ],
)
def test_media_read_out_keys(streams, options, out_keys):

    r, _d = ff.media.read(url, *streams, **options, vframes=1)
    assert set(r.keys()) == set(out_keys)


def test_media_read_filter_complex():
    urls = (url2, url)  # aud + mul
    kwargs = {
        "t": 1,
        "show_log": True,
        "filter_complex": "[0:a]aformat=f=dbl:r=8000:cl=mono;[1:v:1]setpts=0.5*PTS",
    }
    # kwargs = dict(map=(['[vout]','[aout]']), t=1, show_log=True, filter_complex='[0:a]aformat=f=dbl:r=8000:cl=mono[aout];[1:v:1]setpts=0.5*PTS[vout]')
    rates, data = ff.media.read(urls, **kwargs)
    print(rates)
    print([(k, x["shape"], x["dtype"]) for k, x in data.items()])


def test_media_write():
    fs, x = ff.audio.read("tests/assets/testaudio-1m.mp3")

    fps, F = ff.video.read("tests/assets/testvideo-1m.mp4", vframes=120)

    outext = ".mp4"

    print(f"video: {len(F['buffer'])} bytes | audio: {len(x['buffer'])} bytes")

    with TemporaryDirectory() as tmpdirname:
        outfile = path.join(tmpdirname, f"out{outext}")
        ff.media.write(
            outfile, "va", (fps, F), (fs, x), show_log=True, shortest=ff.FLAG
        )

        pprint(ff.probe.format_basic(outfile))
        pprint(ff.probe.streams_basic(outfile))


@pytest.mark.parametrize(
    "output_options, out_keys",
    [
        (None, ("out0", "out1", "out2")),
        ([{'map':'[out0]'}], ("out0", "out1", "out2")),
    ],
)
def test_media_filter(output_options,out_keys):
    fs, x = ff.audio.read("tests/assets/testaudio-1m.mp3")

    fps, F = ff.video.read("tests/assets/testvideo-1m.mp4", vframes=120)

    print(f"video: {len(F['buffer'])} bytes | audio: {len(x['buffer'])} bytes")

    outrates, _outdata = ff.media.filter(
        ["[0:v:0][1:v:0]vstack,split[out0]", "[2:a:0][3:a:0]amerge[out2]"],
        "vvaa",  # 4 inputs
        (fps, F),
        (fps, F),
        (fs, x),
        (fs, x),
        output_options=output_options,
        show_log=True,
        shortest=ff.FLAG,
    )

    assert all(k in out_keys for k in outrates)

    print(outrates)


def test_filter_empty():
    import numpy as np

    outrates, outdata = ff.media.filter(
        [
            "[0]format=pix_fmts=gray,fps=10,scale=40x40[v]",
            "[1]aresample=8000,pan=mono|c0=c0[a]",
        ],
        "va",
        (30, np.empty((0, 100, 100, 3), dtype="uint8")),
        (44100, np.empty((0, 2))),
        squeeze=False,
        show_log=True
    )

    assert outrates["v"] == 10
    assert outrates["a"] == 8000
    assert outdata["v"]["shape"] == (0, 40, 40, 1)
    assert outdata["a"]["shape"] == (0, 1)
