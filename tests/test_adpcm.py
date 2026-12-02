# SPDX-License-Identifier: AGPL-3.0-or-later
import struct
from pathlib import Path

from openwebrx_client.adpcm import ImaAdpcmDecoder
from openwebrx_client.events import IQBlock
from openwebrx_client.protocol import Protocol

FIXTURES = Path(__file__).parent / "fixtures"


def _frames():
    return _length_prefixed("audio_adpcm_frames.bin")


def _length_prefixed(name):
    data = (FIXTURES / name).read_bytes()
    out = []
    offset = 0
    while offset < len(data):
        length = struct.unpack_from(">I", data, offset)[0]
        offset += 4
        out.append(data[offset : offset + length])
        offset += length
    return out


def _pcm_bytes(samples):
    return struct.pack("<{}h".format(len(samples)), *samples)


def test_adpcm_matches_browser_reference_per_message():
    decoder = ImaAdpcmDecoder()
    output = []
    for frame in _frames():
        output.extend(decoder.decode_with_sync(frame))
    expected = (FIXTURES / "audio_adpcm_expected.pcm").read_bytes()
    assert _pcm_bytes(output) == expected


def test_adpcm_matches_browser_reference_as_one_blob():
    decoder = ImaAdpcmDecoder()
    output = decoder.decode_with_sync(b"".join(_frames()))
    expected = (FIXTURES / "audio_adpcm_expected.pcm").read_bytes()
    assert _pcm_bytes(output) == expected


def test_adpcm_reset_starts_the_same_stream_again():
    decoder = ImaAdpcmDecoder()
    first = decoder.decode_with_sync(b"".join(_frames()))
    decoder.reset()
    second = decoder.decode_with_sync(b"".join(_frames()))
    assert list(first) == list(second)


def test_stereo_adpcm_matches_browser_reference():
    payload = (FIXTURES / "stereo_adpcm_frame.bin").read_bytes()
    expected = (FIXTURES / "stereo_adpcm_expected.pcm").read_bytes()
    protocol = Protocol()
    block = protocol.handle_binary(b"\x06" + payload)[0]
    assert block.channels == 2
    assert block.sample_rate == 48000
    assert block.pcm == expected


def test_iq_adpcm_matches_browser_reference_per_message():
    expected = (FIXTURES / "iq_adpcm_expected.pcm").read_bytes()
    protocol = Protocol(hd_output_rate=48000)
    protocol.set_modulation("iq")
    pcm = b""
    for frame in _length_prefixed("iq_adpcm_frames.bin"):
        events = protocol.handle_binary(b"\x06" + frame)
        assert len(events) == 1
        block = events[0]
        assert isinstance(block, IQBlock)
        assert block.sample_rate == 48000
        assert block.channels == 2
        assert block.samples == len(block.pcm) // 4
        assert block.samples == len(block.values)
        pcm += block.pcm
    assert pcm == expected
    assert len(pcm) == 35600


def test_fft_adpcm_matches_browser_reference():
    payload = (FIXTURES / "fft_adpcm_frame.bin").read_bytes()
    expected = (FIXTURES / "fft_adpcm_expected.bin").read_bytes()
    protocol = Protocol()
    protocol.config = {
        "fft_size": 16384,
        "center_freq": 145000000,
        "samp_rate": 2000000,
    }
    protocol.fft_compression = "adpcm"
    rows = protocol.handle_binary(b"\x01" + payload)
    assert len(rows) == 1
    row = rows[0]
    assert row.fft_size == 16384
    assert struct.pack("<16384f", *row.levels) == expected


def test_fft_uncompressed_reference():
    values = (-80.0, -70.0, -60.0, -50.0)
    payload = struct.pack("<4f", *values)
    protocol = Protocol()
    protocol.config = {
        "fft_size": 4,
        "center_freq": 100000000,
        "samp_rate": 8000,
    }
    protocol.fft_compression = "none"
    row = protocol.handle_binary(b"\x01" + payload)[0]
    assert row.levels == values
    assert row.start_frequency == 99996000
    assert row.end_frequency == 100004000
    assert row.hz_per_bin == 2000.0
    assert row.bin_frequency(0) == 99997000.0


def test_stereo_pair_split_across_messages_keeps_the_channels_paired():
    payload = bytes((index * 37 + 11) % 256 for index in range(2002))
    data = b"SYNC" + struct.pack("<hhhh", 0, 0, 0, 0) + payload

    whole = ImaAdpcmDecoder()
    left, right = whole.decode_stereo_with_sync(data)

    split = ImaAdpcmDecoder()
    left_a, right_a = split.decode_stereo_with_sync(data[:101])
    left_b, right_b = split.decode_stereo_with_sync(data[101:])
    assert list(left_a) + list(left_b) == list(left)
    assert list(right_a) + list(right_b) == list(right)
