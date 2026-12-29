import logging

logging.basicConfig(level=logging.INFO)

from pprint import pprint

import pytest

from ffmpegio.filtergraph import FiltergraphInvalidExpression
from ffmpegio.filtergraph import utils as filter_utils


def test_parse_filter():
    f = "loudnorm"
    assert filter_utils.parse_filter(f) == ("loudnorm", (), {})

    f = "loudnorm "
    assert filter_utils.parse_filter(f) == ("loudnorm", (), {})

    with pytest.raises(FiltergraphInvalidExpression):
        f = "loudnorm,"
        filter_utils.parse_filter(f)

    f = "loudnorm=print_format=summary:linear=true"
    assert filter_utils.parse_filter(f) == (
        "loudnorm",
        (),
        {"print_format": "summary", "linear": "true"},
    )

    with pytest.raises(FiltergraphInvalidExpression):
        f = "loudnorm=print_format=summary:linear=true:"
        filter_utils.parse_filter(f)

    with pytest.raises(FiltergraphInvalidExpression):
        f = "loudnorm=print_format=summary:linear=true,"
        filter_utils.parse_filter(f)

    f = "scale=iw/2:-1"
    assert filter_utils.parse_filter(f) == ("scale", ("iw/2", -1), {})

    f = r"select='eq(pict_type,I)'"
    assert filter_utils.parse_filter(f) == ("select", ("eq(pict_type,I)",), {})

    f = r"drawtext=fontfile=/usr/share/fonts/truetype/DroidSans.ttf: timecode=09\:57\:00\:00: r=25: x=(w-tw)/2: y=h-(2*lh): fontcolor=white: box=1: boxcolor=0x00000000@1"
    assert filter_utils.parse_filter(f) == (
        "drawtext",
        (),
        {
            "fontfile": "/usr/share/fonts/truetype/DroidSans.ttf",
            "timecode": "09:57:00:00",
            "r": 25,
            "x": "(w-tw)/2",
            "y": "h-(2*lh)",
            "fontcolor": "white",
            "box": 1,
            "boxcolor": "0x00000000@1",
        },
    )


def test_compose_filter():
    print(filter_utils.compose_filter("loudnorm"))

    print(filter_utils.compose_filter("loudnorm", print_format="summary", linear=True))

    print(filter_utils.compose_filter("scale", "iw/2", -1))

    print(filter_utils.compose_filter("select", "eq(pict_type,I)"))


    print(
        filter_utils.compose_filter(
            "drawtext",
            fontfile="/usr/share/fonts/truetype/DroidSans.ttf",
            timecode="09:57:00:00",
            r=25,
            x="(w-tw)/2",
            y="h-(2*lh)",
            fontcolor="white",
            box=1,
            boxcolor="0x00000000@1",
        )
    )


def test_compose_graph():
    pprint(filter_utils.compose_graph([[("yadif", 0, 0, 0), ("scale", "iw/2", -1)]]))


    pprint(
        filter_utils.compose_graph(
            [
                [("negate",)],  # chain #0
                [("hflip",)],  # chain #1
                [("edgedetect",)],  # chain #2
                [("hstack", {"inputs": 2})],  # chain #3
                [("hstack", {"inputs": 2})],  # chain #4
                [("vstack", {"inputs": 2})],  # chain #5
            ],
            {
                "1:v": [(0, 0, 0), None],  # feeds to negate
                "2:v": [(1, 0, 0), None],  # feeds to hflip
                "3:v": [(2, 0, 0), None],  # feeds to edgedetect
                "0:v": [(3, 0, 0), None],  # feeds to the 1st input of 1st hstack
                "out": [None, (5, 0, 0)],  # feeds from vstack output
                0: [(3, 0, 1), (0, 0, 0)],  # 1st hstack gets its 2nd input from negate
                1: [(4, 0, 0), (1, 0, 0)],  # 2nd hstack gets its 1st input from hflip
                2: [(4, 0, 1), (2, 0, 0)],  # 2nd hstack its 2nd input <- edgedetect
                3: [(5, 0, 0), (3, 0, 0)],  # vstack gets its 1st input from 1st hstack
                4: [(5, 0, 1), (4, 0, 0)],  # vstack gets its 2nd input from 2nd hstack
            },
        )
    )


    pprint(
        filter_utils.compose_graph(
            [
                [("pad", "iw*2", "ih*2")],
                [("negate",)],
                [("hflip",)],
                [("edgedetect",)],
                [("overlay", "w")],
                [("overlay", "0", "h")],
                [("overlay", "w", "h")],
            ],
            {
                "0:v": [(0, 0, 0), None],
                "1:v": [(1, 0, 0), None],
                "2:v": [(2, 0, 0), None],
                "3:v": [(3, 0, 0), None],
                "out": [None, (6, 0, 0)],
                0: [(4, 0, 0), (0, 0, 0)],
                1: [(4, 0, 1), (1, 0, 0)],
                2: [(5, 0, 0), (4, 0, 0)],
                3: [(5, 0, 1), (2, 0, 0)],
                4: [(6, 0, 0), (5, 0, 0)],
                5: [(6, 0, 1), (3, 0, 0)],
            },
        )
    )


    pprint(
        filter_utils.compose_graph(
            [
                [("hflip",), ("setpts", "PTS-STARTPTS")],
                [("setpts", "PTS-STARTPTS")],
                [("overlay",)],
            ],
            {
                "0:v": [(0, 0, 0), None],
                "1:v": [(1, 0, 0), None],
                0: [(2, 0, 0), (0, 1, 0)],
                1: [(2, 0, 1), (1, 0, 0)],
            },
        )
    )
