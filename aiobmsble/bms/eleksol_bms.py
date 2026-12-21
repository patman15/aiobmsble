"""Module to support Eleksol BMS.

Copyright (c) 2024-present Patrick Loschmidt
Project: aiobmsble, https://pypi.org/p/aiobmsble/
License: Apache-2.0, http://www.apache.org/licenses/
"""

from typing import ClassVar, override

from bleak.uuids import normalize_uuid_str

from aiobmsble import BMSInfo
from aiobmsble.bms.jbd_bms import BMS as JBDBMS
from aiobmsble.plugin import GattDef, MatcherPattern


class BMS(JBDBMS):
    """Eleksol battery BMS class implementation."""

    INFO: ClassVar[BMSInfo] = {"manufacturer": "Jiabaida", "model": "Eleksol BMS"}
    GATT: ClassVar[GattDef] = GattDef(
        services=(normalize_uuid_str("ff06"),),
        rx="ff07",
        tx="ff08",
    )

    @staticmethod
    @override
    def _device_matchers() -> tuple[MatcherPattern, ...]:
        """Return the Bluetooth advertisement patterns used to identify the BMS."""
        return tuple(
            MatcherPattern(oui=oui, service_uuid=BMS.GATT.services[0], connectable=True)
            for oui in (
                "A4:C1:37",
                "A4:C1:38",
                "A5:C2:37",
                "A5:C2:39",
                "AA:C2:37",
            )
        )
