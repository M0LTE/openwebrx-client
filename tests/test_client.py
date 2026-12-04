# SPDX-License-Identifier: AGPL-3.0-or-later
import argparse
import csv
import json
import os
import struct
import wave
from dataclasses import replace
from datetime import datetime, timedelta, timezone

import pytest

from openwebrx_client.cli import parse_filter, parse_frequency, parse_squelch
from openwebrx_client.client import Client, status_url, websocket_url
from openwebrx_client import cli as cli_module
from openwebrx_client.events import (
    AudioBlock,
    IQBlock,
    SMeterReading,
    StreamMoved,
    WaterfallRow,
)
from openwebrx_client.protocol import Profile
from openwebrx_client.recording import Recorder

UTC = timezone.utc


def _block(timestamp, samples=4800, rate=8000, value=100):
    pcm = struct.pack("<{}h".format(samples), *([value] * samples))
    return AudioBlock(
        pcm=pcm,
        sample_rate=rate,
        channels=1,
        timestamp=timestamp,
        received_at=timestamp + timedelta(seconds=samples / rate),
    )


def _recorder(path, **kwargs):
    values = dict(
        frequency=50660000,
        modulation="nfm",
        low_cut=-4000,
        high_cut=4000,
        squelch=-150,
        split_seconds=1.0,
    )
    values.update(kwargs)
    return Recorder(path, **values)


def test_websocket_url_for_root_and_subdirectory():
    assert websocket_url("https://sdr.example.org/") == "wss://sdr.example.org/ws/"
    assert websocket_url("http://host:8073") == "ws://host:8073/ws/"
    assert websocket_url("https://host/openwebrx/") == "wss://host/openwebrx/ws/"
    assert websocket_url("wss://host/ws/") == "wss://host/ws/"


def test_status_url_for_root_and_subdirectory():
    assert status_url("https://host/") == "https://host/status.json"
    assert status_url("https://host/openwebrx/") == "https://host/openwebrx/status.json"
    assert status_url("https://host/ws/") == "https://host/status.json"


def test_frequency_parsing():
    assert parse_frequency("50.660M") == 50660000
    assert parse_frequency("144.390mhz") == 144390000
    assert parse_frequency("145.5k") == 145500
    assert parse_frequency("1000") == 1000
    with pytest.raises(argparse.ArgumentTypeError):
        parse_frequency("not a frequency")
    with pytest.raises(argparse.ArgumentTypeError):
        parse_frequency("0")


def test_filter_and_squelch_parsing():
    assert parse_filter("-4000:4000") == (-4000, 4000)
    assert parse_filter("-2.75k:150") == (-2750, 150)
    assert parse_squelch("off") == "off"
    assert parse_squelch("-90") == -90
    with pytest.raises(argparse.ArgumentTypeError):
        parse_filter("4000:-4000")


def test_recorder_splits_and_indexes(tmp_path):
    start = datetime(2026, 1, 1, 0, 0, 0, tzinfo=UTC)
    recorder = _recorder(tmp_path, split_seconds=1.0)
    assert recorder.add_audio(_block(start))[0].startswith("recording ")
    lines = recorder.add_audio(_block(start + timedelta(seconds=0.6)))
    assert any(line.startswith("closed ") for line in lines)
    assert any(line.startswith("recording ") for line in lines)
    closed = recorder.close()
    assert len(closed) == 1

    wavs = sorted(tmp_path.glob("*.wav"))
    assert len(wavs) == 2
    for path in wavs:
        with wave.open(str(path), "rb") as handle:
            assert handle.getframerate() == 8000
            assert handle.getnchannels() == 1
            assert handle.getsampwidth() == 2
            assert handle.getnframes() == 4800

    with (tmp_path / "index.csv").open(newline="") as handle:
        rows = list(csv.reader(handle))
    assert len(rows) == 3
    assert rows[0][0] == "file"
    assert rows[1][3] == "4800"
    assert rows[2][3] == "4800"
    assert rows[1][1].endswith("Z")
    assert rows[1][2] == "250"


