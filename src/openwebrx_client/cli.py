# SPDX-License-Identifier: AGPL-3.0-or-later
"""Command line recorder for OpenWebRX and OpenWebRX+ receivers."""

from __future__ import annotations

import argparse
import math
import re
import sys
from datetime import timedelta

from . import __version__
from .client import Client
from .demod import FmFlatDemodulator, float_to_pcm16
from .errors import OpenWebRXError, ServerBusy
from .events import (
    AudioBlock,
    IQBlock,
    Notice,
    Reconnected,
    Reconnecting,
    SMeterReading,
    StreamMoved,
    WaterfallRow,
)
from .recording import DISCONTINUITY_SECONDS, Recorder


class _FlatStream:
    """Feeds IQ blocks to the discriminator without joining across a gap."""

    def __init__(self, demod: FmFlatDemodulator) -> None:
        self.demod = demod
        self._expected = None

    def reset(self) -> None:
        self.demod.reset()
        self._expected = None

    def process(self, event: IQBlock):
        if self._expected is None or abs(
            (event.timestamp - self._expected).total_seconds()
        ) > DISCONTINUITY_SECONDS:
            self.demod.reset()
        self._expected = event.timestamp + timedelta(seconds=event.duration)
        # The first sample of a stream has no previous phase and gives no
        # output, so only that block starts one sample late.
        shift = 0.0 if self.demod.primed else 1.0 / event.sample_rate
        flat = self.demod.process(event.values)
        if not flat:
            return None
        return AudioBlock(
            pcm=float_to_pcm16(flat),
            sample_rate=event.sample_rate,
            channels=1,
            timestamp=event.timestamp + timedelta(seconds=shift),
            received_at=event.received_at,
        )


def _parse_scaled(text: str) -> float:
    value = text.strip().lower()
    multiplier = 1.0
    for suffix, factor in (
        ("ghz", 1e9),
        ("mhz", 1e6),
        ("khz", 1e3),
        ("hz", 1.0),
        ("g", 1e9),
        ("m", 1e6),
        ("k", 1e3),
    ):
        if value.endswith(suffix):
            value = value[: -len(suffix)]
            multiplier = factor
            break
    try:
        number = float(value)
    except ValueError:
        raise argparse.ArgumentTypeError("invalid frequency: {}".format(text))
    if not math.isfinite(number):
        raise argparse.ArgumentTypeError("invalid frequency: {}".format(text))
    return number * multiplier


def parse_frequency(text: str) -> int:
    value = _parse_scaled(text)
    if value <= 0:
        raise argparse.ArgumentTypeError("invalid frequency: {}".format(text))
    return int(round(value))


def parse_squelch(text: str):
    value = text.strip().lower()
    if value in ("off", "none", "open"):
        return "off"
    try:
        return int(round(float(value)))
    except ValueError:
        raise argparse.ArgumentTypeError("invalid squelch level: {}".format(text))


def parse_filter(text: str):
    match = re.match(r"^\s*(-?[0-9.]+[kKmMgG]?)\s*:\s*(-?[0-9.]+[kKmMgG]?)\s*$", text)
    if not match:
        raise argparse.ArgumentTypeError("filter must look like LOW:HIGH, for example -4000:4000")
    low = int(round(_parse_scaled(match.group(1))))
    high = int(round(_parse_scaled(match.group(2))))
    if low >= high:
        raise argparse.ArgumentTypeError("filter low edge must be below the high edge")
    return low, high


def _mhz(hz) -> str:
    if hz is None:
        return "unknown"
    return "{:.6f} MHz".format(hz / 1e6)


def _stream_move_text(event: StreamMoved) -> str:
    """One plain line for a receiver moved by another listener.

    The recorder stops rather than retuning.  The other listener chose the
    new tuning on a shared receiver, and moving it back would take the
    receiver from them; the wanted frequency may not even be in the profile
    they selected.
    """
    before = _mhz(event.previous_center_frequency)
    after = _mhz(event.center_frequency)
    if event.reason == "profile":
        what = "profile"
    elif event.reason == "sdr":
        what = "device"
    else:
        what = "centre frequency"
    return "stopped: another listener changed the {} from {} to {}; recording stopped".format(
        what, before, after
    )


