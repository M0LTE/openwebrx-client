# The OpenWebRX websocket protocol

This is what the client uses. It was read from the OpenWebRX and OpenWebRX+ sources, then checked against a live OpenWebRX+ receiver (version v1.2.132). Everything below is what the browser does; the two projects agree except where noted.

The upstream sources are AGPL-3.0-or-later:

- OpenWebRX, https://github.com/jketterl/openwebrx
- OpenWebRX+, https://github.com/luarvique/openwebrx

The relevant files are `htdocs/openwebrx.js`, `htdocs/lib/AudioEngine.js` and `owrx/connection.py` in both projects, and `owrx/dsp.py`, `csdr/chain/*.py`, `csdr/src/lib/adpcm.cpp` and `pycsdr` for the audio path.

## Connecting

The browser opens `ws://host/ws/` or `wss://host/ws/` under the receiver's URL. For a receiver installed at `https://host/openwebrx/` the path is `wss://host/openwebrx/ws/`. The websocket carries text (JSON and the handshake) and binary frames.

The first text message from the client is the handshake:

```
SERVER DE CLIENT client=openwebrx.js type=receiver
```

The direction in the name is not a typo. The client sends `SERVER DE CLIENT` and the server answers:

```
CLIENT DE SERVER server=openwebrx version=v1.2.132
```

The `client` value is only informational; `type=receiver` selects the receiver connection, as opposed to `type=map`. This client sends `client=openwebrx-client`.

Immediately after the handshake the browser sends:

```json
{"type": "connectionproperties",
 "params": {"output_rate": 12000, "hd_output_rate": 48000}}
```

`output_rate` is the rate the server should generate normal audio at. The browser at a 48 kHz audio context picks 12000, the lowest value in its accepted 8000 to 12000 Hz range. `hd_output_rate` is used by the HD modes (WFM, BCFM) and is 48000 in the browser. The server resamples the demodulator output to these rates. The client can ask for another rate; the server accepts it.

The browser does not send websocket keepalive pings. The test receiver did not answer pings sent by this client, so the client does not send them either; the audio stream is its own keepalive. The server may send pings, and any normal websocket library answers them.

The server then sends its configuration, profile list, mode list and other state. `config` messages are partial: merge each `value` into the current dictionary, and treat a JSON `null` as removal of that key. The useful keys are:

- `sdr_id`, `profile_id`, `center_freq`, `samp_rate`, `start_freq`, `start_offset_freq`
- `fft_size`, `fft_compression`, `audio_compression`
- `start_mod`, `initial_squelch_level`, `squelch_auto_margin`, `tuning_step`
- `allow_center_freq_changes` (OpenWebRX+)

`profiles` contains a list of profiles:

```json
{"type": "profiles",
 "value": [{"id": "sdr-uuid|profile-uuid", "name": "6m (51MHz centre)"}]}
```

The id is the SDR id and the profile id joined with a vertical bar. That is what `selectprofile` takes. The websocket message does not contain the profile frequency. `GET /status.json` does:

```json
{"sdrs": [{"name": "6m", "profiles": [
    {"name": "(51MHz centre)", "center_freq": 51000000, "sample_rate": 2000000}]}]}
```

The displayed name is the SDR name and the profile name joined with a space. The frequency range is `center_freq` plus or minus half of `sample_rate`. Stock OpenWebRX and OpenWebRX+ both expose `/status.json`.

`modes` lists the available demodulators with their default bandpass, for example:

```json
{"type": "modes", "value": [
  {"modulation": "nfm", "name": "FM", "bandpass": {"low_cut": -4000, "high_cut": 4000}},
  {"modulation": "usb", "name": "USB", "bandpass": {"low_cut": 150, "high_cut": 2750}}]}
```

`features` reports which optional decoders the server has. `receiver_details` has the receiver name, location and similar display data. `secondary_config`, `bookmarks`, `dial_frequencies`, `bands`, `clients`, `cpuusage`, `temperature`, `battery`, `metadata` and `secondary_demod` are display features and are not needed for audio.

## Choosing a profile and tuning

To switch profiles:

```json
{"type": "selectprofile", "params": {"profile": "sdr-uuid|profile-uuid"}}
```

The server stops the old DSP chain and sends a new `config` with the new `sdr_id`, `profile_id`, `center_freq` and `samp_rate`. It may first send a partial config in which `center_freq` and `samp_rate` are null.

To start the demodulator, send its parameters and then the start action:

