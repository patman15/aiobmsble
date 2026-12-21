"""Module to support ACES LiPower smart BMS.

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
    """ACES LiPower battery BMS class implementation."""

    INFO: ClassVar[BMSInfo] = {"manufacturer": "JBD", "model": "Aces battery"}

    @staticmethod
    @override
    def _device_matchers() -> tuple[MatcherPattern, ...]:
        """Provide BluetoothMatcher definition."""
        return (
            MatcherPattern(
                local_name="AL??V???HF*",
                service_uuid=BMS._uuid_services()[0],
                connectable=True,
            ),
        )

    @staticmethod
    @override
    def _uuid_services() -> tuple[str, ...]:
        """Return list of 128-bit UUIDs of services required by BMS."""
        return (normalize_uuid_str("ffe0"),)

    @staticmethod
    @override
    def _uuid_rx() -> str:
        """Return 16-bit UUID of characteristic that provides notifications."""
        return "ffe1"

    @staticmethod
    @override
    def _uuid_tx() -> str:
        """Return 16-bit UUID of characteristic used to send commands."""
        return "ffe1"
