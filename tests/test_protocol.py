# SPDX-License-Identifier: AGPL-3.0-or-later
import json
import struct
from datetime import datetime, timezone

import pytest

from openwebrx_client.errors import ServerBusy
from openwebrx_client.events import (
    AudioBlock,
    ConfigChanged,
    IQBlock,
    ProfilesChanged,
    SMeterReading,
    StreamMoved,
)
from openwebrx_client.protocol import Profile, Protocol


def _config(protocol, **values):
    return protocol.handle_text(json.dumps({"type": "config", "value": values}))


def test_handshake_is_parsed():
    protocol = Protocol()
    assert protocol.handle_text("CLIENT DE SERVER server=openwebrx version=v1.2.132") == []
    assert protocol.server_name == "openwebrx"
    assert protocol.server_version == "v1.2.132"


def test_config_and_profiles_are_merged():
    protocol = Protocol()
    events = _config(
        protocol,
        center_freq=51000000,
        samp_rate=2000000,
        fft_size=16384,
        fft_compression="adpcm",
        audio_compression="adpcm",
        sdr_id="sdr-1",
        profile_id="profile-1",
    )
    assert isinstance(events[0], ConfigChanged)

    events = protocol.handle_text(
        json.dumps(
            {
                "type": "profiles",
                "value": [{"id": "sdr-1|profile-1", "name": "6m (51MHz centre)"}],
            }
        )
    )
    assert isinstance(events[0], ProfilesChanged)
    profile = protocol.profiles[0]
    assert profile.name == "6m (51MHz centre)"
    assert profile.center_frequency == 51000000
    assert profile.sample_rate == 2000000
    assert profile.covers(50660000)
    assert not profile.covers(145000000)


def test_status_attaches_frequency_and_rate():
    protocol = Protocol()
    protocol.handle_text(
        json.dumps({"type": "profiles", "value": [{"id": "a|b", "name": "6m (51MHz centre)"}]})
    )
    protocol.apply_status(
        {
            "sdrs": [
                {
                    "name": "6m",
                    "profiles": [
                        {"name": "(51MHz centre)", "center_freq": 51000000, "sample_rate": 2000000}
                    ],
                }
            ]
        }
    )
    profile = protocol.profiles[0]
    assert profile.center_frequency == 51000000
    assert profile.sample_rate == 2000000
    assert profile.start_frequency == 50000000
    assert profile.end_frequency == 52000000


def test_profile_for_frequency_prefers_current_profile():
    protocol = Protocol()
    protocol.profiles = [
        Profile("a|b", "wide", "a", "b", center_frequency=100000000, sample_rate=2000000),
        Profile("a|c", "narrow", "a", "c", center_frequency=100000000, sample_rate=200000),
    ]
    protocol.profile = protocol.profiles[1]
    assert protocol.profile_for_frequency(100010000).id == "a|c"
    assert protocol.profile_for_frequency(100500000).id == "a|b"


def test_resolve_profile_by_id_name_and_substring():
    protocol = Protocol()
    protocol.profiles = [
        Profile("s|p", "6m (51MHz centre)", "s", "p"),
        Profile("s|q", "2m (145MHz centre)", "s", "q"),
    ]
    assert protocol.resolve_profile("s|q").name.startswith("2m")
    assert protocol.resolve_profile("6m (51MHz centre)").id == "s|p"
    assert protocol.resolve_profile("145MHz").id == "s|q"


def test_smeter_is_converted_to_db():
    protocol = Protocol()
    event = protocol.handle_text(json.dumps({"type": "smeter", "value": 0.0001}))[0]
    assert isinstance(event, SMeterReading)
    assert event.db == pytest.approx(-40.0)
    zero = protocol.handle_text(json.dumps({"type": "smeter", "value": 0}))[0]
    assert zero.db == float("-inf")


def test_backoff_raises_server_busy():
    protocol = Protocol()
    with pytest.raises(ServerBusy) as caught:
        protocol.handle_text(json.dumps({"type": "backoff", "reason": "Too many clients"}))
    assert caught.value.reason == "Too many clients"