```json
{"type": "dspcontrol",
 "params": {"mod": "nfm", "low_cut": -4000, "high_cut": 4000,
            "offset_freq": -340000, "squelch_level": -150}}
{"type": "dspcontrol", "action": "start"}
```

The browser sends its changed parameters first and the start action after them. The server creates the DSP manager when it sees the first `dspcontrol` message, so parameters sent before `start` are kept. After a profile change the DSP is stopped and must be started again with the same two messages.

- `mod` is the modulation name from `modes`: `nfm`, `am`, `usb`, `lsb`, `cw`, `sam`, `wfm`, `bcfm`, `iq`, and the digital names such as `dmr`, `ft8` and so on. Unknown names are passed through to the server, which validates them.
- `offset_freq` is the demodulator offset from the profile's `center_freq`, in Hz. For 50.660 MHz in a profile centred on 51.000 MHz it is -340000.
- `low_cut` and `high_cut` are the audio filter edges in Hz, relative to the demodulated channel. They may be null to disable the filter.
- `squelch_level` is in dB. The browser's default and its "off" value are both -150. Lower values keep the squelch open; a signal must be above the level to open it.

OpenWebRX+ additionally understands:

```json
{"type": "setfrequency", "params": {"frequency": 50660000}}
```

This moves the shared SDR centre frequency and is only accepted when the receiver's `allow_center_freq_changes` is true. Stock OpenWebRX ignores it. This client does not use it: tuning is done with `offset_freq`, so other listeners are not moved.

## Binary frames

Every binary websocket message starts with one type byte:

| Type | Contents |
| ---- | -------- |
| 0x01 | FFT / waterfall row |
| 0x02 | normal audio |
| 0x03 | secondary demodulator FFT |
| 0x04 | HD audio |
| 0x06 | HD stereo audio (OpenWebRX+), or interleaved I/Q in `iq` mode |

Types 0x05 and above 0x06 were not observed. The type byte is not part of the payload. Type 0x06 is the same frame whether it carries broadcast FM stereo or I/Q; the client knows which from the modulation it selected.

The audio and FFT payloads are either uncompressed or ADPCM compressed. The choice comes from `config.audio_compression` and `config.fft_compression`, whose values are `"adpcm"` or `"none"`. OpenWebRX and OpenWebRX+ default both to `adpcm`.

## ADPCM audio

The audio codec is IMA ADPCM with a sync header. The ADPCM nibble arithmetic is the standard IMA variant, with the 89-entry step table and the 16-entry index adjustment table. The framing is not standard:

```
"SYNC" | int16le step_index | int16le predictor | 1001 data bytes
```

The two 16-bit values are the encoder state at the start of the block. The data bytes each hold two samples, low nibble first. The next block starts with another `SYNC` after exactly 1001 data bytes, so a block is 1009 bytes in total.

The 1001 figure is worth stating explicitly. The encoder's counter is set to 1000 at a sync, but the browser's decoder checks the counter after decoding each byte and only then decrements it. The first data byte after the header is therefore followed by 1000 more before the next sync. Any decoder that assumes 1000 bytes will lose sync on the following block. This client ports the browser decoder rather than the encoder's comment.

The decoder state persists across websocket messages. A single websocket message may contain part of a block, one block, or several blocks; the `SYNC` search and the block counter make the boundaries independent of the message boundaries. After a lost connection the decoder must be reset, because the next connection starts a new encoder at step index 0 and predictor 0.

One subtlety in the browser code: `step` and `step_index` are separate variables. A nibble adjusts `step_index` first, then uses the previous `step` for the difference, then updates `step` from the new index. That is equivalent to the standard algorithm as long as the state is continuous. At a sync the header restores `step_index` and `predictor` but not `step`; in a continuous stream `step` already equals the table entry for that index. The first block after a reset starts with `step` 0, which only affects its first nibble. This client follows the browser exactly, including that detail, so its PCM matches the browser sample for sample.

For normal audio (type 0x02) the block is mono. For HD audio (type 0x04) it is also mono. HD stereo (type 0x06, used by OpenWebRX+ for BCFM) has eight bytes of state after `SYNC`:

```
"SYNC" | int16le left_index | int16le left_predictor |
         int16le right_index | int16le right_predictor | 1001 byte pairs
```

Each byte pair holds a left byte and a right byte, low nibble first. There are 1001 byte pairs in a block, and the browser decodes two bytes per counter step.

ADPCM blocks are typically around 2000 samples. The server chunks the stream into websocket messages of varying size, so do not rely on a fixed message length.

