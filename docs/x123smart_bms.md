# 123\\SmartBMS

Protocol details based on the official UART protocol documentation (v3.3.11) and a
BLE advertisement capture of a gen3 battery.

The data semantics (value scaling, cell/pack fields) are documented by 123electric's 
own open-source, MIT-licensed projects `123electric/123SmartBMS-Venus` and 
`123electric/smartbms-thingspeak`. The BLE ASCII transport is additionally covered by 
the pre-existing public implementation `dudeofea/123SmartBMS_Python_Client` (2021).

## Device Discovery

The BMS is not directly BLE-addressable; it is accessed via a BLE UART bridge
(Nordic UART Service, e.g. the Raytac/Alice nRF52810 module, advertising string
`nRF52810 UART AT Command`).

| Attribute | Value |
|-----------|-------|
| Local name | `123\SmartBMS` (also `123BMS-BLE*` after rename) |
| Service UUID | `6e400001-b5a3-f393-e0a9-e50e24dcca9e` |
| RX (notify) | `6e400003-b5a3-f393-e0a9-e50e24dcca9e` |
| TX (write-without-response, write, max 244 B) | `6e400002-b5a3-f393-e0a9-e50e24dcca9e` |
| Battery service | `0000180f-0000-1000-8000-00805f9b34fb` |
| Tx Power | `00001804-0000-1000-8000-00805f9b34fb` |
| Device Info | `0000180a-0000-1000-8000-00805f9b34fb` |
| Manufacturer data | `0x2330: 0x060d02` (gen3 capture) |

## Protocol

* All messages are ASCII and `\r`-terminated. 
* Responses are success = `OK`, failure/not-authorized = `NA`/`WRONG`.
* The module only clocks out its serial buffer while it is polled: a single-byte
  ping `$` has to be sent continuously (~330 ms) or no data is returned at all.
* A 4-digit PIN is mandatory before any command is accepted:  
      `PW<pin>!`         -> `OK`
* Streaming of live values is enabled with:  
      `E!`               -> `OK`, afterwards the device pushes data frames
* Streaming of live values is disabled with:  
      `D!`               -> `OK`
* Data frames (underscore separated, hex fields):  
      `U_<packV>_<inA>_<packA>_<outA>`       pack voltage (`*0.005 V`), current (`*0.05 A`)  
      `C_<idx>_<n>_<cellV>_<cellT>_<..>_<>`  per-cell voltage (`*0.005 V`), temp (raw)  
      `E_<inWh>_<storedWh>_<outWh>_<soc>`    state of charge (hex `%`)  
      `T / V / M / B / H`                    min/max temp, min/max volt, power, capacity, history  

The BMS pushes one 58 byte status frame per second, big-endian. The last byte is
the 8-bit checksum: `frame[57] = sum(frame[:57]) & 0xFF`. There is no frame
header; the driver resynchronizes on any byte position until the checksum matches.

## Frame Format

| Offset | Size | Field | Description |
|--------|------|-------|-------------|
| 0 | 3 | battery voltage | Pack voltage, 5 mV/bit |
| 3 | 1+2 | charge current | ASCII sign byte (`+`/`-`/`X`) + magnitude, 125 mA/bit |
| 6 | 1+2 | discharge current | ASCII sign byte + magnitude, 125 mA/bit |
| 9 | 1+2 | total current | ASCII sign byte + magnitude, 125 mA/bit |
| 12 | 2 | V-min | Minimum cell voltage, 5 mV/bit |
| 14 | 1 | V-min cell number | 1-based cell index |
| 15 | 2 | V-max | Maximum cell voltage, 5 mV/bit |
| 17 | 1 | V-max cell number | 1-based cell index |
| 18 | 2 | T-min | Minimum cell temperature, 1 °C/bit, offset `0x114` |
| 20 | 1 | T-min cell number | 1-based cell index |
| 21 | 2 | T-max | Maximum cell temperature, 1 °C/bit, offset `0x114` |
| 23 | 1 | T-max cell number | 1-based cell index |
| 24 | 1 | cell number | Number of the cell whose data is transferred (rotating) |
| 25 | 1 | cell count | Total number of cells |
| 26 | 2 | cell voltage | Voltage of the cell from offset 24, 5 mV/bit |
| 28 | 2 | cell temperature | Temperature of the cell from offset 24, offset `0x114` |
| 30 | 1 | status byte 1 | See below |
| 34 | 3 | stored energy | Energy stored in Wh |
| 40 | 1 | SoC | State of charge in % |
| 47 | 2 | key/value pair | Rotating data, see below |
| 49 | 2 | capacity | Battery capacity, 0.1 kWh/bit |
| 51 | 6 | settings | V-balance/min/max settings (not parsed) |
| 57 | 1 | checksum | `sum(frame[:57]) & 0xFF` |

