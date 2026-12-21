"""Module to support ACES LiPower smart BMS.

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
    """ACES LiPower battery BMS class implementation."""

    INFO: ClassVar[BMSInfo] = {"manufacturer": "JBD", "model": "Aces battery"}
    GATT: ClassVar[GattDef] = GattDef(services=(normalize_uuid_str("ffe0"),), rx="ffe1", tx="ffe1")

    @staticmethod
    @override
    def _device_matchers() -> tuple[MatcherPattern, ...]:
        """Provide BluetoothMatcher definition."""
        return (
            MatcherPattern(
                local_name="AL??V???HF*", service_uuid=BMS.GATT.services[0], connectable=True
            ),
        )
