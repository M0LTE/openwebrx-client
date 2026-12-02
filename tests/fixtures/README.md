# Test fixtures

These are small captures from a live OpenWebRX+ receiver (version v1.2.132, captured on 2026-12-01 and 2026-12-02), kept so the decoders can be tested without a network connection.

- `audio_adpcm_frames.bin`: six consecutive websocket binary payloads of type 2 (audio), each prefixed with its length as a 4-byte big-endian integer. The receiver was using ADPCM audio compression at 12000 samples per second.
- `audio_adpcm_expected.pcm`: the same stream decoded by the OpenWebRX+ browser JavaScript (`htdocs/lib/AudioEngine.js`) under Node. Signed 16-bit little-endian mono PCM.
- `fft_adpcm_frame.bin`: one websocket binary payload of type 1 (FFT), without the type byte. 16384 bins, ADPCM compressed.
- `fft_adpcm_expected.bin`: the same row decoded by the OpenWebRX+ browser JavaScript (`htdocs/openwebrx.js`) under Node. Float32 little-endian dB values after the ten padding samples were removed.
- `stereo_adpcm_frame.bin`: a synthetic type 6 payload with the stereo sync header and 1001 byte pairs. It is not a live capture; it exercises the OpenWebRX+ stereo framing.
- `stereo_adpcm_expected.pcm`: the synthetic frame decoded by the OpenWebRX+ stereo JavaScript under Node. Interleaved signed 16-bit little-endian PCM.
- `iq_adpcm_frames.bin`: six consecutive type 6 payloads captured in `iq` mode from the live receiver on 2026-12-02 at 50.660 MHz, each prefixed with its length as a 4-byte big-endian integer. The iq stream uses the same stereo ADPCM framing as BCFM, with I and Q in place of left and right.
- `iq_adpcm_expected.pcm`: the same six payloads decoded by the OpenWebRX+ stereo JavaScript under Node with one persistent codec. Interleaved signed 16-bit little-endian I/Q PCM.

The reference scripts used to produce the expected files are in `tools/js_reference/`. To regenerate the expected files:

```
node tools/js_reference/audio_adpcm.js \
    tests/fixtures/audio_adpcm_frames.bin \
    tests/fixtures/audio_adpcm_expected.pcm
node tools/js_reference/fft_adpcm.js \
    tests/fixtures/fft_adpcm_frame.bin \
    tests/fixtures/fft_adpcm_expected.bin
node tools/js_reference/stereo_adpcm.js \
    tests/fixtures/stereo_adpcm_frame.bin \
    tests/fixtures/stereo_adpcm_expected.pcm
node tools/js_reference/iq_adpcm.js \
    tests/fixtures/iq_adpcm_frames.bin \
    tests/fixtures/iq_adpcm_expected.pcm
```
