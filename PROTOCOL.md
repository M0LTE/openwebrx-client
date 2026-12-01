# The OpenWebRX websocket protocol

This is what the client uses. It was read from the OpenWebRX and OpenWebRX+
sources, then checked against a live OpenWebRX+ receiver (version v1.2.132).
Everything below is what the browser does; the two projects agree except where
noted.

The upstream sources are AGPL-3.0-or-later:

- OpenWebRX, https://github.com/jketterl/openwebrx
- OpenWebRX+, https://github.com/luarvique/openwebrx

The relevant files are `htdocs/openwebrx.js`, `htdocs/lib/AudioEngine.js` and
`owrx/connection.py` in both projects, and `owrx/dsp.py`, `csdr/chain/*.py`,
`csdr/src/lib/adpcm.cpp` and `pycsdr` for the audio path.

## Connecting

The browser opens `ws://host/ws/` or `wss://host/ws/` under the receiver's URL.
For a receiver installed at `https://host/openwebrx/` the path is
`wss://host/openwebrx/ws/`. The websocket carries text (JSON and the handshake)
and binary frames.

The first text message from the client is the handshake:

```
SERVER DE CLIENT client=openwebrx.js type=receiver
```

The direction in the name is not a typo. The client sends `SERVER DE CLIENT`
and the server answers:

```
CLIENT DE SERVER server=openwebrx version=v1.2.132
```

The `client` value is only informational; `type=receiver` selects the receiver
connection, as opposed to `type=map`. This client sends
`client=openwebrx-client`.

Immediately after the handshake the browser sends:

```json
{"type": "connectionproperties",
 "params": {"output_rate": 12000, "hd_output_rate": 48000}}
```

`output_rate` is the rate the server should generate normal audio at. The
browser at a 48 kHz audio context picks 12000, the lowest value in its accepted
8000 to 12000 Hz range. `hd_output_rate` is used by the HD modes (WFM, BCFM)
and is 48000 in the browser. The server resamples the demodulator output to
these rates. The client can ask for another rate; the server accepts it.

The browser does not send websocket keepalive pings. The test receiver did not
answer pings sent by this client, so the client does not send them either; the
audio stream is its own keepalive. The server may send pings, and any normal
websocket library answers them.

The server then sends its configuration, profile list, mode list and other
state. `config` messages are partial: merge each `value` into the current
dictionary, and treat a JSON `null` as removal of that key. The useful keys
are:

- `sdr_id`, `profile_id`, `center_freq`, `samp_rate`, `start_freq`,
  `start_offset_freq`
- `fft_size`, `fft_compression`, `audio_compression`
- `start_mod`, `initial_squelch_level`, `squelch_auto_margin`, `tuning_step`
- `allow_center_freq_changes` (OpenWebRX+)

`profiles` contains a list of profiles:

```json
{"type": "profiles",
 "value": [{"id": "sdr-uuid|profile-uuid", "name": "6m (51MHz centre)"}]}
```

The id is the SDR id and the profile id joined with a vertical bar. That is
what `selectprofile` takes. The websocket message does not contain the profile
frequency. `GET /status.json` does:

```json
{"sdrs": [{"name": "6m", "profiles": [
    {"name": "(51MHz centre)", "center_freq": 51000000, "sample_rate": 2000000}]}]}
```

The displayed name is the SDR name and the profile name joined with a space.
The frequency range is `center_freq` plus or minus half of `sample_rate`.
Stock OpenWebRX and OpenWebRX+ both expose `/status.json`.

`modes` lists the available demodulators with their default bandpass, for
example:

```json
{"type": "modes", "value": [
  {"modulation": "nfm", "name": "FM", "bandpass": {"low_cut": -4000, "high_cut": 4000}},
  {"modulation": "usb", "name": "USB", "bandpass": {"low_cut": 150, "high_cut": 2750}}]}
```

`features` reports which optional decoders the server has. `receiver_details`
has the receiver name, location and similar display data. `secondary_config`,
`bookmarks`, `dial_frequencies`, `bands`, `clients`, `cpuusage`,
`temperature`, `battery`, `metadata` and `secondary_demod` are display
features and are not needed for audio.

## Choosing a profile and tuning

To switch profiles:

```json
{"type": "selectprofile", "params": {"profile": "sdr-uuid|profile-uuid"}}
```

The server stops the old DSP chain and sends a new `config` with the new
`sdr_id`, `profile_id`, `center_freq` and `samp_rate`. It may first send a
partial config in which `center_freq` and `samp_rate` are null.

To start the demodulator, send its parameters and then the start action:

```json
{"type": "dspcontrol",
 "params": {"mod": "nfm", "low_cut": -4000, "high_cut": 4000,
            "offset_freq": -340000, "squelch_level": -150}}
{"type": "dspcontrol", "action": "start"}
```

