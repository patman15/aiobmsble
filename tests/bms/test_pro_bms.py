"""Tests for Pro BMS plugin.

Note: Test values updated on 2025-08-06 to match corrected field offsets:
- All field offsets validated against 987 Pro BMS packets
- Power field: Confirmed at data_section offset 28 (packet bytes 32-35)
- Power values cross-validated with V*I calculation (0.019% average error)

Copyright (c) 2024-present Patrick Loschmidt
Project: aiobmsble, https://pypi.org/p/aiobmsble/
License: Apache-2.0, http://www.apache.org/licenses/
"""

import asyncio
import contextlib
import logging
from typing import TYPE_CHECKING

import pytest

from aiobmsble import BMSConfig, BMSSample, TempSensor as TS
from aiobmsble.bms.pro_bms import BMS
from tests.bluetooth import generate_ble_device
from tests.conftest import MockBleakClient
from tests.test_basebms import BMSBasicTests

if TYPE_CHECKING:
    from bleak.backends.device import BLEDevice

# Actual recorded packets from device logs
RECORDED_PACKETS: dict[str, bytes] = {
    "init_response": b"\x55\xaa\x08\x03\x80\xaa\x01\x04\x00\x00\x00\x2c\x52",  # fct. 0x04
    "data_discharging": (
        b"\x55\xaa\x2d\x04\x80\xaa\x01\x70\x1c\x05\x00\x00\x96\x09\x00\x80\xe2\x00\x00\x00\xad\x19"
        b"\x00\x00\x33\x00\x00\x00\xca\x05\x00\x00\x89\x0c\x00\x00\x77\x0b\x00\x00\x04\x4e\x00\x00"
        b"\x82\x64\x8e\x68\x40\x00"
    ),  # fct. 0x70, 13.08V, -2.454A, 22.6°C, 51% SOC
    "data_charging": (
        b"\x55\xaa\x2d\x04\x80\xaa\x01\x70\x3b\x05\x00\x00\x66\x34\x00\x00\xda\x00\x00\x00\x57\x10"
        b"\x00\x00\x20\x00\x00\x00\x86\x01\x00\x00\x29\x46\x00\x00\x58\x0a\x00\x00\xeb\x46\x00\x00"
        b"\x0b\xd9\x8c\x68\xaf\xff"
    ),  # fct. 0x70, 13.39V, 13.414A, 21.8°C, 32% SOC
    "data_with_protection": (
        b"\x55\xaa\x2d\x04\x80\xaa\x01\x70\x1c\x05\x00\x00\x96\x09\x00\x81\xe2\x00\x00\x00\xad\x19"
        b"\x00\x00\x33\x00\x00\x00\xca\x05\x00\x00\x89\x0c\x00\x00\x77\x0b\x00\x00\x04\x4e\x00\x00"
        b"\x82\x64\x8e\x68\x40\x00"
    ),  # fct. 0x70, Same as discharging but with protection bit
    "data_zero_soc": (
        b"\x55\xaa\x2d\x04\x80\xaa\x01\x70\x3b\x05\x00\x00\x66\x34\x00\x00\xda\x00\x00\x00\x57\x10"
        b"\x00\x00\x00\x00\x00\x00\x86\x01\x00\x00\x29\x46\x00\x00\x58\x0a\x00\x00\xeb\x46\x00\x00"
        b"\x0b\xd9\x8c\x68\xaf\xff"
    ),  # fct. 0x70, Same as charging but with 0% SOC
    "basic_machine_info": (
        b"\x55\xaa\x20\x03\x80\xaa\x01\x40\x00\x80\x00\x00\x00\x02\x00\x00\x00\xf7\x04\x00\x00\xc8"
        b"\x00\x00\x00\x04\x01\x00\x00\x06\x5e\xaf\x7a\x4e\xe0\xf7\x00"
    ),  # fct. 0x40, SW version 0x0104 => 1.4
}


class TestBasicBMS(BMSBasicTests):
    """Test the basic BMS functionality."""

    bms_class = BMS


