# SPDX-License-Identifier: AGPL-3.0-or-later
"""IMA ADPCM decoding as used by OpenWebRX and OpenWebRX+.

The wire format is not plain IMA ADPCM.  Every block starts with the four
bytes ``SYNC``, followed by two little-endian signed 16-bit values holding the
encoder's step index and predictor, followed by 1001 bytes of nibble pairs.
The browser decoder in ``htdocs/lib/AudioEngine.js`` is the reference; this
module is a line-by-line port of it, including its block accounting, so the
output matches the browser sample for sample.

The same codec, without the sync framing, is used for compressed waterfall
rows.  Those frames start with ten padding samples which must be discarded.
"""

from __future__ import annotations

import struct
import sys
from array import array

SPDX_IDENTIFIER = "AGPL-3.0-or-later"

IMA_INDEX_TABLE = (
    -1, -1, -1, -1, 2, 4, 6, 8,
    -1, -1, -1, -1, 2, 4, 6, 8,
)

IMA_STEP_TABLE = (
    7, 8, 9, 10, 11, 12, 13, 14, 16, 17,
    19, 21, 23, 25, 28, 31, 34, 37, 41, 45,
    50, 55, 60, 66, 73, 80, 88, 97, 107, 118,
    130, 143, 157, 173, 190, 209, 230, 253, 279, 307,
    337, 371, 408, 449, 494, 544, 598, 658, 724, 796,
    876, 963, 1060, 1166, 1282, 1411, 1552, 1707, 1878, 2066,
    2272, 2499, 2749, 3024, 3327, 3660, 4026, 4428, 4871, 5358,
    5894, 6484, 7132, 7845, 8630, 9493, 10442, 11487, 12635, 13899,
    15289, 16818, 18500, 20350, 22385, 24623, 27086, 29794, 32767,
)

COMPRESS_FFT_PAD_N = 10


def _native_array(values: list[int]) -> array:
    out = array("h", values)
    if sys.byteorder == "big":
        out.byteswap()
    return out


class ImaAdpcmDecoder:
    """Stateful IMA ADPCM decoder matching the OpenWebRX browser code."""

    def __init__(self) -> None:
        self.reset()

    def reset(self) -> None:
        self.step_index = 0
        self.predictor = 0
        self.step = 0
        self.synchronized = 0
        self.sync_counter = 0
        self.phase = 0
        self.sync_buffer = bytearray(8)
        self.sync_buffer_index = 0
        # Second channel, used only by the stereo variant.
        self.ch2_step_index = 0
        self.ch2_predictor = 0
        self.ch2_step = 0
        # A stereo pair split across two websocket messages.
        self.stereo_carry = b""

    def _decode_nibble(self, nibble: int, channel: int = 0) -> int:
        if channel == 0:
            step_index = self.step_index
            predictor = self.predictor
            step = self.step
        else:
            step_index = self.ch2_step_index
            predictor = self.ch2_predictor
            step = self.ch2_step

        step_index += IMA_INDEX_TABLE[nibble]
        if step_index < 0:
            step_index = 0
        elif step_index > 88:
            step_index = 88

        diff = step >> 3
        if nibble & 1:
            diff += step >> 2
        if nibble & 2:
            diff += step >> 1
        if nibble & 4:
            diff += step
        if nibble & 8:
            diff = -diff

        predictor += diff
        if predictor < -32768:
            predictor = -32768
        elif predictor > 32767:
            predictor = 32767

        step = IMA_STEP_TABLE[step_index]

        if channel == 0:
            self.step_index = step_index
            self.predictor = predictor
            self.step = step
        else:
            self.ch2_step_index = step_index
            self.ch2_predictor = predictor
            self.ch2_step = step
        return predictor

    def decode(self, data: bytes) -> array:
        """Decode nibble pairs without looking for sync headers."""
        out: list[int] = []
        append = out.append
        for byte in data:
            append(self._decode_nibble(byte & 0x0F))
            append(self._decode_nibble((byte >> 4) & 0x0F))
        return _native_array(out)

    def decode_with_sync(self, data: bytes) -> array:
        """Decode a mono stream that may contain sync headers.

        The decoder keeps its state between calls, exactly like the browser's
        ``ImaAdpcmCodec`` instance.
        """
        out: list[int] = []
        append = out.append
        for byte in data:
            if self.phase == 0:
                if byte == b"SYNC"[self.synchronized]:
                    self.synchronized += 1
                else:
                    self.synchronized = 0
                if self.synchronized == 4:
                    self.sync_buffer_index = 0
                    self.phase = 1
            elif self.phase == 1:
                self.sync_buffer[self.sync_buffer_index] = byte
                self.sync_buffer_index += 1
                if self.sync_buffer_index == 4:
                    self.step_index, self.predictor = struct.unpack(
                        "<hh", bytes(self.sync_buffer[:4])
                    )
                    self.sync_counter = 1000
                    self.phase = 2
            else:
                append(self._decode_nibble(byte & 0x0F))
                append(self._decode_nibble((byte >> 4) & 0x0F))
                # The browser checks before the post-decrement, which means a
                # block carries 1001 data bytes after its 8-byte header.
                if self.sync_counter == 0:
                    self.synchronized = 0
                    self.phase = 0
                self.sync_counter -= 1
        return _native_array(out)

    def decode_stereo_with_sync(self, data: bytes):
        """Decode an interleaved stereo stream with sync headers.

        Returns two arrays, one per channel, as the browser decoder does.
        Unlike the browser, a message that ends between the two bytes of a
        pair keeps the first byte for the next call, so the channels never
        swap.
        """
        left: list[int] = []
        right: list[int] = []
        left_append = left.append
        right_append = right.append
        if self.stereo_carry:
            data = self.stereo_carry + bytes(data)
            self.stereo_carry = b""
        index = 0
        length = len(data)
        while index < length:
            byte = data[index]
            if self.phase == 0:
                if byte == b"SYNC"[self.synchronized]:
                    self.synchronized += 1
                else:
                    self.synchronized = 0
                if self.synchronized == 4:
                    self.sync_buffer_index = 0
                    self.phase = 1
            elif self.phase == 1:
                self.sync_buffer[self.sync_buffer_index] = byte
                self.sync_buffer_index += 1
                if self.sync_buffer_index == 8:
                    values = struct.unpack("<hhhh", bytes(self.sync_buffer[:8]))
                    self.step_index = values[0]
                    self.predictor = values[1]
                    self.ch2_step_index = values[2]
                    self.ch2_predictor = values[3]
                    self.sync_counter = 1000
                    self.phase = 2
            else:
                if index + 1 >= length:
                    # Keep the I byte until its Q byte arrives, so the
                    # channels stay paired across message boundaries.
                    self.stereo_carry = bytes(data[index:])
                    break
                left_append(self._decode_nibble(byte & 0x0F))
                left_append(self._decode_nibble((byte >> 4) & 0x0F))
                index += 1
                byte = data[index]
                right_append(self._decode_nibble(byte & 0x0F, channel=1))
                right_append(self._decode_nibble((byte >> 4) & 0x0F, channel=1))
                if self.sync_counter == 0:
                    self.synchronized = 0
                    self.phase = 0
                self.sync_counter -= 1
            index += 1
        return _native_array(left), _native_array(right)
