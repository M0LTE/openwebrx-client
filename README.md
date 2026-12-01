# openwebrx-client

A small Python client and command line recorder for [OpenWebRX](https://github.com/jketterl/openwebrx) and [OpenWebRX+](https://github.com/luarvique/openwebrx) receivers.

It speaks the receiver's websocket protocol directly. There is no browser, no audio device and no resampling: the audio you get is the PCM the server sent, at the rate the server generated it.

## Install

```
python3 -m pip install .
```

That installs the library and the `openwebrx-rec` command. Python 3.10 or later is required, and the only runtime dependency is `websockets`.

For work on the source, install it in a virtual environment:

```
python3 -m venv .venv
. .venv/bin/activate
pip install -e .
```

Tests run locally with `pytest`.

## Command line

List the profiles and their frequency ranges:

```
openwebrx-rec https://sdr.example.org/ --list
```

Record 50.660 MHz NFM with the squelch open, using the defaults of ten minute files and no waterfall:

```
openwebrx-rec https://sdr.example.org/ --freq 50.660M --mod nfm --squelch off --out recordings
```

Record two minutes of 7.074 MHz USB with a 150 to 2750 Hz filter, a waterfall CSV, and files split every 60 seconds:

```
openwebrx-rec https://sdr.example.org/ --freq 7.074M --mod usb --filter 150:2750 \
    --duration 120 --split 60 --waterfall --out recordings
```

Filter edges can be negative, so put a leading minus attached to the option: `--filter=-4000:4000`.

The recorder writes:

- `YYYYMMDDTHHMMSSZ_50.660MHz_nfm.wav`: signed 16-bit PCM at the received sample rate, split at the requested length. A new file is started after every reconnection, and after any gap longer than a second; audio is never joined across a gap.
- `index.csv`: one line per WAV file with the UTC time of the first sample, the estimated accuracy of that time, the exact sample count, rate, channels and the settings. `gap_before_s` is the silence before the file started.
- `smeter.csv`: one S-meter reading per second, with the server's raw linear value and the same value in dB.
- `*.waterfall.csv`: with `--waterfall`, rows around the tuned frequency. The first line describes the crop, then each row has the UTC time, frequency span, bin width and the dB values.

`--duration` stops after that many seconds of audio, not counting connection setup. `--list` opens one short websocket connection so it can show the profile ids that `--profile` accepts.

## Library

```python
from openwebrx_client import AudioBlock, Client

with Client("https://sdr.example.org/") as client:
    client.select_profile("6m (51MHz centre)")
    client.set_modulation("nfm")
    client.set_frequency(50_660_000)
    client.set_squelch("off")
    for event in client.events():
        if isinstance(event, AudioBlock):
            print(event.timestamp, event.samples, event.sample_rate)
```

`events()` also yields `WaterfallRow`, `SMeterReading`, `Notice`, `Reconnecting` and `Reconnected`. Audio blocks carry `pcm` (signed 16-bit little-endian), `sample_rate`, `channels`, a UTC `timestamp` for the first sample and the `received_at` arrival time. Waterfall rows carry the dB levels and enough information to map every bin to a frequency.

Useful methods:

- `client.profiles` and `client.select_profile(name_or_id)`
- `client.set_frequency(hz)` and `client.set_offset_frequency(hz)`
- `client.set_modulation("nfm")`, `set_filter(low, high)`, `set_squelch(db)`
- `client.squelch_off()`
- `client.config` for the latest server configuration

A profile is selected automatically when `set_frequency` needs one, as long as the receiver advertises a profile covering the frequency. Frequencies outside every profile raise `TuningError`; the client does not move the receiver's SDR centre.

The client reconnects after a dropped connection with a delay that starts at ten seconds and doubles to a maximum of five minutes. A `backoff` message from the server is different: the server is refusing clients, so the client stops and raises `ServerBusy` rather than knocking again.

## Audio modes

On OpenWebRX+ the `iq` mode is the only undemodulated output. It delivers 48 kHz complex baseband as two channels after the channel selector and an AGC; it is not raw SDR-rate IQ. `openwebrx-rec --mod iq` writes it as a stereo WAV. No mode gives flat FM audio: NFM always uses its fixed de-emphasis and band-limit FIR, and WFM and BCFM always use the configured de-emphasis (50 microseconds by default). A listener cannot turn either off. AM, SAM and SSB have AGC that a listener also cannot turn off; the AGC profiles and the WFM time constant are server settings.

## Being a polite client

These are other people's receivers.

- Use one audio connection per process. The waterfall arrives on the same connection, so it costs the receiver nothing extra.
- Do not poll `--list` in a loop, and do not run several recorders against the same receiver from one machine.
- Honour `backoff`. The client stops when the receiver says it is busy or does not want the connection.
- Reconnects are deliberately slow. Do not reduce the backoff to get around a receiver that is full.
- The handshake identifies this client as `openwebrx-client`.
- Record only what you need, and remember that the receiver pays for the bandwidth.

## Credits

The protocol was worked out from the OpenWebRX and OpenWebRX+ sources, in particular their websocket handling and browser JavaScript. Both are licensed under the GNU Affero General Public License. The ADPCM and FFT decoding in this package is a port of their client-side code; see `PROTOCOL.md` for the details.

This package is licensed under the GNU Affero General Public License, version 3 or later. See `LICENSE`.
