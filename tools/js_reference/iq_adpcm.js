// SPDX-License-Identifier: AGPL-3.0-or-later
// Reference stereo ADPCM decoder extracted from OpenWebRX+ htdocs/lib/AudioEngine.js.
// The iq mode uses the same stereo framing for the interleaved I and Q samples.
// Input: length-prefixed frames (4-byte big-endian length, then payload).
// Output: interleaved signed 16-bit little-endian I/Q PCM.
const fs = require('fs');

function ImaAdpcmCodec() { this.reset(); }
ImaAdpcmCodec.prototype.reset = function() {
    this.stepIndex = 0;
    this.predictor = 0;
    this.step = 0;
    this.synchronized = 0;
    this.syncWord = "SYNC";
    this.syncCounter = 0;
    this.phase = 0;
    this.syncBuffer = new Uint8Array(8);
    this.syncBufferIndex = 0;
    this.ch2 = { stepIndex: 0, predictor: 0, step: 0 };
};
ImaAdpcmCodec.imaIndexTable = [ -1, -1, -1, -1, 2, 4, 6, 8, -1, -1, -1, -1, 2, 4, 6, 8 ];
ImaAdpcmCodec.imaStepTable = [
    7, 8, 9, 10, 11, 12, 13, 14, 16, 17,
    19, 21, 23, 25, 28, 31, 34, 37, 41, 45,
    50, 55, 60, 66, 73, 80, 88, 97, 107, 118,
    130, 143, 157, 173, 190, 209, 230, 253, 279, 307,
    337, 371, 408, 449, 494, 544, 598, 658, 724, 796,
    876, 963, 1060, 1166, 1282, 1411, 1552, 1707, 1878, 2066,
    2272, 2499, 2749, 3024, 3327, 3660, 4026, 4428, 4871, 5358,
    5894, 6484, 7132, 7845, 8630, 9493, 10442, 11487, 12635, 13899,
    15289, 16818, 18500, 20350, 22385, 24623, 27086, 29794, 32767
];
ImaAdpcmCodec.prototype.decodeStereoWithSync = function(data) {
    var output = [ new Int16Array(data.length * 2), new Int16Array(data.length * 2) ];
    var oi = 0;
    for (var index = 0; index < data.length; index++) {
        switch (this.phase) {
            case 0:
                if (data[index] !== this.syncWord.charCodeAt(this.synchronized++)) {
                    this.synchronized = 0;
                }
                if (this.synchronized === 4) {
                    this.syncBufferIndex = 0;
                    this.phase = 1;
                }
                break;
            case 1:
                this.syncBuffer[this.syncBufferIndex++] = data[index];
                if (this.syncBufferIndex === 8) {
                    var syncData = new Int16Array(this.syncBuffer.buffer);
                    this.stepIndex = syncData[0];
                    this.predictor = syncData[1];
                    this.ch2.stepIndex = syncData[2];
                    this.ch2.predictor = syncData[3];
                    this.syncCounter = 1000;
                    this.phase = 2;
                }
                break;
            case 2:
                output[0][oi]   = this.decodeNibble(data[index] & 0x0F);
                output[0][oi+1] = this.decodeNibble(data[index] >> 4);
                index += 1;
                output[1][oi]   = this.decodeNibble(data[index] & 0x0F, this.ch2);
                output[1][oi+1] = this.decodeNibble(data[index] >> 4, this.ch2);
                oi += 2;
                if (this.syncCounter-- === 0) {
                    this.synchronized = 0;
                    this.phase = 0;
                }
                break;
        }
    }
    return [ output[0].slice(0, oi), output[1].slice(0, oi) ];
};
ImaAdpcmCodec.prototype.decodeNibble = function(nibble, state = null) {
    if (state == null) state = this;
    state.stepIndex += ImaAdpcmCodec.imaIndexTable[nibble];
    state.stepIndex = Math.min(Math.max(state.stepIndex, 0), 88);
    var diff = state.step >> 3;
    if (nibble & 1) diff += state.step >> 2;
    if (nibble & 2) diff += state.step >> 1;
    if (nibble & 4) diff += state.step;
    if (nibble & 8) diff = -diff;
    state.predictor += diff;
    state.predictor = Math.min(Math.max(state.predictor, -32768), 32767);
    state.step = ImaAdpcmCodec.imaStepTable[state.stepIndex];
    return state.predictor;
};

const [,, inFile, outPcm] = process.argv;
const buf = fs.readFileSync(inFile);
const codec = new ImaAdpcmCodec();
const chunks = [];
let off = 0;
while (off < buf.length) {
    const len = buf.readUInt32BE(off);
    off += 4;
    const data = new Uint8Array(buf.buffer, buf.byteOffset + off, len);
    const [left, right] = codec.decodeStereoWithSync(data);
    const count = Math.min(left.length, right.length);
    const interleaved = new Int16Array(count * 2);
    for (let i = 0; i < count; i++) {
        interleaved[i * 2] = left[i];
        interleaved[i * 2 + 1] = right[i];
    }
    chunks.push(Buffer.from(interleaved.buffer));
    off += len;
}
fs.writeFileSync(outPcm, Buffer.concat(chunks));
