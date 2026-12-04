# SPDX-License-Identifier: AGPL-3.0-or-later
"""A synchronous OpenWebRX and OpenWebRX+ client."""

from __future__ import annotations

import json
import time
import urllib.error
import urllib.request
from collections import deque
from datetime import datetime, timezone
from typing import Deque, Iterable, List, Optional
from urllib.parse import urljoin, urlsplit, urlunsplit

from websockets.exceptions import ConnectionClosed
from websockets.sync.client import connect as ws_connect

from .errors import (
    ConnectionFailed,
    OpenWebRXError,
    ProtocolError,
    ServerBusy,
    TuningError,
)
from .events import Notice, Reconnected, Reconnecting
from .protocol import (
    DEFAULT_HD_OUTPUT_RATE,
    DEFAULT_OUTPUT_RATE,
    Profile,
    Protocol,
)

BACKOFF_START = 10.0
BACKOFF_MAX = 300.0
BACKOFF_STABLE_SECONDS = 60.0


def websocket_url(url: str) -> str:
    """Turn a receiver page URL into its websocket URL.

    ``https://host/`` becomes ``wss://host/ws/`` and a receiver installed in a
    subdirectory keeps that subdirectory.
    """
    text = url.strip()
    if "://" not in text:
        text = "https://" + text
    parts = urlsplit(text)
    if parts.scheme in ("https", "wss"):
        scheme = "wss"
    elif parts.scheme in ("http", "ws"):
        scheme = "ws"
    else:
        raise ValueError("unsupported URL scheme: {}".format(parts.scheme))
    path = parts.path or "/"
    if not path.endswith("/"):
        path += "/"
    if not path.endswith("/ws/"):
        path += "ws/"
    return urlunsplit((scheme, parts.netloc, path, "", ""))


def status_url(url: str) -> str:
    text = url.strip()
    if "://" not in text:
        text = "https://" + text
    parts = urlsplit(text)
    scheme = "https" if parts.scheme in ("https", "wss") else "http"
    path = parts.path or "/"
    if path.endswith("/ws/"):
        path = path[:-3]
    elif not path.endswith("/"):
        path += "/"
    root = urlunsplit((scheme, parts.netloc, path, "", ""))
    return urljoin(root, "status.json")