def test_recorder_writes_iq_as_a_two_channel_wav(tmp_path):
    start = datetime(2026, 1, 1, 0, 0, 0, tzinfo=UTC)
    pcm = struct.pack("<4h", 100, -200, 300, -400)
    block = IQBlock(
        pcm=pcm,
        sample_rate=48000,
        timestamp=start,
        received_at=start + timedelta(seconds=2 / 48000),
    )
    recorder = _recorder(tmp_path, modulation="iq", label="fmflat")
    recorder.add_audio(block)
    recorder.close()

    wavs = sorted(tmp_path.glob("*.wav"))
    assert len(wavs) == 1
    assert wavs[0].name.endswith("_50.660MHz_iq_fmflat.wav")
    with wave.open(str(wavs[0]), "rb") as handle:
        assert handle.getframerate() == 48000
        assert handle.getnchannels() == 2
        assert handle.getnframes() == 2
        assert handle.readframes(2) == pcm

    with (tmp_path / "index.csv").open(newline="") as handle:
        rows = list(csv.reader(handle))
    assert rows[1][4] == "48000"
    assert rows[1][5] == "2"
    assert rows[1][7] == "iq"
    assert rows[1][3] == "2"


def test_recorder_break_stream_records_gap(tmp_path):
    start = datetime(2026, 1, 1, 0, 0, 0, tzinfo=UTC)
    recorder = _recorder(tmp_path)
    recorder.add_audio(_block(start, samples=4000))
    recorder.add_audio(_block(start + timedelta(seconds=0.5), samples=4000))
    recorder.break_stream()
    recorder.add_audio(_block(start + timedelta(seconds=5), samples=4000))
    recorder.close()

    with (tmp_path / "index.csv").open(newline="") as handle:
        rows = list(csv.reader(handle))
    assert len(rows) == 3
    assert float(rows[1][11]) == pytest.approx(0.0)
    assert float(rows[2][11]) == pytest.approx(4.0)


def test_recorder_starts_a_new_file_on_a_long_gap(tmp_path):
    start = datetime(2026, 1, 1, 0, 0, 0, tzinfo=UTC)
    recorder = _recorder(tmp_path)
    recorder.add_audio(_block(start, samples=4000))
    lines = recorder.add_audio(_block(start + timedelta(seconds=2.5), samples=4000))
    assert any(line.startswith("closed ") for line in lines)
    assert any(line.startswith("recording ") for line in lines)
    recorder.close()

    with (tmp_path / "index.csv").open(newline="") as handle:
        rows = list(csv.reader(handle))
    assert len(rows) == 3
    assert float(rows[2][11]) == pytest.approx(2.0)


def test_recorder_splits_when_the_protocol_reanchors_its_clock(tmp_path):
    # A 0.8 s stall makes the protocol re-anchor its sample clock, because
    # the next block arrives more than a second after the expected end.  The
    # file must split there, or the index puts the later audio 0.8 s early.
    from openwebrx_client.protocol import Protocol

    now = [1767225600.0]
    protocol = Protocol(clock=lambda: now[0])
    protocol.handle_text('{"type":"config","value":{"audio_compression":"none"}}')
    recorder = _recorder(tmp_path, split_seconds=600.0)
    samples = 4000
    frame = b"\x02" + b"\x00\x00" * samples
    for index in range(13):
        if index == 10:
            now[0] += 0.8
        now[0] += samples / 12000.0
        for block in protocol.handle_binary(frame):
            recorder.add_audio(block)
    recorder.close()

    with (tmp_path / "index.csv").open(newline="") as handle:
        rows = list(csv.reader(handle))
    assert len(rows) == 3
    assert int(rows[1][3]) == 40000
    assert int(rows[2][3]) == 12000
    assert float(rows[2][11]) == pytest.approx(0.8)


def test_recorder_waterfall_csv(tmp_path):
    start = datetime(2026, 1, 1, 0, 0, 0, tzinfo=UTC)
    recorder = _recorder(tmp_path, waterfall=True, waterfall_span_hz=10000)
    recorder.add_audio(_block(start))
    levels = tuple(-80.0 + index * 0.01 for index in range(2000))
    row = WaterfallRow(
        levels=levels,
        timestamp=start,
        received_at=start,
        center_frequency=50660000,
        sample_rate=200000,
    )
    recorder.add_waterfall(row)
    recorder.close()

    path = sorted(tmp_path.glob("*.waterfall.csv"))[0]
    lines = path.read_text().splitlines()
    assert lines[0] == "# tuned_freq_hz=50660000 span_hz=10000"
    assert lines[1] == "utc,start_hz,stop_hz,hz_per_bin,levels_db"
    fields = lines[2].split(",")
    assert len(fields) == 5
    assert float(fields[0][:4]) == 2026
    assert float(fields[3]) == 100.0
    assert len(fields[4].split(" ")) == 100


