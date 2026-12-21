r"""Module to support 123\\SmartBMS (123electric) generation 3.

Copyright (c) 2024-present Patrick Loschmidt
Project: aiobmsble, https://pypi.org/p/aiobmsble/
License: Apache-2.0, http://www.apache.org/licenses/
"""

import asyncio
from collections.abc import Iterable
from typing import ClassVar, Final, Literal, cast, override

from bleak.backends.characteristic import BleakGATTCharacteristic
from bleak.uuids import normalize_uuid_str

from aiobmsble import BMSInfo, BMSLimits, BMSSample, Limit, TempSensor, Threshold, TSKind
from aiobmsble._validation import raise_if
from aiobmsble.basebms import BaseBMS
from aiobmsble.exceptions import BMSAuthError, BMSCommandRejectedError, BMSDataError
from aiobmsble.plugin import BMSDp, BMSValue, LimitDp, MatcherPattern


class BMS(BaseBMS):
    r"""123\\SmartBMS gen3 implementation."""

    INFO: ClassVar[BMSInfo] = {"manufacturer": "123electric", "model": "123\\SmartBMS"}

    ACCEPT_SECRET: ClassVar[bool] = True  # requires a 4-digit PIN for authentication

    _ALIVE_INTERVAL: ClassVar[float | None] = 1.0  # s, keep-alive poll rate (app uses 330 ms)
    _CR: Final[bytes] = b"\r"
    _SEP: Final[bytes] = b"_"
    _FIELDS: tuple[BMSDp[BMSValue], ...] = (
        BMSDp("voltage", 1, 1, False, lambda x: x * BMS._V_SCALE, ord("U") << 8),
        BMSDp("current", 3, 1, False, lambda x: x * 0.05, ord("U") << 8),
        BMSDp("battery_level", 4, 1, False, idx=ord("E") << 8),
        BMSDp("battery_health", 1, 1, False, idx=ord("H") << 8),
    )
    HEX_UPPER: Final[frozenset[int]] = frozenset(b"0123456789ABCDEF")
    _LMSG: Final[int] = -1  # last message index
    _MAX_HEX_LEN: Final[int] = 8  # maximum number of hex digits per value
    _MIN_CELL_LINE_LEN: Final[int] = 7  # min cell line elements to read state2
    _MIN_VERSION_LEN: Final[int] = 3  # minimum version string length (major, minor, build-start)
    _MSG_FMT: Final[dict[str, int]] = {
        "U": 5,
        "T": 5,
        "M": 4,
        "V": 6,
        "C": 6,
        "E": 5,
        "H": 7,
        "B": 5,
    }
    _PING: Final[bytes] = b"$"
    _REPLIES: Final[frozenset[bytes]] = frozenset({b"OK", b"NA", b"WRONG", b"KO"})
    _RESPS: frozenset[int] = frozenset(field.idx for field in _FIELDS)
    _T_OFFS: Final[int] = 0x114  # temperature offset
    _TAGS: Final[frozenset[str]] = frozenset(_MSG_FMT)
    _V_SCALE: Final[float] = 0.005  # voltage scale factor
    # S2@ settings reply: field index in the ASCII message (checksum excluded)
    _LIMIT_FIELDS: Final[tuple[LimitDp, ...]] = (
        LimitDp(Limit.CELL_UVP, "trip", 0, scale=_V_SCALE),  # V-min
        LimitDp(Limit.CELL_OVP, "trip", 1, scale=_V_SCALE),  # V-max
        LimitDp(Limit.CHARGE_UTP, "trip", 2, offset=_T_OFFS),  # charge T-min
        LimitDp(Limit.CHARGE_OTP, "trip", 3, offset=_T_OFFS),  # T-max
        LimitDp(Limit.DISCHARGE_OTP, "trip", 3, offset=_T_OFFS),  # T-max (shared)
        LimitDp(Limit.DISCHARGE_UTP, "trip", 6, offset=_T_OFFS),  # discharge T-min
    )

    @override
    def _init_state(self) -> None:
        """Initialize private BMS members."""
        self._msg: dict[int, bytes] = {}
        self._cell_count: int = 0

    @staticmethod
    @override
    def _device_matchers() -> tuple[MatcherPattern, ...]:
        """Return the Bluetooth advertisement patterns used to identify the BMS."""
        return (
            MatcherPattern(
                local_name="123\\SmartBMS",
                service_uuid=BMS._uuid_services()[0],
                connectable=True,
            ),
        )

    @staticmethod
    @override
    def _uuid_services() -> tuple[str, ...]:
        """Return the UUIDs of the services required by the BMS."""
        return (normalize_uuid_str("6e400001-b5a3-f393-e0a9-e50e24dcca9e"),)

    @staticmethod
    @override
    def _uuid_rx() -> str:
        """Return the UUID (16/32/128-bit) of the characteristic providing notifications."""
        return "6e400003-b5a3-f393-e0a9-e50e24dcca9e"

    @staticmethod
    @override
    def _uuid_tx() -> str:
        """Return the UUID (16/32/128-bit) of the characteristic used to send commands."""
        return "6e400002-b5a3-f393-e0a9-e50e24dcca9e"

    @override
    async def _fetch_device_info(self) -> BMSInfo:
        """Fetch the device information via BLE."""
        await self._cmd_expect_ok(b"D!")
        await self._await_msg(b"V@" + BMS._CR)
        ver: Final[str] = self._msg.get(BMS._LMSG, b"").decode("ascii").split("_", 1)[0]
        if len(ver) < BMS._MIN_VERSION_LEN:
            raise BMSDataError
        build: Final[str] = ver[2:]
        await self._cmd_expect_ok(b"E!")
        return {"fw_version": f"{int(ver[0], 16)}.{int(ver[1], 16)}.{int(build, 16)}"}

    @staticmethod
    def _parse_int(hex_str: str) -> int:
        num: Literal[-1, 1] = 1
        if hex_str[:1] in ("+", "-"):
            num = -1 if hex_str[0] == "-" else 1
            hex_str = hex_str[1:]

        if len(hex_str) > BMS._MAX_HEX_LEN:
            return 0

        try:
            result = int(hex_str, 16)
            return result * num
        except ValueError:
            return 0

    @staticmethod
    def _parse_limits(elements: list[str]) -> BMSLimits:
        """Decode thresholds from the ASCII fields of the S2@ reply."""
        values: dict[Limit, dict[str, float]] = {}
        for field in BMS._LIMIT_FIELDS:
            if field.pos >= len(elements):
                continue  # field not present in this firmware
            raw: int = BMS._parse_int(elements[field.pos])
            values.setdefault(field.prot, {})[field.attr] = round(
                raw * field.scale - field.offset, 6
            )
        return {prot: Threshold(**attrs) for prot, attrs in values.items()}

    @override
    async def _fetch_limits(self) -> BMSLimits:
        """Fetch the protection thresholds from the settings reply (S2@)."""
        self._msg.pop(BMS._LMSG, None)  # discard stale reply
        await self._await_msg(b"S2@" + BMS._CR)
        reply: Final[bytes] = self._msg.pop(BMS._LMSG, b"")
        return BMS._parse_limits(reply.decode("ascii", errors="ignore").split("_")[:-1])

    @override
    async def _alive(self) -> None:
        """Send the keep-alive ping while connected."""
        await self._await_msg(BMS._PING, await_notify=False)

    async def _cmd_expect_ok(self, cmd: bytes) -> None:
        """Send a command and wait for an 'OK' reply, raise otherwise."""
        await self._await_msg(cmd + BMS._CR)
        if (reply := self._msg.get(BMS._LMSG, b"")) != b"OK":
            message = f"Command rejected ({reply.decode('ascii') or 'no reply'})."
            if cmd.startswith(b"PW"):
                raise BMSAuthError(message)
            if cmd == b"E!" and not self._cfg.secret and reply:
                msg = "Secret required."
                raise BMSAuthError(msg)
            raise BMSCommandRejectedError(message)
        self._msg.clear()
        self._msg_event.clear()

    @override
    async def _init_connection(
        self, char_notify: BleakGATTCharacteristic | int | str | None = None
    ) -> None:
        """Set up notifications, keep-alive ping, PIN auth and data streaming."""
        await super()._init_connection(char_notify)
        if self._cfg.secret:
            # authenticate (4-digit PIN)
            await self._cmd_expect_ok(f"PW{self._cfg.secret}!".encode("ascii"))

        # enable live data streaming (fails if not authorized) and ping once
        await self._cmd_expect_ok(b"E!")
        await self._await_msg(BMS._PING, await_notify=False)

    @override
    def _notification_handler(self, sender: BleakGATTCharacteristic, data: bytearray) -> None:
        """Handle notifications: split CR-terminated ASCII lines."""
        self._log.debug("RX BLE data: %s", data)
        self._frame.extend(data)
        while (pos := self._frame.find(BMS._CR)) != -1:
            line = bytes(self._frame[:pos])
            del self._frame[: pos + 1]
            if not line:
                continue

            msg_t: str = chr(line[0])
            if (line in BMS._REPLIES) or (
                line[1:2] != BMS._SEP
                and all(c in BMS.HEX_UPPER for c in line[-2:])
                and all(c in (BMS.HEX_UPPER | frozenset(b"+-_")) for c in line)
                and self._crc_sum(line[:-2]) == int(line[-2:], 16)
            ):
                self._msg[BMS._LMSG] = line
                self._msg_event.set()
                return

            if msg_t not in self._TAGS or line[1:2] != BMS._SEP:
                self._log.debug("invalid message type '%s'", msg_t)
                continue
            if line.count(BMS._SEP) + 1 < BMS._MSG_FMT.get(msg_t, 0xFF):
                self._log.debug("invalid message format: %s", line)
                continue
            if msg_t == "C":
                if not (line[2:4].isdigit() and line[5:7].isdigit()):
                    self._log.debug("invalid cell message: %s", line)
                    continue
                self._msg[(line[0] << 8) + int(line[2:4])] = bytes(line)
                self._cell_count = int(line[5:7])
            else:
                self._msg[line[0] << 8] = bytes(line)
        if BMS._RESPS.issubset(self._msg.keys()):
            self._msg_event.set()

    @staticmethod
    def _crc_sum(data: bytes | bytearray) -> int:
        return (sum(data) - data.count(0x5F) * 0x5F) & 0xFF

    @override
    async def _update(self) -> BMSSample:
        """Update battery status information."""

        try:
            await asyncio.wait_for(self._msg_event.wait(), timeout=BMS._TIMEOUT)
        except TimeoutError as exc:
            if len(self._msg):
                raise BMSDataError from exc
            raise
        self._msg_event.clear()

        result: BMSSample = (
            BMS._decode_data(BMS._FIELDS, self._msg)
            | BMS._parse_cells(self._msg, cells=self._cell_count)
            | {"cell_count": self._cell_count}
        )
        self._msg.clear()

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
        result: BMSSample = {}
        for field in fields:
            raise_if(isinstance(data, dict), TypeError, "Invalid data type")
            data = cast("dict[int, bytes]", data)
            raise_if(field.idx in data, KeyError, "Invalid field index")

            elements: list[bytes] = data[field.idx].split(BMS._SEP)
            pos: int = start + field.pos
            if pos < 0 or pos >= len(elements):
                continue  # slice out of range, skip this field

            result[field.key] = field.fct(
                BMS._parse_int(elements[pos].decode("ascii", errors="ignore"))
            )
        return result

    @staticmethod
    def _parse_cells(
        data: dict[int, bytes],
        cells: int,
    ) -> BMSSample:
        """Parse cell voltages from message."""
        cell_v: list[float] = []
        cell_t: list[TempSensor] = []
        cell_s: int = 0

        for cell in range(cells):
            if (line := data.get((ord("C") << 8) + cell + 1)) is None:
                raise BMSDataError
            elements: list[str] = line.decode("ascii", errors="ignore").split("_")
            cell_v.append(BMS._parse_int(elements[3]) * BMS._V_SCALE)
            cell_t.append(TempSensor(BMS._parse_int(elements[4]) - BMS._T_OFFS, TSKind.CELL))
            cell_s |= BMS._parse_int(elements[5])
            if len(elements) >= BMS._MIN_CELL_LINE_LEN:
                cell_s |= BMS._parse_int(elements[6]) << 8

        return {
            "cell_voltages": cell_v,
            "temperatures": cell_t,
            "charge_mosfet": bool(cell_s & 0x1),
            "discharge_mosfet": bool(cell_s & 0x2),
            "problem_code": cell_s & 0x0EFC,
        }
