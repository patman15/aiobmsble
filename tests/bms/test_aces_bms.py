"""Test the ACES LiPower BMS implementation.

Copyright (c) 2024-present Patrick Loschmidt
Project: aiobmsble, https://pypi.org/p/aiobmsble/
License: Apache-2.0, http://www.apache.org/licenses/
"""

from aiobmsble.bms.aces_bms import BMS
from tests.test_basebms import BMSBasicTests


class TestBasicBMS(BMSBasicTests):
    """Test the basic BMS functionality."""

    bms_class = BMS


def test_characteristic_uuids() -> None:
    """Test the ACES GATT service and characteristic UUIDs."""
    assert BMS._uuid_services() == ("0000ffe0-0000-1000-8000-00805f9b34fb",)
    assert BMS._uuid_rx() == "ffe1"
    assert BMS._uuid_tx() == "ffe1"
