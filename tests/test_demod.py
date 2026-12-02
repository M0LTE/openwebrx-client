# SPDX-License-Identifier: AGPL-3.0-or-later
import math
import struct

import pytest

from openwebrx_client.demod import FmFlatDemodulator, float_to_pcm16

RATE = 48000
FULL_SCALE = RATE / 2.0


def _phasor(frequency, count, amplitude=1.0, phase=0.0):
    step = 2.0 * math.pi * frequency / RATE
    return [
        amplitude * complex(math.cos(phase + step * index), math.sin(phase + step * index))
        for index in range(count)
    ]


def test_steady_tone_gives_the_known_deviation():
    demod = FmFlatDemodulator(RATE)
    output = demod.process(_phasor(1000.0, 4800))
    assert demod.hz_per_unit == FULL_SCALE
    assert len(output) == 4799
    assert output[0] == pytest.approx(1000.0 / FULL_SCALE, abs=1e-12)
    assert max(output) - min(output) < 1e-12


def test_negative_frequency_gives_negative_output():
    demod = FmFlatDemodulator(RATE)
    output = demod.process(_phasor(-1000.0, 480))
    assert output[-1] == pytest.approx(-1000.0 / FULL_SCALE, abs=1e-12)


def test_flat_scale_can_be_stated_in_the_constructor():
    demod = FmFlatDemodulator(RATE, full_scale_hz=5000.0)
    output = demod.process(_phasor(1000.0, 480))
    assert demod.hz_per_unit == 5000.0
    assert output[-1] == pytest.approx(0.2, abs=1e-12)


def test_audio_tone_is_recovered_at_the_right_frequency_and_level():
    audio = 1000.0
    deviation = 1000.0
    beta = deviation / audio
    samples = [
        complex(
            math.cos(beta * math.sin(2.0 * math.pi * audio * index / RATE)),
            math.sin(beta * math.sin(2.0 * math.pi * audio * index / RATE)),
        )
        for index in range(4800)
    ]
    demod = FmFlatDemodulator(RATE)
    output = demod.process(samples)

    expected_rms = (
        deviation
        * math.sin(math.pi * audio / RATE)
        / (math.pi * audio / RATE)
        / FULL_SCALE
        / math.sqrt(2.0)
    )
    rms = math.sqrt(sum(value * value for value in output) / len(output))
    assert rms == pytest.approx(expected_rms, rel=0.001)

    crossings = sum(
        1 for previous, current in zip(output, output[1:]) if previous < 0.0 <= current
    )
    assert crossings == pytest.approx(audio * len(output) / RATE, abs=1)


def test_a_level_step_in_the_iq_does_not_change_the_audio():
    samples = _phasor(1000.0, 4800)
    stepped = [
        sample * (1.0 if index < 2400 else 10.0)
        for index, sample in enumerate(samples)
    ]
    flat = FmFlatDemodulator(RATE).process(samples)
    after_step = FmFlatDemodulator(RATE).process(stepped)
    assert after_step == pytest.approx(flat, abs=1e-9)


def test_state_is_continuous_across_blocks():
    samples = _phasor(700.0, 1000)
    whole = FmFlatDemodulator(RATE).process(samples)
    demod = FmFlatDemodulator(RATE)
    pieces = demod.process(samples[:400]) + demod.process(samples[400:])
    assert pieces == pytest.approx(whole, abs=1e-12)


def test_dc_block_removes_a_constant_offset():
    demod = FmFlatDemodulator(RATE, dc_block=True)
    output = demod.process(_phasor(500.0, RATE))
    assert output[0] > 0.0
    assert abs(output[-1]) < 1e-9
    assert abs(sum(output[-4800:]) / 4800) < 1e-9


def test_dc_block_leaves_an_audio_tone_alone():
    audio = 1000.0
    samples = [
        complex(
            math.cos(math.sin(2.0 * math.pi * audio * index / RATE)),
            math.sin(math.sin(2.0 * math.pi * audio * index / RATE)),
        )
        for index in range(4800)
    ]
    flat = FmFlatDemodulator(RATE)
    blocked = FmFlatDemodulator(RATE, dc_block=True)
    flat_output = flat.process(samples)
    blocked_output = blocked.process(samples)
    ratio = math.sqrt(
        sum(value * value for value in blocked_output[2400:])
        / sum(value * value for value in flat_output[2400:])
    )
    assert ratio == pytest.approx(1.0, abs=0.002)


def test_float_to_pcm16_scales_and_clips():
    packed = float_to_pcm16([0.0, 1.0, -1.0, 2.0, -2.0])
    assert struct.unpack("<5h", packed) == (0, 32767, -32767, 32767, -32768)


def _iq_block(timestamp, values):
    from openwebrx_client.events import IQBlock

    pairs = []
    for value in values:
        pairs.append(int(round(value.real * 32767)))
        pairs.append(int(round(value.imag * 32767)))
    return IQBlock(
        pcm=struct.pack("<{}h".format(len(pairs)), *pairs),
        sample_rate=RATE,
        timestamp=timestamp,
        received_at=timestamp,
    )


def test_flat_stream_timestamps_are_contiguous_across_blocks():
    from datetime import datetime, timedelta, timezone

    from openwebrx_client.cli import _FlatStream

    start = datetime(2026, 1, 1, tzinfo=timezone.utc)
    tone = _phasor(1000.0, 960)
    stream = _FlatStream(FmFlatDemodulator(RATE))
    first = stream.process(_iq_block(start, tone[:480]))
    second = stream.process(_iq_block(start + timedelta(seconds=480 / RATE), tone[480:]))
    assert first.samples == 479
    assert first.timestamp == start + timedelta(seconds=1 / RATE)
    assert second.samples == 480
    assert second.timestamp == first.timestamp + timedelta(seconds=first.duration)


def test_flat_stream_does_not_difference_across_a_gap():
    from datetime import datetime, timedelta, timezone

    from openwebrx_client.cli import _FlatStream

    start = datetime(2026, 1, 1, tzinfo=timezone.utc)
    stream = _FlatStream(FmFlatDemodulator(RATE))
    stream.process(_iq_block(start, _phasor(1000.0, 480)))
    # After a gap the carrier phase is unrelated to the last sample held.
    later = _phasor(1000.0, 480, phase=math.pi * 0.9)
    block = stream.process(_iq_block(start + timedelta(seconds=5), later))
    values = struct.unpack("<{}h".format(block.samples), block.pcm)
    assert block.samples == 479
    assert max(abs(value) for value in values) < 1400