class Client:
    """A client for one OpenWebRX or OpenWebRX+ receiver.

    The public API is synchronous.  Call :meth:`connect`, configure the
    receiver, then iterate over :meth:`events`.  A new connection is opened
    automatically after a dropped connection, with a backoff starting at ten
    seconds and capped at five minutes.
    """

    def __init__(
        self,
        url: str,
        output_rate: int = DEFAULT_OUTPUT_RATE,
        hd_output_rate: int = DEFAULT_HD_OUTPUT_RATE,
        client_name: str = "openwebrx-client",
        connect_timeout: float = 15.0,
        on_notice=None,
    ) -> None:
        self.url = url
        self.ws_url = websocket_url(url)
        self.client_name = client_name
        self.connect_timeout = float(connect_timeout)
        self.output_rate = int(output_rate)
        self.hd_output_rate = int(hd_output_rate)

        self.protocol = Protocol(self.output_rate, self.hd_output_rate)
        self._ws = None
        self._ws_context = None
        self._pending: Deque[object] = deque()
        self._closing = False
        self._dsp_started = False
        self._profile: Optional[Profile] = None
        self.frequency: Optional[int] = None
        self._backoff = BACKOFF_START
        self._connected_at = 0.0
        self._last_message_epoch = 0.0
        self._on_notice = on_notice

    # ------------------------------------------------------------------
    # Connection

    def connect(self) -> "Client":
        try:
            self._open_and_wait()
        except ServerBusy:
            self.close()
            raise
        except OpenWebRXError:
            self.close()
            raise
        except Exception as exc:
            self.close()
            raise ConnectionFailed(str(exc)) from exc
        self._connected_at = time.time()
        return self

    def _open_and_wait(self) -> None:
        self._closing = False
        self._open_socket()
        self._send_text(Protocol.handshake_message(self.client_name))
        self._send_json(self.protocol.connection_properties_message())
        self._wait_for_initial()
        self._apply_status()

    def _open_socket(self) -> None:
        options = {
            "max_size": None,
            "open_timeout": self.connect_timeout,
            "close_timeout": 2,
            # The browser does not send keepalive pings, and some receivers
            # do not answer them.  The audio stream itself is the keepalive.
            "ping_interval": None,
        }
        try:
            try:
                # websockets 17 and later return the context manager rather
                # than an already connected socket.
                context = ws_connect(self.ws_url, legacy=False, **options)
            except TypeError:
                context = ws_connect(self.ws_url, **options)
            self._ws_context = context
            self._ws = context.__enter__()
        except Exception as exc:
            self._close_socket()
            raise ConnectionFailed("cannot connect to {}: {}".format(self.ws_url, exc)) from exc

    def _wait_for_initial(self) -> None:
        deadline = time.monotonic() + self.connect_timeout
        while True:
            if self._initial_complete():
                return
            remaining = deadline - time.monotonic()
            if remaining <= 0:
                raise ConnectionFailed("timed out waiting for the receiver's configuration")
            try:
                self._receive_one(min(remaining, 1.0))
            except TimeoutError:
                continue
            except (ConnectionClosed, OSError) as exc:
                raise ConnectionFailed("connection closed during handshake: {}".format(exc)) from exc

    def _initial_complete(self) -> bool:
        handshake = self.protocol.handshake
        config = self.protocol.config
        return bool(
            handshake
            and config.get("center_freq") is not None
            and config.get("samp_rate") is not None
            and self.protocol.profiles
            and self.protocol.profiles_received
        )

    def _fetch_status(self) -> Optional[dict]:
        request = urllib.request.Request(
            status_url(self.url),
            headers={"User-Agent": "{}/{}".format(self.client_name, "0.1")},
        )
        try:
            with urllib.request.urlopen(request, timeout=10) as response:
                if response.status != 200:
                    return None
                return json.loads(response.read().decode("utf-8", "replace"))
        except (urllib.error.URLError, OSError, ValueError, json.JSONDecodeError):
            return None

    def _apply_status(self) -> None:
        status = self._fetch_status()
        if isinstance(status, dict):
            self.protocol.apply_status(status)

    # ------------------------------------------------------------------
    # Configuration

    @property
    def profiles(self) -> List[Profile]:
        return list(self.protocol.profiles)

    @property
    def profile(self) -> Optional[Profile]:
        return self.protocol.profile

    @property
    def config(self) -> dict:
        return dict(self.protocol.config)

    @property
    def server_name(self) -> Optional[str]:
        return self.protocol.server_name

    @property
    def server_version(self) -> Optional[str]:
        return self.protocol.server_version

    @property
    def audio_rate(self) -> int:
        return self.protocol.output_rate

    @property
    def hd_audio_rate(self) -> int:
        return self.protocol.hd_output_rate

    @property
    def modulation(self) -> str:
        return self.protocol.modulation

    @property
    def audio_compression(self) -> str:
        """The coding the receiver is sending: ``adpcm`` or ``none``."""
        return self.protocol.audio_compression

    @property
    def filter(self):
        return self.protocol.low_cut, self.protocol.high_cut

    @property
    def squelch(self) -> int:
        return self.protocol.squelch_level

    def profile_for_frequency(self, frequency: int) -> Optional[Profile]:
        return self.protocol.profile_for_frequency(int(frequency))

    def select_profile(self, profile) -> Profile:
        if self._ws is None:
            raise OpenWebRXError("not connected")
        target = self.protocol.resolve_profile(profile)
        current = self.protocol.profile
        if current is not None and current.id == target.id:
            self._profile = current
            return current

        self._send_json(Protocol.select_profile_message(target.id))
        deadline = time.monotonic() + self.connect_timeout
        while True:
            config = self.protocol.config
            if (
                config.get("sdr_id") == target.sdr_id
                and config.get("profile_id") == target.profile_id
                and config.get("center_freq") is not None
                and config.get("samp_rate") is not None
            ):
                break
            remaining = deadline - time.monotonic()
            if remaining <= 0:
                raise ProtocolError("timed out selecting profile {}".format(target.name))
            try:
                self._receive_one(min(remaining, 1.0))
            except TimeoutError:
                continue
            except (ConnectionClosed, OSError) as exc:
                raise ConnectionFailed("connection closed while selecting profile") from exc

        self._profile = self.protocol.profile
        self._dsp_started = False
        if self.frequency is not None and self._profile is not None and not self._profile.covers(self.frequency):
            self.frequency = None
        return self._profile

    def set_frequency(self, frequency: int) -> None:
        """Tune to an absolute frequency in Hz.

        A profile that covers the frequency is selected automatically.  The
        receiver's SDR centre frequency is not changed; only the demodulator
        offset within the profile is used.
        """
        frequency = int(frequency)
        if frequency <= 0:
            raise TuningError("frequency must be positive")
        current = self.protocol.profile
        if current is None or not current.covers(frequency):
            target = self.protocol.profile_for_frequency(frequency)
            if target is None:
                raise TuningError(
                    "frequency {} Hz is outside every available profile".format(frequency)
                )
            if current is None or target.id != current.id:
                current = self.select_profile(target)
        if current.center_frequency is None:
            raise TuningError("the selected profile has no centre frequency")
        self.set_offset_frequency(frequency - current.center_frequency)
        self.frequency = frequency

    def set_offset_frequency(self, offset: int) -> None:
        offset = int(offset)
        current = self.protocol.profile
        if current is not None and current.sample_rate is not None:
            if abs(offset) > current.sample_rate // 2:
                raise TuningError(
                    "offset {} Hz is outside the profile's {:.3f} MHz span".format(
                        offset, current.sample_rate / 1e6
                    )
                )
        self.protocol.offset_frequency = offset
        self._send_params_if_running()

    def set_modulation(self, modulation: str) -> None:
        self.protocol.set_modulation(str(modulation))
        self._send_params_if_running()

    def set_filter(self, low_cut: int, high_cut: int) -> None:
        self.protocol.set_filter(int(low_cut), int(high_cut))
        self._send_params_if_running()

    def set_squelch(self, level) -> None:
        self.protocol.set_squelch(level)
        self._send_params_if_running()

    def squelch_off(self) -> None:
        self.set_squelch("off")

    # ------------------------------------------------------------------
    # Events

    def _ensure_dsp_started(self) -> None:
        if self._dsp_started:
            return
        if self._ws is None:
            raise OpenWebRXError("not connected")
        self._send_json(self.protocol.demod_message())
        self._send_json(Protocol.start_message())
        self._dsp_started = True
        self.protocol.begin_stream()

    def _send_params_if_running(self) -> None:
        if self._dsp_started and self._ws is not None:
            self._send_json(self.protocol.demod_message())

    def events(self) -> Iterable[object]:
        """Yield audio, waterfall, S-meter and connection events forever."""
        self._ensure_dsp_started()
        while not self._closing:
            while self._pending:
                yield self._pending.popleft()
            if self._closing:
                return
            try:
                message = self._ws.recv(timeout=1.0)
            except TimeoutError:
                continue
            except (ConnectionClosed, OSError) as exc:
                if self._closing:
                    return
                reason = str(exc) or exc.__class__.__name__
                try:
                    yield from self._recover(reason)
                except ServerBusy:
                    self.close()
                    raise
                continue
            try:
                events = self._dispatch(message)
            except ServerBusy:
                self.close()
                raise
            for event in events:
                if isinstance(event, Notice) and self._on_notice is not None:
                    self._on_notice(event)
                yield event

    def _dispatch(self, message) -> List[object]:
        if isinstance(message, str):
            events = self.protocol.handle_text(message)
        else:
            events = self.protocol.handle_binary(message)
        self._last_message_epoch = time.time()
        return events

    def _recover(self, reason: str) -> Iterable[object]:
        last_audio_end = self.protocol.last_audio_end_epoch
        uptime = time.time() - self._connected_at
        if uptime >= BACKOFF_STABLE_SECONDS:
            self._backoff = BACKOFF_START

        self._close_socket()
        self._dsp_started = False

        while not self._closing:
            delay = self._backoff
            yield Reconnecting(delay=delay, reason=reason)
            if self._sleep(delay):
                return
            try:
                self._reconnect()
            except ServerBusy:
                raise
            except OpenWebRXError as exc:
                reason = str(exc)
                self._backoff = min(self._backoff * 2.0, BACKOFF_MAX)
                continue
            except Exception as exc:
                reason = str(exc) or exc.__class__.__name__
                self._backoff = min(self._backoff * 2.0, BACKOFF_MAX)
                continue

            # A connection that then stays up for BACKOFF_STABLE_SECONDS
            # resets this; one that drops quickly waits longer next time.
            self._backoff = min(self._backoff * 2.0, BACKOFF_MAX)
            self._connected_at = time.time()
            gap = (
                max(0.0, time.time() - last_audio_end)
                if last_audio_end is not None
                else 0.0
            )
            yield Reconnected(gap_seconds=gap, timestamp=datetime.now(timezone.utc))
            return

    def _reconnect(self) -> None:
        saved_profile_id = self._profile.id if self._profile is not None else None
        saved_frequency = self.frequency
        saved_offset = self.protocol.offset_frequency
        saved_modulation = self.protocol.modulation
        saved_low_cut = self.protocol.low_cut
        saved_high_cut = self.protocol.high_cut
        saved_filter_explicit = self.protocol.filter_explicit
        saved_squelch = self.protocol.squelch_level

        self.protocol = Protocol(self.output_rate, self.hd_output_rate)
        self._pending.clear()
        try:
            self._open_socket()
            self._send_text(Protocol.handshake_message(self.client_name))
            self._send_json(self.protocol.connection_properties_message())
            self._wait_for_initial()
            self._apply_status()

            target = None
            if saved_profile_id is not None:
                for profile in self.protocol.profiles:
                    if profile.id == saved_profile_id:
                        target = profile
                        break
            if target is None and saved_frequency is not None:
                target = self.protocol.profile_for_frequency(saved_frequency)
            if target is None and self.protocol.profiles:
                target = self.protocol.profiles[0]
            if target is not None:
                self.select_profile(target)
            self.protocol.set_modulation(saved_modulation)
            if saved_filter_explicit:
                self.protocol.set_filter(saved_low_cut, saved_high_cut)
            else:
                self.protocol.low_cut = saved_low_cut
                self.protocol.high_cut = saved_high_cut
            self.protocol.set_squelch(saved_squelch)
            if saved_frequency is not None:
                self.set_frequency(saved_frequency)
            else:
                self.protocol.offset_frequency = saved_offset
            self._ensure_dsp_started()
        except Exception:
            self._close_socket()
            raise

    def _sleep(self, delay: float) -> bool:
        deadline = time.monotonic() + delay
        while not self._closing:
            remaining = deadline - time.monotonic()
            if remaining <= 0:
                return False
            time.sleep(min(remaining, 0.25))
        return True

    # ------------------------------------------------------------------
    # Sending and shutdown

    def _send_text(self, text: str) -> None:
        if self._ws is None:
            raise OpenWebRXError("not connected")
        self._ws.send(text)

    def _send_json(self, payload: dict) -> None:
        self._send_text(json.dumps(payload, separators=(",", ":")))

    def _receive_one(self, timeout: float) -> None:
        message = self._ws.recv(timeout=timeout)
        for event in self._dispatch(message):
            self._pending.append(event)

    def _close_socket(self) -> None:
        self.protocol.end_stream()
        if self._ws_context is not None:
            try:
                self._ws_context.__exit__(None, None, None)
            except Exception:
                pass
        self._ws_context = None
        self._ws = None

    def close(self) -> None:
        self._closing = True
        self._close_socket()

    def __enter__(self) -> "Client":
        return self.connect()

    def __exit__(self, exc_type, exc, traceback) -> None:
        self.close()