When `audio_compression` is `none`, the type 0x02 payload is raw signed 16-bit little-endian mono PCM at `output_rate`. Type 0x04 is raw mono PCM at `hd_output_rate`, and type 0x06 is raw interleaved stereo PCM at `hd_output_rate`.

## Sample rates

- Normal audio is generated at the client's `output_rate`, default 12000 Hz on this client and in a typical browser.
- HD audio is generated at the client's `hd_output_rate`, default 48000 Hz. This applies to WFM and BCFM.
- `iq` is fixed at 48000 samples per second by the server's chain. The selector runs at the client's `hd_output_rate` for this mode, and the client audio chain then resamples from the mode's fixed 48000 Hz if the two differ. Keep `hd_output_rate` at 48000 for `iq`; other values mix the two rates in the upstream server.
- The server does not send an audio sample rate in the stream. Use the rate you requested, and use `hd_output_rate` for types 0x04 and 0x06.
- The rate can change after a profile change. A recorder should start a new file when it does.

## S-meter

The S-meter arrives as text, not as a binary frame:

```json
{"type": "smeter", "value": 8.02e-06}
```

The value is linear power from the server's squelch and S-meter module. The browser converts it with `10 * log10(value)` and displays the result in dB. A value of zero is possible and maps to minus infinity. Readings arrive about once per second. They are not timestamped; the client timestamps them on arrival.

## Waterfall

Type 0x01 carries one FFT row. The row covers the whole SDR sample rate, centred on the profile's `center_freq`:

```
start_frequency = center_freq - samp_rate / 2
end_frequency   = center_freq + samp_rate / 2
bin_width       = samp_rate / fft_size
```

Bin 0 is the lowest frequency. The server applies `FftSwap` after the FFT, so the bins run from negative to positive frequency in increasing order. Bin `i` is centred on `start_frequency + (i + 0.5) * bin_width`.

`fft_size` comes from `config.fft_size` (16384 on the test receiver). A row is `fft_size` values, one per bin.

### Uncompressed FFT

With `fft_compression` `none`, the payload is `fft_size` little-endian 32-bit floats, in dB. The values come from the server's log power stage, which adds -70 dB before sending, so they are already dB values rather than linear power.

### Compressed FFT

With `fft_compression` `adpcm`, the payload is a single `FftAdpcmEncoder` frame. It has no `SYNC` word and is not the same framing as the audio:

```
10 padding samples (5 bytes) | fft_size samples (fft_size / 2 bytes)
```

Each decoded 16-bit value is `dB * 100`. The encoder resets its ADPCM state at the start of every frame. The first ten decoded values are padding, deliberately filled with the first bin's value so that the codec's initial garbage is discarded. Decode the lot, drop the first ten values, and divide the rest by 100. The browser does exactly this:

```javascript
fft_codec.reset()
const i16 = fft_codec.decode(payload)
for (let i = 0; i < i16.length; i++) level[i] = i16[i + 10] / 100
```

The FFT frames are sent as separate websocket messages. Rows arrive at the receiver's `fft_fps` rate; the test receiver sent about twenty per second.

## Audio processing on the server

The line references below are pinned to these revisions:

| Label | Source | Revision |
| ----- | ------ | -------- |
| `OWRX+` | `luarvique/openwebrx` tag `1.2.132` | `e831e01` |
| `csdr+` | `luarvique/csdr` | `2684a5c` |
| `pycsdr+` | `luarvique/pycsdr` | `8a0b78c` |
| `OWRX` | `jketterl/openwebrx` `develop` | `640c5b0` |
| `csdr` | `jketterl/csdr` `0.19.0-dev` | `1f15b8c` |
| `pycsdr` | `jketterl/pycsdr` `0.19.0-dev` | `041986e` |

OpenWebRX+ 1.2.132 imports API that only exists in the luarvique forks, for example `NoiseFilter` in `csdr/chain/clientaudio.py:2`, so its DSP is the `csdr+` and `pycsdr+` pair. Stock OpenWebRX uses the jketterl `csdr` and `pycsdr` pair. The NFM filter coefficients and the signal flow are the same in both trees; the AGC implementation and the available AGC profiles differ, as noted below. The receiver in the live check reported v1.2.132.

### The NFM chain in order

The chain is constructed in `OWRX+ csdr/chain/analog.py:25-37` and inserted between the channel selector and the client audio chain in `OWRX+ owrx/dsp.py:39-70`. `_getDemodulator` builds it with the client's `output_rate` and the server's `nfm_agc_profile` (`OWRX+ owrx/dsp.py:605-607`). For NFM the selector output rate and the client audio input rate are both `output_rate` (`OWRX+ owrx/dsp.py:161-177`), so the demodulator, the FIR and the audio all run at that rate. The default is 12000 samples per second.

