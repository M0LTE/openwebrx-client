# Report

## What works

- The library connects over `ws` or `wss`, reads the server configuration, lists profiles with their frequency ranges, selects a profile, tunes by absolute frequency or offset, sets modulation, filter edges and squelch, and yields audio, S-meter readings and waterfall rows.
- The ADPCM audio decoder matches the OpenWebRX+ browser decoder sample for sample. The tests use captured websocket payloads and expected PCM produced by the upstream JavaScript under Node. The compressed FFT decoder is tested the same way.
- `openwebrx-rec` records WAV files at the received sample rate, splits them at the requested length, writes the index, S-meter CSV and optional waterfall CSV, and stops after `--duration` seconds of audio.
- Normal audio, HD audio (48 kHz WFM) and the separately framed ADPCM blocks all work against the live receiver.
- Reconnection was exercised with a local test receiver and during a live drop. The client waits ten seconds, then backs off exponentially to five minutes, re-selects the profile, retunes and starts a new file. No audio is stitched across the gap.
- A `backoff` message from the server is treated as a refusal: the client stops and reports the reason.
- 31 local tests pass with `pytest`.

## Live check

Receiver: `https://sdr.radarc.org/`, OpenWebRX+ v1.2.132, on 2026-12-01. One websocket connection was used. The recording and its CSV files were kept outside the repository.

Command:

```
openwebrx-rec https://sdr.radarc.org/ --freq 50.660M --mod nfm \
    --squelch off --duration 120 --waterfall --out /tmp/opencode/livecheck
```

The connection stayed up for the whole run. The receiver sent 1,440,570 samples at 12000 Hz, which is 120.0475 seconds of audio. The WAV file is `20261201T200640Z_50.660MHz_nfm.wav`.

- Audio level: RMS -10.69 dBFS, peak -1.12 dBFS.
- S-meter: 121 readings. Raw linear value min 5.243e-06, median 7.596e-06, max 1.386e-05. That is -52.8 dB, -51.2 dB and -48.6 dB.
- Waterfall: 2399 rows over 120 seconds, about 20 rows per second. The 10 kHz crop around 50.660 MHz was flat at about -59 dB. There was no narrow carrier in the crop.
- File index: exact sample count 1440570, rate 12000, one channel, first sample UTC 2026-12-01T20:06:40.318Z, accuracy recorded as 250 ms.

### Audio response from band noise

Method: 4096-sample Hann windows, 50 percent overlap, median periodogram over the two minute recording. The level at each frequency is the mean power in bins within 10 Hz of the target, relative to the same measurement at 1 kHz. The noise is the receiver's band noise with squelch fully open. The shape is the receiver's NFM audio response, including its de-emphasis and audio filter.

| Frequency | Level relative to 1 kHz |
| --------- | ----------------------- |
| 200 Hz | -21.3 dB |
| 300 Hz | -4.2 dB |
| 500 Hz | +1.5 dB |
| 1000 Hz | 0.0 dB |
| 1500 Hz | -2.1 dB |
| 2000 Hz | -4.3 dB |
| 2500 Hz | -7.0 dB |
| 3000 Hz | -10.7 dB |
| 3500 Hz | -16.3 dB |
| 4000 Hz | -27.2 dB |
| 4500 Hz | -27.5 dB |
| 5000 Hz | -27.8 dB |
| 5500 Hz | -27.9 dB |

The response falls away above 3 kHz and is essentially at the noise floor by 4 kHz. That is consistent with the receiver's 4 kHz NFM filter and de-emphasis. Nothing above 6 kHz can be measured at a 12 kHz sample rate.

## Timestamp accuracy

The protocol has no timestamps. The client estimates the time of the first sample of the first audio block as its arrival time minus that block's duration, then advances a sample clock.

A separate 20 second run measured the difference between each block's arrival time and its estimated first-sample time:

- 303 audio blocks, 227070 samples.
- Median block duration: 62.5 ms.
- Arrival minus estimated block start: median 67.6 ms.
- Implied one-way latency after subtracting the block duration: median 5.1 ms, range -54.9 to +64.9 ms, standard deviation 25.4 ms, 95th percentile 49.3 ms.
- Sample clock drift over the run: about -267 ppm, or 32 ms over two minutes.

The negative tail comes from bursty delivery: the server does not pace every websocket message exactly with its samples. The absolute UTC accuracy is therefore about 0.1 seconds on this network, and the index conservatively records 250 ms.

## What does not work, or was not checked live

- Only OpenWebRX+ was tested live. The handshake, config, profile, DSP, audio, S-meter and waterfall messages used here are the same in stock OpenWebRX, which was read but not run against.
- HD WFM at 48 kHz was checked live. HD stereo (binary type 0x06, used by OpenWebRX+ for BCFM) is implemented and its framing is tested against the browser decoder on a synthetic frame, but no live BCFM source was available to capture.
- The client does not decode the secondary digital data streams (FT8, DMR, APRS and so on). It receives their audio and ignores their metadata.
- Tuning is always within a profile using the demodulator offset. The OpenWebRX+ `setfrequency` message is not used because it moves the shared SDR centre. A frequency outside every advertised profile raises `TuningError`.
- OpenWebRX+ locked profiles need a magic key. The client has no option for one, so selecting a locked profile ends with the server's log message and a timeout rather than a profile change.
- If `/status.json` is blocked, profiles are still listed but their centre frequencies and ranges are unknown.

## Left to do

- Run the same check against a stock OpenWebRX server and a BCFM stereo source.
- Decide whether to add CI and PyPI publishing. Both were deliberately left out.
- Add more receivers' capture fixtures if a decoder difference is ever found.
