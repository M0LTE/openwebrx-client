# SPDX-License-Identifier: AGPL-3.0-or-later
"""OpenWebRX and OpenWebRX+ websocket protocol handling.

The message names, field names and binary frame types here were read from the
upstream server and client sources.  See PROTOCOL.md for the full notes.
"""

from __future__ import annotations

import json
import math
import struct
import time
from dataclasses import dataclass, replace
from datetime import datetime, timezone
from typing import Dict, Iterable, List, Optional, Tuple

from .adpcm import COMPRESS_FFT_PAD_N, ImaAdpcmDecoder
from .errors import ServerBusy
from .events import (
    AudioBlock,
    ConfigChanged,
    IQBlock,
    Notice,
    ProfilesChanged,
    SMeterReading,
    StreamMoved,
    WaterfallRow,
)

DEFAULT_OUTPUT_RATE = 12000
DEFAULT_HD_OUTPUT_RATE = 48000
DEFAULT_SQUELCH_OFF = -150
AUDIO_GAP_SECONDS = 1.0

# Used when the server has not sent its modes list yet.
DEFAULT_BANDPASS = {
    "nfm": (-4000, 4000),
    "wfm": (-75000, 75000),
    "am": (-4000, 4000),
    "sam": (-4000, 4000),
    "lsb": (-2750, -150),
    "usb": (150, 2750),
    "cw": (700, 900),
    "iq": (0, 48000),
}


@dataclass(frozen=True)
class Profile:
    """One selectable receiver profile."""

    id: str
    name: str
    sdr_id: str
    profile_id: str
    center_frequency: Optional[int] = None
    sample_rate: Optional[int] = None
    sdr_name: Optional[str] = None

    @classmethod
    def from_message(cls, item: dict) -> "Profile":
        profile_id = str(item.get("id", ""))
        sdr_id, _, profile_part = profile_id.partition("|")
        return cls(
            id=profile_id,
            name=str(item.get("name", profile_id)),
            sdr_id=sdr_id,
            profile_id=profile_part,
        )

    @property
    def start_frequency(self) -> Optional[int]:
        if self.center_frequency is None or self.sample_rate is None:
            return None
        return self.center_frequency - self.sample_rate // 2

    @property
    def end_frequency(self) -> Optional[int]:
        if self.center_frequency is None or self.sample_rate is None:
            return None
        return self.center_frequency + self.sample_rate // 2

    def covers(self, frequency: int) -> bool:
        start = self.start_frequency
        end = self.end_frequency
        return start is not None and end is not None and start <= frequency <= end

    def with_status(self, center_frequency, sample_rate, sdr_name) -> "Profile":
        return replace(
            self,
            center_frequency=center_frequency,
            sample_rate=sample_rate,
            sdr_name=sdr_name,
        )


def _utc(epoch: float) -> datetime:
    return datetime.fromtimestamp(epoch, tz=timezone.utc)


