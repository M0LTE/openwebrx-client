# SPDX-License-Identifier: AGPL-3.0-or-later
"""Exceptions raised by the client."""


class OpenWebRXError(Exception):
    """Base class for all client errors."""


class ConnectionFailed(OpenWebRXError):
    """The server could not be reached, or the handshake failed."""


class ProtocolError(OpenWebRXError):
    """The server sent something the client could not understand."""


class ServerBusy(OpenWebRXError):
    """The server said it is busy or does not want this client."""

    def __init__(self, reason: str):
        self.reason = reason
        super().__init__(reason)


class TuningError(OpenWebRXError):
    """The requested frequency is not covered by an available profile."""
