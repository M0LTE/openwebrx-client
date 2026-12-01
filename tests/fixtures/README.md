# Test fixtures

These are small captures from a live OpenWebRX+ receiver (version v1.2.132,
captured on 2026-12-01), kept so the decoders can be tested without a network
connection.

- `audio_adpcm_frames.bin`: six consecutive websocket binary payloads of type
  2 (audio), each prefixed with its length as a 4-byte big-endian integer.
  The receiver was using ADPCM audio compression at 12000 samples per second.
- `audio_adpcm_expected.pcm`: the same stream decoded by the OpenWebRX+
  browser JavaScript (`htdocs/lib/AudioEngine.js`) under Node. Signed 16-bit
  little-endian mono PCM.
- `fft_adpcm_frame.bin`: one websocket binary payload of type 1 (FFT), without
  the type byte. 16384 bins, ADPCM compressed.
- `fft_adpcm_expected.bin`: the same row decoded by the OpenWebRX+ browser
  JavaScript (`htdocs/openwebrx.js`) under Node. Float32 little-endian dB
  values after the ten padding samples were removed.

The reference scripts used to produce the expected files are in
`tools/js_reference/`. To regenerate the expected files:

```
node tools/js_reference/audio_adpcm.js \
    tests/fixtures/audio_adpcm_frames.bin \
    tests/fixtures/audio_adpcm_expected.pcm
node tools/js_reference/fft_adpcm.js \
    tests/fixtures/fft_adpcm_frame.bin \
    tests/fixtures/fft_adpcm_expected.bin
```