The browser sends its changed parameters first and the start action after
them. The server creates the DSP manager when it sees the first `dspcontrol`
message, so parameters sent before `start` are kept. After a profile change
the DSP is stopped and must be started again with the same two messages.

- `mod` is the modulation name from `modes`: `nfm`, `am`, `usb`, `lsb`, `cw`,
  `sam`, `wfm`, `bcfm`, `iq`, and the digital names such as `dmr`, `ft8` and
  so on. Unknown names are passed through to the server, which validates them.
- `offset_freq` is the demodulator offset from the profile's `center_freq`, in
  Hz. For 50.660 MHz in a profile centred on 51.000 MHz it is -340000.
- `low_cut` and `high_cut` are the audio filter edges in Hz, relative to the
  demodulated channel. They may be null to disable the filter.
- `squelch_level` is in dB. The browser's default and its "off" value are both
  -150. Lower values keep the squelch open; a signal must be above the level
  to open it.

OpenWebRX+ additionally understands:

```json
{"type": "setfrequency", "params": {"frequency": 50660000}}
```

This moves the shared SDR centre frequency and is only accepted when the
receiver's `allow_center_freq_changes` is true. Stock OpenWebRX ignores it.
This client does not use it: tuning is done with `offset_freq`, so other
listeners are not moved.

## Binary frames

Every binary websocket message starts with one type byte:

| Type | Contents |
| ---- | -------- |
| 0x01 | FFT / waterfall row |
| 0x02 | normal audio |
| 0x03 | secondary demodulator FFT |
| 0x04 | HD audio |
| 0x06 | HD stereo audio (OpenWebRX+) |

Types 0x05 and above 0x06 were not observed. The type byte is not part of the
payload.

The audio and FFT payloads are either uncompressed or ADPCM compressed. The
choice comes from `config.audio_compression` and `config.fft_compression`,
whose values are `"adpcm"` or `"none"`. OpenWebRX and OpenWebRX+ default both
to `adpcm`.

## ADPCM audio

The audio codec is IMA ADPCM with a sync header. The ADPCM nibble arithmetic
is the standard IMA variant, with the 89-entry step table and the 16-entry
index adjustment table. The framing is not standard:

```
"SYNC" | int16le step_index | int16le predictor | 1001 data bytes
```

The two 16-bit values are the encoder state at the start of the block. The
data bytes each hold two samples, low nibble first. The next block starts with
another `SYNC` after exactly 1001 data bytes, so a block is 1009 bytes in
total.

The 1001 figure is worth stating explicitly. The encoder's counter is set to
1000 at a sync, but the browser's decoder checks the counter after decoding
each byte and only then decrements it. The first data byte after the header is
therefore followed by 1000 more before the next sync. Any decoder that assumes
1000 bytes will lose sync on the following block. This client ports the
browser decoder rather than the encoder's comment.

The decoder state persists across websocket messages. A single websocket
message may contain part of a block, one block, or several blocks; the
`SYNC` search and the block counter make the boundaries independent of the
message boundaries. After a lost connection the decoder must be reset, because
the next connection starts a new encoder at step index 0 and predictor 0.

One subtlety in the browser code: `step` and `step_index` are separate
variables. A nibble adjusts `step_index` first, then uses the previous `step`
for the difference, then updates `step` from the new index. That is equivalent
to the standard algorithm as long as the state is continuous. At a sync the
header restores `step_index` and `predictor` but not `step`; in a continuous
stream `step` already equals the table entry for that index. The first block
after a reset starts with `step` 0, which only affects its first nibble. This
client follows the browser exactly, including that detail, so its PCM matches
the browser sample for sample.

For normal audio (type 0x02) the block is mono. For HD audio (type 0x04) it is
also mono. HD stereo (type 0x06, used by OpenWebRX+ for BCFM) has eight bytes
of state after `SYNC`:

```
"SYNC" | int16le left_index | int16le left_predictor |
         int16le right_index | int16le right_predictor | 1001 byte pairs
```

Each byte pair holds a left byte and a right byte, low nibble first. There
are 1001 byte pairs in a block, and the browser decodes two bytes per counter
step.

ADPCM blocks are typically around 2000 samples. The server chunks the stream
into websocket messages of varying size, so do not rely on a fixed message
length.

When `audio_compression` is `none`, the type 0x02 payload is raw signed 16-bit
little-endian mono PCM at `output_rate`. Type 0x04 is raw mono PCM at
`hd_output_rate`, and type 0x06 is raw interleaved stereo PCM at
`hd_output_rate`.

## Sample rates

- Normal audio is generated at the client's `output_rate`, default 12000 Hz
  on this client and in a typical browser.
