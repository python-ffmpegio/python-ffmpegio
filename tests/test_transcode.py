import re
import tempfile
from os import path

import pytest

from ffmpegio import FFmpegError, FilterGraph, ffmpegprocess, transcode


def test_transcode():
    url = "tests/assets/testmulti-1m.mp4"
    outext = ".flac"

    progress = lambda d, done: print(d, done)

    with tempfile.TemporaryDirectory() as tmpdirname:
        # print(probe.audio_streams_basic(url))
        out_url = path.join(tmpdirname, re.sub(r"\..*?$", outext, path.basename(url)))
        # print(out_url)
        transcode(url, out_url, overwrite=True)
        # print(probe.audio_streams_basic(out_url))
        # transcode(url, out_url)
        with pytest.raises(FFmpegError):
            transcode(url, out_url, overwrite=False)
        transcode(url, out_url, overwrite=True, show_log=True, progress=progress)

        # test mimo
        url1 = "tests/assets/testvideo-1m.mp4"
        out_url1 = path.join(tmpdirname, "vid1.mp4")
        out_url2 = path.join(tmpdirname, "vid2.mp4")
        transcode(
            [url, url1],
            [(out_url1, {"map": "1:v:0"}), (out_url2, {"map": "0:v:0"})],
            vframes=10,
        )


def test_transcode_from_filter():
    with tempfile.TemporaryDirectory() as tmpdirname:
        out_url = path.join(tmpdirname, "test.png")
        transcode("color=r=1:d=1", out_url, f_in="lavfi", vframes=1, show_log=True)
        transcode(
            FilterGraph("color=r=1:d=1"),
            out_url,
            f_in="lavfi",
            vframes=1,
            show_log=True,
            overwrite=True,
        )
        transcode(
            FilterGraph("color=r=1:d=1"),
            out_url,
            f_in="lavfi",
            pix_fmt="rgba",
            vframes=1,
            show_log=True,
            overwrite=True,
        )


def test_transcode_2pass():
    url = "tests/assets/testmulti-1m.mp4"

    with tempfile.TemporaryDirectory() as tmpdirname:
        out_url = path.join(tmpdirname, path.basename(url))
        transcode(
            url,
            out_url,
            show_log=True,
            two_pass=True,
            t=1,
            **{"c:v": "libx264", "b:v": "1000k", "c:a": "aac", "b:a": "128k"},
        )

        transcode(
            url,
            out_url,
            show_log=True,
            two_pass=True,
            pass1_omits=["c:a", "b:a"],
            pass1_extras={"an": None},
            overwrite=True,
            t=1,
            **{"c:v": "libx264", "b:v": "1000k", "c:a": "aac", "b:a": "128k"},
        )


def test_transcode_vf():
    url = "tests/assets/testmulti-1m.mp4"
    with tempfile.TemporaryDirectory() as tmpdirname:
        # print(probe.audio_streams_basic(url))
        out_url = path.join(tmpdirname, path.basename(url))
        transcode(url, out_url, t="0.1", vf="scale=in_w:in_h*9/10", show_log=True)
        assert path.isfile(out_url)


@pytest.mark.parametrize("show_log", [True, False, None])
def test_transcode_log_with_python_stderr(tmp_path, capsys, show_log):
    """Python-level streams (like a notebook's stderr) receive requested logs."""
    out = str(tmp_path / "silence.wav")
    transcode(
        "anullsrc=r=8000:cl=mono",
        out,
        f_in="lavfi",
        t=0.1,
        acodec="pcm_s16le",
        show_log=show_log,
    )
    captured = capsys.readouterr()
    assert path.isfile(out)
    assert ("Output #0" in captured.err) is (show_log is True)
    assert captured.out == ""


def test_transcode_failed_log_with_python_stderr(tmp_path, capsys):
    with pytest.raises(FFmpegError):
        transcode(
            str(tmp_path / "missing.wav"),
            str(tmp_path / "out.wav"),
            show_log=True,
        )
    assert "missing.wav" in capsys.readouterr().err


def test_ffmpegprocess_run_log_capture_modes(tmp_path, capsys):
    def args():
        return {
            "inputs": [("anullsrc=r=8000:cl=mono", {"f": "lavfi"})],
            "outputs": [("-", {"f": "s16le", "t": 0.1})],
        }

    displayed = ffmpegprocess.run(args())
    assert displayed.returncode == 0
    assert displayed.stderr is None
    assert "Output #0" in capsys.readouterr().err

    captured = ffmpegprocess.run(args(), capture_log=True)
    assert "Output #0" in captured.stderr
    assert not capsys.readouterr().err

    suppressed = ffmpegprocess.run(args(), capture_log=False)
    assert suppressed.stderr is None
    assert not capsys.readouterr().err

    logfile = tmp_path / "ffmpeg.log"
    with logfile.open("wb") as f:
        redirected = ffmpegprocess.run(args(), stderr=f)
    assert "Output #0" in logfile.read_text(encoding="utf-8")
    assert redirected.stderr is None
    assert not capsys.readouterr().err
    assert len(displayed.stdout) == 1600
    assert displayed.stdout == captured.stdout == suppressed.stdout == redirected.stdout


if __name__ == "__main__":
    test_transcode_from_filter()
