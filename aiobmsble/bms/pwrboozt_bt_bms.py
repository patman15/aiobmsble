"""Module to support PowerBoozt BT-Battery devices.

Copyright (c) 2024-present Patrick Loschmidt
Project: aiobmsble, https://pypi.org/p/aiobmsble/
License: Apache-2.0, http://www.apache.org/licenses/
"""

from typing import ClassVar, override

from aiobmsble import BMSInfo
from aiobmsble.bms.pwrboozt_bms import BMS as PWRBOOZTBMS
from aiobmsble.plugin import GattDef, MatcherPattern


class BMS(PWRBOOZTBMS):
    """PowerBoozt BT-Battery implementation using its alternate GATT characteristic."""

    INFO: ClassVar[BMSInfo] = {"manufacturer": "Powerboozt", "model": "BT-Battery"}
    GATT: ClassVar[GattDef] = GattDef(services=("fff0",), rx="fff6", tx="fff6")

    @staticmethod
    @override
    def _device_matchers() -> tuple[MatcherPattern, ...]:
        """Return the Bluetooth advertisement patterns used to identify the BMS."""
        return (
            {
                "local_name": "BT-Battery",
                "service_data_uuid": "0000ffe1-0000-1000-8000-00805f9b34fb",
                "oui": "00:25:07",
                "connectable": True,
            },
        )
