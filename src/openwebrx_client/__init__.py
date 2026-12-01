# SPDX-License-Identifier: AGPL-3.0-or-later
"""A Python client for OpenWebRX and OpenWebRX+ receivers."""

from .client import Client, websocket_url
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
    Notice,
    ProfilesChanged,
    Reconnected,
    Reconnecting,
    SMeterReading,
    WaterfallRow,
)
from .protocol import Profile

__version__ = "0.1.0"

__all__ = [
    "AudioBlock",
    "Client",
    "ConfigChanged",
    "ConnectionFailed",
    "Notice",
    "OpenWebRXError",
    "Profile",
    "ProfilesChanged",
    "ProtocolError",
    "Reconnected",
    "Reconnecting",
    "SMeterReading",
    "ServerBusy",
    "TuningError",
    "WaterfallRow",
    "websocket_url",
]
