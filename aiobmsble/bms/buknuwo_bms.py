"""Module to support Buknuwo BMS.

Copyright (c) 2024-present Patrick Loschmidt
Project: aiobmsble, https://pypi.org/p/aiobmsble/
License: Apache-2.0, http://www.apache.org/licenses/
"""

from typing import ClassVar, Final, override

from bleak.backends.characteristic import BleakGATTCharacteristic

from aiobmsble import BMSInfo, BMSSample, TSKind
from aiobmsble.basebms import BaseBMS
from aiobmsble.plugin import BMSDp, BMSValue, GattDef, MatcherPattern, TempDp, crc_modbus


class BMS(BaseBMS):
    """Buknuwo BMS implementation."""

    INFO: ClassVar[BMSInfo] = {"manufacturer": "Buknuwo", "model": "smart battery"}
    GATT: ClassVar[GattDef] = GattDef(
        services=("00002760-08c2-11e1-9073-0e8ac72e1001",),
        rx="00002760-08c2-11e1-9073-0e8ac72e0002",
        tx="00002760-08c2-11e1-9073-0e8ac72e0001",
    )
    _DEV_ID: Final[int] = 0x1
    _HEAD: Final[bytes] = b"\x01\x03"  # dev, read (0x03)
    _HEAD_LEN: Final[int] = 3  # device id, function code, byte count
    _MIN_LEN: Final[int] = 5  # length of frame, including SOF and checksum
    _MAX_TEMP: Final[int] = 10  # maximum number of cell temperature
    _PRB_MASK: Final[int] = 0xFF3FFF7F007F
    _FIELDS: Final[tuple[BMSDp[BMSValue], ...]] = (
        BMSDp("current", 3, 2, True, lambda x: x / 100),
        BMSDp("voltage", 5, 2, False, lambda x: x / 100),
        BMSDp("battery_level", 7, 2, False),
        BMSDp("battery_health", 9, 2, False),
        BMSDp("cycle_charge", 11, 2, False, lambda x: x / 100),
        BMSDp("design_capacity", 15, 2, False, lambda x: x // 100),
        BMSDp("cycles", 17, 2, False),
        BMSDp("charge_mosfet", 25, 1, False, lambda x: bool(x & 0x4)),
        BMSDp("discharge_mosfet", 25, 1, False, lambda x: bool(x & 0x8)),
        BMSDp("problem_code", 21, 6, False, lambda x: x & BMS._PRB_MASK),
    )
    _CMDS: Final[tuple[tuple[int, int], ...]] = ((0x0, 0xD), (0x39, 0x1))
    _RESPS: Final[frozenset[int]] = frozenset(cmd[1] for cmd in _CMDS)

    @override
    def _init_state(self) -> None:
        """Initialize private BMS members."""
        self._exp_len: int = 0
        self._msg: dict[int, bytes] = {}

    @staticmethod
    @override
    def _device_matchers() -> tuple[MatcherPattern, ...]:
        """Return the Bluetooth advertisement patterns used to identify the BMS."""
        return (
            {"local_name": "CDZG*", "connectable": True},
            {"local_name": "MEY-?????-*", "connectable": True},
        )

    @override
    def _notification_handler(self, sender: BleakGATTCharacteristic, data: bytearray) -> None:
        """Handle the RX characteristics notify event (new data arrives)."""

        if (
            len(data) > BMS._MIN_LEN
            and data.startswith(BMS._HEAD)
            and (not self._frame or len(self._frame) >= self._exp_len)
        ):
            self._exp_len = BMS._MIN_LEN + data[2]
            self._frame.clear()

        self._frame.extend(data)
        self._log.debug("RX BLE data (%s): %s", "start" if data == self._frame else "cnt.", data)

        if len(self._frame) < BMS._HEAD_LEN or len(self._frame) < self._frame[2] + BMS._MIN_LEN:
            return

        if not self._check_integrity(
            self._frame, crc_modbus, slice(None, -2), slice(-2, None), "little"
        ):
            self._frame.clear()
            return

        self._msg[self._frame[2] // 2] = bytes(self._frame)
        self._frame.clear()
        self._msg_event.set()

    @override
    async def _update(self) -> BMSSample:
        """Update battery status information."""
        await self._query_modbus(self._msg, dev_id=BMS._DEV_ID, regset=BMS._CMDS)

        result: BMSSample = BMS._decode_data(BMS._FIELDS, self._msg[0xD])
        result["temperatures"] = BMS._decode_temp(
            self._msg[0x1], TempDp(start=3, divider=10, types=(TSKind.MOSFET,))
        )

        await self._query_modbus(
            self._msg, dev_id=BMS._DEV_ID, regset=((0x2E, (BMS._MAX_TEMP + 1)),)
        )

        result["temp_count"] = int.from_bytes(self._msg[BMS._MAX_TEMP + 1][3:5], "big")
        result["temperatures"].extend(
            BMS._decode_temp(
                self._msg[BMS._MAX_TEMP + 1],
                TempDp(
                    start=5,
                    values=result.get("temp_count", 0),
                    divider=10,
                    types=(TSKind.CELL,) * result.get("temp_count", 0),
                ),
            )
        )

        return result
