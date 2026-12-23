"""Reference script for 'aiobmsble' to detect and query BMSs in range.

Copyright (c) 2024-present Patrick Loschmidt
Project: aiobmsble, https://pypi.org/p/aiobmsble/
License: Apache-2.0, http://www.apache.org/licenses/
"""

import argparse
import asyncio
import getpass
import json
import logging
from typing import Any, Final

import aiooui
from bleak import BleakScanner
from bleak.backends.device import BLEDevice
from bleak.backends.scanner import AdvertisementData
from bleak.exc import BleakError

from aiobmsble import (
    BMSConfig,
    BMSConfigError,
    BMSError,
    BMSInfo,
    BMSLimits,
    BMSSample,
    __version__,
)
from aiobmsble.basebms import BaseBMS
from aiobmsble.utils import adv_dict_to_advdata, identify

_MIN_RSSI: Final[int] = -75

logger: logging.Logger = logging.getLogger(__package__)


async def _scan_devices() -> dict[str, tuple[BLEDevice, AdvertisementData]]:
    """Scan for BLE devices and return results."""
    logger.info("starting scan ...")
    try:
        scan_result: dict[str, tuple[BLEDevice, AdvertisementData]] = await BleakScanner.discover(
            return_adv=True
        )
    except BleakError:
        logger.exception("Could not scan for BT devices.")
        return {}

    logger.debug(scan_result)
    logger.info("%i BT device(s) in range.", len(scan_result))
    return scan_result


async def _try_query(bms_cls: type[BaseBMS], ble_dev: BLEDevice, secret: str = "") -> bool:
    """Attempt to query the BMS once. Returns True on success, False on failure."""
    bms_inst: BaseBMS = (
        bms_cls(ble_device=ble_dev, config=BMSConfig(secret=secret))
        if secret
        else bms_cls(ble_device=ble_dev)
    )
    logger.info("Querying BMS%s...", " with secret" if secret else "")

    try:
        async with bms_inst as bms:
            info: BMSInfo = await bms.device_info()
            limits: BMSLimits = await bms.limits()
            data: BMSSample = await bms.update()
        logger.info("BMS info: %s", repr(info).replace(", '", ",\n\t'"))
        logger.info(
            "BMS limits: %s",
            repr({str(k): v for k, v in limits.items()}).replace(", '", ",\n\t'"),
        )
        logger.info("BMS data: %s", repr(data).replace(", '", ",\n\t'"))
    except BMSError as exc:
        logger.exception(
            "Failed to query BMS%s: %s",
            " with secret" if secret else "",
            type(exc).__name__,
        )
        return False
    return True


async def _log_advertisement_issues(adv_dict: dict[str, Any]) -> None:
    """Log potential issues with the advertisement data that may affect BMS detection.

    Args:
        adv_dict: Dictionary containing advertisement data fields.
    """

    if adv_dict.get("connectable", False) is False:
        logger.error(
            "Advertisement reports device is not actively connectable. "
            "This blocks communication with the device."
        )

    if adv_dict.get("rssi", -127) < _MIN_RSSI:
        logger.warning(
            "Advertisement RSSI %d dBm is below recommended level of %d dBm. "
            "Reduce distance to the device.",
            adv_dict.get("rssi", -127),
            _MIN_RSSI,
        )

    await aiooui.async_load()
    vendor: str | None = aiooui.get_vendor(adv_dict.get("source", ""))
    if vendor and vendor.startswith("Raspberry Pi"):
        logger.warning(
            "Advertisement is received via a Raspberry Pi device. "
            "This is likely to cause reception issues. "
            "See https://www.home-assistant.io/integrations/bluetooth/#cypress-based-adapters"
        )


async def _identify_bms_from_json(json_str: str) -> None:
    """Identify BMS type from advertisement data provided as JSON string.

    Args:
        json_str: JSON string containing advertisement data with 'address' field.
    """
    try:
        adv_dict: dict[str, Any] = json.loads(json_str)
    except json.JSONDecodeError:
        logger.exception("Failed to parse JSON: %s")
        return

    # Map 'name' to 'local_name' if present
    if "name" in adv_dict and "local_name" not in adv_dict:
        adv_dict["local_name"] = adv_dict.pop("name")

    # Remove fields not used by AdvertisementData
    filtered_dict: dict[str, Any] = {
        k: v for k, v in adv_dict.items() if k in AdvertisementData._fields
    }

    try:
        # Convert dictionary to AdvertisementData
        adv_data: AdvertisementData = adv_dict_to_advdata(filtered_dict)
    except BMSConfigError:
        logger.exception("Failed to convert advertisement data: %s")
        return

    await _log_advertisement_issues(adv_dict)  # Log any potential issues

    # Identify BMS
    if bms_classes := await identify(adv_data, adv_dict.get("address", "")):
        for bms_class in bms_classes:
            logger.info("Detected BMS: %s", bms_class.bms_descr())
        return

    logger.info("No matching BMS type found for the given advertisement data")


async def _detect_bms() -> None:
    """Scan for BLE devices and query each one identified as a supported BMS."""

    scan_result: dict[str, tuple[BLEDevice, AdvertisementData]] = await _scan_devices()
    for ble_dev, advertisement in scan_result.values():
        logger.info(
            "%s\nBT device '%s' (%s)\n\t%s",
            "-" * 72,
            ble_dev.name,
            ble_dev.address,
            repr(advertisement).replace(", ", ",\n\t"),
        )

        for bms_cls in await identify(advertisement, ble_dev.address):
            logger.info("Found matching BMS: %s", bms_cls.bms_descr())

            if not await _try_query(bms_cls, ble_dev) and bms_cls.ACCEPT_SECRET:
                secret: str = getpass.getpass(f"Enter secret for {bms_cls.__name__}: ")
                await _try_query(bms_cls, ble_dev, secret)

    logger.info("done.")


def _setup_logging(args: argparse.Namespace) -> None:
    """Configure logging based on command line arguments."""
    logging.basicConfig(
        format="%(levelname)s: %(message)s",
        level=logging.INFO,
    )
    loglevel: Final[int] = logging.DEBUG if args.verbose else logging.INFO

    if args.logfile:
        file_handler = logging.FileHandler(args.logfile)
        file_handler.setLevel(loglevel)
        file_handler.setFormatter(logging.Formatter("%(asctime)s - %(levelname)s: %(message)s"))
        logger.addHandler(file_handler)

    logger.setLevel(loglevel)
    logger.info("%s version %s", __package__, __version__)


def main() -> None:
    """Entry point for the script to run the BMS detection."""
    parser = argparse.ArgumentParser(
        description=(
            "Reference script for 'aiobmsble' to show all recognized BMS in range "
            "or identify BMS from JSON advertisement."
        )
    )
    parser.add_argument(
        "-j",
        "--json",
        type=str,
        help="JSON string containing advertisement data to identify BMS type",
    )
    parser.add_argument("-l", "--logfile", type=str, help="Path to the log file")
    parser.add_argument("-v", "--verbose", action="store_true", help="Enable debug logging")
    parser.add_argument("--version", action="version", version=f"%(prog)s {__version__}")

    args: argparse.Namespace = parser.parse_args()
    _setup_logging(args)

    if args.json:
        asyncio.run(_identify_bms_from_json(args.json))
    else:
        asyncio.run(_detect_bms())


if __name__ == "__main__":
    main()  # pragma: no cover
