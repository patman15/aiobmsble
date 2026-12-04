"""Module to support ACES LiPower smart BMS.

Project: aiobmsble, https://pypi.org/p/aiobmsble/
License: Apache-2.0, http://www.apache.org/licenses/
"""

from bleak.uuids import normalize_uuid_str

from aiobmsble import BMSInfo
from aiobmsble.bms.jbd_bms import BMS as JBDBMS
from aiobmsble.plugin import MatcherPattern


class BMS(JBDBMS):
    """ACES LiPower battery BMS class implementation."""

    INFO: BMSInfo = {"manufacturer": "JBD", "model": "Aces battery"}

    @staticmethod
    def matcher_dict_list() -> list[MatcherPattern]:
        """Provide BluetoothMatcher definition."""
        return [
            MatcherPattern(
                local_name="AL??V???HF*",
                service_uuid=BMS.uuid_services()[0],
                connectable=True,
            )
        ]

    @staticmethod
    def uuid_services() -> tuple[str, ...]:
        """Return list of 128-bit UUIDs of services required by BMS."""
        return (normalize_uuid_str("ffe0"),)

    @staticmethod
    def uuid_rx() -> str:
        """Return 16-bit UUID of characteristic that provides notifications."""
        return "ffe1"

    @staticmethod
    def uuid_tx() -> str:
        """Return 16-bit UUID of characteristic used to send commands."""
        return "ffe2"