1. **Channel selector.** The selector is `OWRX+ csdr/chain/selector.py:90-113`. It applies a complex frequency shift (`.../selector.py:132-140`), decimates from the SDR sample rate to the output rate (`.../selector.py:10-40`), applies a complex FFT bandpass (`.../selector.py:115-117, 149-166`), and then an optional complex-power squelch (`.../selector.py:107-111, 145-147`). The bandpass cutoffs are the client's `low_cut` and `high_cut` divided by the output rate (`.../selector.py:159-166`); NFM defaults to -4000 and +4000 Hz (`OWRX+ owrx/modes.py:138`), with a 320 Hz transition at the output rate. This is the channel filter, not an audio filter. The squelch gates the complex signal before demodulation and is not part of the audio response.

2. **FM demodulation.** `FmDemod` is `csdr+ src/lib/fmdemod.cpp:39-49`. It takes the argument of each complex sample, differences it against the previous phase, wraps the difference into -pi to +pi, and divides by pi. The output is a floating-point discriminator signal where full scale is one pi of phase change per sample. It has no filter and no AGC.

3. **Hard limiter.** `Limit(Format.FLOAT)` is the second worker (`OWRX+ csdr/chain/analog.py:33`). The pycsdr wrapper defaults the amplitude limit to 1.0 (`pycsdr+ src/limit.cpp:7-14`), and the C++ limiter clamps to plus or minus that limit (`csdr+ src/lib/limit.cpp:35-38`). This is a clipper after the discriminator, not an audio AGC: it has no attack, decay or target, and it cannot be adjusted by a client.

4. **NFM de-emphasis and band limiting.** `NfmDeemphasis(sampleRate)` is the third worker (`OWRX+ csdr/chain/analog.py:34`). It is not an RC de-emphasis and has no time constant. It is a 79-tap FIR at 12000 samples per second (`csdr+ src/lib/deemphasis.cpp:55-83`, with the 12000 case at lines 64-65), using the coefficients in `csdr+ src/lib/predefined.h:77-79`. The design comment at `csdr+ src/lib/predefined.h:41-54` gives the target envelope: zero at DC, transition through 200 to 400 Hz, 0 dB from 400 to 3700 Hz, 0.1 (minus 20 dB) at 3700 Hz, and zero at Nyquist; the coefficients are normalized to 0 dB at 500 Hz. The FIR therefore contains both the low-frequency cutoff near 300 Hz and the high-frequency cutoff near 3.7 kHz. For rates without a dedicated table, `csdr+` chooses the nearest table (`csdr+ src/lib/deemphasis.cpp:72-81`); stock `csdr` throws `invalid sample rate` instead (`csdr src/lib/deemphasis.cpp:70-71`). WFM and BCFM use a different, one-pole de-emphasis with a time constant, described below.

5. **AGC.** The AGC is the fourth worker (`OWRX+ csdr/chain/analog.py:28-36`). It is an `Agc(Format.FLOAT)` with `setProfile(AgcProfile.SLOW)` from `nfm_agc_profile` (default `Slow`, `OWRX+ owrx/config/defaults.py:455-457`) and `setMaxGain(3)` (`OWRX+ csdr/chain/analog.py:30`). In `csdr+` the Slow profile is attack 0.005, decay 0.0001 and hang 600 samples (`pycsdr+ pycsdr/types.py:13-24`); the module defaults are reference 0.8, initial gain 1.0, maximum gain 65535 (overridden to 3 for NFM) and 100 samples of look-ahead (`csdr+ include/agc.hpp:60-71`). The loop computes the gain error from the look-ahead envelope (`csdr+ src/lib/agc.cpp:62-121`), multiplies the gain by `1 - attack` on a level increase, by `1 + decay` after the hang expires on a level decrease, clamps the gain, and clips the scaled sample to plus or minus 1.0 (`csdr+ src/lib/agc.cpp:153-164`). At 12000 samples per second the 1/e times are about 200 samples (16.7 ms) for attack and 10000 samples (0.83 s) for decay; the hang is 600 samples (50 ms) and the look-ahead is 100 samples (8.3 ms). The target is a peak amplitude of 0.8, about -1.9 dBFS. The AGC cannot be turned off by a client. The AGC profile names are server settings; `nfm_agc_profile` is in the read-only configuration layer (`OWRX+ owrx/dsp.py:475-495`) and is not among the client-writable properties (`OWRX+ owrx/dsp.py:455-470`). The available profiles are Slow, Laggy, Mid and Fast (`pycsdr+ pycsdr/types.py:13-17`); none is off. Stock OpenWebRX uses a fixed Slow profile with attack 0.01, decay 0.0001 and hang 600 (`pycsdr pycsdr/types.py:13-15`), and its AGC is the older alpha-beta implementation without look-ahead (`csdr src/lib/agc.cpp:33-98`).

