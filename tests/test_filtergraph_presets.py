import pytest

from ffmpegio.filtergraph import presets


@pytest.mark.parametrize(
    "kwargs",
    [
        {"crop": None, "flip": None, "transpose": None},
        {"scale": 1.2, "crop": 100, "flip": "both", "transpose": 90},
    ],
)
def test_video_basic_filter(kwargs):
    print(presets.filter_video_basic(**kwargs))


@pytest.mark.parametrize(
    "kwargs",
    [
        {"fill_color": "red"},
        {"fill_color": "red", "input_label": "in", "output_label": "[out]"},
    ],
)
def test_remove_alpha(kwargs):
    print(presets.remove_alpha(**kwargs))