def test_uncompressed_audio_is_passed_through():
    protocol = Protocol(output_rate=12000)
    protocol.audio_compression = "none"
    payload = struct.pack("<6h", 1, -2, 3, -4, 5, -6)
    events = protocol.handle_binary(b"\x02" + payload)
    assert len(events) == 1
    block = events[0]
    assert isinstance(block, AudioBlock)
    assert block.pcm == payload
    assert block.samples == 6
    assert block.sample_rate == 12000
    assert block.channels == 1


def test_audio_timestamps_advance_by_sample_count():
    now = [1000.0]
    protocol = Protocol(output_rate=12000, clock=lambda: now[0])
    protocol.audio_compression = "none"
    first = protocol.handle_binary(b"\x02" + b"\x00\x00" * 1200)[0]
    assert first.timestamp == datetime.fromtimestamp(999.9, tz=timezone.utc)
    now[0] = 1000.1
    second = protocol.handle_binary(b"\x02" + b"\x00\x00" * 1200)[0]
    assert (second.timestamp - first.timestamp).total_seconds() == pytest.approx(0.1)
    assert protocol.last_audio_end_epoch == pytest.approx(1000.1)


def test_audio_clock_reanchors_after_a_gap():
    now = [1000.0]
    protocol = Protocol(output_rate=12000, clock=lambda: now[0])
    protocol.audio_compression = "none"
    protocol.handle_binary(b"\x02" + b"\x00\x00" * 1200)
    now[0] = 1002.0
    block = protocol.handle_binary(b"\x02" + b"\x00\x00" * 1200)[0]
    assert block.timestamp == datetime.fromtimestamp(1001.9, tz=timezone.utc)
    assert protocol.last_audio_end_epoch == pytest.approx(1002.0)


def test_unknown_binary_frames_are_ignored():
    protocol = Protocol()
    assert protocol.handle_binary(b"") == []
    assert protocol.handle_binary(b"\x03payload") == []
    assert protocol.handle_binary(b"\x09payload") == []


def test_client_messages():
    protocol = Protocol(output_rate=8000, hd_output_rate=48000)
    assert protocol.handshake_message("openwebrx-client") == (
        "SERVER DE CLIENT client=openwebrx-client type=receiver"
    )
    assert protocol.connection_properties_message() == {
        "type": "connectionproperties",
        "params": {"output_rate": 8000, "hd_output_rate": 48000},
    }
    assert Protocol.select_profile_message("a|b") == {
        "type": "selectprofile",
        "params": {"profile": "a|b"},
    }
    protocol.set_modulation("usb")
    protocol.set_squelch("off")
    protocol.offset_frequency = 1234
    message = protocol.demod_message()
    assert message["type"] == "dspcontrol"
    params = message["params"]
    assert params["mod"] == "usb"
    assert params["low_cut"] == 150
    assert params["high_cut"] == 2750
    assert params["offset_freq"] == 1234
    assert params["squelch_level"] == -150
    assert Protocol.start_message() == {"type": "dspcontrol", "action": "start"}


def test_modes_from_server_override_default_bandpass():
    protocol = Protocol()
    protocol.handle_text(
        json.dumps(
            {
                "type": "modes",
                "value": [
                    {
                        "modulation": "nfm",
                        "name": "FM",
                        "bandpass": {"low_cut": -5000, "high_cut": 5000},
                    }
                ],
            }
        )
    )
    protocol.set_modulation("nfm")
    assert protocol.low_cut == -5000
    assert protocol.high_cut == 5000


def test_explicit_filter_is_not_overridden_by_mode_change():
    protocol = Protocol()
    protocol.set_filter(-1000, 2000)
    protocol.set_modulation("am")
    assert protocol.low_cut == -1000
    assert protocol.high_cut == 2000


def test_iq_mode_uses_the_full_band_default():
    protocol = Protocol()
    protocol.set_modulation("iq")
    assert (protocol.low_cut, protocol.high_cut) == (0, 48000)

    protocol = Protocol()
    protocol.handle_text(
        json.dumps(
            {
                "type": "modes",
                "value": [
                    {
                        "modulation": "iq",
                        "name": "IQ",
                        "bandpass": {"low_cut": 0, "high_cut": 48000},
                    }
                ],
            }
        )
    )
    protocol.set_modulation("iq")
    assert (protocol.low_cut, protocol.high_cut) == (0, 48000)


