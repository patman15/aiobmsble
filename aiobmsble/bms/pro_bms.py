"""Module to support Pro BMS.

Project: aiobmsble, https://pypi.org/p/aiobmsble/
License: Apache-2.0, http://www.apache.org/licenses/
"""

import asyncio
import logging
from typing import ClassVar, Final, override

from bleak.backends.characteristic import BleakGATTCharacteristic
from bleak.backends.device import BLEDevice
from bleak.uuids import normalize_uuid_str

from aiobmsble import BMSConfig, BMSInfo, BMSSample, TempSensor
from aiobmsble.basebms import BaseBMS
from aiobmsble.plugin import BMSDp, BMSValue, MatcherPattern


class BMS(BaseBMS):
    """Pro BMS Smart Shunt class implementation."""

    INFO: ClassVar[BMSInfo] = {"manufacturer": "Pro BMS", "model": "Smart Shunt"}
    _HEAD: Final[bytes] = b"\x55\xaa"
    _MIN_LEN: Final[int] = 5
    _INIT_RESP: Final[int] = 0x03
    _RT_DATA: Final[int] = 0x04

    _CMD_INIT: Final[bytes] = b"\x0a\x01\x01\x55\x80\x04\x07\x7f\x64\x8e\x68\x2b"
    _CMD_HWID: Final[bytes] = b"\x07\x01\x01\x55\x80\x40\x00\x00\x95"
    _CMD_DATA_STREAM: Final[bytes] = b"\x07\x01\x01\x55\x80\x42\x00\x00\x97"
    # command that triggers data streaming (fct. 0x43)
    _CMD_TRIGGER_DATA: Final[bytes] = b"\x09\x01\x01\x55\x80\x43\x00\x00\x12\x00\x84"

    _FIELDS: Final[tuple[BMSDp[BMSValue], ...]] = (
        BMSDp("voltage", 8, 2, False, lambda x: x / 100),
        BMSDp(
            "current",
            12,
            4,
            False,
            lambda x: ((x & 0xFFFF) / 1000) * (-1 if (x >> 24) & 0x80 else 1),
        ),
        BMSDp("problem_code", 15, 4, False, lambda x: x & 0x7F),
        BMSDp(
            "temperatures",
            16,
            3,
            False,
            lambda x: [TempSensor(((x & 0xFFFF) / 10) * (-1 if x >> 16 else 1))],
        ),
        BMSDp("cycle_charge", 20, 4, False, lambda x: x / 100),
        BMSDp("battery_level", 24, 1, False),
        BMSDp("power", 32, 4, False, lambda x: x / 100),
    )

    @override
    def __init__(
        self,
        ble_device: BLEDevice,
        *,
        config: BMSConfig | None = None,
        logger: logging.Logger | None = None,
    ) -> None:
        """Initialize private BMS members."""
        super().__init__(ble_device, config=config, logger=logger)
        self._valid_reply: int = BMS._RT_DATA
        self._msg: bytes = b""

    @staticmethod
    @override
    def _device_matchers() -> tuple[MatcherPattern, ...]:
        """Return the Bluetooth advertisement patterns used to identify the BMS."""
        return (
            MatcherPattern(
                local_name="Pro BMS",
                service_uuid=BMS._uuid_services()[0],
                connectable=True,
            ),
        )

    @staticmethod
    @override
    def _uuid_services() -> tuple[str, ...]:
        """Return the UUIDs of the services required by the BMS."""
        return (normalize_uuid_str("fff0"),)

    @staticmethod
    @override
    def _uuid_rx() -> str:
        """Return the UUID (16/32/128-bit) of the characteristic providing notifications."""
        return "fff4"

    @staticmethod
    @override
    def _uuid_tx() -> str:
        """Return the UUID (16/32/128-bit) of the characteristic used to send commands."""
        return "fff3"

    @override
    async def _init_connection(
        self, char_notify: BleakGATTCharacteristic | int | str | None = None
    ) -> None:
        """Initialize RX/TX characteristics and protocol state."""
        await super()._init_connection()
        self._valid_reply = BMS._INIT_RESP

        # Send initialization command and await response
        await self._await_msg(BMS._HEAD + BMS._CMD_INIT)
        for cmd in (BMS._CMD_HWID, BMS._CMD_DATA_STREAM, BMS._CMD_TRIGGER_DATA):
            await self._await_msg(BMS._HEAD + cmd, await_notify=False)

        self._valid_reply = BMS._RT_DATA

    @override
    def _notification_handler(self, sender: BleakGATTCharacteristic, data: bytearray) -> None:
        self._log.debug("RX BLE data: %s", data)

        if len(data) < BMS._MIN_LEN or not data.startswith(BMS._HEAD):
            self._log.debug("invalid packet header")
            return

        if data[3] != self._valid_reply:
            self._log.debug("unexpected response (type 0x%X)", data[3])
            return

        _exp_len: Final[int] = data[2] + BMS._MIN_LEN
        if len(data) != _exp_len:
            self._log.debug("incorrect frame length: %i != %i).", len(data), _exp_len)
            return

        self._msg = bytes(data)
        self._msg_event.set()

    @override
    async def _update(self) -> BMSSample:
        """Update battery status information."""

        try:
            # Wait for new data packet
            await asyncio.wait_for(self._wait_event(), timeout=BMS._TIMEOUT)
        except TimeoutError:
            await self.disconnect()
            raise

        result: BMSSample = BMS._decode_data(BMS._FIELDS, self._msg, byteorder="little")
        result["power"] = result.get("power", 0) * (-1 if result.get("current", 0) < 0 else 1)
        self._msg_event.clear()
        self._frame.clear()
        return result
