"""Module to support Lithionics BMS.

Project: aiobmsble, https://pypi.org/p/aiobmsble/
License: Apache-2.0, http://www.apache.org/licenses/
"""

import asyncio
from collections.abc import Iterable
from enum import IntEnum, auto
import logging
from typing import ClassVar, Final, Literal, override

from bleak.backends.characteristic import BleakGATTCharacteristic
from bleak.backends.device import BLEDevice
from bleak.uuids import normalize_uuid_str

from aiobmsble import BMSConfig, BMSInfo, BMSSample, PackSample, TempSensor as TS, TSKind
from aiobmsble.basebms import BaseBMS
from aiobmsble.exceptions import BMSDataError
from aiobmsble.plugin import BMSDp, BMSPackValue, BMSValue, MatcherPattern


class BMS(BaseBMS):
    """Lithionics BMS implementation (ASCII stream protocol)."""

    class _Msg(IntEnum):
        prim = auto()
        stat = auto()

    INFO: ClassVar[BMSInfo] = {"manufacturer": "Lithionics", "model": "NeverDie smart BMS"}
    _HEAD_STAT: Final[bytes] = b"&,"
    _MIN_FIELDS_PRIM: Final[int] = 10
    _MIN_FIELDS_STAT: Final[int] = 3
    _MIN_FIELDS_MOD: Final[int] = 13
    _FIXED_LEN_PRIM: Final[int] = 46
    _FIELDS_STAT: Final[int] = 15
    _PRB_MASK: Final[int] = 0x68CEFD
    _MAX_DIGITS: Final[int] = 9  # maximum length of a numeric field
    _MAX_MODULE: Final[int] = 9  # maximum module ID

    _FIELDS: Final[tuple[BMSDp[BMSValue], ...]] = (
        BMSDp("voltage", 0, 1, False, lambda x: x / 100, _Msg.prim),
        BMSDp("current", 7, 1, False, float, _Msg.prim),
        BMSDp("battery_level", 8, 1, False, lambda x: x, _Msg.prim),
        BMSDp("cycle_charge", 2, 1, False, lambda x: x, _Msg.stat),
        BMSDp("total_charge", 3, 1, False, lambda x: x, _Msg.stat),
    )
    _FIELDS_FIXED: Final[tuple[BMSDp[BMSValue], ...]] = (
        BMSDp("voltage", 2, 1, False, lambda x: x / 10, _Msg.prim),
        BMSDp("battery_level", 3, 1, False, int, _Msg.prim),
        BMSDp("cycle_charge", 1, 1, False, lambda x: x / 10, _Msg.prim),
        BMSDp("current", 6, 1, False, lambda x: x / 10, _Msg.prim),
        BMSDp("power", 7, 1, False, lambda x: x, _Msg.prim),
        BMSDp("battery_charging", 5, 1, False, lambda x: x == 1, _Msg.prim),
    )
    _PFIELDS: Final[tuple[BMSDp[BMSPackValue], ...]] = (
        BMSDp("cell_count", 5, 1, False, int),
        BMSDp("delta_cell_voltage", 8, 2, False),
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
        self._msg: dict[int, bytes] = {}

    @staticmethod
    @override
    def _device_matchers() -> tuple[MatcherPattern, ...]:
        """Return the Bluetooth advertisement patterns used to identify the BMS."""
        return (
            MatcherPattern(
                local_name="Li[0-9]-*",
                service_uuid=BMS._uuid_services()[0],
                manufacturer_id=19784,
                connectable=True,
            ),
        )

    @staticmethod
    @override
    def _uuid_services() -> tuple[str, ...]:
        """Return the UUIDs of the services required by the BMS."""
        return (normalize_uuid_str("ffe0"),)

    @staticmethod
    @override
    def _uuid_rx() -> str:
        """Return the UUID (16/32/128-bit) of the characteristic providing notifications."""
        return "ffe1"

    @staticmethod
    @override
    def _uuid_tx() -> str:
        """Return the UUID (16/32/128-bit) of the characteristic used to send commands.

        Raises:
            NotImplementedError: if the BMS is receive-only and has no write characteristic.
        """
        raise NotImplementedError

    @override
    def _notification_handler(self, sender: BleakGATTCharacteristic, data: bytearray) -> None:
        """Handle the RX characteristics notify event (new data arrives)."""
        self._log.debug("RX BLE data: %s", data)

        self._frame.extend(data)

        while (idx := self._frame.find(b"\r\n")) >= 0:
            line = bytes(self._frame[:idx])
            del self._frame[: idx + 2]

            if not line:
                continue

            if line == b"ERROR":
                self._log.debug("ignoring command response: %s", line)
                continue

            fields: int = line.count(b",") + 1

            if line.startswith(b"#,") and fields >= BMS._MIN_FIELDS_MOD:
                module_id: bytes = line.split(b",", 3)[2]
                if not module_id.isdigit() or int(module_id) > BMS._MAX_MODULE:
                    self._log.debug("invalid pack ID: %s", line)
                    continue
                self._msg[int(module_id) << 8] = line
            elif line.startswith(BMS._HEAD_STAT) and fields >= BMS._MIN_FIELDS_STAT:
                self._msg[BMS._Msg.stat] = line
            elif line[:1].isdigit() and fields >= BMS._MIN_FIELDS_PRIM:
                self._msg[BMS._Msg.prim] = line

        if self._msg.keys() >= {m.value for m in BMS._Msg}:
            self._msg_event.set()

        if len(self._frame) > BMS._BLE_MAX_ATTR_SIZE:
            self._log.debug("invalid frame")
            self._frame.clear()

    @staticmethod
    def _is_fixed_length(msg: bytes) -> bool:
        """Detect the zero-padded fixed-length stream variant."""
        # check number of fields and battery ID < 10 as comma separated has voltage as first field
        return len(msg) == BMS._FIXED_LEN_PRIM and msg.find(b",") == 1

    @staticmethod
    def _csv(data: bytes) -> list[str]:
        """Split a CSV line into its fields."""
        return data.decode("ascii").strip().split(",")

    @staticmethod
    def _int(value: str) -> int:
        """Convert a numeric CSV field, rejecting implausibly long values."""
        if len(value) > BMS._MAX_DIGITS:
            raise BMSDataError(f"numeric field too long: {value}")
        return int(value)

    @staticmethod
    def _temperature(value: str) -> float:
        """Convert a CSV temperature field to Celsius (decimal values are already Celsius)."""
        if len(value) > BMS._MAX_DIGITS:
            raise BMSDataError(f"numeric field too long: {value}")
        temperature: float = float(value)
        return temperature if "." in value else round((temperature - 32) * 5 / 9, 3)

    @staticmethod
    def _decode_module(data: bytes) -> PackSample:
        """Decode a module information CSV line."""
        fields: Final[list[str]] = data.decode("ascii").split(",")
        result: PackSample = {}
        for field in BMS._PFIELDS:
            values: list[str] = fields[field.pos : field.pos + field.size]
            if field.key == "delta_cell_voltage":
                result[field.key] = (BMS._int(values[1]) - BMS._int(values[0])) / 100
            else:
                result[field.key] = field.fct(BMS._int(values[0]))
        result["temperatures"] = BMS._decode_temp(data, start=6, values=2)

        cell_count: int = result.get("cell_count", 0)
        cell_values: list[str] = fields[13 : 13 + cell_count]
        if len(cell_values) == cell_count:
            result["cell_voltages"] = [BMS._int(value) / 100 for value in cell_values]
        return result

    @override
    async def _update(self) -> BMSSample:
        """Update battery status information."""
        try:
            await asyncio.wait_for(self._wait_event(), timeout=BMS._TIMEOUT)
            prim: Final[bytes] = self._msg[BMS._Msg.prim]
            result: BMSSample
            if BMS._is_fixed_length(prim):
                result = BMS._decode_data(BMS._FIELDS_FIXED, self._msg)
                result["temperatures"] = BMS._decode_temp(prim, start=8)
            else:
                result = BMS._decode_data(BMS._FIELDS, self._msg)
                result["cell_voltages"] = BMS._decode_cells(prim, cells=4, start=1, divider=100)
                result["temperatures"] = BMS._decode_temp(prim, start=5, values=2)
            result["problem_code"] = int(BMS._csv(prim)[9], 16) & BMS._PRB_MASK
            module_keys: Final[list[int]] = sorted(key for key in self._msg if key >= 0x100)
            if module_keys:
                result["packs"] = [
                    BMS._decode_module(self._msg[module_key]) for module_key in module_keys
                ]
        except (IndexError, ValueError) as exc:
            raise BMSDataError from exc
        finally:
            self._msg.clear()  # never keep lines across updates
            self._msg_event.clear()

        return result

    @staticmethod
    @override
    def _decode_data(
        fields: Iterable[BMSDp[BMSValue]],
        data: bytes | dict[int, bytes],
        *,
        byteorder: Literal["little", "big"] = "big",
        start: int = 0,
    ) -> BMSSample:
        """Decode scalar values of a CSV stream payload using the shared field definitions."""
        assert isinstance(data, dict)

        result: BMSSample = {}
        lines: dict[int, list[str]] = {}
        for field in fields:
            if field.idx not in data:
                continue
            if field.idx not in lines:
                lines[field.idx] = BMS._csv(data[field.idx])
            pos: int = start + field.pos
            if pos + field.size > len(lines[field.idx]):
                continue
            result[field.key] = field.fct(BMS._int(lines[field.idx][pos]))  # field.size is always 1

        return result

    @staticmethod
    @override
    def _decode_cells(
        data: bytes,
        *,
        cells: int,
        start: int,
        size: int = 1,
        gap: int = 0,
        byteorder: Literal["little", "big"] = "big",
        divider: int = 1000,
    ) -> list[float]:
        """Decode cell voltages from consecutive CSV fields."""
        msg: Final[list[str]] = BMS._csv(data)
        return [BMS._int(msg[idx]) / divider for idx in range(start, start + cells)]

    @staticmethod
    @override
    def _decode_temp(
        data: bytes,
        *,
        start: int,
        values: int = 1,
        size: int = 1,
        gap: int = 0,
        byteorder: Literal["little", "big"] = "big",
        signed: bool = True,
        offset: float = 0,
        divider: int = 1,
        types: tuple[TSKind, ...] = (),
    ) -> list[TS]:
        """Decode temperatures in degrees Fahrenheit from consecutive CSV fields to Celsius."""
        msg: Final[list[str]] = BMS._csv(data)
        return [TS(BMS._temperature(value)) for value in msg[start : start + values]]