6. **Client audio conversion, optional noise reduction and compression.** `ClientAudioChain` is `OWRX+ csdr/chain/clientaudio.py:50-70`. With `inputRate == clientRate` it adds no audio resampler; for NFM it adds only a float-to-short conversion (`.../clientaudio.py:41-42`). If the client enables `nr_enabled`, the converter adds a `NoiseFilter` before that conversion (`.../clientaudio.py:28-34`); the default is off (`OWRX+ owrx/dsp.py:504-505`). When `audio_compression` is `adpcm`, the chain appends `AdpcmEncoder(Format.SHORT, sync=True)` (`.../clientaudio.py:61-70`). The server sends the result as binary type 0x02 (`OWRX+ owrx/connection.py:492-493`). No audio resampling happens for NFM at the default 12000 rate: the 2 MHz to 12 kHz conversion is the complex selector decimator before the FM demodulator. If a client asks for a different `output_rate`, the selector and the whole NFM chain change to that rate; there is still no separate audio resampler. The ADPCM framing is described in the ADPCM audio section above.

The WFM and BCFM paths are different: WFM is `FmDemod` -> hard `Limit` -> `FractionalDecimator` from the fixed 192 kHz IF to 48 kHz -> one-pole `WfmDeemphasis` (`OWRX+ csdr/chain/analog.py:91-122`), and BCFM is `BCFmDemod` -> hard `Limit` -> `StereoFractionalDecimator` with the same tau (`.../analog.py:125-158`). Both have no AGC. WFM uses the configured `wfm_deemphasis_tau`, default 50 microseconds (`OWRX+ owrx/config/defaults.py:22`; `OWRX+ owrx/dsp.py:54`), not a client setting. The one-pole implementation computes `alpha = dt / tau + dt` in this revision (`csdr+ src/lib/deemphasis.cpp:39-51`), while its comment describes `dt / (tau + dt)`; the code as written is what runs. BCFM passes tau into the stereo decimator (`OWRX+ csdr/chain/analog.py:149-158`). Stock OpenWebRX has the same WFM blocks but a fixed 200 kHz IF decimator instead of 192 kHz, and no BCFM or IQ mode (`OWRX csdr/chain/analog.py:46-83`; `OWRX owrx/modes.py:120-137`).

### Predicted NFM response and the REPORT measurement

The FIR response can be evaluated directly from the 79 coefficients used by the 12000 Hz chain. The table below compares that filter, normalized to 1 kHz, with the band-noise measurement in `REPORT.md` on the `report` branch. The filter prediction does not include the selector bandpass, the AGC or ADPCM; the measured column includes all of them and the analysis.

| Frequency | FIR prediction relative to 1 kHz | REPORT.md measurement |
| --------- | -------------------------------- | --------------------- |
| 200 Hz | -23.4 dB | -21.3 dB |
| 300 Hz | -4.3 dB | -4.2 dB |
| 500 Hz | +1.5 dB | +1.5 dB |
| 1000 Hz | 0.0 dB | 0.0 dB |
| 1500 Hz | -1.6 dB | -2.1 dB |
| 2000 Hz | -3.4 dB | -4.3 dB |
| 2500 Hz | -5.9 dB | -7.0 dB |
| 3000 Hz | -9.2 dB | -10.7 dB |
| 3500 Hz | -14.3 dB | -16.3 dB |
| 4000 Hz | -45.3 dB | -27.2 dB |

The filter predicts the measured passband shape from 300 to 3500 Hz within about 2 dB, with a small extra rolloff toward 3.5 kHz that is consistent with the selector filter and the measurement. The 4 kHz numbers do not agree: the FIR predicts -45.3 dB but the recording measures -27.2 dB. The measurement is 18 dB above the filter stopband, and the flat approximately -27 dB level continues to 4.5, 5 and 5.5 kHz. That plateau is a floor in the measurement chain, most likely ADPCM quantisation or aliasing, not the FIR response. The code's intended cut is the -20 dB point at 3700 Hz and the zero at Nyquist. The measured response therefore confirms the de-emphasis and band-limit shape, but the REPORT.md value at 4 kHz should not be read as the filter's stopband depth.

