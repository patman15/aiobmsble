"""Module to support Eleksol BMS.

Copyright (c) 2024-present Patrick Loschmidt
Project: aiobmsble, https://pypi.org/p/aiobmsble/
License: Apache-2.0, http://www.apache.org/licenses/
"""

from typing import ClassVar, override

from bleak.uuids import normalize_uuid_str

from aiobmsble import BMSInfo
from aiobmsble.bms.jbd_bms import BMS as JBDBMS
from aiobmsble.plugin import MatcherPattern


class BMS(JBDBMS):
    """Eleksol battery BMS class implementation."""

    INFO: ClassVar[BMSInfo] = {"manufacturer": "Jiabaida", "model": "Eleksol BMS"}

    @staticmethod
    @override
    def _device_matchers() -> tuple[MatcherPattern, ...]:
        """Return the Bluetooth advertisement patterns used to identify the BMS."""
        return tuple(
            MatcherPattern(oui=oui, service_uuid=BMS._uuid_services()[0], connectable=True)
            for oui in (
                "A4:C1:37",
                "A4:C1:38",
                "A5:C2:37",
                "A5:C2:39",
                "AA:C2:37",
            )
        )

    @staticmethod
    @override
    def _uuid_services() -> tuple[str, ...]:
        """Return the UUIDs of the services required by the BMS."""
        return (normalize_uuid_str("ff06"),)

    @staticmethod
    @override
    def _uuid_rx() -> str:
        """Return the UUID (16/32/128-bit) of the characteristic providing notifications."""
        return "ff07"

    @staticmethod
    @override
    def _uuid_tx() -> str:
        """Return the UUID (16/32/128-bit) of the characteristic used to send commands."""
        return "ff08"