def _rate(hz) -> str:
    if hz is None:
        return "unknown"
    return "{:.6f} MHz".format(hz / 1e6)


def _range(profile) -> str:
    start = profile.start_frequency
    end = profile.end_frequency
    if start is None or end is None:
        return "unknown"
    return "{:.6f} - {:.6f} MHz".format(start / 1e6, end / 1e6)


def _print_list(client: Client) -> None:
    print("receiver {} server={} version={}".format(
        client.url,
        client.server_name or "unknown",
        client.server_version or "unknown",
    ))
    for profile in client.profiles:
        print(
            "{}  centre {}  rate {}  range {}  id {}".format(
                profile.name,
                _mhz(profile.center_frequency),
                _rate(profile.sample_rate),
                _range(profile),
                profile.id,
            )
        )


def _build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(
        prog="openwebrx-rec",
        description="Record audio or IQ from an OpenWebRX or OpenWebRX+ receiver.",
    )
    parser.add_argument("url", help="receiver URL, for example https://sdr.example.org/")
    parser.add_argument("--list", action="store_true", help="list profiles and exit")
    parser.add_argument("--freq", type=parse_frequency, help="frequency to tune, for example 50.660M")
    parser.add_argument("--mod", help="modulation name, for example nfm, am, usb, lsb, cw or iq")
    parser.add_argument(
        "--demod",
        choices=["fm-flat"],
        help="demodulate iq locally instead of recording it; fm-flat is a plain phase discriminator",
    )
    parser.add_argument("--filter", type=parse_filter, help="filter edges in Hz, for example -4000:4000")
    parser.add_argument("--squelch", type=parse_squelch, default="off", help="squelch in dB, or off")
    parser.add_argument(
        "--require-uncompressed-iq",
        action="store_true",
        help="stop unless the receiver sends IQ with audio_compression none",
    )
    parser.add_argument("--out", help="directory for recordings")
    parser.add_argument("--profile", help="profile id or name; chosen from the frequency when omitted")
    parser.add_argument("--split", type=float, default=600.0, help="file length in seconds, default 600")
    parser.add_argument("--duration", type=float, help="stop after this many seconds")
    parser.add_argument("--waterfall", action="store_true", help="write waterfall CSV next to each WAV file")
    parser.add_argument(
        "--waterfall-span",
        type=parse_frequency,
        default=10000,
        help="waterfall CSV width around the tuned frequency, default 10000 Hz",
    )
    parser.add_argument(
        "--rate",
        type=int,
        default=12000,
        help="requested audio sample rate, default 12000",
    )
    parser.add_argument("--version", action="version", version="openwebrx-client {}".format(__version__))
    return parser


