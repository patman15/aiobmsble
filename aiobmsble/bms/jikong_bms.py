"""Module to support Jikong smart BMS.

Copyright (c) 2024-present Patrick Loschmidt
Project: aiobmsble, https://pypi.org/p/aiobmsble/
License: Apache-2.0, http://www.apache.org/licenses/
"""

import asyncio
from functools import lru_cache
from typing import ClassVar, Final, override

from bleak.backends.characteristic import BleakGATTCharacteristic
from bleak.uuids import normalize_uuid_str

from aiobmsble import BMSInfo, BMSMode, BMSSample, PrbType as PT, Severity as Sv, TempSensor, TSKind
from aiobmsble._validation import raise_if
from aiobmsble.basebms import BaseBMS
from aiobmsble.exceptions import BMSUnsupportedError
from aiobmsble.plugin import (
    UINT8_MAX,
    BMSDp,
    BMSPrbDef,
    BMSValue,
    CellDp,
    MatcherPattern,
    b2str,
    crc_sum,
    lstr2int,
)


class BMS(BaseBMS):
    """Jikong smart BMS class implementation."""

    INFO: ClassVar[BMSInfo] = {"manufacturer": "Jikong", "model": "smart BMS"}
    _MODES: Final[dict[int, BMSMode]] = {
        0x00: BMSMode.BULK,
        0x01: BMSMode.ABSORPTION,
        0x02: BMSMode.FLOAT,
    }
    _HEAD_RSP: Final[bytes] = b"\x55\xaa\xeb\x90"  # header for responses
    _HEAD_CMD: Final[bytes] = b"\xaa\x55\x90\xeb"  # cmd header (endianness!)
    _READY_MSG: Final[bytes] = _HEAD_CMD + b"\xc8\x01\x01" + bytes(12) + b"\x44"
    _READY_TAG: Final[int] = _READY_MSG[4]
    _BT_MODULE_MSG: Final[bytes] = b"\x41\x54\x0d\x0a"  # AT\r\n from BLE module
    _TYPE_POS: Final[int] = 4  # frame type is right after the header
    _INFO_LEN: Final[int] = 300
    _MAX_VALUE_LEN: Final[int] = 13  # fixed 14-byte command value area
    _CELL_INFO_TAG: Final[int] = 0x02  # cell information message type
    _V11_SW_VERSION: Final[int] = 11  # minimum software version with cell-info protocol
    _V14_SW_VERSION: Final[int] = 14  # minimum software version with extended temp sensors
    _V15_SW_VERSION: Final[int] = 15  # minimum software version with battery mode
    _NO_TEMP: Final[int] = -2000  # sentinel temperature: no sensor (0.1 °C units)
    _FIELDS: Final[tuple[BMSDp[BMSValue], ...]] = (  # Protocol: JK02_32S; JK02_24S has offset -32
        BMSDp("voltage", 150, 4, False, lambda x: x / 1000),
        BMSDp("current", 158, 4, True, lambda x: x / 1000),
        BMSDp("problem_code", 166, 4, False),
        BMSDp("balance_current", 170, 2, True, lambda x: x / 1000),
        BMSDp("balancer", 172, 1, False, bool),
        BMSDp("battery_level", 173, 1, False),
        BMSDp("cycle_charge", 174, 4, False, lambda x: x / 1000),
        BMSDp("design_capacity", 178, 4, False, lambda x: x // 1000),
        BMSDp("cycles", 182, 4, False),
        BMSDp("battery_health", 190, 1, False),
        BMSDp("charge_mosfet", 198, 1, False, bool),
        BMSDp("discharge_mosfet", 199, 1, False, bool),
        BMSDp("temp_count", 214, 1, False),
        BMSDp("heater", 215, 1, False, bool),
        BMSDp("heater_current", 236, 2, True, lambda x: x / 1000),
    )
    _PROBLEMS: ClassVar[tuple[BMSPrbDef, ...]] = (
        BMSPrbDef(1 << 0, PT.OTHER, text="Wire resistance"),
        BMSPrbDef(1 << 1, PT.FET_OT),
        BMSPrbDef(1 << 2, PT.OTHER, text="Cell count is not equal to settings"),
        BMSPrbDef(1 << 4, PT.OTHER, Sv.INFO, text="Battery is fully charged"),
        BMSPrbDef(1 << 5, PT.PACK_OV),
        BMSPrbDef(1 << 6, PT.CHARGE_OC),
        BMSPrbDef(1 << 7, PT.SHORT_CIRCUIT, text="Charge short circuit"),
        BMSPrbDef(1 << 8, PT.CHARGE_OT),
        BMSPrbDef(1 << 9, PT.CHARGE_UT),
        BMSPrbDef(1 << 10, PT.COMM_FAILURE),
        BMSPrbDef(1 << 11, PT.CELL_UV),
        BMSPrbDef(1 << 12, PT.PACK_UV),
        BMSPrbDef(1 << 13, PT.DISCHARGE_OC),
        BMSPrbDef(1 << 14, PT.SHORT_CIRCUIT, text="Discharge short circuit"),
        BMSPrbDef(1 << 15, PT.DISCHARGE_OT),
        BMSPrbDef(1 << 16, PT.FET_FAILURE, text="Charging MOSFET"),
        BMSPrbDef(1 << 17, PT.FET_FAILURE, text="Discharging MOSFET"),
        BMSPrbDef(1 << 18, PT.OTHER, text="GPS disconnected"),
        BMSPrbDef(1 << 19, PT.OTHER, Sv.INFO, text="Modify password in time"),
        BMSPrbDef(1 << 20, PT.OTHER, text="Discharge on failed"),
        BMSPrbDef(1 << 21, PT.SYSTEM_OT, text="Battery overtemperature"),
        BMSPrbDef(1 << 22, PT.SENSOR_FAILURE, text="Temperature sensor"),
        BMSPrbDef(1 << 23, PT.OTHER, text="PL module anomaly"),
        BMSPrbDef(1 << 24, PT.OTHER, Sv.FAULT, text="SCP release failed"),
        BMSPrbDef(1 << 25, PT.DISCHARGE_OC, text="Discharge OCP II"),
        BMSPrbDef(1 << 26, PT.DISCHARGE_OC, text="Discharge OCP III"),
        BMSPrbDef(1 << 27, PT.DISCHARGE_UT),
        BMSPrbDef(1 << 28, PT.FET_LOCKED, Sv.PROTECT, text="GPS remote lock"),
    )  # JK02 error bit definitions; undocumented bits remain UNKNOWN

    @override
    def _init_state(self) -> None:
        """Initialize private BMS members."""
        self._msg: bytes = b""
        self._char_write_handle: int = -1
        self._sw_version: int = 0
        self._prot_offset: int = 0
        self._valid_reply: int = BMS._CELL_INFO_TAG
        self._bms_ready: bool = False

    @staticmethod
    @override
    def _device_matchers() -> tuple[MatcherPattern, ...]:
        """Return the Bluetooth advertisement patterns used to identify the BMS."""
        return tuple(
            MatcherPattern(
                {
                    "service_uuid": BMS._uuid_services()[0],
                    "connectable": True,
                    "manufacturer_id": m_id,
                }
            )
            for m_id in (0x0B65, 0x4B4A)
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
        """Return the UUID (16/32/128-bit) of the characteristic used to send commands."""
        return "ffe1"

    @override
    async def _fetch_device_info(self) -> BMSInfo:
        """Fetch the device information via BLE."""
        self._valid_reply = 0x03
        try:
            await self._await_msg(self._cmd(0x97), char=self._char_write_handle)
        finally:
            self._valid_reply = BMS._CELL_INFO_TAG
        return {
            "model": b2str(self._msg[6:22]),
            "hw_version": b2str(self._msg[22:30]),
            "sw_version": b2str(self._msg[30:38]),
            "name": b2str(self._msg[46:62]),
            "serial_number": b2str(self._msg[86:94]),
        }

    @override
    async def _init_connection(
        self, char_notify: BleakGATTCharacteristic | int | str | None = None
    ) -> None:
        """Initialize RX/TX characteristics and protocol state."""
        char_notify_handle: int = -1
        self._char_write_handle = -1
        self._bms_ready = False

        for service in self._client.services:
            for char in service.characteristics:
                if char.uuid == normalize_uuid_str(
                    BMS._uuid_rx()
                ) or char.uuid == normalize_uuid_str(BMS._uuid_tx()):
                    if "notify" in char.properties:
                        char_notify_handle = char.handle
                    if "write" in char.properties or "write-without-response" in char.properties:
                        self._char_write_handle = char.handle
        self._log.debug(
            "received characteristic handles #%i (notify), #%i (write).",
            char_notify_handle,
            self._char_write_handle,
        )
        if char_notify_handle == -1 or self._char_write_handle == -1:
            self._log.debug("failed to detect characteristics")
            msg = f"Failed to detect characteristics from {self.name}."
            raise BMSUnsupportedError(msg)

        await super()._init_connection()
        _bms_info: BMSInfo = await self._fetch_device_info()

        try:
            self._sw_version = lstr2int(_bms_info.get("sw_version", "0"))
        except ValueError:
            self._log.debug("invalid sw_version '%s', assuming 0", _bms_info.get("sw_version"))
            self._sw_version = 0
        self._log.debug("device information: %s", _bms_info)
        self._prot_offset = -32 if self._sw_version < BMS._V11_SW_VERSION else 0
        if not self._bms_ready:
            self._msg_event.clear()
            self._valid_reply = BMS._READY_TAG  # wait for BMS ready
            await asyncio.wait_for(self._wait_event(), timeout=BMS._TIMEOUT)
        self._valid_reply = BMS._CELL_INFO_TAG  # cell information

    @override
    def _notification_handler(self, sender: BleakGATTCharacteristic, data: bytearray) -> None:
        """Retrieve BMS data update."""

        if data.startswith(BMS._BT_MODULE_MSG):
            self._log.debug("filtering AT cmd")
            if not (data := data.removeprefix(BMS._BT_MODULE_MSG)):
                return

        if data.startswith(BMS._HEAD_RSP) or not self._frame.startswith(BMS._HEAD_RSP):
            if self._frame:
                self._log.debug("incomplete frame (%i bytes)", len(self._frame))
            self._frame.clear()

        self._frame.extend(data)

        self._log.debug("RX BLE data (%s): %s", "start" if data == self._frame else "cnt.", data)

        # verify that data is long enough
        if len(self._frame) < BMS._INFO_LEN and not self._frame.startswith(BMS._READY_MSG):
            return

        # check that message type is expected
        if self._frame[BMS._TYPE_POS] not in (self._valid_reply, BMS._READY_TAG):
            self._log.debug(
                "unexpected message type 0x%X (length %i)",
                self._frame[BMS._TYPE_POS],
                len(self._frame),
            )
            return

        # trim AT\r\n message from the end
        if self._frame.endswith(BMS._BT_MODULE_MSG):
            self._log.debug("trimming AT cmd")
            self._frame = self._frame.removesuffix(BMS._BT_MODULE_MSG)

        # set BMS ready if msg is attached to last responses (v19.05)
        if self._frame[BMS._INFO_LEN :].startswith(BMS._READY_MSG):
            self._log.debug("BMS reported ready")
            del self._frame[BMS._INFO_LEN : BMS._INFO_LEN + len(BMS._READY_MSG)]
            self._bms_ready = True

        # trim message in case oversized
        if len(self._frame) > BMS._INFO_LEN:
            self._log.debug("wrong data length (%i)", len(self._frame))
            del self._frame[BMS._INFO_LEN :]

        if not self._check_integrity(self._frame, crc_sum, slice(None, -1), slice(-1, None)):
            return

        # handle the ready message at any time
        if self._frame.startswith(BMS._READY_MSG):
            self._log.debug("BMS ready message")
            self._bms_ready = True
            self._frame.clear()
            if self._valid_reply == BMS._READY_TAG:
                self._msg_event.set()
            return

        self._msg = bytes(self._frame)
        self._frame.clear()
        self._msg_event.set()

    @staticmethod
    @lru_cache(maxsize=32)
    def _cmd(cmd: int, value: bytes = b"") -> bytes:
        """Assemble a Jikong BMS command."""
        raise_if(
            len(value) <= BMS._MAX_VALUE_LEN,
            ValueError,
            f"value length must be <= {BMS._MAX_VALUE_LEN}, got {len(value)}",
        )
        raise_if(0 <= cmd <= UINT8_MAX, ValueError, f"cmd must be in [0, 255], got {cmd}")
        frame: bytes = (
            BMS._HEAD_CMD
            + bytes([cmd, len(value)])
            + value
            + bytes(BMS._MAX_VALUE_LEN - len(value))
        )

        return bytes(frame) + crc_sum(frame).to_bytes(1)

    def _temp_pos(self) -> list[tuple[int, int, TSKind]]:
        sensors_v11: Final = [
            (0, 144, TSKind.MOSFET),
            (1, 162, TSKind.GENERIC),
            (2, 164, TSKind.GENERIC),
            (3, 254, TSKind.MOSFET),
        ]
        if self._sw_version >= BMS._V14_SW_VERSION:
            return [
                *sensors_v11,
                (4, 256, TSKind.GENERIC),
                (5, 258, TSKind.GENERIC),
            ]
        if self._sw_version >= BMS._V11_SW_VERSION:
            return sensors_v11
        return [
            (0, 130, TSKind.GENERIC),
            (1, 132, TSKind.GENERIC),
            (2, 134, TSKind.MOSFET),
        ]

    @staticmethod
    def _temp_count(
        data: bytes, temp_pos: list[tuple[int, int, TSKind]], mask: int
    ) -> list[TempSensor]:
        return [
            TempSensor(value / 10, T)
            for idx, pos, T in temp_pos
            if mask & (1 << idx)
            and (value := int.from_bytes(data[pos : pos + 2], byteorder="little", signed=True))
            != BMS._NO_TEMP
        ]

    @staticmethod
    def _conv_data(data: bytes, offs: int, sw_majv: int) -> BMSSample:
        """Return BMS data from status message."""

        result: BMSSample = BMS._decode_data(BMS._FIELDS, data, byteorder="little", start=offs)
        result["cell_count"] = int.from_bytes(
            data[70 + (offs >> 1) : 74 + (offs >> 1)], byteorder="little"
        ).bit_count()

        result["delta_cell_voltage"] = (
            int.from_bytes(data[76 + (offs >> 1) : 78 + (offs >> 1)], byteorder="little") / 1000
        )

        if sw_majv >= BMS._V15_SW_VERSION:
            result["battery_mode"] = BMS._MODES.get(data[280 + offs], BMSMode.UNKNOWN)

        return result

    @override
    async def _update(self) -> BMSSample:
        """Update battery status information."""
        if not self._msg_event.is_set() or self._msg[4] != BMS._CELL_INFO_TAG:
            # request cell info (only if data is not constantly published)
            self._log.debug("requesting cell info")
            await self._await_msg(data=BMS._cmd(0x96), char=self._char_write_handle)

        data: BMSSample = self._conv_data(self._msg, self._prot_offset, self._sw_version)
        data["temperatures"] = BMS._temp_count(
            self._msg, self._temp_pos(), data.get("temp_count", 0)
        )

        data["problem_code"] = (
            ((data.get("problem_code", 0)) >> 16)
            if self._prot_offset
            else data.get("problem_code", 0)
        )

        data["cell_voltages"] = BMS._decode_cells(
            self._msg, CellDp(values=data.get("cell_count", 0), start=6, byteorder="little")
        )

        self._msg_event.clear()
        return data