- HD audio is generated at the client's `hd_output_rate`, default 48000 Hz.
  This applies to WFM and BCFM.
- The server does not send an audio sample rate in the stream. Use the rate
  you requested, and use `hd_output_rate` for types 0x04 and 0x06.
- The rate can change after a profile change. A recorder should start a new
  file when it does.

## S-meter

The S-meter arrives as text, not as a binary frame:

```json
{"type": "smeter", "value": 8.02e-06}
```

The value is linear power from the server's squelch and S-meter module. The
browser converts it with `10 * log10(value)` and displays the result in dB.
A value of zero is possible and maps to minus infinity. Readings arrive about
once per second. They are not timestamped; the client timestamps them on
arrival.

## Waterfall

Type 0x01 carries one FFT row. The row covers the whole SDR sample rate,
centred on the profile's `center_freq`:

```
start_frequency = center_freq - samp_rate / 2
end_frequency   = center_freq + samp_rate / 2
bin_width       = samp_rate / fft_size
```

Bin 0 is the lowest frequency. The server applies `FftSwap` after the FFT, so
the bins run from negative to positive frequency in increasing order. Bin `i`
is centred on `start_frequency + (i + 0.5) * bin_width`.

`fft_size` comes from `config.fft_size` (16384 on the test receiver). A row is
`fft_size` values, one per bin.

### Uncompressed FFT

With `fft_compression` `none`, the payload is `fft_size` little-endian 32-bit
floats, in dB. The values come from the server's log power stage, which adds
-70 dB before sending, so they are already dB values rather than linear power.

### Compressed FFT

With `fft_compression` `adpcm`, the payload is a single `FftAdpcmEncoder`
frame. It has no `SYNC` word and is not the same framing as the audio:

```
10 padding samples (5 bytes) | fft_size samples (fft_size / 2 bytes)
```

Each decoded 16-bit value is `dB * 100`. The encoder resets its ADPCM state at
the start of every frame. The first ten decoded values are padding, deliberately
filled with the first bin's value so that the codec's initial garbage is
discarded. Decode the lot, drop the first ten values, and divide the rest by
100. The browser does exactly this:

```javascript
fft_codec.reset()
const i16 = fft_codec.decode(payload)
for (let i = 0; i < i16.length; i++) level[i] = i16[i + 10] / 100
```

The FFT frames are sent as separate websocket messages. Rows arrive at the
receiver's `fft_fps` rate; the test receiver sent about twenty per second.

## Receiver messages that change what the client should do

- `backoff`: `{"type": "backoff", "reason": "Too many clients"}`. The server
  is refusing clients. Stop and tell the user; do not reconnect immediately.
- `sdr_error`: the SDR device failed or no device is available. OpenWebRX+
  may select another device and continue; stock OpenWebRX shows the message
  and stops the demodulator. Treat it as a notice and allow the normal
  reconnect logic to decide.
- `demodulator_error`: the requested demodulator could not be started.
- `log_message`: a human-readable server message, sometimes about a locked
  profile. OpenWebRX+ sends "This profile is locked, keeping current profile"
  when a profile needs the magic key.
- `secondary_demod`: decoded data from a digital voice or data mode. Not used
  by this client.

## Differences between OpenWebRX and OpenWebRX+

- `setfrequency` is an OpenWebRX+ extension. Stock OpenWebRX ignores it.
- OpenWebRX+ adds `txcontrol`, chat (`sendmessage`/`chat_message`), locked
  profiles with a magic key, and a bot ban for clients that change profiles
  too often. This client does not use any of them, and does not change
  profiles in a loop.
- OpenWebRX+ can send type 0x06 HD stereo audio for BCFM. Stock OpenWebRX
  sends type 0x04 HD mono audio for WFM.
- OpenWebRX+ sends a `bands` message for its bandplan display. Stock
  OpenWebRX does not.
- The handshake, config, profile selection, `dspcontrol`, S-meter and
  waterfall formats are the same in both.

## Timestamps

The protocol carries no timestamps for audio, FFT rows or the S-meter. The
client can only use the local arrival time.

This client estimates the time of the first sample of an audio block from the
arrival time of the first block of a stream: subtract the block's duration
from the time the first block arrived, then advance a sample clock for later
blocks. The estimate therefore includes one-way network latency and server
scheduling. `index.csv` records 250 ms as the accuracy of the first-sample
time; the true value is usually better than that on a local network and worse
on a congested one. The live check in `REPORT.md` includes the measured
residuals.

S-meter and waterfall timestamps are the arrival times, with a similar
uncertainty. After a reconnection the audio clock starts again, and the
recorder starts a new file. If the audio stops for more than a second without
a reconnection, the client treats it as a gap, starts a new sample clock and
the recorder starts a new file.
