"""Test the ACES LiPower BMS implementation."""

from aiobmsble.bms.aces_bms import BMS
from tests.test_basebms import BMSBasicTests


class TestBasicBMS(BMSBasicTests):
    """Test the basic BMS functionality."""

    bms_class = BMS


def test_characteristic_uuids() -> None:
    """Test the ACES GATT service and characteristic UUIDs."""
    assert BMS.uuid_services() == ("0000ffe0-0000-1000-8000-00805f9b34fb",)
    assert BMS.uuid_rx() == "ffe1"
    assert BMS.uuid_tx() == "ffe2"