### The iq path in detail

`iq` is an OpenWebRX+ mode (`OWRX+ owrx/modes.py:146`); stock OpenWebRX has no IQ mode. `_getDemodulator` maps it to `IqStream` (`OWRX+ owrx/dsp.py:662-664`), which is a `FixedAudioRateChain` and `HdStereo` at 48000 samples per second (`OWRX+ csdr/chain/analog.py:197-206`). The chain contains one worker, a complex AGC. Everything else that the IQ has been through happened in the selector before the demodulator. In order:

1. **Complex frequency shift.** The selector shifts by `-offset_freq / input_rate` (`OWRX+ csdr/chain/selector.py:132-140`). The tuned frequency ends up at 0 Hz, positive frequencies above it and negative below.

2. **Decimation to the selector rate.** The input is the SDR rate. For `iq`, `_getSelectorOutputRate` returns the client's `hd_output_rate`, because `IqStream` is `HdAudio` (`OWRX+ owrx/dsp.py:161-169`). With the default 48000 the selector runs at 48 kHz. The decimator is an integer `FirDecimate` with an anti-alias lowpass at half the output rate and a transition of 0.15 times the output rate, followed by a fractional decimator when the ratio is not an integer (`OWRX+ csdr/chain/selector.py:10-40`). At 48 kHz the complex channel is therefore flat to about 20 kHz and rolls off to the 24 kHz Nyquist edge. This is a lowpass after the shift, so it is symmetrical about the tuned frequency.

3. **Complex bandpass.** The mode's bandpass is 0 to 48000 Hz (`OWRX+ owrx/modes.py:146`). The selector divides the edges by the selector rate, giving 0 to 1.0, and builds a complex FIR bandpass with a 320 Hz transition at that rate (`OWRX+ csdr/chain/selector.py:115-118, 159-166`). The tap generator builds a real lowpass of width `(high - low) / 2` and shifts it by `(high + low) / 2` (`csdr+ src/lib/fir.cpp:181-205`). With the default edges the prototype cutoff is 0.5, whose windowed-sinc taps are exactly a delta at the centre, and the shift only alternates their sign. The default bandpass is therefore all-pass: it does not shape the IQ at all. A client that sends narrower `low_cut` and `high_cut` gets a normal complex bandpass, asymmetric around 0 Hz if the edges are asymmetric, and the filter runs before the AGC. Sending null edges removes the bandpass entirely (`OWRX+ owrx/dsp.py:244-251`).

4. **Squelch.** The selector's complex-power squelch sits after the bandpass and gates the complex signal before the AGC (`OWRX+ csdr/chain/selector.py:107-111, 145-147`). The browser's and this client's default is -150 dB, which leaves it open. A real squelch level would gate IQ to zero, so keep it off for IQ.

5. **Complex AGC.** `IqStream` constructs `Agc(Format.COMPLEX_FLOAT)` without calling `setProfile` (`OWRX+ csdr/chain/analog.py:197-206`), so the library defaults apply, not one of the named Slow/Laggy/Mid/Fast profiles: reference 0.8, attack 0.1, decay 0.001, hang 200 samples, maximum gain 65535, 100 samples of look-ahead and an initial gain of 1.0 (`csdr+ include/agc.hpp:62-69`). At 48 kHz the hang is 4.17 ms and the look-ahead 2.08 ms. The loop follows a running peak envelope (`csdr+ src/lib/agc.cpp:73-118`). The complex `scale` multiplies by the gain and, when the result would exceed unit magnitude, divides the whole complex value by its magnitude (`csdr+ src/lib/agc.cpp:172-177`). That is a positive real gain at every sample: it changes the amplitude and never the phase. The absolute level is meaningless, the phase is not. The AGC cannot be disabled from the client; none of the client-writable DSP properties controls it (`OWRX+ owrx/dsp.py:455-470`).

6. **Conversion and framing.** The complex float samples are converted to complex short by multiplying each component by 32767 and truncating (`csdr+ src/lib/converter.cpp:52-56`). `ClientAudioChain` then applies the stereo ADPCM encoder (`OWRX+ csdr/chain/clientaudio.py:14-26, 68-70`), so the IQ arrives as binary type 0x06: `SYNC`, four little-endian 16-bit state values (I step index and predictor, then Q), then 1001 pairs of bytes, exactly the HD stereo framing described above, with I in the place of left and Q in the place of right. With `audio_compression` `none` the payload is raw interleaved signed 16-bit I and Q instead. If the client's `hd_output_rate` is 48000 there is no resampler; the IQ blocks are exactly as the selector produced them.

