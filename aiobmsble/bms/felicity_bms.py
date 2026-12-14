"""Module to support Felicity BMS.

Project: aiobmsble, https://pypi.org/p/aiobmsble/
License: Apache-2.0, http://www.apache.org/licenses/
"""

from collections.abc import Callable
from json import JSONDecodeError, loads
import logging
from typing import Any, ClassVar, Final, Literal, cast, override

from bleak.backends.characteristic import BleakGATTCharacteristic
from bleak.backends.device import BLEDevice
from bleak.uuids import normalize_uuid_str

from aiobmsble import BMSConfig, BMSInfo, BMSSample, TempSensor
from aiobmsble.basebms import BaseBMS
from aiobmsble.exceptions import BMSDataError
from aiobmsble.plugin import MatcherPattern


class BMS(BaseBMS):
    """Felicity BMS implementation."""

    INFO: ClassVar[BMSInfo] = {"manufacturer": "Felicity Solar", "model": "LiFePo4 battery"}
    _HEAD: Final[bytes] = b"{"
    _TAIL: Final[bytes] = b"}"
    _CMD_PRE: Final[bytes] = b"wifilocalMonitor:"  # CMD prefix
    _CMD_BI: Final[bytes] = b"get dev basice infor"
    _CMD_DT: Final[bytes] = b"get Date"
    _CMD_RT: Final[bytes] = b"get dev real infor"
    _MAX_VAL: Final[int] = 0xFFFFFFFF  # limit JSON numbers to 32 bit
    _FIELDS: Final[
        list[
            tuple[
                Literal["voltage", "current", "cycle_charge", "battery_level"],
                str,
                Callable[[list[list[int]]], float],
            ]
        ]
    ] = [
        ("voltage", "BattList", lambda x: x[0][0] / 1000),
        ("current", "BattList", lambda x: x[1][0] / 10),
        ("cycle_charge", "BatsocList", lambda x: (x[0][0] * x[0][2]) / 1e7),
        ("battery_level", "BatsocList", lambda x: x[0][0] / 100),
    ]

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
        self._msg: dict[str, Any] = {}

    @staticmethod
    @override
    def _device_matchers() -> tuple[MatcherPattern, ...]:
        """Return the Bluetooth advertisement patterns used to identify the BMS."""
        return tuple({"local_name": pattern, "connectable": True} for pattern in ("F07*", "F10*"))

    @staticmethod
    @override
    def _uuid_services() -> tuple[str, ...]:
        """Return the UUIDs of the services required by the BMS."""
        return (normalize_uuid_str("6e6f736a-4643-4d44-8fa9-0fafd005e455"),)

    @staticmethod
    @override
    def _uuid_rx() -> str:
        """Return the UUID (16/32/128-bit) of the characteristic providing notifications."""
        return "49535458-8341-43f4-a9d4-ec0e34729bb3"

    @staticmethod
    @override
    def _uuid_tx() -> str:
        """Return the UUID (16/32/128-bit) of the characteristic used to send commands."""
        return "49535258-184d-4bd9-bc61-20c647249616"

    @override
    async def _fetch_device_info(self) -> BMSInfo:
        """Fetch the device information via BLE."""
        await self._await_msg(BMS._CMD_PRE + BMS._CMD_BI)
        return {
            "fw_version": str(self._msg.get("M1SwVer", "")),
            "sw_version": str(self._msg.get("version", "")),
            "model_id": str(self._msg.get("Type", "")),
            "serial_number": str(self._msg.get("DevSN", "")),
        }

    @override
    def _notification_handler(self, sender: BleakGATTCharacteristic, data: bytearray) -> None:
        """Handle the RX characteristics notify event (new data arrives)."""

        if data.startswith(BMS._HEAD):
            self._frame.clear()

        try:
            if not self._frame or self._frame[0] == BMS._HEAD[0]:
                self._frame.extend(data)
        except BufferError:
            self._log.debug("frame buffer overflow")
            self._frame.clear()
        finally:
            self._log.debug(
                "RX BLE data (%s): %s", "start" if data == self._frame else "cnt.", data
            )

        if not data.endswith(BMS._TAIL):
            return

        try:
            self._msg = loads(bytes(self._frame))
        except (JSONDecodeError, UnicodeDecodeError):
            self._log.debug("JSON decode error: %s", self._frame)
            self._frame.clear()
            return

        if (ver := self._msg.get("CommVer", 0)) != 1:
            self._log.debug("unknown protocol version (%s)", ver)
            self._frame.clear()
            return

        self._msg_event.set()

    @staticmethod
    def _int(value: str) -> int:
        """Convert a JSON value to an integer within the 32 bit range."""
        if abs(result := int(value)) > BMS._MAX_VAL:
            raise BMSDataError(f"value out of range: {result}")
        return result

    @staticmethod
    def _conv_data(data: dict[str, Any]) -> BMSSample:
        result: BMSSample = {}
        for key, itm, func in BMS._FIELDS:
            values: list[list[int]] = [
                [BMS._int(value) for value in row] for row in data.get(itm, [])
            ]
            result[key] = func(values)
        return result

    @staticmethod
    def _conv_cells(data: dict[str, Any]) -> list[float]:
        return [BMS._int(value) / 1000 for value in data.get("BatcelList", [])[0]]

    @staticmethod
    def _conv_temp(data: dict[str, object]) -> list[TempSensor]:
        temp_list: object | None = data.get("BtemList")
        if not temp_list or not isinstance(temp_list, list) or not isinstance(temp_list[0], list):
            raise BMSDataError("invalid temperature data")
        raw_temps: list[object] = cast(list[object], temp_list[0])
        if any(isinstance(value, bool) or not isinstance(value, (int, str)) for value in raw_temps):
            raise BMSDataError("invalid temperature value")
        return [
            TempSensor(temperature / 10)
            for value in raw_temps
            if (temperature := BMS._int(str(value))) != 0x7FFF
        ]

    @override
    async def _update(self) -> BMSSample:
        """Update battery status information."""

        await self._await_msg(BMS._CMD_PRE + BMS._CMD_RT)

        try:
            return (
                BMS._conv_data(self._msg)
                | {"temperatures": BMS._conv_temp(self._msg)}
                | {"cell_voltages": BMS._conv_cells(self._msg)}
                | {
                    "problem_code": BMS._int(self._msg.get("Bwarn", 0))
                    + BMS._int(self._msg.get("Bfault", 0))
                }
            )
        except (IndexError, OverflowError, TypeError, ValueError) as exc:
            raise BMSDataError from exc
