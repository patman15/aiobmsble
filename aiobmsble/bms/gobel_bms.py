"""Module to support Gobel Power BMS.

Copyright (c) 2024-present Patrick Loschmidt
Project: aiobmsble, https://pypi.org/p/aiobmsble/
License: Apache-2.0, http://www.apache.org/licenses/
"""

from typing import ClassVar, Final, override

from bleak.backends.characteristic import BleakGATTCharacteristic

from aiobmsble import BMSInfo, BMSSample, TempSensor, TSKind
from aiobmsble.basebms import BaseBMS
from aiobmsble.plugin import BMSDp, BMSValue, CellDp, MatcherPattern, TempDp, b2str, crc_modbus


class BMS(BaseBMS):
    """Gobel Power BLE BMS class implementation using Modbus RTU over BLE."""

    INFO: ClassVar[BMSInfo] = {"manufacturer": "Gobel Power", "model": "BLE BMS"}

    # Modbus constants
    _SLAVE_ADDR: Final[int] = 0x01
    _FUNC_READ: Final[int] = 0x03

    # Frame constants
    _MIN_FRAME_LEN: Final[int] = 5  # addr + func + len + 2*crc minimum
    _MIN_HEADER_LEN: Final[int] = 2  # header: addr + function code
    _MAX_CELLS: Final[int] = 32
    _MAX_TEMP: Final[int] = 8

    # Each command: (start_address, register_count)
    _RD_CMD_STATUS: Final[tuple[int, int]] = (
        0x0000,
        0x003B,  # 59 registers
    )
    _RD_CMD_DEV_INFO: Final[tuple[int, int]] = (
        0x00AA,
        0x0023,  # 35 registers
    )

    _FIELDS: Final[tuple[BMSDp[BMSValue], ...]] = (
        BMSDp("current", 0, 2, True, lambda x: x / 100),
        BMSDp("voltage", 2, 2, False, lambda x: x / 100),
        BMSDp("battery_level", 4, 2, False),
        BMSDp("battery_health", 6, 2, False),
        BMSDp("cycle_charge", 8, 2, False, lambda x: x / 100),
        BMSDp("design_capacity", 10, 2, False, lambda x: x // 100),
        BMSDp("cycles", 14, 2, False),
        BMSDp("problem_code", 16, 6, False),
        BMSDp("charge_mosfet", 28, 2, False, lambda x: bool(x & 0x4000)),
        BMSDp("discharge_mosfet", 28, 2, False, lambda x: bool(x & 0x8000)),
        BMSDp("cell_count", 30, 2, False, lambda x: x & 0xFF),
        BMSDp("temp_count", 92, 2, False, lambda x: x & 0xFF),
    )

    _CELLV_START: Final[int] = 35
    _TEMP_START: Final[int] = 97
    _TEMP_FET_OFFSET: Final[int] = 117
    _DEV_INFO_MIN_LEN: Final[int] = 65  # minimum frame length to decode device info
    # (sw_version: 3:21, serial_number: 23:43, model_id: 43:63)
    # sentinel: MOSFET temperature sensor not present (0xFFFF)
    _FET_TEMP_INVALID: Final[float] = -0.1

    @override
    def _init_state(self) -> None:
        """Initialize private BMS members."""
        self._msg: bytes = b""

    @staticmethod
    @override
    def _device_matchers() -> tuple[MatcherPattern, ...]:
        """Return the Bluetooth advertisement patterns used to identify the BMS."""
        return (
            {"local_name": "BMS-[0-9A-F]*", "connectable": True},
            {
                "local_name": "B[0-9D][0-9]*",
                "manufacturer_id": 65535,
                "manufacturer_data_start": [0x4E],
                "connectable": True,
            },
        )

    @staticmethod
    @override
    def _uuid_services() -> tuple[str, ...]:
        """Return the UUIDs of the services required by the BMS."""
        return ("00002760-08c2-11e1-9073-0e8ac72e1001",)

    @staticmethod
    @override
    def _uuid_rx() -> str:
        """Return the UUID (16/32/128-bit) of the characteristic providing notifications."""
        return "00002760-08c2-11e1-9073-0e8ac72e0002"

    @staticmethod
    @override
    def _uuid_tx() -> str:
        """Return the UUID (16/32/128-bit) of the characteristic used to send commands."""
        return "00002760-08c2-11e1-9073-0e8ac72e0001"

    @override
    async def _fetch_device_info(self) -> BMSInfo:
        """Fetch device info from BMS via Modbus."""
        # First get standard BLE device info (may contain generic values)
        info: BMSInfo = await super()._fetch_device_info()

        # Read device info registers via Modbus
        try:
            await self._await_msg(BMS._cmd_modbus(0x1, 0x3, *BMS._RD_CMD_DEV_INFO))
        except TimeoutError:
            return info

        if len(self._msg) >= BMS._DEV_INFO_MIN_LEN:
            info.update(
                {
                    "sw_version": b2str(self._msg[3:21]),
                    "serial_number": b2str(self._msg[23:43]),
                    "model_id": b2str(self._msg[43:63]),
                }
            )

        return info

    @override
    def _notification_handler(self, sender: BleakGATTCharacteristic, data: bytearray) -> None:
        """Handle the RX characteristics notify event (new data arrives)."""
        self._log.debug("RX BLE data (%s): %s", "start" if not self._frame else "cnt.", data)

        # Start of a new frame - check for valid Modbus response header
        if len(data) >= BMS._MIN_HEADER_LEN and data[0] == BMS._SLAVE_ADDR:
            # Check if it's a valid read response or error response
            if data[1] != BMS._FUNC_READ and data[1] != (BMS._FUNC_READ | 0x80):
                self._log.debug("unexpected function code: 0x%02X", data[1])
                return
            # Start new frame (clear any old data)
            self._frame.clear()
        elif not self._frame:
            self._log.debug("unexpected data, ignoring: %s", data.hex(" "))
            return

        self._frame.extend(data)

        # Check if we have enough data for minimum frame
        if len(self._frame) < BMS._MIN_FRAME_LEN:
            return

        # Check for error response
        if self._frame[1] == (BMS._FUNC_READ | 0x80):
            self._log.warning("Modbus error response: 0x%02X", self._frame[2])
            self._frame.clear()
            return

        # Get expected frame length from byte count field
        expected_len: Final[int] = BMS._MIN_FRAME_LEN + self._frame[2]

        if len(self._frame) < expected_len:
            return

        # Truncate if we received extra data
        del self._frame[expected_len:]

        if not self._check_integrity(
            self._frame, crc_modbus, slice(None, -2), slice(-2, None), "little"
        ):
            self._frame.clear()
            return

        self._log.debug("valid frame received: %d bytes", len(self._frame))
        self._msg = bytes(self._frame)
        self._msg_event.set()

    @override
    async def _update(self) -> BMSSample:
        """Update battery status information."""
        await self._await_msg(BMS._cmd_modbus(0x1, 0x3, *BMS._RD_CMD_STATUS))

        if self._msg[2] != BMS._RD_CMD_STATUS[1] * 2:
            self._log.debug(
                "incorrect response: %d bytes, expected %d",
                self._msg[2],
                BMS._RD_CMD_STATUS[1] * 2,
            )
            return {}

        result: BMSSample = BMS._decode_data(BMS._FIELDS, self._msg, byteorder="big", start=3)

        result["cell_voltages"] = BMS._decode_cells(
            self._msg,
            CellDp(values=min(result.get("cell_count", 0), BMS._MAX_CELLS), start=BMS._CELLV_START),
        )

        result["temperatures"] = BMS._decode_temp(
            self._msg,
            TempDp(
                start=BMS._TEMP_START,
                values=min(result.get("temp_count", 0), BMS._MAX_TEMP),
                divider=10,
            ),
        )

        # Append MOSFET temperature if valid (0xFFFF indicates no sensor)
        fet_temp: list[TempSensor] = BMS._decode_temp(
            self._msg,
            TempDp(start=BMS._TEMP_FET_OFFSET, divider=10, types=(TSKind.MOSFET,)),
        )
        if fet_temp[0] != BMS._FET_TEMP_INVALID:
            result["temperatures"].append(fet_temp[0])

        return result
