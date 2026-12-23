"""Module to support AG Automotive (E&J) BMS.

Copyright (c) 2024-present Patrick Loschmidt
Project: aiobmsble, https://pypi.org/p/aiobmsble/
License: Apache-2.0, http://www.apache.org/licenses/
"""

from typing import ClassVar, override

from aiobmsble import BMSInfo
from aiobmsble.bms.ej_bms import BMS as EJBMS
from aiobmsble.plugin import GattDef, MatcherPattern


class BMS(EJBMS):
    """AG Automotive (E&J) BMS implementation."""

    INFO: ClassVar[BMSInfo] = {"manufacturer": "AG Automotive", "model": "AG Power Lithium"}
    GATT: ClassVar[GattDef] = GattDef(
        services=("00008000-0000-1000-8000-57616c6b697a",),
        rx="00008002-0000-1000-8000-57616c6b697a",
        tx="00008001-0000-1000-8000-57616c6b697a",
    )

    @staticmethod
    @override
    def _device_matchers() -> tuple[MatcherPattern, ...]:
        """Return the Bluetooth advertisement patterns used to identify the BMS."""
        return (
            MatcherPattern(
                local_name="AG???L*",
                manufacturer_id=21320,
                connectable=True,
            ),
        )
