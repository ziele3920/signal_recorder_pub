"""Standalone DT9800 hardware check (no GUI, no recording pipeline).

Lists Open Layers boards, prints the A/D subsystem capabilities and runs a
short continuous acquisition through the DT9800 plugin to validate the clock
configuration and sample flow.

Usage (from the project root, device plugged in):

    python -m src.plugins.devices.dt9800.smoke_test [--input 0] [--fs 100]
        [--seconds 2] [--board NAME]
"""

import argparse
import asyncio
import time

from ..base_device import SampleBlock
from . import oldaapi as ol
from .dt9800 import DT9800


def print_board_info(board_name: str) -> None:
    api = ol.get_api()
    hdev = api.initialize(board_name)
    try:
        ad_count = api.get_dev_caps(hdev, ol.OLDC_ADELEMENTS)
        print(f"  A/D subsystems: {ad_count}")
        if not ad_count:
            return
        hdass = api.get_ad_subsystem(hdev)
        try:
            vmin, vmax = api.get_range(hdass)
            print(f"  Range: [{vmin}, {vmax}] V")
            print(f"  Resolution: {api.get_resolution(hdass)} bits")
            encoding = api.get_encoding(hdass)
            enc_name = {ol.OL_ENC_BINARY: "binary", ol.OL_ENC_2SCOMP: "2's complement"}
            print(f"  Encoding: {enc_name.get(encoding, encoding)}")
            print(f"  Max single-ended channels: {api.get_ss_caps(hdass, ol.OLSSC_MAXSECHANS)}")
            print(f"  Max differential channels: {api.get_ss_caps(hdass, ol.OLSSC_MAXDICHANS)}")
            print(f"  Number of gains: {api.get_ss_caps(hdass, ol.OLSSC_NUMGAINS)}")
        finally:
            api.olDaReleaseDASS(hdass)
    finally:
        api.olDaTerminate(hdev)


async def run_acquisition(args) -> None:
    device = DT9800(
        device_name="DT9800SmokeTest",
        board_name=args.board,
        channels=[{
            "input": args.input,
            "name": f"AIN{args.input}",
            "min_v": -10.0,
            "max_v": 10.0,
            "min_value": -10.0,
            "max_value": 10.0,
            "fs": args.fs,
        }],
    )

    if not await device.connect():
        raise SystemExit("connect() failed")
    try:
        if not await device.start_data_reading():
            raise SystemExit("start_data_reading() failed")

        stream = device.get_stream(f"AIN{args.input}")
        print(f"\nAcquiring {args.seconds} s at {stream.get_sampling_rate():.6g} Hz...")
        start = time.perf_counter()
        await asyncio.sleep(args.seconds)
        await device.stop_data_reading()
        elapsed = time.perf_counter() - start

        count = stream.get_sample_count()
        print(f"Received {count} samples in {elapsed:.2f} s "
              f"(~{count / elapsed:.2f} Hz effective, requested {args.fs} Hz)")

        items = []
        while not stream.data_queue.empty():
            items.append(stream.data_queue.get())
        for timestamp, value in SampleBlock.from_items(items).rows()[:5]:
            print(f"  t={timestamp:.4f}  value={value:+.5f}")
    finally:
        await device.disconnect()


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--input", type=int, default=0, help="analog input number")
    parser.add_argument("--fs", type=float, default=100.0, help="sampling rate [Hz]")
    parser.add_argument("--seconds", type=float, default=2.0, help="acquisition length")
    parser.add_argument("--board", default="", help="board name (default: first with A/D)")
    args = parser.parse_args()

    api = ol.get_api()
    boards = api.enum_board_names()
    print(f"Open Layers boards found: {boards or 'none'}")
    for name in boards:
        print(f"\n[{name}]")
        try:
            print_board_info(name)
        except ol.OpenLayersError as e:
            print(f"  Error: {e}")

    if not boards:
        raise SystemExit(
            "No boards registered. Plug in the DT9800 and check the "
            "DT Device Collection Manager."
        )

    asyncio.run(run_acquisition(args))


if __name__ == "__main__":
    main()
