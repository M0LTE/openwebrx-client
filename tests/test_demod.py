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
