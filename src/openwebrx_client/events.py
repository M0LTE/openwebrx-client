# SPDX-License-Identifier: AGPL-3.0-or-later
"""Event types yielded by the client."""

from __future__ import annotations

from dataclasses import dataclass
from datetime import datetime
from typing import Tuple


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


Event = object
