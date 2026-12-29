import os

import pytest

from ffmpegio import devices
from ffmpegio.path import check_version
from ffmpegio.plugins.devices import dshow


@pytest.mark.skipif(os.name != "nt", reason="only run on windows")
def test_dshow():
    if check_version("5.0"):
        devices.scan()
        try:
            devs = devices.SOURCES["dshow"]["list"]
        except:  # noqa: E722
            print("no dshow device found")
            return
    else:
        devs = dshow._scan()
    for spec in devs.values():
        print(dshow._resolve([spec]))
        print(dshow._list_options(spec))
    if devs:
        print(dshow._resolve([dev for dev in devs.values()]))