def main(argv=None) -> int:
    parser = _build_parser()
    args = parser.parse_args(argv)

    if not args.list and args.freq is None:
        parser.error("--freq is required unless --list is used")
    if not args.list and not args.out:
        parser.error("--out is required unless --list is used")
    if args.split <= 0:
        parser.error("--split must be positive")
    if args.duration is not None and args.duration <= 0:
        parser.error("--duration must be positive")
    if args.rate <= 0:
        parser.error("--rate must be positive")

    if args.demod is not None:
        if args.mod is not None and args.mod.lower() != "iq":
            parser.error("--demod fm-flat records iq; do not combine it with --mod {}".format(args.mod))
        args.mod = "iq"
    elif args.mod is None:
        args.mod = "nfm"

    if args.require_uncompressed_iq and args.mod != "iq":
        parser.error("--require-uncompressed-iq requires --mod iq or --demod fm-flat")

    client = Client(args.url, output_rate=args.rate)
    try:
        client.connect()
    except ServerBusy as exc:
        print("stopped: server is busy: {}".format(exc.reason))
        return 2
    except OpenWebRXError as exc:
        print("error: {}".format(exc))
        return 1

    try:
        if args.list:
            _print_list(client)
            return 0

        frequency = args.freq
        profile = None
        if args.profile:
            try:
                profile = client.select_profile(args.profile)
            except (OpenWebRXError, ValueError) as exc:
                print("error: {}".format(exc))
                return 1
            if not profile.covers(frequency):
                print(
                    "error: {} does not cover {}".format(profile.name, _mhz(frequency))
                )
                return 1
        else:
            target = client.profile_for_frequency(frequency)
            if target is None:
                print("error: no profile covers {}".format(_mhz(frequency)))
                return 1
            if client.profile is None or client.profile.id != target.id:
                try:
                    profile = client.select_profile(target)
                except OpenWebRXError as exc:
                    print("error: {}".format(exc))
                    return 1
            else:
                profile = client.profile

        print(
            "profile {}  centre {}  rate {}".format(
                profile.name,
                _mhz(profile.center_frequency),
                _rate(profile.sample_rate),
            )
        )

        client.set_modulation(args.mod)
        if args.filter is not None:
            client.set_filter(args.filter[0], args.filter[1])
        client.set_squelch(args.squelch)
        client.set_frequency(frequency)

        low_cut, high_cut = client.filter
        print(
            "tuned {}  {}  filter {}..{} Hz  squelch {}".format(
                _mhz(frequency),
                client.modulation,
                low_cut,
                high_cut,
                "off" if client.squelch == -150 else "{} dB".format(client.squelch),
            )
        )

        if args.mod == "iq":
            compression = client.audio_compression
            if compression == "none":
                print("iq uncompressed")
            elif compression == "adpcm":
                print(
                    "iq compression adpcm: quantisation noise is added to I, Q "
                    "and the phase"
                )
            else:
                print("iq compression {}".format(compression))
            if args.require_uncompressed_iq and compression != "none":
                print(
                    "stopped: receiver audio compression is {}; uncompressed IQ "
                    "was required".format(compression)
                )
                return 3

        demod = None
        flat_stream = None
        if args.demod == "fm-flat":
            demod = FmFlatDemodulator(client.hd_audio_rate)
            flat_stream = _FlatStream(demod)
            print(
                "flat FM discriminator: {} Hz output, 1.0 = {:.0f} Hz deviation".format(
                    client.hd_audio_rate, demod.hz_per_unit
                )
            )

        try:
            recorder = Recorder(
                args.out,
                frequency=frequency,
                modulation=client.modulation,
                low_cut=low_cut,
                high_cut=high_cut,
                squelch=client.squelch,
                waterfall=args.waterfall,
                waterfall_span_hz=args.waterfall_span,
                split_seconds=args.split,
                label="fmflat" if demod is not None else None,
            )
        except OSError as exc:
            print("error: cannot write to {}: {}".format(args.out, exc))
            return 1

        recorded = 0.0
        try:
            for event in client.events():
                if isinstance(event, IQBlock):
                    if flat_stream is None:
                        block = event
                    else:
                        block = flat_stream.process(event)
                        if block is None:
                            continue
                    recorded += block.duration
                    for line in recorder.add_audio(block):
                        print(line)
                    if args.duration is not None and recorded >= args.duration:
                        break
                elif isinstance(event, AudioBlock) and demod is None:
                    recorded += event.duration
                    for line in recorder.add_audio(event):
                        print(line)
                    if args.duration is not None and recorded >= args.duration:
                        break
                elif isinstance(event, WaterfallRow):
                    recorder.add_waterfall(event)
                elif isinstance(event, SMeterReading):
                    recorder.add_smeter(event)
                elif isinstance(event, StreamMoved):
                    for line in recorder.break_stream():
                        print(line)
                    print(_stream_move_text(event))
                    break
                elif isinstance(event, Reconnecting):
                    if flat_stream is not None:
                        flat_stream.reset()
                    for line in recorder.break_stream():
                        print(line)
                    print("reconnecting in {:.0f} s: {}".format(event.delay, event.reason))
                elif isinstance(event, Reconnected):
                    recorder.note_gap(event.gap_seconds)
                    print("reconnected after a gap of {:.3f} s".format(event.gap_seconds))
                elif isinstance(event, Notice):
                    print("server {}: {}".format(event.kind, event.message))
        except ServerBusy as exc:
            print("stopped: server is busy: {}".format(exc.reason))
            return 2
        except OpenWebRXError as exc:
            print("error: {}".format(exc))
            return 1
        except KeyboardInterrupt:
            print("interrupted")
        finally:
            for line in recorder.close():
                print(line)
        return 0
    finally:
        client.close()


if __name__ == "__main__":
    sys.exit(main())
