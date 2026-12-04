# SPDX-License-Identifier: AGPL-3.0-or-later
"""A Python client for OpenWebRX and OpenWebRX+ receivers."""

from .client import Client, websocket_url
from .demod import FmFlatDemodulator, float_to_pcm16
from .errors import (
    ConnectionFailed,
    OpenWebRXError,
    ProtocolError,
    ServerBusy,
    TuningError,
)
from .events import (
    AudioBlock,
    ConfigChanged,
    IQBlock,
    Notice,
    ProfilesChanged,
    Reconnected,
    Reconnecting,
    SMeterReading,
    StreamMoved,
    WaterfallRow,
)
from .protocol import Profile

__version__ = "0.2.0"

__all__ = [
    "AudioBlock",
    "Client",
    "ConfigChanged",
    "ConnectionFailed",
    "FmFlatDemodulator",
    "IQBlock",
    "Notice",
    "OpenWebRXError",
    "Profile",
    "ProfilesChanged",
    "ProtocolError",
    "Reconnected",
    "Reconnecting",
    "SMeterReading",
    "ServerBusy",
    "StreamMoved",
    "TuningError",
    "WaterfallRow",
    "float_to_pcm16",
    "websocket_url",
]