The result is complex baseband at 48 kHz, centred on the tuned frequency, with the channel shape of the selector, an amplitude normalisation, and 16-bit and ADPCM quantisation. There is no demodulation, no de-emphasis, no audio filter and no audio AGC anywhere in the path. It is not raw SDR-rate IQ and not IQ from before the selector. A client-side phase-difference discriminator therefore sees the phase the selector delivered, but by default that phase has been through IMA ADPCM: the codec quantises I and Q independently and adds noise to both, so the phase is intact only to the codec's noise floor. The protocol gives a client no way to request uncompressed IQ. `audio_compression` is a receiver-wide setting in the read-only configuration layer, not one of the client-writable DSP properties, so only the receiver operator can set it to `none`; when it is `none` the type 0x06 payload is the raw interleaved 16-bit samples.

### Flat audio and undemodulated IQ

No mode offered to a web client gives flat, non-de-emphasised FM audio. `iq` is undemodulated, not flat audio: the client has to discriminate it itself, and this package's `FmFlatDemodulator` does that. The server-side details are above.

`empty` is not a useful audio or IQ path. `Empty` has no workers and its `setWriter` is a no-op (`OWRX+ csdr/chain/analog.py:172-180`). It is not in the mode list (`OWRX+ owrx/modes.py:136-146`; `EmptyMode` is defined at `.../modes.py:45` and is only used as the underlying mode of some digital service modes, for example `.../modes.py:220-238`). A custom client can send `mod: "empty"` because the validator accepts any lowercase name (`OWRX+ owrx/dsp.py:433-439`), but the chain produces no audio. It is not a raw path.

WFM and BCFM are also not flat. WFM is 48 kHz mono, type 0x04, with a 150 kHz channel (mode bandpass -75000 to +75000, `OWRX+ owrx/modes.py:139`), FM demodulation, a hard limiter, decimation from 192 kHz and the 50 microsecond one-pole de-emphasis; it has no AGC. BCFM is 48 kHz stereo, type 0x06, with no channel bandpass (`.../modes.py:145`), broadcast FM stereo demodulation, a hard limiter and the stereo decimator with the same tau; it also has no AGC. `audio_compression` and `hd_output_rate` change coding and rate only, not the de-emphasis. HD audio is a rate/marker path, not a bypass: `HdAudio` selects the hd output rate (`OWRX+ owrx/dsp.py:56-58`) and the WFM/BCFM chains above (`OWRX+ csdr/chain/analog.py:91-102, 125-135`).

Digital modes are not an independent audio path. A `DigitalMode` uses its underlying analog modulation (`OWRX+ owrx/modes.py:52-75`), so, for example, FT8 uses USB and the USB AGC and filter, while a service mode whose underlying mode is `empty` (CW Skimmer, ISM and similar, `.../modes.py:220-238, 278-405`) has no primary audio and feeds the secondary decoder from the selector output. There is no client-selectable digital mode that produces flat FM or raw IQ.

The client-writable DSP properties are exactly the validator keys in `OWRX+ owrx/dsp.py:455-470`: `output_rate`, `hd_output_rate`, `squelch_level`, `secondary_mod`, `low_cut`, `high_cut`, `offset_freq`, `mod`, `secondary_offset_freq`, `dmr_filter`, `audio_service_id`, `nr_enabled`, `nr_threshold` and `rig_transmit`. None of them controls de-emphasis, AGC or audio compression. `audio_compression`, `fft_compression`, `wfm_deemphasis_tau` and the three AGC profile names are server configuration in the read-only layer (`OWRX+ owrx/dsp.py:475-495`); the AGC profile controls are admin settings (`OWRX+ owrx/controllers/settings/decoding.py:36-50`). `nr_enabled` and `nr_threshold` only insert the optional `NoiseFilter` before compression. Setting `low_cut` or `high_cut` to null disables the selector bandpass, but it does not remove the NFM FIR or the WFM/BCFM de-emphasis. There is no protocol setting for an AGC bypass, a de-emphasis bypass or raw SDR-rate IQ.

### AM and SSB AGC

