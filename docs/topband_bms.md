# Topband BMS

## Overview

The Topband BMS is an asynchronous Python library implementation for querying battery-management systems over Bluetooth Low Energy (BLE). This document describes the protocol used by Topband BMS devices.

## Authentication flow

| Message | Header | Cmd | Length | Data | Checksum
|---|---|---|---|---|---|
| Cmd | `0xAF` | `0x30` | `0x33` | `33 34 30 30 ...` | `3b`

The checksum is an 8-bit sum of the `Cmd, Length, Data` fields.

## Frame format

Topband BMS uses a hex-encoded frame format where each byte is represented by two ASCII hex characters. The frame structure is:

1. **Header byte**: `0xAF` - Start of frame marker
2. **Command byte**: Identifies the type of response (e.g., `0x30` for basic info)
3. **Length byte**: Specifies the data length
4. **Data field**: Contains the sensor readings and status information
5. **CRC**: 4-byte CRC checksum (calculated using `crc_sum` function)

The frame is validated by:
- Detecting the `0xAF` start marker using the `_HEAD_TABLE` translation
- Verifying the frame length matches expected `_INFO_LEN` (113 bytes)
- Checking the CRC integrity using the `_check_integrity` method

## Fields decoded

The following fields are decoded from the BMS response using `BMSDp` entries:

| Field | Offset | Size | Signed | Conversion
|---|---|---|---|---|
| `voltage` | 0 | 4 bytes | Unsigned | `x / 1000` (mV to V)
| `current` | 4 | 4 bytes | Signed | `x / 1000` (mA to A)
| measured capacity | 8 | 4 bytes | Unsigned | `x / 1000` (mAh to Ah)
| `cycles` | 12 | 2 bytes | Unsigned | Raw value
| `battery_level` | 14 | 2 bytes | Unsigned | Raw percentage (0-100)
| `temperatures` | 16 | 2 bytes | Unsigned | `[TS(round(x / 10 - 273.15, 3))]` (raw to °C)
| `problem_code` | 18 | 1 byte | Unsigned | Raw problem code byte

Cell voltages are decoded separately using `_decode_cells` with `CellDp` configuration:
- Start offset: 22
- Byte order: little-endian
- Maximum cells: 16

## Device identification (matchers)

Topband BMS devices are identified by Bluetooth advertisement using the following matchers:

- Service UUID: `ffe0`
- Manufacturer ID: `0` or `0xFFFF`
- Connectable: True

Multiple matcher patterns are returned to handle different manufacturer ID scenarios.

## Related information

- Package: `aiobmsble`
- Python version: `>=3.12`
- License: `Apache-2.0`
- Related BMS protocols: JBD, Overkill Solar (same bitfield layout)
