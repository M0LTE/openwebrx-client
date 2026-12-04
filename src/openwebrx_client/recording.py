# SPDX-License-Identifier: AGPL-3.0-or-later
"""WAV recording, S-meter CSV and waterfall CSV output."""

from __future__ import annotations

import csv
import math
import re
import wave
from array import array
from dataclasses import dataclass
from datetime import datetime, timedelta, timezone
from pathlib import Path
from typing import List, Optional, Union

from .events import AudioBlock, IQBlock, SMeterReading, WaterfallRow

UTC_ACCURACY_MS = 250
# Shorter files cannot separate clock drift from arrival jitter, so their
# drift column is zero and the arrival-time accuracy stands alone.
MIN_DRIFT_SECONDS = 5.0
WATERFALL_SPAN_HZ = 10000
# Blocks from one sample clock are exactly contiguous, so any larger step
# means the protocol re-anchored the clock after a stall.
DISCONTINUITY_SECONDS = 0.01


def _utc_text(moment: datetime, milliseconds: bool = True) -> str:
    text = moment.astimezone(timezone.utc).strftime("%Y-%m-%dT%H:%M:%S.%f")
    return text[:-3] + "Z" if milliseconds else text[:-7] + "Z"


def _safe_name(text: str) -> str:
    cleaned = re.sub(r"[^A-Za-z0-9]+", "", text)
    return cleaned.lower() or "audio"


def _pcm_stats(pcm: bytes):
    samples = array("h")
    samples.frombytes(pcm[: len(pcm) - (len(pcm) % 2)])
    if array("h", [1]).tobytes() != b"\x01\x00":
        samples.byteswap()
    total = 0
    peak = 0
    for value in samples:
        total += value * value
        if value > peak:
            peak = value
        elif -value > peak:
            peak = -value
    count = len(samples)
    if count == 0:
        return 0.0, 0
    return math.sqrt(total / count) / 32768.0, peak


@dataclass
class _Recording:
    path: Path
    wav: wave.Wave_write
    rate: int
    channels: int
    first_timestamp: datetime
    offset: timedelta
    samples: int = 0
    last_end: Optional[datetime] = None
    sum_squares: float = 0.0
    peak: int = 0
    gap_before: float = 0.0
    first_received_at: Optional[datetime] = None
    last_received_at: Optional[datetime] = None
    first_sample_clock_end: Optional[datetime] = None
    last_sample_clock_end: Optional[datetime] = None
    waterfall_path: Optional[Path] = None
    waterfall_file: Optional[object] = None


