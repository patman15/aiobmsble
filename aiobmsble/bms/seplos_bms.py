"""Module to support Seplos V3 smart BMS.

Copyright (c) 2024-present Patrick Loschmidt
Project: aiobmsble, https://pypi.org/p/aiobmsble/
License: Apache-2.0, http://www.apache.org/licenses/
"""

from functools import lru_cache
from typing import ClassVar, Final, override

from bleak.backends.characteristic import BleakGATTCharacteristic
from bleak.uuids import normalize_uuid_str

from aiobmsble import (
    BMSInfo,
    BMSLimits,
    BMSSample,
    Limit,
    PackSample,
    PrbType as PT,
    Severity as Sv,
    TSKind,
)
from aiobmsble._validation import raise_if
from aiobmsble.basebms import BaseBMS
from aiobmsble.exceptions import BMSDataError
from aiobmsble.plugin import (
    UINT16_MAX,
    BMSDp,
    BMSPackValue,
    BMSPrbDef,
    BMSValue,
    CellDp,
    LimitDp,
    MatcherPattern,
    TempDp,
    crc_modbus,
    swap32,
)


class BMS(BaseBMS):
    """Seplos V3 smart BMS class implementation."""

    INFO: ClassVar[BMSInfo] = {"manufacturer": "Seplos", "model": "smart BMS V3"}
    _CMD_READ: Final[list[int]] = [0x01, 0x04]
    _HEAD_LEN: Final[int] = 3
    _CRC_LEN: Final[int] = 2
    _PIA_LEN: Final[int] = 0x11
    _PIB_LEN: Final[int] = 0x1A
    _EIA_LEN: Final[int] = _PIB_LEN
    _EIB_LEN: Final[int] = 0x16
    _EIC_LEN: Final[int] = 0x5
    _SPA_LEN: Final[int] = 0x35
    _SPA_BLOCKS: Final[tuple[int, int]] = (0x1300, 0x1335)  # start registers
    _TEMP_START: Final[int] = _HEAD_LEN + 32
    _MAX_PACKS: Final[int] = 0x10  # maximum number of battery packs
    # problem_code bytes (EIC 0x2208..0x2248): TB02, TB03, TB05, TB06, TB15 (MSB first)
    _PRB_MASK: Final[int] = 0xFFFF00FF00FF0000FF
    _PROBLEMS: ClassVar[tuple[BMSPrbDef, ...]] = (
        # byte 0: voltage event code (TB02)
        BMSPrbDef(1 << 64, PT.CELL_OV, Sv.WARN),
        BMSPrbDef(1 << 65, PT.CELL_OV),
        BMSPrbDef(1 << 66, PT.CELL_UV, Sv.WARN),
        BMSPrbDef(1 << 67, PT.CELL_UV),
        BMSPrbDef(1 << 68, PT.PACK_OV, Sv.WARN),
        BMSPrbDef(1 << 69, PT.PACK_OV),
        BMSPrbDef(1 << 70, PT.PACK_UV, Sv.WARN),
        BMSPrbDef(1 << 71, PT.PACK_UV),
        # byte 1: cell temperature event code (TB03)
        BMSPrbDef(1 << 56, PT.CHARGE_OT, Sv.WARN),
        BMSPrbDef(1 << 57, PT.CHARGE_OT),
        BMSPrbDef(1 << 58, PT.CHARGE_UT, Sv.WARN),
        BMSPrbDef(1 << 59, PT.CHARGE_UT),
        BMSPrbDef(1 << 60, PT.DISCHARGE_OT, Sv.WARN),
        BMSPrbDef(1 << 61, PT.DISCHARGE_OT),
        BMSPrbDef(1 << 62, PT.DISCHARGE_UT, Sv.WARN),
        BMSPrbDef(1 << 63, PT.DISCHARGE_UT),
        # byte 3: current event code 1 (TB05)
        BMSPrbDef(1 << 40, PT.CHARGE_OC, Sv.WARN),
        BMSPrbDef(1 << 41, PT.CHARGE_OC),
        BMSPrbDef(1 << 42, PT.CHARGE_OC, text="Charge second level overcurrent"),
        BMSPrbDef(1 << 43, PT.DISCHARGE_OC, Sv.WARN),
        BMSPrbDef(1 << 44, PT.DISCHARGE_OC),
        BMSPrbDef(1 << 45, PT.DISCHARGE_OC, text="Discharge second level overcurrent"),
        BMSPrbDef(1 << 46, PT.SHORT_CIRCUIT),
        # byte 5: residual capacity event code (TB06)
        BMSPrbDef(1 << 26, PT.LOW_SOC, Sv.WARN),
        BMSPrbDef(1 << 27, PT.LOW_SOC, Sv.PROTECT),
        BMSPrbDef(1 << 28, PT.CELL_IMBALANCE, Sv.WARN, text="Cell difference"),
        # byte 8: hard fault event code (TB15)
        BMSPrbDef(1 << 0, PT.SENSOR_FAILURE, text="NTC"),
        BMSPrbDef(1 << 1, PT.AFE_FAILURE),
        BMSPrbDef(1 << 2, PT.FET_FAILURE, text="Charge MOSFET"),
        BMSPrbDef(1 << 3, PT.FET_FAILURE, text="Discharge MOSFET"),
        BMSPrbDef(1 << 4, PT.CELL_FAILURE),
        BMSPrbDef(1 << 5, PT.OTHER, Sv.FAULT, text="Break line"),
        BMSPrbDef(1 << 6, PT.OTHER, Sv.FAULT, text="Key"),
        BMSPrbDef(1 << 7, PT.OTHER, Sv.WARN, text="Aerosol"),
    )
    _QUERY: Final[dict[str, tuple[int, int, int]]] = {
        # name: fct, address, count
        "EIA": (0x4, 0x2000, _EIA_LEN),
        "EIB": (0x4, 0x2100, _EIB_LEN),
        "EIC": (0x1, 0x2200, _EIC_LEN),
    }
    _PQUERY: Final[dict[str, tuple[int, int, int]]] = {
        "PIA": (0x4, 0x1000, _PIA_LEN),
        "PIB": (0x4, 0x1100, _PIB_LEN),
    }
    _FIELDS: Final[tuple[BMSDp[BMSValue], ...]] = (  # Protocol Seplos V3
        BMSDp("voltage", 0, 4, False, lambda x: swap32(x) / 100, _EIA_LEN),
        BMSDp("current", 4, 4, True, lambda x: swap32(x, signed=True) / 10, _EIA_LEN),
        BMSDp("cycle_charge", 8, 4, False, lambda x: swap32(x) / 100, _EIA_LEN),
        BMSDp("design_capacity", 20, 4, False, lambda x: swap32(x) // 100, _EIA_LEN),
        BMSDp("pack_count", 44, 2, False, idx=_EIA_LEN),
        BMSDp("cycles", 46, 2, False, idx=_EIA_LEN),
        BMSDp("battery_level", 48, 2, False, lambda x: x / 10, _EIA_LEN),
        BMSDp("battery_health", 50, 2, False, lambda x: x / 10, _EIA_LEN),
        BMSDp("problem_code", 1, 9, False, lambda x: x & BMS._PRB_MASK, _EIC_LEN),
        BMSDp("discharge_mosfet", 7, 1, False, lambda x: bool(x & 1), _EIC_LEN),
        BMSDp("charge_mosfet", 7, 1, False, lambda x: bool(x & 2), _EIC_LEN),
        BMSDp("heater", 7, 1, False, lambda x: bool(x & 8), _EIC_LEN),
        BMSDp("balancer", 7, 1, False, lambda x: bool(x & 4), _EIC_LEN),  # limit FET
    )
    _PFIELDS: Final[tuple[BMSDp[BMSPackValue], ...]] = (
        BMSDp("voltage", 0, 2, False, lambda x: x / 100),
        BMSDp("current", 2, 2, True, lambda x: x / 100),
        BMSDp("cycle_charge", 4, 2, False, lambda x: x / 100),
        BMSDp("design_capacity", 6, 2, False, lambda x: x // 100),
        BMSDp("battery_level", 10, 2, False, lambda x: x / 10),
        BMSDp("battery_health", 12, 2, False, lambda x: x / 10),
        BMSDp("cycles", 14, 2, False, lambda x: x),
    )
    # SPA register offsets: byte position = 2 * (register - 0x1300)
    _LIMIT_FIELDS: Final[tuple[LimitDp, ...]] = (
        LimitDp(Limit.PACK_OVP, "trip", 10, scale=0.01),  # 0x1305
        LimitDp(Limit.PACK_OVP, "release", 8, scale=0.01),  # 0x1304
        LimitDp(Limit.PACK_UVP, "trip", 18, scale=0.01),  # 0x1309
        LimitDp(Limit.PACK_UVP, "release", 16, scale=0.01),  # 0x1308
        LimitDp(Limit.CELL_OVP, "trip", 26, scale=0.001),  # 0x130D
        LimitDp(Limit.CELL_OVP, "release", 24, scale=0.001),  # 0x130C
        LimitDp(Limit.CELL_UVP, "trip", 34, scale=0.001),  # 0x1311
        LimitDp(Limit.CELL_UVP, "release", 32, scale=0.001),  # 0x1310
        LimitDp(Limit.CHARGE_OCP, "trip", 46),  # 0x1317
        LimitDp(Limit.CHARGE_OCP, "release", 42),  # 0x1315
        LimitDp(Limit.CHARGE_OCP, "delay", 48, scale=0.1),  # 0x1318
        LimitDp(Limit.DISCHARGE_OCP, "trip", 58, scale=-1, signed=True),  # 0x131D
        LimitDp(Limit.DISCHARGE_OCP, "delay", 60, scale=0.1),  # 0x131E
        LimitDp(Limit.CHARGE_OTP, "trip", 100, scale=0.1, offset=273.1),  # 0x1332
        LimitDp(Limit.CHARGE_OTP, "release", 98, scale=0.1, offset=273.1),  # 0x1331
        LimitDp(Limit.CHARGE_UTP, "trip", 108, scale=0.1, offset=273.1),  # 0x1336
        LimitDp(Limit.CHARGE_UTP, "release", 106, scale=0.1, offset=273.1),  # 0x1335
        LimitDp(Limit.DISCHARGE_OTP, "trip", 116, scale=0.1, offset=273.1),  # 0x133A
        LimitDp(Limit.DISCHARGE_OTP, "release", 114, scale=0.1, offset=273.1),  # 0x1339
        LimitDp(Limit.DISCHARGE_UTP, "trip", 124, scale=0.1, offset=273.1),  # 0x133E
        LimitDp(Limit.DISCHARGE_UTP, "release", 122, scale=0.1, offset=273.1),  # 0x133D
        LimitDp(Limit.FET_OTP, "trip", 148, scale=0.1, offset=273.1),  # 0x134A
        LimitDp(Limit.FET_OTP, "release", 146, scale=0.1, offset=273.1),  # 0x1349
    )
    _CMDS: Final = frozenset({field[2] for field in _QUERY.values()})
    _PCMDS: Final = frozenset({field[2] for field in _PQUERY.values()})
    _VALID_CMDS: Final = frozenset(_CMDS | _PCMDS | {_SPA_LEN})

    @override
    def _init_state(self) -> None:
        """Initialize private BMS members."""
        self._msg: dict[int, bytes] = {}
        self._pack_count: int = 0  # number of battery packs
        self._pkglen: int = 0  # expected packet length

    @staticmethod
    @override
    def _device_matchers() -> tuple[MatcherPattern, ...]:
        """Return the Bluetooth advertisement patterns used to identify the BMS."""
        return tuple(
            {
                "local_name": pattern,
                "service_uuid": BMS._uuid_services()[0],
                "connectable": True,
            }
            for pattern in ("SP??B*", "XZHX*", "CSY*", "SP1??B*", "ST*")
        )

    # setup UUIDs
    #    serv fff0
    # 	 char fff1 (#16): ['read', 'notify']
    # 	 char fff2 (#20): ['read', 'write-without-response', 'write']
    @staticmethod
    @override
    def _uuid_services() -> tuple[str, ...]:
        """Return the UUIDs of the services required by the BMS."""
        return (normalize_uuid_str("fff0"),)

    @staticmethod
    @override
    def _uuid_rx() -> str:
        """Return the UUID (16/32/128-bit) of the characteristic providing notifications."""
        return "fff1"

    @staticmethod
    @override
    def _uuid_tx() -> str:
        """Return the UUID (16/32/128-bit) of the characteristic used to send commands."""
        return "fff2"

    @override
    async def _fetch_limits(self) -> BMSLimits:
        """Fetch the protection thresholds from the SPA register blocks."""
        payload = bytearray()
        for start in BMS._SPA_BLOCKS:
            await self._await_msg(BMS._cmd(0x0, 0x4, start, BMS._SPA_LEN))
            if BMS._SPA_LEN not in self._msg:
                raise BMSDataError
            payload += self._msg.pop(BMS._SPA_LEN)[BMS._HEAD_LEN : -BMS._CRC_LEN]
        return BMS._decode_limits(BMS._LIMIT_FIELDS, bytes(payload))

    @override
    async def _init_connection(
        self, char_notify: BleakGATTCharacteristic | int | str | None = None
    ) -> None:
        """Initialize RX/TX characteristics."""
        await super()._init_connection()
        self._pack_count = 0
        self._pkglen = 0

    @override
    def _notification_handler(self, sender: BleakGATTCharacteristic, data: bytearray) -> None:
        """Retrieve BMS data update."""

        if (
            len(data) > BMS._HEAD_LEN + BMS._CRC_LEN
            and data[0] <= self._pack_count
            and data[1] & 0x7F in BMS._CMD_READ  # include read errors
            and data[2] >= BMS._HEAD_LEN + BMS._CRC_LEN
        ):
            self._frame.clear()
            self._pkglen = data[2] + BMS._HEAD_LEN + BMS._CRC_LEN
        elif (  # error message
            len(data) == BMS._HEAD_LEN + BMS._CRC_LEN
            and data[0] <= self._pack_count
            and data[1] & 0x80
        ):
            self._log.debug("RX error: %X", data[2])
            self._frame.clear()
            self._pkglen = BMS._HEAD_LEN + BMS._CRC_LEN

        self._frame.extend(data)
        self._log.debug("RX BLE data (%s): %s", "start" if data == self._frame else "cnt.", data)

        # verify that data is long enough
        if len(self._frame) < self._pkglen:
            return

        if not self._check_integrity(
            self._frame,
            crc_modbus,
            slice(None, self._pkglen - 2),
            slice(self._pkglen - 2, self._pkglen),
            "little",
        ):
            self._frame.clear()
            return

        if self._frame[2] >> 1 not in BMS._VALID_CMDS or self._frame[1] & 0x80:
            self._log.debug("unknown message: %s, length: %s", self._frame[0:2], self._frame[2])
            self._frame.clear()
            return

        if len(self._frame) != self._pkglen:
            self._log.debug(
                "wrong data length (%i!=%s): %s",
                len(self._frame),
                self._pkglen,
                self._frame,
            )

        self._msg[self._frame[0] << 8 | self._frame[2] >> 1] = bytes(self._frame)
        self._frame.clear()
        self._msg_event.set()

    @staticmethod
    @lru_cache(maxsize=32)
    def _cmd(device: int, cmd: int, start: int, count: int) -> bytes:
        """Assemble a Seplos BMS (only read) command."""
        raise_if(device >= 0, ValueError, f"device must be >= 0, got {device}")
        raise_if(
            device <= BMS._MAX_PACKS or device in (0xC0, 0xE0),
            ValueError,
            f"unsupported device id: {device}",
        )
        raise_if(cmd in (0x01, 0x04), ValueError, f"unsupported command: {cmd}")
        raise_if(start >= 0, ValueError, f"start must be >= 0, got {start}")
        raise_if(count > 0, ValueError, f"count must be positive, got {count}")
        raise_if(
            start + count <= UINT16_MAX, ValueError, f"end must be <= 65535, got {start + count}"
        )
        frame: bytearray = bytearray([device, cmd])
        frame.extend(int.to_bytes(start, 2, byteorder="big"))
        frame.extend(int.to_bytes(count * (0x10 if cmd == 0x1 else 0x1), 2, byteorder="big"))
        frame.extend(int.to_bytes(crc_modbus(frame), 2, byteorder="little"))
        return bytes(frame)

    @override
    async def _update(self) -> BMSSample:
        """Update battery status information."""
        self._msg.clear()
        for block in BMS._QUERY.values():
            await self._await_msg(BMS._cmd(0x0, *block))
        if not BMS._CMDS.issubset(self._msg.keys()):
            raise BMSDataError

        data: BMSSample = BMS._decode_data(BMS._FIELDS, self._msg, start=BMS._HEAD_LEN)

        self._pack_count = min(data.get("pack_count", 0), BMS._MAX_PACKS)

        for pack in range(1, 1 + self._pack_count):
            for block in BMS._PQUERY.values():
                await self._await_msg(self._cmd(pack, *block))
            if not {pack << 8 | cmd for cmd in BMS._PCMDS}.issubset(self._msg.keys()):
                raise BMSDataError

            pack_sample: PackSample = BMS._decode_pack(
                BMS._PFIELDS, self._msg[pack << 8 | BMS._PIA_LEN], start=BMS._HEAD_LEN
            )
            pack_sample["cell_voltages"] = BMS._decode_cells(
                self._msg[pack << 8 | BMS._PIB_LEN], CellDp(values=16, start=BMS._HEAD_LEN)
            )

            # add temperature sensors (4x cell temperature + 4 reserved)
            pack_sample["temperatures"] = BMS._decode_temp(
                self._msg[pack << 8 | BMS._PIB_LEN],
                TempDp(
                    start=BMS._TEMP_START,
                    values=4,
                    signed=False,
                    offset=2731,
                    divider=10,
                    types=(TSKind.CELL,) * 4,
                ),
            ) + BMS._decode_temp(
                self._msg[pack << 8 | BMS._PIB_LEN],
                TempDp(
                    start=BMS._TEMP_START + 16,
                    values=2,
                    signed=False,
                    offset=2731,
                    divider=10,
                    types=(TSKind.AMBIENT, TSKind.MOSFET),
                ),
            )

            data.setdefault("packs", []).append(pack_sample)

        return data
