# SPDX-License-Identifier: AGPL-3.0-or-later
"""Event types yielded by the client."""

from __future__ import annotations

import sys
from array import array
from dataclasses import dataclass
from datetime import datetime
from typing import Optional, Tuple


@dataclass(frozen=True)
class AudioBlock:
    """A block of decoded PCM audio.

    ``pcm`` is signed 16-bit little-endian PCM, mono or interleaved stereo.
    ``timestamp`` is the estimated UTC time of the first sample in the block.
    """

    pcm: bytes
    sample_rate: int
    channels: int
    timestamp: datetime
    received_at: datetime
    hd: bool = False

    @property
    def samples(self) -> int:
        return len(self.pcm) // (2 * self.channels)

    @property
    def duration(self) -> float:
        return self.samples / self.sample_rate


@dataclass(frozen=True)
class IQBlock:
    """A block of complex baseband samples from the ``iq`` mode.

    ``pcm`` is interleaved signed 16-bit little-endian I and Q, exactly as the
    server sent it after ADPCM decoding.  ``values`` gives the same samples as
    complex numbers, with 1.0 equal to the server's full scale.  The server's
    complex AGC normalises the amplitude, so the phase is meaningful and the
    level is not.  ``timestamp`` is the estimated UTC time of the first sample.
    """

    pcm: bytes
    sample_rate: int
    timestamp: datetime
    received_at: datetime

    @property
    def channels(self) -> int:
        return 2

    @property
    def samples(self) -> int:
        return len(self.pcm) // 4

    @property
    def duration(self) -> float:
        return self.samples / self.sample_rate

    @property
    def values(self) -> Tuple[complex, ...]:
        pairs = array("h")
        pairs.frombytes(self.pcm[: len(self.pcm) - (len(self.pcm) % 2)])
        if sys.byteorder == "big":
            pairs.byteswap()
        return tuple(
            complex(pairs[index] / 32767.0, pairs[index + 1] / 32767.0)
            for index in range(0, len(pairs) - 1, 2)
        )


@dataclass(frozen=True)
class WaterfallRow:
    """One FFT row, covering the whole SDR sample rate.

    Bin ``i`` is centred on ``start_frequency + (i + 0.5) * hz_per_bin``.
    """

    levels: Tuple[float, ...]
    timestamp: datetime
    received_at: datetime
    center_frequency: int
    sample_rate: int

    @property
    def fft_size(self) -> int:
        return len(self.levels)

    @property
    def hz_per_bin(self) -> float:
        return self.sample_rate / self.fft_size

    @property
    def start_frequency(self) -> int:
        return self.center_frequency - self.sample_rate // 2

    @property
    def end_frequency(self) -> int:
        return self.center_frequency + self.sample_rate // 2

    def bin_frequency(self, index: int) -> float:
        return self.start_frequency + (index + 0.5) * self.hz_per_bin


@dataclass(frozen=True)
class SMeterReading:
    """One S-meter reading.

    ``value`` is the server's linear power value; ``db`` is 10 * log10(value).
    """

    value: float
    db: float
    timestamp: datetime


@dataclass(frozen=True)
class ConfigChanged:
    value: dict
    timestamp: datetime


@dataclass(frozen=True)
class ProfilesChanged:
    profiles: tuple
    timestamp: datetime


@dataclass(frozen=True)
class StreamMoved:
    """Another listener changed the receiver's shared profile or centre.

    The event is only emitted while a stream is active.  ``reason`` is
    ``profile``, ``sdr`` or ``centre``.  A profile change also changes the
    centre frequency; a centre change leaves the profile id alone.
    """

    reason: str
    previous_sdr_id: Optional[str]
    sdr_id: Optional[str]
    previous_profile_id: Optional[str]
    profile_id: Optional[str]
    previous_center_frequency: Optional[int]
    center_frequency: Optional[int]
    timestamp: datetime


@dataclass(frozen=True)
class Notice:
    """A message from the server that is not part of the audio stream."""

    kind: str
    message: str
    timestamp: datetime


@dataclass(frozen=True)
class Reconnecting:
    delay: float
    reason: str


@dataclass(frozen=True)
class Reconnected:
    gap_seconds: float
    timestamp: datetime
