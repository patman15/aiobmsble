"""Module to support JBD smart BMS.

Copyright (c) 2024-present Patrick Loschmidt
Project: aiobmsble, https://pypi.org/p/aiobmsble/
License: Apache-2.0, http://www.apache.org/licenses/
"""

from functools import lru_cache
from typing import ClassVar, Final, override

from bleak.backends.characteristic import BleakGATTCharacteristic
from bleak.uuids import normalize_uuid_str

from aiobmsble import BMSInfo, BMSSample, PrbType as PT, TSKind
from aiobmsble._validation import raise_if
from aiobmsble.basebms import BaseBMS
from aiobmsble.exceptions import BMSAuthError, BMSDataError
from aiobmsble.plugin import (
    UINT8_MAX,
    BMSDp,
    BMSPrbDef,
    BMSValue,
    CellDp,
    MatcherPattern,
    TempDp,
    b2str,
    crc_sum,
    swap32,
)


class BMS(BaseBMS):
    """JBD smart BMS class implementation."""

    INFO: ClassVar[BMSInfo] = {"manufacturer": "Jiabaida", "model": "smart BMS"}
    _HEAD_INIT: Final[bytes] = b"\xff\xaa"  # header for initialization
    _HEAD_RSP: Final[bytes] = b"\xdd"  # header for responses
    _HEAD_CMD: Final[bytes] = b"\xdd\xa5"  # read header for commands
    _VALID_CMD: frozenset[int] = frozenset({0x03, 0x04, 0x05})
    _TAIL: Final[int] = 0x77  # tail for command
    _INIT_LEN: Final[int] = 5  # initialization frame size
    _INIT_CMD: Final[int] = 0x15  # initialization command/message type
    _INIT_SEQ: Final[int] = 0x01  # expected initialization sequence/length byte
    _INFO_LEN: Final[int] = 7  # minimum frame size
    _BASIC_INFO: Final[int] = 23  # basic info data length
    _MAX_CELL_COUNT: Final[int] = 32  # maximum number of cells supported
    _POS_SWVER: Final[int] = 22  # position of SW version
    _TEMP_TYPES: tuple[TSKind, ...] = (TSKind.CELL,) * 4
    _FIELDS: tuple[BMSDp[BMSValue], ...] = (
        BMSDp("voltage", 4, 2, False, lambda x: x / 100),
        BMSDp("current", 6, 2, True, lambda x: x / 100),
        BMSDp("cycle_charge", 8, 2, False, lambda x: x / 100),
        BMSDp("design_capacity", 10, 2, False, lambda x: x // 100),
        BMSDp("cycles", 12, 2, False),
        BMSDp("balancing_cells", 16, 4, False, swap32),
        BMSDp("problem_code", 20, 2, False),
        BMSDp("battery_level", 23, 1, False),
        BMSDp("charge_mosfet", 24, 1, False, lambda x: bool(x & 0x1)),
        BMSDp("discharge_mosfet", 24, 1, False, lambda x: bool(x & 0x2)),
        BMSDp("cell_count", 25, 1, False, lambda x: min(x, BMS._MAX_CELL_COUNT)),
        BMSDp("temp_count", 26, 1, False),  # count is not limited
    )  # general protocol v4
    _FIELDS_D10: tuple[BMSDp[BMSValue], ...] = (
        BMSDp("current", 6, 2, True, lambda x: x / 10),
        BMSDp("cycle_charge", 8, 2, False, lambda x: x / 10),
        BMSDp("design_capacity", 10, 2, False, lambda x: x // 10),
    )  # overrides for BMS reporting 100 mA / 100 mAh units
    _PROBLEMS: ClassVar[tuple[BMSPrbDef, ...]] = (
        BMSPrbDef(1 << 0, PT.CELL_OV),
        BMSPrbDef(1 << 1, PT.CELL_UV),
        BMSPrbDef(1 << 2, PT.PACK_OV),
        BMSPrbDef(1 << 3, PT.PACK_UV),
        BMSPrbDef(1 << 4, PT.CHARGE_OT),
        BMSPrbDef(1 << 5, PT.CHARGE_UT),
        BMSPrbDef(1 << 6, PT.DISCHARGE_OT),
        BMSPrbDef(1 << 7, PT.DISCHARGE_UT),
        BMSPrbDef(1 << 8, PT.CHARGE_OC),
        BMSPrbDef(1 << 9, PT.DISCHARGE_OC),
        BMSPrbDef(1 << 10, PT.SHORT_CIRCUIT),
        BMSPrbDef(1 << 11, PT.AFE_FAILURE),
        BMSPrbDef(1 << 12, PT.FET_LOCKED, text="MOSFET software lock"),
        BMSPrbDef(1 << 13, PT.OTHER, text="Charge timeout"),
    )  # bits 14, 15 undocumented

    ACCEPT_SECRET: ClassVar[bool] = True

    @override
    def _init_state(self) -> None:
        """Initialize private BMS members."""
        self._valid_reply: int = 0x00
        self._exp_len: int = 0
        self._msg: bytes = b""

    @staticmethod
    @override
    def _device_matchers() -> tuple[MatcherPattern, ...]:
        """Return the Bluetooth advertisement patterns used to identify the BMS."""
        return tuple(
            MatcherPattern(
                local_name=pattern,
                service_uuid=BMS._uuid_services()[0],
                connectable=True,
            )
            for pattern in (
                "12???BL*",  # SBL connect battery
                "24???BL*",  # SBL connect battery
                "@KsM:*",  # RVPOWER
                "J-?????Y*",  # Chins
                "JBD-*",
                "LSG-*",  # Lossigy battery
                "N-?????BL*",  # Nordström battery
                "OGR-*",  # OGRPHY
                "SBL-*",  # SBL
                "SJ-???-*",  # Supervolt Jumbo
                "SX1*",  # Supervolt v3
                "SX60*",  # Supervolt Ultra
                "TITAN-*",  # Titan battery
                "TZ-H*",  # CERRNSS battery
            )
        ) + tuple(
            MatcherPattern(oui=oui, service_uuid=BMS._uuid_services()[0], connectable=True)
            for oui in (
                "10:A5:62",  # CHINS
                "70:3E:97",
                "A2:C2:37",
                "A4:C1:37",
                "A4:C1:38",
                "A5:C2:37",
                "A5:C2:39",
                "A5:C2:3A",
                "AA:C2:37",
            )
        )

    @staticmethod
    @override
    def _uuid_services() -> tuple[str, ...]:
        """Return the UUIDs of the services required by the BMS."""
        return (normalize_uuid_str("ff00"),)

    @staticmethod
    @override
    def _uuid_rx() -> str:
        """Return the UUID (16/32/128-bit) of the characteristic providing notifications."""
        return "ff01"

    @staticmethod
    @override
    def _uuid_tx() -> str:
        """Return the UUID (16/32/128-bit) of the characteristic used to send commands."""
        return "ff02"

    @override
    async def _fetch_device_info(self) -> BMSInfo:
        """Fetch the device information via BLE."""
        await self._await_cmd_resp(0x03)
        if len(self._msg) <= BMS._POS_SWVER:
            raise BMSDataError
        sw_version: Final[int] = self._msg[BMS._POS_SWVER]
        result: BMSInfo = {"sw_version": f"{sw_version >> 4}.{sw_version & 0xF}"}
        try:
            await self._await_cmd_resp(0x05)
            result["hw_version"] = b2str(self._msg[4 : self._msg[3] + 4])
        except TimeoutError:
            pass
        return result

    def _notify_init_handler(self, _sender: BleakGATTCharacteristic, data: bytearray) -> None:
        """Handle the RX characteristics notify event (new init data arrives)."""
        self._log.debug("RX BLE data: %s", data)

        if not data.startswith(BMS._HEAD_INIT):
            self._log.debug("incorrect SOF")
            return

        if len(data) < BMS._INIT_LEN or len(data) < BMS._INIT_LEN + data[3]:
            self._log.debug("incorrect frame length")
            return

        if not self._check_integrity(data, crc_sum, slice(2, -1), slice(-1, None)):
            return

        if data[2] != BMS._INIT_CMD or data[3] != BMS._INIT_SEQ:
            self._log.debug("unexpected response")
            return

        self._msg = bytes(data)
        self._msg_event.set()

    @override
    async def _init_connection(
        self, char_notify: BleakGATTCharacteristic | int | str | None = None
    ) -> None:
        if self._cfg.secret:
            await self._client.start_notify(BMS._uuid_rx(), self._notify_init_handler)
            data: Final[bytes] = self._cfg.secret.encode(encoding="ASCII")
            try:
                await self._await_msg(
                    BMS._HEAD_INIT
                    + BMS._INIT_CMD.to_bytes(1)
                    + len(self._cfg.secret).to_bytes(1)
                    + data
                    + ((BMS._INIT_CMD + len(self._cfg.secret) + sum(data)) & 0xFF).to_bytes(1)
                )
            except TimeoutError:
                self._log.warning("Failed to initialize connection with secret")
                raise
            if self._msg[4] != 0x00:
                self._log.warning("incorrect secret")
                msg = "Incorrect secret."
                raise BMSAuthError(msg)

            await self._client.stop_notify(BMS._uuid_rx())

        await super()._init_connection(char_notify)

    @override
    def _notification_handler(self, sender: BleakGATTCharacteristic, data: bytearray) -> None:
        """Handle the RX characteristics notify event (new data arrives)."""
        if (
            len(data) >= BMS._INFO_LEN
            and data.startswith(BMS._HEAD_RSP)
            and data[1] in self._VALID_CMD
            and data[2] in (0x00, 0x80)
            and (not self._frame.startswith(BMS._HEAD_RSP))
        ):
            self._exp_len = BMS._INFO_LEN + data[3]
            self._frame.clear()

        self._frame.extend(data)
        self._log.debug("RX BLE data (%s): %s", "start" if data == self._frame else "cnt.", data)

        if not self._frame or len(self._frame) < self._exp_len:
            return

        # check correct frame ending
        frame_end: Final[int] = self._exp_len - 1
        if self._frame[frame_end] != BMS._TAIL:
            self._log.debug("incorrect frame end (length: %i).", len(self._frame))
            self._frame.clear()
            return

        if not self._check_integrity(
            self._frame, BMS._crc, slice(2, frame_end - 2), slice(frame_end - 2, frame_end)
        ):
            self._frame.clear()
            return

        if len(self._frame) != self._exp_len:
            self._log.debug("wrong data length (%i != %i)", len(self._frame), self._exp_len)

        if self._frame[1] != self._valid_reply or self._frame[2] & 0x80:
            self._log.debug(
                "unexpected response (type 0x%X, code: 0x%X)", self._frame[1], self._frame[2]
            )
            self._frame.clear()
            return

        self._msg = bytes(self._frame[: frame_end - 2])
        self._frame.clear()
        self._msg_event.set()

    @staticmethod
    def _crc(frame: bytes | bytearray) -> int:
        """Calculate JBD frame CRC."""
        return 0x10000 - sum(frame)

    @staticmethod
    @lru_cache(maxsize=32)
    def _cmd(cmd: int, data: bytes = b"") -> bytes:
        """Assemble a JBD BMS command."""
        raise_if(0 <= cmd <= UINT8_MAX, ValueError, f"cmd must be in [0, 255], got {cmd}")
        raise_if(len(data) <= UINT8_MAX, ValueError, f"data length must be <= 255, got {len(data)}")
        frame = bytes(BMS._HEAD_CMD + cmd.to_bytes(1) + len(data).to_bytes(1) + data)

        return frame + BMS._crc(frame[2:]).to_bytes(2, "big") + BMS._TAIL.to_bytes(1)

    async def _await_cmd_resp(self, cmd: int, data: bytes = b"") -> None:
        msg: Final[bytes] = BMS._cmd(cmd, data)
        self._valid_reply = msg[2]
        await self._await_msg(msg)
        self._valid_reply = 0x00

    @override
    async def _update(self) -> BMSSample:
        """Update battery status information."""

        await self._await_cmd_resp(0x03)
        result: BMSSample = BMS._decode_data(self._FIELDS, self._msg)

        # check for /10 scaling flag
        ctrl: Final[int] = 27 + 2 * result.get("temp_count", 0)
        if int.from_bytes(self._msg[ctrl : ctrl + 1]) & 0x80:
            result |= BMS._decode_data(self._FIELDS_D10, self._msg)

        result["temperatures"] = BMS._decode_temp(
            self._msg,
            TempDp(
                start=27,
                values=result.get("temp_count", 0),
                signed=False,
                offset=2731,
                divider=10,
                types=self._TEMP_TYPES,
            ),
        )

        await self._await_cmd_resp(0x04)
        result["cell_voltages"] = BMS._decode_cells(
            self._msg, CellDp(values=result.get("cell_count", 0), start=4, byteorder="big")
        )

        return result
