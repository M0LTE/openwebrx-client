# SPDX-License-Identifier: AGPL-3.0-or-later
import argparse
import csv
import struct
import wave
from datetime import datetime, timedelta, timezone

import pytest

from openwebrx_client.cli import parse_filter, parse_frequency, parse_squelch
from openwebrx_client.client import status_url, websocket_url
from openwebrx_client.events import AudioBlock, IQBlock, SMeterReading, WaterfallRow
from openwebrx_client.recording import Recorder

UTC = timezone.utc


def _block(timestamp, samples=4800, rate=8000, value=100):
    pcm = struct.pack("<{}h".format(samples), *([value] * samples))
    return AudioBlock(
        pcm=pcm,
        sample_rate=rate,
        channels=1,
        timestamp=timestamp,
        received_at=timestamp,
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
        received_at=start,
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