def test_recorder_smeter_one_row_per_second(tmp_path):
    start = datetime(2026, 1, 1, 0, 0, 0, tzinfo=UTC)
    recorder = _recorder(tmp_path)
    recorder.add_smeter(SMeterReading(value=1e-5, db=-50.0, timestamp=start))
    recorder.add_smeter(SMeterReading(value=2e-5, db=-47.0, timestamp=start + timedelta(milliseconds=500)))
    recorder.add_smeter(SMeterReading(value=3e-5, db=-45.0, timestamp=start + timedelta(seconds=1)))
    recorder.close()

    with (tmp_path / "smeter.csv").open(newline="") as handle:
        rows = list(csv.reader(handle))
    assert len(rows) == 3
    assert rows[0] == ["utc", "raw", "db"]
    assert len(rows[1]) == 3


def test_recorder_stops_when_another_listener_moves_the_receiver(tmp_path, capsys, monkeypatch):
    start = datetime(2026, 1, 1, 0, 0, 0, tzinfo=UTC)
    profile = Profile(
        "s|p",
        "test profile",
        "s",
        "p",
        center_frequency=51000000,
        sample_rate=2000000,
    )

    class FakeClient:
        def __init__(self, url, output_rate=12000):
            self.url = url
            self.profiles = [profile]
            self.profile = profile
            self.modulation = "nfm"
            self.audio_compression = "none"
            self.filter = (-4000, 4000)
            self.squelch = -150
            self.hd_audio_rate = 48000
            self.config = {
                "sdr_id": "s",
                "profile_id": "p",
                "center_freq": 51000000,
                "samp_rate": 2000000,
                "audio_compression": "none",
            }
            self.closed = False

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
            yield _block(start, samples=12000, rate=12000)
            yield StreamMoved(
                reason="centre",
                previous_sdr_id="s",
                sdr_id="s",
                previous_profile_id="p",
                profile_id="p",
                previous_center_frequency=51000000,
                center_frequency=145000000,
                timestamp=start + timedelta(seconds=1),
            )
            yield _block(start + timedelta(seconds=1), samples=12000, rate=12000)

        def close(self):
            self.closed = True

    monkeypatch.setattr(cli_module, "Client", FakeClient)
    code = cli_module.main(
        ["https://sdr.example.org/", "--freq", "50.660M", "--out", str(tmp_path)]
    )
    assert code == 0
    output = capsys.readouterr().out.splitlines()
    stopped = [line for line in output if line.startswith("stopped:")]
    assert stopped == [
        "stopped: another listener changed the centre frequency from "
        "51.000000 MHz to 145.000000 MHz; recording stopped"
    ]

    wavs = sorted(tmp_path.glob("*.wav"))
    assert len(wavs) == 1
    with wave.open(str(wavs[0]), "rb") as handle:
        assert handle.getnframes() == 12000
    with (tmp_path / "index.csv").open(newline="") as handle:
        rows = list(csv.reader(handle))
    assert len(rows) == 2
    assert rows[1][3] == "12000"


def test_client_watches_for_a_shared_tuning_change_when_the_dsp_starts():
    client = Client("https://sdr.example.org/")
    sent = []
    client._ws = object()
    client._send_json = sent.append
    client.protocol.handle_text(
        json.dumps(
            {
                "type": "config",
                "value": {
                    "sdr_id": "s",
                    "profile_id": "p",
                    "center_freq": 100000000,
                    "samp_rate": 2000000,
                },
            }
        )
    )
    client._ensure_dsp_started()
    events = client._dispatch(
        json.dumps({"type": "config", "value": {"center_freq": 145000000}})
    )
    moved = [event for event in events if isinstance(event, StreamMoved)]
    assert len(moved) == 1
    assert moved[0].reason == "centre"
    assert sent[-1] == {"type": "dspcontrol", "action": "start"}


def test_recorder_reanchors_each_file_and_measures_drift(tmp_path):
    start = datetime(2026, 1, 1, 0, 0, 0, tzinfo=UTC)

    def at(timestamp, received_at):
        return replace(
            _block(timestamp, samples=40000, rate=8000),
            received_at=received_at,
        )

    recorder = _recorder(tmp_path, split_seconds=600.0)
    recorder.add_audio(at(start, start + timedelta(seconds=5)))
    # The sample clock has fallen 1 ms behind the wall clock by this block's end.
    recorder.add_audio(at(start + timedelta(seconds=5), start + timedelta(seconds=10.001)))
    recorder.break_stream()
    # The next file starts 2.002 s behind; it is re-anchored on its own arrival.
    recorder.add_audio(at(start + timedelta(seconds=10), start + timedelta(seconds=17.002)))
    recorder.close()

    with (tmp_path / "index.csv").open(newline="") as handle:
        rows = list(csv.reader(handle))
    assert rows[0][-1] == "drift_ppm"
    assert rows[1][1] == "2026-01-01T00:00:00.000Z"
    assert rows[1][2] == "251"
    assert float(rows[1][12]) == pytest.approx(100.0)
    assert rows[2][0].startswith("20260101T000012Z_")
    assert rows[2][1] == "2026-01-01T00:00:12.002Z"
    assert rows[2][2] == "250"
    assert float(rows[2][11]) == pytest.approx(2.002)