AM is `AmDemod` -> `DcBlock` -> `Agc` (`OWRX+ csdr/chain/analog.py:12-22`). SAM is `Afc` -> `RealPart` -> `DcBlock` -> `Agc` (`.../analog.py:183-194`). Both use the `am_agc_profile`, default `Slow`, set an initial gain of 200 and leave the maximum gain at the library default of 65535 (`OWRX+ owrx/config/defaults.py:456`; `.../analog.py:13-16, 184-187`). The Slow profile is attack 0.005, decay 0.0001 and hang 600 samples (`pycsdr+ pycsdr/types.py:14`), with the same 0.8 reference, 100-sample look-ahead and plus or minus 1.0 output clamp as NFM.

SSB (USB, LSB and CW) is `RealPart` -> `Agc` (`OWRX+ csdr/chain/analog.py:161-169`). It uses `ssb_agc_profile`, default `Fast`, with an initial gain of 1 and the same 65535 maximum (`OWRX+ owrx/config/defaults.py:455`; `.../analog.py:162-169`). The Fast profile is attack 0.01, decay 0.001 and hang 200 samples (`pycsdr+ pycsdr/types.py:17`). There is no de-emphasis in AM, SAM or SSB; their audio bandwidth is set by the selector bandpass (AM and SAM -4000 to +4000 Hz, USB 150 to 2750 Hz, LSB -2750 to -150 Hz and CW 700 to 900 Hz, `OWRX+ owrx/modes.py:140-143`). AGC cannot be turned off from the client for any of them; the profiles are server settings.

Stock OpenWebRX uses the same AM and SSB blocks, and it has no SAM, BCFM or IQ mode (`OWRX owrx/modes.py:120-137`). Its AGC choices are fixed: AM and NFM use Slow (attack 0.01, decay 0.0001, hang 600) and SSB uses the csdr defaults (attack 0.1, decay 0.001, hang 200) because no profile is set (`OWRX csdr/chain/analog.py:11-22, 25-37, 110-116`; `pycsdr pycsdr/types.py:13-15`; `csdr include/agc.hpp:60-65`). It has no AGC profile configuration. The stock AGC is the older alpha-beta form without the look-ahead (`csdr src/lib/agc.cpp:33-98`).

## Receiver messages that change what the client should do

- `backoff`: `{"type": "backoff", "reason": "Too many clients"}`. The server is refusing clients. Stop and tell the user; do not reconnect immediately.
- `sdr_error`: the SDR device failed or no device is available. OpenWebRX+ may select another device and continue; stock OpenWebRX shows the message and stops the demodulator. Treat it as a notice and allow the normal reconnect logic to decide.
- `demodulator_error`: the requested demodulator could not be started.
- `log_message`: a human-readable server message, sometimes about a locked profile. OpenWebRX+ sends "This profile is locked, keeping current profile" when a profile needs the magic key.
- `secondary_demod`: decoded data from a digital voice or data mode. Not used by this client.

## Differences between OpenWebRX and OpenWebRX+

- `setfrequency` is an OpenWebRX+ extension. Stock OpenWebRX ignores it.
- OpenWebRX+ adds `txcontrol`, chat (`sendmessage`/`chat_message`), locked profiles with a magic key, and a bot ban for clients that change profiles too often. This client does not use any of them, and does not change profiles in a loop.
- OpenWebRX+ can send type 0x06 HD stereo audio for BCFM. Stock OpenWebRX sends type 0x04 HD mono audio for WFM.
- OpenWebRX+ sends a `bands` message for its bandplan display. Stock OpenWebRX does not.
- The handshake, config, profile selection, `dspcontrol`, S-meter and waterfall formats are the same in both.

## Timestamps

The protocol carries no timestamps for audio, FFT rows or the S-meter. The client can only use the local arrival time.

This client estimates the time of the first sample of an audio block from the arrival time of the first block of a stream: subtract the block's duration from the time the first block arrived, then advance a sample clock for later blocks. The estimate therefore includes one-way network latency and server scheduling. The sample clock follows the receiver's own clock, which drifts against UTC. Each output WAV file is re-anchored from the arrival time of its first block, so the drift does not accumulate from file to file. `index.csv` records the 250 ms arrival-time accuracy plus the drift measured within the file; `drift_ppm` is that measured drift, and is 0 for files shorter than five seconds because arrival jitter and clock drift cannot be separated over so short a span. The live check in `REPORT.md` includes the measured residuals.

S-meter and waterfall timestamps are the arrival times, with a similar uncertainty. After a reconnection the audio clock starts again, and the recorder starts a new file. If the audio stops for more than a second without a reconnection, the client treats it as a gap, starts a new sample clock and the recorder starts a new file.
