"""Module to support "C4S100"-family generic Modbus-over-BLE Smart BMS.

Copyright (c) 2024-present Patrick Loschmidt
Project: aiobmsble, https://pypi.org/p/aiobmsble/
License: Apache-2.0, http://www.apache.org/licenses/
"""

from typing import ClassVar, Final, override

from aiobmsble import BMSInfo, BMSSample, TSKind
from aiobmsble.bms.vatrer_bms import BMS as VATRERBMS
from aiobmsble.exceptions import BMSDataError
from aiobmsble.plugin import BMSDp, BMSValue, CellDp, MatcherPattern, TempDp


class BMS(VATRERBMS):
    """C4S100-family generic Modbus-over-BLE Smart BMS (derived from VatrerBMS)."""

    INFO: ClassVar[BMSInfo] = {"manufacturer": "Generic", "model": "C4S100 Smart BMS (RC6621A)"}
    _TEMPS: Final[int] = 2  # 2 physical temp sensors (FET_T, ENV_T), see docs
    _REG_COUNT: Final[int] = 0x46  # 70 holding registers polled in one request

    # BMSDp(key, pos, size, signed, fct, idx); pos/idx documented in docs/c4s_bms.md
    _FIELDS: ClassVar[tuple[BMSDp[BMSValue], ...]] = (
        BMSDp("voltage", 3, 2, False, lambda x: x / 100),
        BMSDp("current", 5, 4, True, lambda x: x / 100),
        BMSDp("battery_level", 9, 2, False),
        BMSDp("cycle_charge", 11, 2, False, lambda x: x / 100),
        BMSDp("design_capacity", 13, 2, False, lambda x: x // 100),
        BMSDp("cycles", 15, 2, False),
        BMSDp("battery_health", 17, 2, False),
        BMSDp("delta_cell_voltage", 29, 2, False, lambda x: x / 1000),
        BMSDp("cell_count", 45, 2, False),
    )

    @staticmethod
    @override
    def _device_matchers() -> tuple[MatcherPattern, ...]:
        """Return the Bluetooth advertisement patterns used to identify the BMS."""
        return (
            {
                "local_name": "C4S100IE?????",
                "service_uuid": BMS.GATT.services[0],
                "connectable": True,
            },
        )

    @override
    async def _update(self) -> BMSSample:
        """Update battery status information."""
        self._msg.clear()
        await self._await_msg(BMS._cmd_modbus(dev_id=0x2, addr=0x0, count=BMS._REG_COUNT))
        if BMS._REG_COUNT * 2 not in self._msg:
            self._log.debug("incomplete data set %s", self._msg.keys())
            raise BMSDataError

        result: BMSSample = BMS._decode_data(BMS._FIELDS, self._msg[BMS._REG_COUNT * 2])
        result["cell_voltages"] = BMS._decode_cells(
            self._msg[BMS._REG_COUNT * 2], CellDp(values=result.get("cell_count", 0), start=47)
        )
        result["temperatures"] = BMS._decode_temp(
            self._msg[BMS._REG_COUNT * 2],
            TempDp(start=35, values=BMS._TEMPS, types=(TSKind.MOSFET, TSKind.AMBIENT)),
        )

        return result