def test_recorder_keeps_the_wav_header_current_and_removes_its_sidecar(tmp_path):
    start = datetime(2026, 1, 1, 0, 0, 0, tzinfo=UTC)
    recorder = _recorder(tmp_path, split_seconds=600.0)
    for index in range(3):
        recorder.add_audio(
            _block(start + timedelta(seconds=index), samples=12000, rate=12000)
        )
    wavs = sorted(tmp_path.glob("*.wav"))
    assert len(wavs) == 1
    assert len(list(tmp_path.glob("*.wav.json"))) == 1
    with wave.open(str(wavs[0]), "rb") as handle:
        assert handle.getnframes() == 36000

    recorder.close()
    assert not list(tmp_path.glob("*.wav.json"))
    with wave.open(str(wavs[0]), "rb") as handle:
        assert handle.getnframes() == 36000


def test_recorder_indexes_a_crashed_wav_on_the_next_start(tmp_path):
    data = struct.pack("<8000h", *([100] * 8000))
    wav_path = tmp_path / "20260101T000000Z_50.660MHz_nfm.wav"
    header = struct.pack(
        "<4sI4s4sIHHIIHH4sI",
        b"RIFF", 36, b"WAVE", b"fmt ", 16, 1, 1, 8000, 16000, 2, 16, b"data", 0,
    )
    with wav_path.open("wb") as handle:
        handle.write(header)
        handle.write(data)
    sidecar = wav_path.with_name(wav_path.name + ".json")
    sidecar.write_text(
        json.dumps(
            {
                "first_sample_utc": "2026-01-01T00:00:00.000Z",
                "frequency_hz": 50660000,
                "modulation": "nfm",
                "filter_low_hz": -4000,
                "filter_high_hz": 4000,
                "squelch_db": -150,
                "gap_before_s": 0.0,
                "rate": 8000,
                "channels": 1,
            }
        ),
        encoding="ascii",
    )

    recorder = _recorder(tmp_path)
    recorder.close()

    with wave.open(str(wav_path), "rb") as handle:
        assert handle.getnframes() == 8000
        assert handle.readframes(8000) == data
    with (tmp_path / "index.csv").open(newline="") as handle:
        rows = list(csv.reader(handle))
    assert len(rows) == 2
    assert rows[1][0] == wav_path.name
    assert rows[1][1] == "2026-01-01T00:00:00.000Z"
    assert rows[1][2] == "250"
    assert rows[1][3] == "8000"
    assert rows[1][7] == "nfm"
    assert rows[1][12] == "0.0"
    assert not sidecar.exists()


def test_recorder_leaves_a_live_recorders_sidecar_alone(tmp_path):
    data = struct.pack("<8000h", *([100] * 8000))
    wav_path = tmp_path / "20260101T000000Z_50.660MHz_nfm.wav"
    header = struct.pack(
        "<4sI4s4sIHHIIHH4sI",
        b"RIFF", 36, b"WAVE", b"fmt ", 16, 1, 1, 8000, 16000, 2, 16, b"data", 0,
    )
    with wav_path.open("wb") as handle:
        handle.write(header)
        handle.write(data)
    sidecar = wav_path.with_name(wav_path.name + ".json")
    sidecar.write_text(
        json.dumps(
            {
                "pid": os.getpid(),
                "first_sample_utc": "2026-01-01T00:00:00.000Z",
                "rate": 8000,
                "channels": 1,
            }
        ),
        encoding="ascii",
    )

    recorder = _recorder(tmp_path)
    recorder.close()

    with (tmp_path / "index.csv").open(newline="") as handle:
        rows = list(csv.reader(handle))
    assert len(rows) == 1
    assert sidecar.exists()
    with wave.open(str(wav_path), "rb") as handle:
        assert handle.getnframes() == 0