### Status byte 1 (offset 30)

| Bit | Meaning |
|-----|---------|
| 0 | Charge FET allowed (charge_mosfet) |
| 1 | Discharge FET allowed (discharge_mosfet) |
| 2 | Communication error |
| 3-6 | Voltage/temperature exceeded (problem_code, bits 0-3) |
| 7 | SoC not calibrated |

### Rotating cell data

The specific cell information (offsets 24-29) rotates through all cells, one per
frame. The driver collects `(voltage, temperature)` per cell number and only
reports `cell_voltages` / per-cell temperature once the complete set has been
received.

### Key/value pairs (offset 47: key, offset 48: value)

The key is stored with an offset of 25 (raw key 25 = key 0). One pair is
transmitted per frame, rotating, so the full cycle takes roughly 20 s.

| Key | Bytes | Field |
|-----|-------|-------|
| 0 | 1 | SoH in % |
| 1 | 1 | Charge efficiency |
| 2-3 | 2 | V-low setting |
| 4-5 | 2 | Nominal cell voltage, 5 mV/bit |
| 6-7 | 2 | Firmware version (nibbles) |
| 8-9 | 2 | Charge cycles |
| 10-12 | 3 | Charged energy in Wh |
| 13-15 | 3 | Discharged energy in Wh |
| 16 | 1 | Status byte 2 (see below) |
| 17-18 | 2 | V-full setting |

### Status byte 2 (key 16)

| Bit | Meaning |
|-----|---------|
| 1 | Early warning |
| 2 | T-min discharge exceeded |
| 3 | T-min charge exceeded |
| 4 | Relay charge |
| 5 | Relay load |

Bits 1-3 are ORed into `problem_code` (`0x0E` mask).

## Protection thresholds (`limits()`)

Requested with `S2@` (settings). The reply is ASCII, `_`-separated, with a checksum
as last field. Fields used for `BMSLimits` (index in the reply, checksum excluded):

| Index | Field | Scale | Limit |
|-------|-------|-------|-------|
| 0 | V-min | 0.005 V/bit | `CELL_UVP` |
| 1 | V-max | 0.005 V/bit | `CELL_OVP` |
| 2 | T-min charge | 1 °C/bit, offset `0x114` | `CHARGE_UTP` |
| 3 | T-max | 1 °C/bit, offset `0x114` | `CHARGE_OTP`, `DISCHARGE_OTP` |
| 6 | T-min discharge | 1 °C/bit, offset `0x114` | `DISCHARGE_UTP` |

Older firmware sends shorter replies; missing fields are skipped. Hysteresis and
restart values are not reported as `Threshold.release`, as the app does not define
their relation to the trip points.

## Notes

- Temperature decode follows the official documentation: `°C = raw - 0x114`
  (`0x114` = 0 °C, `0x128` = 20 °C).
- `design_capacity` is derived from the configured capacity and nominal cell
  voltage: `capacity_kWh * 1000 / (nominal_V * cell_count)`.
- `cycle_energy` is taken from the stored energy field (Wh).
- SoC byte interpretation (plain vs. /2) still needs live validation.