def test_iq_mode_decodes_type_6_as_complex_samples():
    protocol = Protocol(hd_output_rate=48000)
    protocol.set_modulation("iq")
    protocol.audio_compression = "none"
    payload = struct.pack("<4h", 100, -200, 300, -400)
    events = protocol.handle_binary(b"\x06" + payload)
    assert len(events) == 1
    block = events[0]
    assert isinstance(block, IQBlock)
    assert block.pcm == payload
    assert block.channels == 2
    assert block.samples == 2
    assert block.sample_rate == 48000
    assert block.duration == pytest.approx(2 / 48000)
    assert block.values == (
        complex(100 / 32767.0, -200 / 32767.0),
        complex(300 / 32767.0, -400 / 32767.0),
    )


def test_iq_timestamps_advance_by_sample_count():
    now = [1000.0]
    protocol = Protocol(hd_output_rate=48000, clock=lambda: now[0])
    protocol.set_modulation("iq")
    protocol.audio_compression = "none"
    first = protocol.handle_binary(b"\x06" + b"\x00\x00" * 2 * 4800)[0]
    assert first.timestamp == datetime.fromtimestamp(999.9, tz=timezone.utc)
    assert first.sample_rate == 48000
    now[0] = 1000.1
    second = protocol.handle_binary(b"\x06" + b"\x00\x00" * 2 * 4800)[0]
    assert (second.timestamp - first.timestamp).total_seconds() == pytest.approx(0.1)


def test_stream_move_is_reported_only_while_a_stream_is_active():
    protocol = Protocol()
    _config(
        protocol,
        sdr_id="s",
        profile_id="p",
        center_freq=100000000,
        samp_rate=2000000,
    )
    # A config change before the demodulator starts is this client's own
    # tuning, or the initial handshake, and is not a move.
    assert not any(
        isinstance(event, StreamMoved)
        for event in _config(protocol, fft_size=4096)
    )

    protocol.begin_stream()
    events = _config(protocol, center_freq=145000000)
    moved = [event for event in events if isinstance(event, StreamMoved)]
    assert len(moved) == 1
    assert moved[0].reason == "centre"
    assert moved[0].previous_center_frequency == 100000000
    assert moved[0].center_frequency == 145000000
    assert moved[0].previous_profile_id == "p"
    assert moved[0].profile_id == "p"

    events = _config(
        protocol,
        profile_id="q",
        center_freq=430000000,
        samp_rate=500000,
    )
    moved = [event for event in events if isinstance(event, StreamMoved)]
    assert len(moved) == 1
    assert moved[0].reason == "profile"
    assert moved[0].profile_id == "q"


def test_stream_move_waits_for_a_complete_new_config():
    protocol = Protocol()
    _config(
        protocol,
        sdr_id="s",
        profile_id="p",
        center_freq=100000000,
        samp_rate=2000000,
    )
    protocol.begin_stream()

    # The server first sends a partial config with the identity removed.
    events = _config(protocol, sdr_id="s", profile_id="q", center_freq=None, samp_rate=None)
    assert not any(isinstance(event, StreamMoved) for event in events)
    events = _config(protocol, center_freq=145000000, samp_rate=2000000)
    moved = [event for event in events if isinstance(event, StreamMoved)]
    assert len(moved) == 1
    assert moved[0].reason == "profile"

    protocol.end_stream()
    assert not any(
        isinstance(event, StreamMoved)
        for event in _config(protocol, center_freq=435000000)
    )


def test_a_non_identity_config_change_is_not_a_stream_move():
    protocol = Protocol()
    _config(
        protocol,
        sdr_id="s",
        profile_id="p",
        center_freq=100000000,
        samp_rate=2000000,
    )
    protocol.begin_stream()
    events = _config(protocol, fft_size=4096, audio_compression="none")
    assert not any(isinstance(event, StreamMoved) for event in events)
