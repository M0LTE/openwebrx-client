# SPDX-License-Identifier: AGPL-3.0-or-later
from pathlib import Path

import pytest

from openwebrx_client import cli as cli_module
from openwebrx_client.protocol import Profile


class FakeClient:
    compression = "adpcm"

    def __init__(self, url, output_rate=12000):
        self.url = url
        self.profile = Profile(
            "s|p",
            "test profile",
            "s",
            "p",
            center_frequency=51000000,
            sample_rate=2000000,
        )
        self.profiles = [self.profile]
        self.modulation = "nfm"
        self.audio_compression = type(self).compression
        self.filter = (-4000, 4000)
        self.squelch = -150
        self.hd_audio_rate = 48000
        self.config = {"audio_compression": self.audio_compression}
        self.frequency = None

    def connect(self):
        return self

    def profile_for_frequency(self, frequency):
        return self.profile

    def select_profile(self, selected):
        return self.profile

    def set_modulation(self, modulation):
        self.modulation = modulation

    def set_filter(self, low_cut, high_cut):
        self.filter = (low_cut, high_cut)

    def set_squelch(self, level):
        self.squelch = -150

    def set_frequency(self, frequency):
        self.frequency = frequency

    def events(self):
        return iter(())

    def close(self):
        pass


def _run(tmp_path, monkeypatch, compression, require):
    FakeClient.compression = compression
    monkeypatch.setattr(cli_module, "Client", FakeClient)
    arguments = [
        "https://sdr.example.org/",
        "--freq",
        "50.660M",
        "--mod",
        "iq",
        "--out",
        str(tmp_path),
    ]
    if require:
        arguments.append("--require-uncompressed-iq")
    return cli_module.main(arguments)


def test_uncompressed_iq_is_refused_and_reported_when_adpcm(tmp_path, monkeypatch, capsys):
    code = _run(tmp_path, monkeypatch, "adpcm", require=True)
    lines = capsys.readouterr().out.splitlines()
    assert code == 3
    assert (
        "iq compression adpcm: quantisation noise is added to I, Q and the phase"
        in lines
    )
    assert (
        "stopped: receiver audio compression is adpcm; uncompressed IQ was required"
        in lines
    )


def test_uncompressed_iq_is_accepted_when_none(tmp_path, monkeypatch, capsys):
    code = _run(tmp_path, monkeypatch, "none", require=True)
    lines = capsys.readouterr().out.splitlines()
    assert code == 0
    assert "iq uncompressed" in lines


def test_iq_compression_is_reported_even_when_not_required(tmp_path, monkeypatch, capsys):
    code = _run(tmp_path, monkeypatch, "adpcm", require=False)
    lines = capsys.readouterr().out.splitlines()
    assert code == 0
    assert (
        "iq compression adpcm: quantisation noise is added to I, Q and the phase"
        in lines
    )


def test_uncompressed_guard_only_applies_to_iq(tmp_path, monkeypatch):
    FakeClient.compression = "adpcm"
    monkeypatch.setattr(cli_module, "Client", FakeClient)
    with pytest.raises(SystemExit):
        cli_module.main(
            [
                "https://sdr.example.org/",
                "--freq",
                "50.660M",
                "--mod",
                "nfm",
                "--require-uncompressed-iq",
                "--out",
                str(tmp_path),
            ]
        )


def test_readme_states_that_iq_is_compressed_by_default():
    readme = (Path(__file__).resolve().parents[1] / "README.md").read_text(
        encoding="utf-8"
    )
    assert "Audio and IQ are ADPCM-compressed by default" in readme
    assert "audio_compression" in readme
    assert "--require-uncompressed-iq" in readme
    assert "the phase is intact and the absolute level" not in readme
