# SPDX-License-Identifier: AGPL-3.0-or-later
"""Flat FM demodulation of complex baseband samples.

This is the discriminator a measuring receiver needs: phase difference only,
with no de-emphasis, no audio filter, no limiter and no AGC.  The server's
``iq`` mode supplies the complex baseband; the selector, its channel filter
and the complex AGC happen before the samples reach this module.
"""

from __future__ import annotations

import math
import sys
from array import array
from typing import Iterable, List, Optional

DEFAULT_DC_BLOCK_HZ = 20.0


class FmFlatDemodulator:
    """A plain phase-difference FM discriminator.

    Each output sample is the frequency deviation of the input in units of
    ``full_scale_hz``.  With the default full scale of half the sample rate
    (24 kHz at 48 kHz), one unit is one pi of phase change per sample, so a
    steady 1 kHz tone at 48 kHz gives 1000 / 24000 = 0.041667.  The output is
    not clipped: larger deviations give values beyond 1.0.

    The first sample of a stream has no previous phase and produces no
    output.  The phase-difference state is kept across calls, so consecutive
    blocks produce a continuous stream.

    ``dc_block`` inserts a one-pole high-pass at ``dc_block_hz`` after the
    discriminator.  It is off by default, because a measurement should not
    depend on a filter it did not ask for.  Use it when the carrier is offset
    from the tuned frequency and the resulting DC would otherwise dominate.
    """

    def __init__(
        self,
        sample_rate: float = 48000.0,
        full_scale_hz: Optional[float] = None,
        dc_block: bool = False,
        dc_block_hz: float = DEFAULT_DC_BLOCK_HZ,
    ) -> None:
        sample_rate = float(sample_rate)
        if sample_rate <= 0:
            raise ValueError("sample rate must be positive")
        if full_scale_hz is None:
            full_scale_hz = sample_rate / 2.0
        full_scale_hz = float(full_scale_hz)
        if full_scale_hz <= 0:
            raise ValueError("full scale deviation must be positive")
        if dc_block_hz <= 0:
            raise ValueError("DC block cutoff must be positive")

        self.sample_rate = sample_rate
        self.full_scale_hz = full_scale_hz
        self.dc_block = bool(dc_block)
        self.dc_block_hz = float(dc_block_hz)
        self._dc_pole = (
            math.exp(-2.0 * math.pi * self.dc_block_hz / sample_rate)
            if self.dc_block
            else 0.0
        )
        self.reset()

    @property
    def hz_per_unit(self) -> float:
        """Frequency deviation represented by an output value of 1.0."""
        return self.full_scale_hz

    @property
    def primed(self) -> bool:
        """True once a sample is held, so the next block yields one output per input."""
        return self._previous is not None

    def reset(self) -> None:
        self._previous = None
        self._dc_input = 0.0
        self._dc_output = 0.0

    def process(self, samples: Iterable[complex]) -> List[float]:
        """Demodulate one block of complex samples into deviation floats."""
        scale = self.sample_rate / (2.0 * math.pi * self.full_scale_hz)
        use_dc_block = self.dc_block
        pole = self._dc_pole
        previous = self._previous
        dc_input = self._dc_input
        dc_output = self._dc_output
        output: List[float] = []
        append = output.append

        for sample in samples:
            current = complex(sample)
            if previous is not None:
                product = current * previous.conjugate()
                delta = math.atan2(product.imag, product.real)
                value = delta * scale
                if use_dc_block:
                    blocked = value - dc_input + pole * dc_output
                    dc_input = value
                    dc_output = blocked
                    value = blocked
                append(value)
            previous = current

        self._previous = previous
        self._dc_input = dc_input
        self._dc_output = dc_output
        return output


def float_to_pcm16(values: Iterable[float]) -> bytes:
    """Convert deviation floats to signed 16-bit little-endian PCM.

    An output value of 1.0 becomes 32767.  Values outside -1.0 to 1.0 are
    clipped, since 16-bit PCM cannot hold them.
    """
    packed = array(
        "h",
        (
            max(-32768, min(32767, int(round(value * 32767.0))))
            for value in values
        ),
    )
    if sys.byteorder == "big":
        packed.byteswap()
    return packed.tobytes()
