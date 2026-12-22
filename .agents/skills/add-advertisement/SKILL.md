---
name: add-advertisement
description: Add a captured BLE advertisement (as JSON) to an aiobmsble test_data file using scripts/add_advertisement.py — validates, anonymizes, selects the target file, and verifies the written entry.
---

# Add a BLE advertisement to test data

Use this skill when a real or synthetic BLE advertisement must be stored in an
`aiobmsble/test_data/*.json` file (e.g. when adding coverage for a device or a
new protocol).

## Input format

The script reads an advertisement in a raw capture shape (one JSON object, via
`--json '<json string>'` or `--file <path>`):

```json
{
  "name": "BT-Battery",
  "address": "00:25:07:00:00:00",
  "rssi": -84,
  "manufacturer_data": {"9472": "07000000"},
  "service_data": {"0000ffe1-0000-1000-8000-00805f9b34fb": "002507000000"},
  "service_uuids": [],
  "source": "58:D8:12:00:00:00",
  "connectable": true,
  "time": 1797945852.968848,
  "tx_power": null,
  "raw": "0201060b0942542d426174746572790916e1ff002507000000"
}
```

Note: the example above is anonymized (the device and adapter MAC addresses
have their last three bytes zeroed). Real captures must never be copied into
the repository; anonymize them first or pass them through the script as-is.

- `name` is accepted as an alias for `local_name` (`local_name` wins).
- Optional: `local_name`, `address`, `rssi`, `tx_power`, `connectable`, `time`,
  `source`, `raw`, `manufacturer_data`, `service_data`, `service_uuids`.
- `manufacturer_data` keys are decimal OEM IDs (0-65535); the values are hex
  strings. `service_data` keys are UUID strings; the values are hex strings.
- `time` is a Unix timestamp (number). `source` is the capture adapter MAC.
- Extra data goes into `--comment` (repeatable) and is stored in `_comments`.

## Workflow

1. Activate the project environment: `source .venv/bin/activate`.
2. **Dry-run first** to inspect the transformed entry before it is written:

   ```bash
   python scripts/add_advertisement.py --json '<json>' --dry-run
   ```

   The script anonymizes MAC addresses (last three bytes become `00:00:00`,
   including the device MAC inside hex payloads) and identifies the
   advertisement against all registered plugins.
3. If the advertisement identifies as exactly one BMS, the target file is
   selected automatically. Otherwise pass `--target <stem>` (e.g.
   `ej_bms`) or use `ignore` for not-a-supported cases.
4. For `ignore.json`, the advertisement must **not** identify as any BMS;
   otherwise pass `--force`. Provide a reason with `--reason "..."`
   (default: `Not a supported BMS`); it is only valid for the `ignore` target.
5. Write the entry (writes the file after a self-check; on any failure the
   original file content is restored):

   ```bash
   python scripts/add_advertisement.py --json '<json>'
   python scripts/add_advertisement.py --file advertisement.json --target ej_bms
   python scripts/add_advertisement.py --file advertisement.json --target ignore --reason "MPPT controller, no BMS"
   ```

   A duplicate entry is refused unless `--force` is passed; a target mismatch
   (identify != file) is also refused unless `--force` is passed.
6. **Never** commit or publish the raw captured advertisement in the repository.
   Only the anonymized entry written by the script belongs in
   `aiobmsble/test_data/`. Never hand-write a real device address into a file.

## Verification

```bash
python -m pytest tests/test_plugins.py tests/test_test_data.py --no-cov
```

The plugin tests require that every stored advertisement matches exactly one
plugin (or no plugin for `ignore.json`). If the written entry fails those
checks, the entry data is wrong — do not bypass the checks.

## Notes

- The script requires the environment from `AGENTS.md` (`.venv`).
- The stored entry uses `local_name` (not `name`) plus `platform_data` with the
  anonymized address. `manufacturer_data`/`service_data`/`service_uuids`/`rssi`/`tx_power`
  are kept as-is. The `source`, `time`, `connectable`, and `raw` values are
  anonymized into `_comments`.
- The CLI exits with code 2 on invalid input; see `--help` for all flags.