class Protocol:
    """Turns websocket messages into events and client commands into messages.

    This class has no network code, which keeps the message handling testable.
    """

    def __init__(
        self,
        output_rate: int = DEFAULT_OUTPUT_RATE,
        hd_output_rate: int = DEFAULT_HD_OUTPUT_RATE,
        clock=time.time,
    ) -> None:
        self.output_rate = int(output_rate)
        self.hd_output_rate = int(hd_output_rate)
        self.clock = clock

        self.server_name: Optional[str] = None
        self.server_version: Optional[str] = None
        self.handshake: Dict[str, str] = {}
        self.receiver_details: Dict[str, object] = {}
        self.features: Dict[str, object] = {}
        self.modes: Dict[str, dict] = {}
        self.secondary_config: Dict[str, object] = {}

        self.config: Dict[str, object] = {}
        self.profiles: List[Profile] = []
        self.profile: Optional[Profile] = None
        self.profiles_received = False

        self.audio_compression = "adpcm"
        self.fft_compression = "adpcm"

        self.modulation = "nfm"
        self.low_cut = -4000
        self.high_cut = 4000
        self.offset_frequency = 0
        self.squelch_level = DEFAULT_SQUELCH_OFF
        self.filter_explicit = False

        self._audio_decoder = ImaAdpcmDecoder()
        self._hd_decoder = ImaAdpcmDecoder()
        self._hd_stereo_decoder = ImaAdpcmDecoder()
        self._audio_key: Optional[tuple] = None
        self._audio_anchor = 0.0
        self._audio_samples = 0
        self.last_audio_end_epoch: Optional[float] = None
        self._last_config_epoch = 0.0

        # Set by the client when the demodulator starts.  A complete config
        # whose identity differs while this is true came from another
        # listener, because this client does not retune a running stream.
        self.stream_active = False
        self._stream_identity: Optional[Tuple[str, str, int]] = None

    # ------------------------------------------------------------------
    # Incoming messages

    def handle_text(self, message: str) -> List[object]:
        if message.startswith("CLIENT DE SERVER"):
            self._parse_handshake(message)
            return []

        try:
            payload = json.loads(message)
        except json.JSONDecodeError:
            return [Notice("protocol", "server sent invalid JSON", _utc(self.clock()))]

        if not isinstance(payload, dict):
            return []

        kind = payload.get("type")
        now = self.clock()

        if kind == "config":
            value = payload.get("value")
            if not isinstance(value, dict):
                return []
            moved = self._merge_config(value)
            events: List[object] = [ConfigChanged(dict(self.config), _utc(now))]
            if moved is not None:
                events.append(moved)
            return events

        if kind == "profiles":
            value = payload.get("value")
            if not isinstance(value, list):
                return []
            self._set_profiles(value)
            return [ProfilesChanged(tuple(self.profiles), _utc(now))]

        if kind == "modes":
            value = payload.get("value")
            if isinstance(value, list):
                for mode in value:
                    if isinstance(mode, dict) and "modulation" in mode:
                        self.modes[str(mode["modulation"])] = mode
            return []

        if kind == "receiver_details":
            if isinstance(payload.get("value"), dict):
                self.receiver_details = payload["value"]
            return []

        if kind == "features":
            if isinstance(payload.get("value"), dict):
                self.features = payload["value"]
            return []

        if kind == "secondary_config":
            if isinstance(payload.get("value"), dict):
                self.secondary_config = payload["value"]
            return []

        if kind == "smeter":
            try:
                value = float(payload.get("value"))
            except (TypeError, ValueError):
                return []
            db = 10.0 * math.log10(value) if value > 0 else float("-inf")
            return [SMeterReading(value=value, db=db, timestamp=_utc(now))]

        if kind == "backoff":
            raise ServerBusy(str(payload.get("reason", "server is busy")))

        if kind in ("sdr_error", "demodulator_error", "log_message"):
            return [Notice(str(kind), str(payload.get("value", "")), _utc(now))]

        return []

    def handle_binary(self, message: bytes) -> List[object]:
        if not message:
            return []
        frame_type = message[0]
        payload = message[1:]
        now = self.clock()

        if frame_type == 0x01:
            return self._waterfall(payload, now)
        if frame_type == 0x02:
            return self._audio(payload, self.output_rate, hd=False, channels=1, now=now)
        if frame_type == 0x04:
            return self._audio(payload, self.hd_output_rate, hd=True, channels=1, now=now)
        if frame_type == 0x06:
            if self.modulation == "iq":
                return self._iq(payload, now)
            return self._audio(payload, self.hd_output_rate, hd=True, channels=2, now=now)
        # 0x03 is the secondary FFT and is not used here.
        return []

    def _parse_handshake(self, message: str) -> None:
        fields: Dict[str, str] = {}
        for part in message[17:].split(" "):
            if "=" in part:
                key, _, value = part.partition("=")
                fields[key] = value
        self.handshake = fields
        self.server_name = fields.get("server")
        self.server_version = fields.get("version")

    def _merge_config(self, value: dict) -> Optional[StreamMoved]:
        previous_sdr = self.config.get("sdr_id")
        previous_profile = self.config.get("profile_id")
        previous_rate = self.config.get("samp_rate")
        previous_center = self.config.get("center_freq")
        previous_compression = self.audio_compression

        for key, item in value.items():
            if item is None:
                self.config.pop(key, None)
            else:
                self.config[key] = item

        if "audio_compression" in value:
            compression = str(value["audio_compression"])
            if compression != self.audio_compression:
                self.audio_compression = compression
                self._audio_decoder.reset()
                self._hd_decoder.reset()
                self._hd_stereo_decoder.reset()
        if "fft_compression" in value:
            self.fft_compression = str(value["fft_compression"])

        sdr_id = self.config.get("sdr_id")
        profile_id = self.config.get("profile_id")
        if sdr_id and profile_id:
            combined = "{}|{}".format(sdr_id, profile_id)
            center = self.config.get("center_freq")
            rate = self.config.get("samp_rate")
            found = None
            for profile in self.profiles:
                if profile.id == combined:
                    found = profile
                    break
            if found is None:
                found = Profile(
                    id=combined,
                    name=str(profile_id),
                    sdr_id=str(sdr_id),
                    profile_id=str(profile_id),
                )
                self.profiles.append(found)
            updated = replace(
                found,
                center_frequency=int(center) if center is not None else None,
                sample_rate=int(rate) if rate is not None else None,
            )
            self.profiles = [updated if p.id == updated.id else p for p in self.profiles]
            self.profile = updated

        if (
            previous_sdr != self.config.get("sdr_id")
            or previous_profile != self.config.get("profile_id")
            or previous_rate != self.config.get("samp_rate")
            or previous_center != self.config.get("center_freq")
            or previous_compression != self.audio_compression
        ):
            self.reset_audio_clock()

        self._last_config_epoch = self.clock()

        moved = None
        new_identity = self._config_identity()
        if self.stream_active:
            if (
                self._stream_identity is not None
                and new_identity is not None
                and new_identity != self._stream_identity
            ):
                old_sdr, old_profile, old_center = self._stream_identity
                sdr_id, profile_id, center = new_identity
                if sdr_id != old_sdr:
                    reason = "sdr"
                elif profile_id != old_profile:
                    reason = "profile"
                else:
                    reason = "centre"
                moved = StreamMoved(
                    reason=reason,
                    previous_sdr_id=old_sdr,
                    sdr_id=sdr_id,
                    previous_profile_id=old_profile,
                    profile_id=profile_id,
                    previous_center_frequency=old_center,
                    center_frequency=center,
                    timestamp=_utc(self._last_config_epoch),
                )
            if new_identity is not None:
                self._stream_identity = new_identity
        return moved

    def _config_identity(self) -> Optional[Tuple[str, str, int]]:
        sdr_id = self.config.get("sdr_id")
        profile_id = self.config.get("profile_id")
        center = self.config.get("center_freq")
        if sdr_id is None or profile_id is None or center is None:
            return None
        try:
            return str(sdr_id), str(profile_id), int(center)
        except (TypeError, ValueError):
            return None

    def begin_stream(self) -> None:
        """Start watching the shared tuning, which only another client changes."""
        self.stream_active = True
        self._stream_identity = self._config_identity()

    def end_stream(self) -> None:
        self.stream_active = False
        self._stream_identity = None

    def reset_audio_clock(self) -> None:
        """Drop the sample clock and decoder state for a new stream."""
        self._audio_key = None
        self._audio_anchor = 0.0
        self._audio_samples = 0
        self.last_audio_end_epoch = None
        self._audio_decoder.reset()
        self._hd_decoder.reset()
        self._hd_stereo_decoder.reset()

    def _set_profiles(self, value: Iterable[dict]) -> None:
        self.profiles_received = True
        old = {profile.id: profile for profile in self.profiles}
        new: List[Profile] = []
        for item in value:
            if not isinstance(item, dict):
                continue
            profile = Profile.from_message(item)
            previous = old.get(profile.id)
            if previous is not None:
                profile = replace(
                    profile,
                    center_frequency=previous.center_frequency,
                    sample_rate=previous.sample_rate,
                    sdr_name=previous.sdr_name,
                )
            new.append(profile)
        self.profiles = new

        sdr_id = self.config.get("sdr_id")
        profile_id = self.config.get("profile_id")
        if sdr_id and profile_id:
            combined = "{}|{}".format(sdr_id, profile_id)
            for profile in self.profiles:
                if profile.id == combined:
                    self.profile = profile
                    break

    def apply_status(self, status: dict) -> None:
        """Attach centre frequency and sample rate from /status.json."""
        by_name: Dict[str, Tuple[Optional[int], Optional[int], Optional[str]]] = {}
        for sdr in status.get("sdrs", []):
            if not isinstance(sdr, dict):
                continue
            sdr_name = str(sdr.get("name", ""))
            for item in sdr.get("profiles", []):
                if not isinstance(item, dict):
                    continue
                profile_name = str(item.get("name", ""))
                key = "{} {}".format(sdr_name, profile_name).strip()
                try:
                    center = int(item["center_freq"])
                except (KeyError, TypeError, ValueError):
                    center = None
                try:
                    rate = int(item["sample_rate"])
                except (KeyError, TypeError, ValueError):
                    rate = None
                by_name[key] = (center, rate, sdr_name)

        updated: List[Profile] = []
        for profile in self.profiles:
            info = by_name.get(profile.name)
            if info is None and profile.sdr_name:
                info = by_name.get("{} {}".format(profile.sdr_name, profile.name))
            if info is None:
                for key, candidate in by_name.items():
                    if key.endswith(" " + profile.name):
                        info = candidate
                        break
            if info is None:
                updated.append(profile)
            else:
                updated.append(profile.with_status(info[0], info[1], info[2]))
        self.profiles = updated
        if self.profile is not None:
            for profile in updated:
                if profile.id == self.profile.id:
                    self.profile = profile
                    break

    # ------------------------------------------------------------------
    # Decoding

    def _waterfall(self, payload: bytes, now: float) -> List[object]:
        center = self.config.get("center_freq")
        rate = self.config.get("samp_rate")
        if center is None or rate is None:
            return []
        center = int(center)
        rate = int(rate)

        fft_size = int(self.config.get("fft_size", 0) or 0)
        if self.fft_compression == "none":
            count = len(payload) // 4
            if count <= 0:
                return []
            if fft_size and fft_size != count:
                # A frame from an older FFT size can arrive during a restart.
                fft_size = count
            elif not fft_size:
                fft_size = count
            levels = struct.unpack_from("<{}f".format(count), payload)
        else:
            decoder = ImaAdpcmDecoder()
            samples = decoder.decode(payload)
            count = len(samples) - COMPRESS_FFT_PAD_N
            if count <= 0:
                return []
            if fft_size and fft_size != count:
                fft_size = count
            elif not fft_size:
                fft_size = count
            levels = [
                samples[COMPRESS_FFT_PAD_N + index] / 100.0
                for index in range(count)
            ]

        return [
            WaterfallRow(
                levels=tuple(levels),
                timestamp=_utc(now),
                received_at=_utc(now),
                center_frequency=center,
                sample_rate=rate,
            )
        ]

    def _audio(
        self, payload: bytes, sample_rate: int, hd: bool, channels: int, now: float
    ) -> List[object]:
        if not payload:
            return []

        if self.audio_compression == "adpcm":
            if channels == 2:
                left, right = self._hd_stereo_decoder.decode_stereo_with_sync(payload)
                count = min(len(left), len(right))
                if count == 0:
                    return []
                interleaved = [0] * (count * 2)
                interleaved[0::2] = left[:count]
                interleaved[1::2] = right[:count]
                pcm = _array_bytes(interleaved)
                sample_count = count
            else:
                decoder = self._hd_decoder if hd else self._audio_decoder
                samples = decoder.decode_with_sync(payload)
                if not samples:
                    return []
                pcm = _array_bytes(samples)
                sample_count = len(samples)
        else:
            # Uncompressed audio is signed 16-bit little-endian PCM.
            usable = len(payload) - (len(payload) % (2 * channels))
            if usable <= 0:
                return []
            pcm = payload[:usable]
            sample_count = usable // (2 * channels)

        timestamp = self._block_timestamp(sample_rate, channels, hd, sample_count, now)
        return [
            AudioBlock(
                pcm=pcm,
                sample_rate=sample_rate,
                channels=channels,
                timestamp=_utc(timestamp),
                received_at=_utc(now),
                hd=hd,
            )
        ]

    def _iq(self, payload: bytes, now: float) -> List[object]:
        if not payload:
            return []

        if self.audio_compression == "adpcm":
            left, right = self._hd_stereo_decoder.decode_stereo_with_sync(payload)
            count = min(len(left), len(right))
            if count == 0:
                return []
            interleaved = [0] * (count * 2)
            interleaved[0::2] = left[:count]
            interleaved[1::2] = right[:count]
            pcm = _array_bytes(interleaved)
            sample_count = count
        else:
            # Uncompressed IQ is interleaved signed 16-bit I and Q.
            usable = len(payload) - (len(payload) % 4)
            if usable <= 0:
                return []
            pcm = payload[:usable]
            sample_count = usable // 4

        rate = self.hd_output_rate
        timestamp = self._block_timestamp(rate, 2, True, sample_count, now, iq=True)
        return [
            IQBlock(
                pcm=pcm,
                sample_rate=rate,
                timestamp=_utc(timestamp),
                received_at=_utc(now),
            )
        ]

    def _block_timestamp(
        self,
        sample_rate: int,
        channels: int,
        hd: bool,
        sample_count: int,
        now: float,
        iq: bool = False,
    ) -> float:
        key = (sample_rate, channels, hd, iq)
        if key == self._audio_key:
            expected_end = self._audio_anchor + self._audio_samples / sample_rate
            if now - expected_end > AUDIO_GAP_SECONDS:
                # The stream stopped without a reconnect.  Start a new sample
                # clock so the block gets an honest wall-clock timestamp.
                self._audio_key = None
        if key != self._audio_key:
            self._audio_key = key
            self._audio_anchor = now - sample_count / sample_rate
            self._audio_samples = 0
        timestamp = self._audio_anchor + self._audio_samples / sample_rate
        self._audio_samples += sample_count
        self.last_audio_end_epoch = timestamp + sample_count / sample_rate
        return timestamp

    # ------------------------------------------------------------------
    # Outgoing messages

    @staticmethod
    def handshake_message(client_name: str) -> str:
        return "SERVER DE CLIENT client={} type=receiver".format(client_name)

    def connection_properties_message(self) -> dict:
        return {
            "type": "connectionproperties",
            "params": {
                "output_rate": self.output_rate,
                "hd_output_rate": self.hd_output_rate,
            },
        }

    @staticmethod
    def select_profile_message(profile_id: str) -> dict:
        return {"type": "selectprofile", "params": {"profile": profile_id}}

    def demod_message(self) -> dict:
        return {
            "type": "dspcontrol",
            "params": {
                "mod": self.modulation,
                "low_cut": int(self.low_cut),
                "high_cut": int(self.high_cut),
                "offset_freq": int(self.offset_frequency),
                "squelch_level": int(self.squelch_level),
            },
        }

    @staticmethod
    def start_message() -> dict:
        return {"type": "dspcontrol", "action": "start"}

    def default_bandpass(self, modulation: str) -> Optional[Tuple[int, int]]:
        mode = self.modes.get(modulation)
        if mode and isinstance(mode.get("bandpass"), dict):
            try:
                return int(mode["bandpass"]["low_cut"]), int(mode["bandpass"]["high_cut"])
            except (KeyError, TypeError, ValueError):
                pass
        return DEFAULT_BANDPASS.get(modulation)

    def set_modulation(self, modulation: str) -> None:
        self.modulation = modulation
        if not self.filter_explicit:
            bandpass = self.default_bandpass(modulation)
            if bandpass is not None:
                self.low_cut, self.high_cut = bandpass

    def set_filter(self, low_cut: int, high_cut: int) -> None:
        if low_cut >= high_cut:
            raise ValueError("low cut must be below high cut")
        self.low_cut = int(low_cut)
        self.high_cut = int(high_cut)
        self.filter_explicit = True

    def set_squelch(self, level) -> None:
        if level is None or (isinstance(level, str) and level.lower() == "off"):
            self.squelch_level = DEFAULT_SQUELCH_OFF
        else:
            self.squelch_level = int(level)

    def profile_for_frequency(self, frequency: int) -> Optional[Profile]:
        if self.profile is not None and self.profile.covers(frequency):
            return self.profile
        for profile in self.profiles:
            if profile.covers(frequency):
                return profile
        return None

    def resolve_profile(self, profile) -> Profile:
        if isinstance(profile, Profile):
            for candidate in self.profiles:
                if candidate.id == profile.id:
                    return candidate
            raise ValueError("unknown profile: {}".format(profile.id))
        if isinstance(profile, int):
            try:
                return self.profiles[profile]
            except IndexError:
                raise ValueError("profile index out of range")
        text = str(profile)
        for candidate in self.profiles:
            if candidate.id == text:
                return candidate
        for candidate in self.profiles:
            if candidate.name == text:
                return candidate
        for candidate in self.profiles:
            if text.lower() in candidate.name.lower():
                return candidate
        raise ValueError("unknown profile: {}".format(text))


def _array_bytes(values) -> bytes:
    from array import array
    import sys

    packed = array("h", values)
    if sys.byteorder == "big":
        packed.byteswap()
    return packed.tobytes()
