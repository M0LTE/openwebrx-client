# SPDX-License-Identifier: AGPL-3.0-or-later
import json
import struct
import threading
import time

import pytest
from websockets.sync.server import serve

import openwebrx_client.client as client_module
from openwebrx_client import AudioBlock, Client, IQBlock, Reconnected, Reconnecting, ServerBusy


def _config(profile="p"):
    return json.dumps(
        {
            "type": "config",
            "value": {
                "sdr_id": "s",
                "profile_id": profile,
                "center_freq": 100000000,
                "samp_rate": 2000000,
                "fft_size": 4,
                "fft_compression": "none",
                "audio_compression": "none",
            },
        }
    )


def _profiles():
    return json.dumps(
        {"type": "profiles", "value": [{"id": "s|p", "name": "test profile"}]}
    )


def _audio_frame():
    return b"\x02" + struct.pack("<1200h", *([0] * 1200))


def _iq_frame():
    values = [1000, -1000] * 1200
    return b"\x06" + struct.pack("<2400h", *values)


class FakeReceiver:
    def __init__(self, busy=False):
        self.busy = busy
        self.connections = 0
        self.modulations = []
        self.started = threading.Event()
        self.server = serve(self._handler, "127.0.0.1", 0)
        self.port = self.server.socket.getsockname()[1]
        self.thread = threading.Thread(target=self.server.serve_forever, daemon=True)

    def __enter__(self):
        self.thread.start()
        return self

    def __exit__(self, exc_type, exc, traceback):
        self.server.shutdown()
        self.thread.join(timeout=2)

    def _handler(self, connection):
        self.connections += 1
        try:
            handshake = connection.recv(timeout=5)
            if not isinstance(handshake, str) or not handshake.startswith("SERVER DE CLIENT"):
                return
            if self.busy:
                connection.send(json.dumps({"type": "backoff", "reason": "Too many clients"}))
                connection.close()
                return
            connection.send("CLIENT DE SERVER server=openwebrx version=test")
            connection.send(_config())
            connection.send(_profiles())
            params = {}
            for message in connection:
                if not isinstance(message, str):
                    continue
                payload = json.loads(message)
                if payload.get("type") == "dspcontrol" and payload.get("action") == "start":
                    modulation = params.get("mod", "nfm")
                    self.modulations.append(modulation)
                    connection.send(_iq_frame() if modulation == "iq" else _audio_frame())
                    self.started.set()
                    if self.connections == 1:
                        time.sleep(0.1)
                        connection.close()
                        return
                elif payload.get("type") == "dspcontrol":
                    params.update(payload.get("params", {}))
                elif payload.get("type") == "selectprofile":
                    connection.send(_config())
        except Exception:
            pass


def test_server_busy_is_reported(tmp_path, monkeypatch):
    with FakeReceiver(busy=True) as receiver:
        client = Client("http://127.0.0.1:{}/".format(receiver.port))
        with pytest.raises(ServerBusy):
            client.connect()
        client.close()


def test_reconnect_resumes_with_backoff(tmp_path, monkeypatch):
    monkeypatch.setattr(client_module, "BACKOFF_START", 0.1)
    monkeypatch.setattr(client_module, "BACKOFF_MAX", 0.2)
    monkeypatch.setattr(client_module, "BACKOFF_STABLE_SECONDS", 0.0)

    with FakeReceiver() as receiver:
        client = Client("http://127.0.0.1:{}/".format(receiver.port))
        client.connect()
        client.set_squelch("off")
        client.set_frequency(100000000)

        audio = 0
        reconnecting = None
        reconnected = None
        for event in client.events():
            if isinstance(event, AudioBlock):
                audio += 1
            elif isinstance(event, Reconnecting):
                reconnecting = event
            elif isinstance(event, Reconnected):
                reconnected = event
            if audio >= 2:
                break
        client.close()

    assert receiver.connections == 2
    assert audio == 2
    assert reconnecting is not None
    assert reconnecting.delay == pytest.approx(0.1)
    assert reconnected is not None


def test_reconnect_restores_iq_mode(monkeypatch):
    monkeypatch.setattr(client_module, "BACKOFF_START", 0.1)
    monkeypatch.setattr(client_module, "BACKOFF_MAX", 0.2)
    monkeypatch.setattr(client_module, "BACKOFF_STABLE_SECONDS", 0.0)

    with FakeReceiver() as receiver:
        client = Client("http://127.0.0.1:{}/".format(receiver.port))
        client.connect()
        client.set_modulation("iq")
        client.set_squelch("off")
        client.set_frequency(100000000)

        iq = 0
        reconnected = None
        deadline = time.time() + 5
        for event in client.events():
            if isinstance(event, IQBlock):
                iq += 1
            elif isinstance(event, Reconnected):
                reconnected = event
            if iq >= 2 or time.time() > deadline:
                break
        client.close()

    assert receiver.connections == 2
    assert receiver.modulations == ["iq", "iq"]
    assert iq == 2
    assert reconnected is not None


def test_backoff_grows_when_reconnects_keep_dropping(monkeypatch):
    client = Client("http://127.0.0.1:1/")
    monkeypatch.setattr(client, "_reconnect", lambda: None)
    monkeypatch.setattr(client, "_sleep", lambda delay: False)
    monkeypatch.setattr(client, "_close_socket", lambda: None)

    delays = []
    for _ in range(4):
        # Each new connection drops again straight away.
        for event in client._recover("dropped"):
            if isinstance(event, Reconnecting):
                delays.append(event.delay)
    assert delays == [10.0, 20.0, 40.0, 80.0]

    client._connected_at = time.time() - client_module.BACKOFF_STABLE_SECONDS
    events = list(client._recover("dropped"))
    assert events[0].delay == 10.0
