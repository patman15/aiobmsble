"""Module to support Daren smart BMS.

Copyright (c) 2024-present Patrick Loschmidt
Project: aiobmsble, https://pypi.org/p/aiobmsble/
License: Apache-2.0, http://www.apache.org/licenses/
"""

from typing import ClassVar, Final, override

from aiobmsble import BMSInfo, TSKind
from aiobmsble.bms.jbd_bms import BMS as JBDBMS
from aiobmsble.plugin import BMSDp, BMSValue, MatcherPattern, b2str, swap32


class BMS(JBDBMS):
    """Daren smart BMS class implementation."""

    INFO: ClassVar[BMSInfo] = {"manufacturer": "Daren", "model": "smart BMS"}
    _VALID_CMD: ClassVar[frozenset[int]] = frozenset({0x03, 0x04, 0x05, 0x08, 0xFF})
    _MAX_TEMP_COUNT: Final[int] = 4
    _TEMP_TYPES: ClassVar[tuple[TSKind, ...]] = (TSKind.CELL,) * 4 + (
        TSKind.MOSFET,
        TSKind.AMBIENT,
    )
    _FIELDS: ClassVar[tuple[BMSDp[BMSValue], ...]] = (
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
        BMSDp("temp_count", 26, 1, False, lambda x: min(x, BMS._MAX_TEMP_COUNT) + 2),
        # extended frame fields, overwrite previous fields
        BMSDp("battery_health", 39, 1, False),
        BMSDp("cycle_charge", 43, 2, False, lambda x: x / 10),
        BMSDp("design_capacity", 45, 2, False, lambda x: x // 10),
        BMSDp("current", 49, 2, True, lambda x: x / 10),
    )

    ACCEPT_SECRET: ClassVar[bool] = False

    @staticmethod
    @override
    def _device_matchers() -> tuple[MatcherPattern, ...]:
        """Return the Bluetooth advertisement patterns used to identify the BMS."""
        return tuple(
            MatcherPattern(
                local_name=pattern,
                service_uuid=BMS.GATT.services[0],
                connectable=True,
            )
            for pattern in ("DWF*",)  # Daren BMS, Docan battery
        )

    @override
    async def _fetch_device_info(self) -> BMSInfo:
        """Fetch the device information via BLE."""
        await self._await_cmd_resp(0x08)
        result: BMSInfo = {
            "fw_version": b2str(self._msg[177:197]),
            "hw_version": b2str(self._msg[117:127]),
            "sw_version": b2str(self._msg[127:157]),
            "model": b2str(self._msg[64:94]),
        }
        return result