class MockProBMSBleakClient(MockBleakClient):
    """Mock Pro BMS BleakClient for testing."""

    _init_packet: bytes = RECORDED_PACKETS["init_response"]

    def __init__(self, address_or_ble_device, disconnected_callback=None, **kwargs) -> None:
        """Initialize the mock client."""
        super().__init__(address_or_ble_device, disconnected_callback, **kwargs)
        self._test_packet: bytes = RECORDED_PACKETS["data_discharging"]
        self._streaming_task: asyncio.Task[None] | None = None
        self._stop_streaming: bool = False

    def set_test_packet(self, packet: bytes) -> None:
        """Set the packet to return."""
        self._test_packet = packet

    async def _stream_data(self) -> None:
        """Continuously stream data packets like a real device."""
        # Wait for initialization to complete and the 1-second sleep

        while not self._stop_streaming:
            if self._notify_callback and self._test_packet:
                self._notify_callback(None, bytearray(self._test_packet))
            # Send data, real every 500ms, but use shorter sleep to speed up tests
            await asyncio.sleep(0)

    async def write_gatt_char(self, char_specifier, data, response=None) -> None:
        """Mock write to handle initialization and data requests."""
        await super().write_gatt_char(char_specifier, data, response)

        if data == BMS._HEAD + BMS._CMD_INIT:
            # Send initialization response
            if self._notify_callback:
                self._notify_callback(None, bytearray(self._init_packet))

        elif data == BMS._HEAD + BMS._CMD_TRIGGER_DATA and not self._streaming_task:
            # Start streaming data packets
            self._stop_streaming = False
            self._streaming_task = asyncio.create_task(self._stream_data(), name="send_loop")
            await asyncio.sleep(0)  # yield control to allow task to start

    async def disconnect(self) -> None:
        """Stop streaming on disconnect."""
        self._stop_streaming = True
        if self._streaming_task:
            self._streaming_task.cancel()
            with contextlib.suppress(asyncio.CancelledError):
                await self._streaming_task
        await super().disconnect()


@pytest.mark.asyncio
async def test_update_discharging(patch_bleak_client) -> None:
    """Test async update with discharging data."""
    device: BLEDevice = generate_ble_device("AA:BB:CC:DD:EE:FF", "Pro BMS")
    mock_client: MockProBMSBleakClient = MockProBMSBleakClient(device)
    mock_client.set_test_packet(RECORDED_PACKETS["data_discharging"])
    patch_bleak_client(lambda *args, **kwargs: mock_client)

    bms = BMS(device)

    assert await bms.update() == {
        "voltage": 13.08,
        "current": -2.454,  # 0x96090080: discharge
        "temperatures": [TS(22.6)],
        "battery_level": 51,
        "battery_charging": False,
        "cycle_charge": 65.73,
        "cycle_energy": 859.748,
        "power": -32.09,
        "runtime": 96425,
        "problem_code": 0,
        "problem": False,
    }

    await bms.disconnect()


@pytest.mark.asyncio
async def test_update_charging(patch_bleak_client) -> None:
    """Test async update with charging data."""
    device: BLEDevice = generate_ble_device("AA:BB:CC:DD:EE:FF", "Pro BMS")
    mock_client: MockProBMSBleakClient = MockProBMSBleakClient(device)
    mock_client.set_test_packet(RECORDED_PACKETS["data_charging"])
    patch_bleak_client(lambda *args, **kwargs: mock_client)

    bms = BMS(device)

    assert await bms.update() == {
        "voltage": 13.39,
        "current": 13.414,
        "temperatures": [TS(21.8)],
        "battery_level": 32,
        "battery_charging": True,
        "cycle_charge": 41.83,
        "cycle_energy": 560.104,
        "power": 179.61,
        "problem_code": 0,
        "problem": False,
    }
    await bms.disconnect()


@pytest.mark.asyncio
async def test_update_with_protection(patch_bleak_client) -> None:
    """Test async update with protection status."""
    device: BLEDevice = generate_ble_device("AA:BB:CC:DD:EE:FF", "Pro BMS")
    mock_client: MockProBMSBleakClient = MockProBMSBleakClient(device)
    mock_client.set_test_packet(RECORDED_PACKETS["data_with_protection"])
    patch_bleak_client(lambda *args, **kwargs: mock_client)

    bms = BMS(device)

    assert await bms.update() == {
        "voltage": 13.08,
        "current": -2.454,  # 0x96090080: discharge
        "temperatures": [TS(22.6)],
        "battery_level": 51,
        "battery_charging": False,
        "cycle_charge": 65.73,
        "cycle_energy": 859.748,
        "power": -32.09,
        "runtime": 96425,
        "problem_code": 1,  # 0x81 & 0x7F = 1
        "problem": True,
    }
    await bms.disconnect()