class Recorder:
    """Writes one WAV file at a time plus the session CSV sidecars."""

    def __init__(
        self,
        out_dir,
        frequency: int,
        modulation: str,
        low_cut: int,
        high_cut: int,
        squelch: int,
        waterfall: bool = False,
        waterfall_span_hz: int = WATERFALL_SPAN_HZ,
        split_seconds: float = 600.0,
        label: Optional[str] = None,
    ) -> None:
        self.out_dir = Path(out_dir)
        self.out_dir.mkdir(parents=True, exist_ok=True)
        self.frequency = int(frequency)
        self.modulation = modulation
        self.label = label
        self.low_cut = int(low_cut)
        self.high_cut = int(high_cut)
        self.squelch = int(squelch)
        self.waterfall_enabled = bool(waterfall)
        self.waterfall_span_hz = int(waterfall_span_hz)
        self.split_seconds = float(split_seconds)

        self.index_path = self.out_dir / "index.csv"
        self.smeter_path = self.out_dir / "smeter.csv"
        self._write_header_if_needed(
            self.index_path,
            "file,first_sample_utc,utc_accuracy_ms,samples,rate,channels,"
            "frequency_hz,modulation,filter_low_hz,filter_high_hz,squelch_db,"
            "gap_before_s,drift_ppm",
        )
        self._write_header_if_needed(self.smeter_path, "utc,raw,db")

        self._current: Optional[_Recording] = None
        self._last_end: Optional[datetime] = None
        self._gap_before_next = 0.0
        self._last_smeter_second: Optional[int] = None
        self._closed = False

    @staticmethod
    def _write_header_if_needed(path: Path, header: str) -> None:
        if not path.exists() or path.stat().st_size == 0:
            with path.open("w", encoding="ascii", newline="") as handle:
                handle.write(header + "\n")

    def note_gap(self, seconds: float) -> None:
        self._gap_before_next = max(self._gap_before_next, float(seconds))

    def break_stream(self) -> List[str]:
        """Close the current file so a gap cannot be stitched across."""
        if self._closed:
            return []
        return self._close_current()

    def add_audio(self, block: Union[AudioBlock, IQBlock]) -> List[str]:
        lines: List[str] = []
        if self._closed:
            return lines

        if self._current is not None and (
            self._current.rate != block.sample_rate
            or self._current.channels != block.channels
        ):
            lines.extend(self._close_current())

        if self._current is None:
            offset = self._wall_offset(block)
            wall_start = block.timestamp + offset
            gap = 0.0
            if self._last_end is not None:
                gap = max(0.0, (wall_start - self._last_end).total_seconds())
            gap = max(gap, self._gap_before_next)
            self._gap_before_next = 0.0
            self._current = self._open_recording(block, gap, offset)
            lines.append("recording {}".format(self._current.path))

        current = self._current
        offset = current.offset
        wall_start = block.timestamp + offset
        if current.samples > 0 and current.last_end is not None:
            gap = (wall_start - current.last_end).total_seconds()
            if gap > DISCONTINUITY_SECONDS:
                lines.extend(self._close_current())
                offset = self._wall_offset(block)
                wall_start = block.timestamp + offset
                gap = 0.0
                if self._last_end is not None:
                    gap = max(0.0, (wall_start - self._last_end).total_seconds())
                self._current = self._open_recording(block, gap, offset)
                lines.append("recording {}".format(self._current.path))
                current = self._current

        split_samples = int(self.split_seconds * current.rate)
        if current.samples > 0 and current.samples + block.samples > split_samples:
            lines.extend(self._close_current())
            offset = self._wall_offset(block)
            self._current = self._open_recording(block, 0.0, offset)
            lines.append("recording {}".format(self._current.path))
            current = self._current

        current.wav.writeframes(block.pcm)
        current.samples += block.samples
        wall_start = block.timestamp + current.offset
        current.last_end = wall_start + timedelta(seconds=block.duration)
        current.last_received_at = block.received_at
        current.last_sample_clock_end = block.timestamp + timedelta(
            seconds=block.duration
        )
        rms, peak = _pcm_stats(block.pcm)
        current.sum_squares += (rms * 32768.0) ** 2 * (block.samples * block.channels)
        current.peak = max(current.peak, peak)
        return lines

    @staticmethod
    def _wall_offset(block: Union[AudioBlock, IQBlock]) -> timedelta:
        """The sample clock's error at the block start, from its arrival time."""
        return (
            block.received_at
            - block.timestamp
            - timedelta(seconds=block.duration)
        )

    def _open_recording(
        self,
        block: Union[AudioBlock, IQBlock],
        gap: float,
        offset: timedelta,
    ) -> _Recording:
        first_timestamp = block.timestamp + offset
        moment = first_timestamp.astimezone(timezone.utc)
        frequency = "{:.3f}MHz".format(self.frequency / 1e6)
        base = "{}_{}_{}".format(
            moment.strftime("%Y%m%dT%H%M%SZ"),
            frequency,
            _safe_name(self.modulation),
        )
        if self.label:
            base += "_" + _safe_name(self.label)
        path = self.out_dir / (base + ".wav")
        counter = 2
        while path.exists():
            path = self.out_dir / ("{}_{}.wav".format(base, counter))
            counter += 1

        handle = wave.open(str(path), "wb")
        handle.setnchannels(block.channels)
        handle.setsampwidth(2)
        handle.setframerate(block.sample_rate)
        handle.setcomptype("NONE", "not compressed")

        recording = _Recording(
            path=path,
            wav=handle,
            rate=block.sample_rate,
            channels=block.channels,
            first_timestamp=first_timestamp,
            offset=offset,
            gap_before=gap,
            first_received_at=block.received_at,
            first_sample_clock_end=block.timestamp
            + timedelta(seconds=block.duration),
        )

        if self.waterfall_enabled:
            waterfall_path = path.with_suffix(".waterfall.csv")
            waterfall_file = waterfall_path.open("w", encoding="ascii", newline="")
            waterfall_file.write(
                "# tuned_freq_hz={} span_hz={}\n".format(
                    self.frequency, self.waterfall_span_hz
                )
            )
            waterfall_file.write("utc,start_hz,stop_hz,hz_per_bin,levels_db\n")
            waterfall_file.flush()
            recording.waterfall_path = waterfall_path
            recording.waterfall_file = waterfall_file

        return recording

    def _close_current(self) -> List[str]:
        current = self._current
        if current is None:
            return []
        self._current = None
        try:
            current.wav.close()
        finally:
            if current.waterfall_file is not None:
                current.waterfall_file.close()

        if current.samples == 0:
            return []

        count = current.samples * current.channels
        rms = math.sqrt(current.sum_squares / count) / 32768.0 if count else 0.0
        rms_db = 20.0 * math.log10(rms) if rms > 0 else float("-inf")
        peak_db = 20.0 * math.log10(current.peak / 32768.0) if current.peak > 0 else float("-inf")
        duration = current.samples / current.rate
        drift_seconds, drift_ppm = self._measured_drift(current)
        accuracy_ms = UTC_ACCURACY_MS + int(round(abs(drift_seconds) * 1000.0))
        self._last_end = current.last_end

        with self.index_path.open("a", encoding="ascii", newline="") as handle:
            writer = csv.writer(handle)
            writer.writerow(
                [
                    current.path.name,
                    _utc_text(current.first_timestamp),
                    accuracy_ms,
                    current.samples,
                    current.rate,
                    current.channels,
                    self.frequency,
                    self.modulation,
                    self.low_cut,
                    self.high_cut,
                    self.squelch,
                    "{:.3f}".format(current.gap_before),
                    "{:.1f}".format(drift_ppm),
                ]
            )

        return [
            "closed {} {:.1f} s {} samples rms {:.1f} dBFS peak {:.1f} dBFS".format(
                current.path.name,
                duration,
                current.samples,
                rms_db,
                peak_db,
            )
        ]

    @staticmethod
    def _measured_drift(current: _Recording):
        """Clock drift over one file, and its start-time accuracy.

        The protocol anchors its sample clock when the stream starts, so a
        separate file can begin minutes or hours later with the clock already
        behind or ahead of UTC.  Each file is re-anchored from its first
        block's arrival time, and the remaining within-file drift is measured
        from how the arrival delay changes between the first and last block.
        """
        duration = current.samples / current.rate
        if (
            duration < MIN_DRIFT_SECONDS
            or current.first_received_at is None
            or current.first_sample_clock_end is None
            or current.last_received_at is None
            or current.last_sample_clock_end is None
        ):
            return 0.0, 0.0
        error_start = (
            current.first_received_at - current.first_sample_clock_end
        ).total_seconds()
        error_end = (
            current.last_received_at - current.last_sample_clock_end
        ).total_seconds()
        drift = error_end - error_start
        return drift, drift / duration * 1e6

    def add_smeter(self, reading: SMeterReading) -> None:
        if self._closed:
            return
        second = int(reading.timestamp.timestamp())
        if self._last_smeter_second == second:
            return
        self._last_smeter_second = second
        with self.smeter_path.open("a", encoding="ascii", newline="") as handle:
            writer = csv.writer(handle)
            writer.writerow(
                [
                    _utc_text(reading.timestamp),
                    "{:.9g}".format(reading.value),
                    "{:.1f}".format(reading.db) if math.isfinite(reading.db) else "-inf",
                ]
            )

    def add_waterfall(self, row: WaterfallRow) -> None:
        current = self._current
        if self._closed or not self.waterfall_enabled or current is None:
            return
        if current.waterfall_file is None:
            return

        hz_per_bin = row.hz_per_bin
        if hz_per_bin <= 0:
            return
        low = self.frequency - self.waterfall_span_hz / 2.0
        high = self.frequency + self.waterfall_span_hz / 2.0
        first_index = max(
            0, math.ceil((low - row.start_frequency) / hz_per_bin - 0.5)
        )
        last_index = min(
            row.fft_size - 1,
            math.floor((high - row.start_frequency) / hz_per_bin - 0.5),
        )
        if last_index < first_index:
            return
        start_hz = row.start_frequency + first_index * hz_per_bin
        stop_hz = row.start_frequency + (last_index + 1) * hz_per_bin
        levels = " ".join(
            "{:.1f}".format(value)
            for value in row.levels[first_index : last_index + 1]
        )
        current.waterfall_file.write(
            "{},{:.1f},{:.1f},{:.6f},{}\n".format(
                _utc_text(row.timestamp),
                start_hz,
                stop_hz,
                hz_per_bin,
                levels,
            )
        )
        current.waterfall_file.flush()

    def close(self) -> List[str]:
        if self._closed:
            return []
        self._closed = True
        return self._close_current()
