# ACES LiPower AL24V300HFA

The ACES AL24V300HFA 24 V / 300 Ah battery uses the JBD BMS command protocol.
The advertised name starts with `AL24V300HFA`; the BMS communicates through
service `FFE0`, notification characteristic `FFE1`, and write characteristic
`FFE2`.

The library reuses the JBD implementation for frame assembly, checksums, and
the standard information (`0x03`) and cell-voltage (`0x04`) requests. A
recorded Bluetooth capture confirms these command frames and the compatible
response layout.
