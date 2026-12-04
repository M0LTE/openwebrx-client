# openwebrx-client

A small Python client and command line recorder for [OpenWebRX](https://github.com/jketterl/openwebrx) and [OpenWebRX+](https://github.com/luarvique/openwebrx) receivers.

It speaks the receiver's websocket protocol directly. There is no browser, no audio device and no resampling: the audio you get is the PCM the server's chain produced, at the rate the server generated it. It can also record the receiver's complex IQ and demodulate it locally when a mode with de-emphasis is not what you want. Audio and IQ are ADPCM-compressed by default; see Audio modes and IQ for what that costs and how to avoid it.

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

Record two minutes of OpenWebRX+ complex IQ; the WAV has I in the left channel and Q in the right:

```
openwebrx-rec https://sdr.example.org/ --freq 50.660M --mod iq \
    --squelch off --duration 120 --out recordings
```

The receiver sends IQ as ADPCM by default. That adds quantisation noise to I and Q, and so to the phase. Add `--require-uncompressed-iq` to stop unless the receiver is configured to send it uncompressed; see Audio modes and IQ.

Record the same two minutes as flat FM audio, demodulated locally from that IQ with no de-emphasis, no audio filter and no AGC:

```
openwebrx-rec https://sdr.example.org/ --freq 50.660M --demod fm-flat \
    --squelch off --duration 120 --out recordings
```

`--demod fm-flat` records the `iq` mode, so it sets the modulation itself and rejects `--mod` if it names something else. For measuring a transmitter's audio response, use `--demod fm-flat`: it is the discriminator output, and the receiver's own NFM, WFM and BCFM chains always apply a de-emphasis and band limit that a listener cannot turn off. Record `--mod iq` when you want to choose your own discriminator or analysis filter.

The recorder writes:

- `YYYYMMDDTHHMMSSZ_50.660MHz_nfm.wav`: signed 16-bit PCM at the received sample rate, split at the requested length. A new file is started after every reconnection, and after any gap longer than a second; audio is never joined across a gap.
- `YYYYMMDDTHHMMSSZ_50.660MHz_iq.wav`: with `--mod iq`, two-channel signed 16-bit PCM at 48 kHz, I and Q, in place of the audio file.
- `YYYYMMDDTHHMMSSZ_50.660MHz_iq_fmflat.wav`: with `--demod fm-flat`, mono signed 16-bit flat FM audio at 48 kHz. Full scale is 24000 Hz of deviation, so a steady 1000 Hz deviation is about 1365 counts.
- `index.csv`: one line per WAV file with the UTC time of the first sample, the estimated worst-case accuracy of that time over the file, the measured sample-clock drift, the exact sample count, rate, channels and the settings. `gap_before_s` is the silence before the file started. IQ and flat FM files use the same columns; their modulation column is `iq`.
- `smeter.csv`: one S-meter reading per second, with the server's raw linear value and the same value in dB.
- `*.waterfall.csv`: with `--waterfall`, rows around the tuned frequency. The first line describes the crop, then each row has the UTC time, frequency span, bin width and the dB values.

Each WAV file is re-anchored to the wall clock from the arrival time of its first block, so the receiver's sample-clock drift does not accumulate from one file to the next. `utc_accuracy_ms` is the 250 ms arrival-time uncertainty plus the drift measured within that file, and `drift_ppm` is the measured drift. A file shorter than five seconds is too short to separate drift from arrival jitter, so its `drift_ppm` is 0 and its accuracy stays at 250 ms.

The WAV header is updated about once a second while a file is open, so a killed process leaves a readable file with at most the last second of samples missing from its declared length. A `.wav.json` sidecar beside the file carries the index metadata until the index line is written. On the next start in the same output directory the recorder repairs each unindexed WAV from its actual length, adds the missing index line and removes the sidecar. Files written by an older version have no sidecar and are not recovered.

`--duration` stops after that many seconds of audio, not counting connection setup. `--list` opens one short websocket connection so it can show the profile ids that `--profile` accepts.

If another listener changes the profile or the receiver centre frequency while a recording is running, the recorder closes the current file, writes its index line, prints one line naming the old and new tuning and stops. It does not retune. The other listener chose the new tuning on a shared receiver, and moving the receiver back would take it from them; the frequency you asked for may not be in the profile they selected.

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

`events()` also yields `WaterfallRow`, `SMeterReading`, `Notice`, `StreamMoved`, `Reconnecting` and `Reconnected`. Audio blocks carry `pcm` (signed 16-bit little-endian), `sample_rate`, `channels`, a UTC `timestamp` for the first sample and the `received_at` arrival time. Waterfall rows carry the dB levels and enough information to map every bin to a frequency. `StreamMoved` reports a profile or centre-frequency change made by another listener while the stream is running.

With `iq` selected, the complex blocks arrive as `IQBlock` instead. They carry the raw interleaved I/Q `pcm`, `sample_rate`, `timestamp` and `received_at`, and `values` gives the samples as complex numbers with 1.0 equal to the server's full scale. The server's AGC normalises the amplitude, so use the phase, not the level. Unless the receiver has `audio_compression` set to `none`, the samples have been through IMA ADPCM, which quantises I and Q independently and adds noise to the phase; see Audio modes and IQ. A demodulated example:

```python
from openwebrx_client import Client, FmFlatDemodulator, IQBlock

with Client("https://sdr.example.org/") as client:
    client.select_profile("6m (51MHz centre)")
    client.set_modulation("iq")
    client.set_frequency(50_660_000)
    client.squelch_off()
    demod = FmFlatDemodulator(client.hd_audio_rate)
    for event in client.events():
        if isinstance(event, IQBlock):
            audio = demod.process(event.values)
            print(event.timestamp, len(audio), demod.hz_per_unit)
```

`FmFlatDemodulator` output is in units of its `full_scale_hz`, which defaults to half the sample rate: at 48 kHz, 1.0 is 24000 Hz of deviation. It has no de-emphasis, no audio filter and no AGC, and `dc_block=True` adds an optional one-pole DC block.

Useful methods:

- `client.profiles` and `client.select_profile(name_or_id)`
- `client.set_frequency(hz)` and `client.set_offset_frequency(hz)`
- `client.set_modulation("nfm")`, or `"iq"` for complex baseband
- `set_filter(low, high)`, `set_squelch(db)` and `client.squelch_off()`
- `client.config` for the latest server configuration
- `client.audio_compression` for the coding the receiver is sending, `adpcm` or `none`

A profile is selected automatically when `set_frequency` needs one, as long as the receiver advertises a profile covering the frequency. Frequencies outside every profile raise `TuningError`; the client does not move the receiver's SDR centre.

The client reconnects after a dropped connection with a delay that starts at ten seconds and doubles to a maximum of five minutes. A `backoff` message from the server is different: the server is refusing clients, so the client stops and raises `ServerBusy` rather than knocking again.

## Audio modes and IQ

On OpenWebRX+ the `iq` mode is the only undemodulated output. It delivers 48 kHz complex baseband as two channels after the channel selector and its complex AGC; it is not raw SDR-rate IQ. The AGC only scales amplitude, so no processing in the IQ path rotates or filters the phase, and the absolute level is not calibrated. The samples themselves are compressed by default: OpenWebRX and OpenWebRX+ set `audio_compression` to `adpcm`, which quantises I and Q independently and adds noise to both, including the phase. The decoded phase is therefore intact only to the ADPCM noise floor, not bit-exact. Uncompressed IQ arrives only when the receiver operator sets `audio_compression` to `none`. The websocket protocol has no per-client compression request: `audio_compression` is a receiver-wide setting outside the client-writable DSP properties, so this client cannot ask for it. `openwebrx-rec` prints which coding the receiver is sending, and `--require-uncompressed-iq` stops an IQ recording unless it is uncompressed. The selector's default 0 to 48000 Hz bandpass is all-pass at 48 kHz; `--filter` narrows it before the AGC. `openwebrx-rec --mod iq` writes the I/Q as a stereo WAV at 48 kHz. Keep `hd_output_rate` at 48000 for `iq`.

`FmFlatDemodulator` and `--demod fm-flat` turn that IQ into flat FM audio: a plain phase-difference discriminator, with no de-emphasis, no audio filter and no AGC, plus an optional DC block in the library. The output rate is the IQ rate, and 1.0 is 24000 Hz of deviation at 48 kHz. Use this route for measuring a transmitter's audio response; the receiver's own NFM, WFM and BCFM chains always apply a de-emphasis and band limit that a listener cannot turn off. Record `--mod iq` instead if you want to choose your own discriminator, filter or analysis method. A one-sample phase difference is not quite a perfect differentiator: a modulating tone at f reads sin(pi f / fs) / (pi f / fs) of its true deviation, which at 48 kHz is -0.06 dB at 3 kHz and -0.6 dB at 10 kHz.

With no carrier, the discriminator output of band noise is white, not rising: the familiar 6 dB per octave FM noise slope is what noise on a carrier does. The absence of the NFM edges at 300 Hz and 3.7 kHz is the useful check on a noise-only recording.

AM, SAM and SSB have AGC that a listener also cannot turn off; the AGC profiles and the WFM time constant are server settings.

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