@pytest.mark.asyncio
async def test_update_incomplete_data(patch_bleak_client, patch_bms_timeout) -> None:
    """Test handling of incomplete data packet."""
    device: BLEDevice = generate_ble_device("AA:BB:CC:DD:EE:FF", "Pro BMS")
    mock_client: MockProBMSBleakClient = MockProBMSBleakClient(device)
    # Set incomplete data (too short)
    mock_client.set_test_packet(b"\x55\xaa\x0d\x04\x80\xaa\x01\x70")
    patch_bms_timeout("pro_bms")
    patch_bleak_client(lambda *args, **kwargs: mock_client)

    bms = BMS(device)

    result: BMSSample = {}
    with pytest.raises(TimeoutError):
        await bms.update()  # Should return empty dict for incomplete data
    assert not result

    await bms.disconnect()


@pytest.mark.asyncio
async def test_update_already_streaming(patch_bleak_client) -> None:
    """Test async update when already streaming (second update)."""
    device: BLEDevice = generate_ble_device("AA:BB:CC:DD:EE:FF", "Pro BMS")
    mock_client: MockProBMSBleakClient = MockProBMSBleakClient(device)
    mock_client.set_test_packet(RECORDED_PACKETS["data_charging"])
    patch_bleak_client(lambda *args, **kwargs: mock_client)

    bms = BMS(device, config=BMSConfig(keep_alive=True))

    # First update to initialize
    await bms.update()

    # Second update should reuse existing connection
    assert await bms.update() == {
        "voltage": 13.39,
        "current": 13.414,
        "temperatures": [TS(21.8)],
        "battery_level": 32,
        "battery_charging": True,
        "cycle_charge": 41.83,
        "cycle_energy": 560.104,
        "power": 179.61,
        "problem_code": 0,
        "problem": False,
    }

    await bms.disconnect()


@pytest.mark.asyncio
async def test_update_no_data_after_init(
    monkeypatch: pytest.MonkeyPatch, patch_bleak_client, patch_bms_timeout
) -> None:
    """Test when initialization completes but no valid data is received."""

    # Replace write_gatt_char to send init response after trigger command
    # This will set the event but not _streaming
    async def mock_write(self, char, data, response=None) -> None:
        await MockBleakClient.write_gatt_char(self, char, data, response)
        assert self._notify_callback is not None
        if data == BMS._CMD_INIT:
            # Send initialization response
            self._notify_callback(None, RECORDED_PACKETS["init_response"])
        elif data == BMS._CMD_TRIGGER_DATA:
            # Wait for the 1-second sleep and event clear to complete
            async def send_wrong_packet() -> None:
                # Send another init response instead of data
                self._notify_callback(None, RECORDED_PACKETS["init_response"])

            # Store task reference to prevent garbage collection
            self._streaming_task = asyncio.create_task(
                send_wrong_packet(), name="send wrong packet"
            )
            await asyncio.sleep(0)  # yield control to allow task to start

    monkeypatch.setattr(MockProBMSBleakClient, "write_gatt_char", mock_write)

    patch_bms_timeout()
    patch_bleak_client(MockProBMSBleakClient)

    bms = BMS(generate_ble_device(name="Pro BMS"))

    result: BMSSample = {}
    with pytest.raises(TimeoutError):
        result = await bms.update()

    assert not result
    assert not bms._client.is_connected, "BMS should be disconnected if streaming is not working."


@pytest.mark.parametrize(
    ("wrong_response"),
    [
        b"\x55\xaa\x07\x03\x80\xaa\x01\x04\x00\x00\x00\x2c\x52",
        RECORDED_PACKETS["data_zero_soc"],
        b"\x00\xaa\x08\x03\x80\xaa\x01\x04\x00\x00\x00\x2c\x52",
        b"\x55\xaa\x08\x03",
        b"",
    ],
    ids=[
        "wrong_length",
        "unexpected_RT_data",
        "invalid_header",
        "short_packet",
        "empty_packet",
    ],
)
async def test_invalid_response(
    monkeypatch: pytest.MonkeyPatch,
    patch_bleak_client,
    patch_bms_timeout,
    wrong_response: bytearray,
    caplog: pytest.LogCaptureFixture,
) -> None:
    """Test data up date with BMS returning invalid data."""

    patch_bms_timeout()
    monkeypatch.setattr(MockProBMSBleakClient, "_init_packet", wrong_response)
    patch_bleak_client(MockProBMSBleakClient)

    bms = BMS(generate_ble_device())

    logging.getLogger(__name__)
    result: BMSSample = {}
    with caplog.at_level(logging.DEBUG), pytest.raises(TimeoutError):
        result = await bms.update()
    assert not result
    assert "failed to initialize BMS connection" in caplog.text

    await bms.disconnect()
