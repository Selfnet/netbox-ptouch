# netbox-ptouch

NetBox plugin that prints labels on Brother P-touch printers in the network. NetBox sends the label directly to the printer:
no printer driver, no print dialog of the browser, no additional service. Tested with NetBox 4.7.7.

This is not a product of Brother. P-touch is a trademark of Brother Industries, Ltd.

## Features

- Button *Label* on the page of every object, with a preview that shows the label exactly as it is printed.
- Several printers, one per location. The one closest to the object is preselected, afterwards the last used one.
- Reads the inserted tape from the printer and refuses to print on another one.
- Labels for cables: as a flag or wrapped around the cable.
- REST API for the printers, permissions for printing and for maintaining printers.

## Printers

PT-E550W, PT-P750W, PT-P900W and PT-P950NW. So far this is only tested against a simulated printer that follows the raster
command reference of Brother.

NetBox must reach the printers on TCP port 9100 (print) and UDP port 161 (SNMPv1 with community `public`, reads the tape).

## Installation

Install the package in the Python environment of NetBox, then add it to `configuration.py` and run `manage.py migrate`:

```python
PLUGINS = ['netbox_ptouch']
PLUGINS_CONFIG = {
    'netbox_ptouch': {
        'allowed_printers': {'192.0.2.10': [9100], 'printer.example.org': [9100]},
        'cable_diameter': 6,
    },
}
```

| Setting | Default | |
|---|---|---|
| `allowed_printers` | `{}` | Exact hosts mapped to lists of permitted TCP ports. Empty disables all destinations. |
| `cable_diameter` | `6` | Diameter in mm that is preselected for the labels of cables |
| `cable_url` | `None` | Path in the QR code of cables that have a label, `{label}` is replaced. `None` leads to the page of the cable |

Add the printers under *P-touch > Label printers*. The tape width stored there is only the default for printers that do not
report their tape.

Users need the permission `print` for label printers and `view` for the object. Maintaining printers needs `add`, `change` and
`delete`.

## Security

Before enabling or upgrading the plugin, replace the example destinations with the printers you control.
Existing printers also require a matching host and port. Restart NetBox after configuration changes.
Prefer fixed IP addresses. Only allow DNS names whose records you control. Restrict outbound traffic
to the approved printers and ports, including UDP 161 for status requests.

RAW printing and SNMPv1 do not encrypt traffic. The SNMP community is `public`. Use a trusted,
isolated printer network. Labels can contain serial numbers, port names and internal URLs.
Limit printer administration to trusted operators and grant print access only where needed.
Cable labels require view access to both connected endpoints and their parent objects.
The plugin refuses preview and printing if any of these permissions are missing.

## Labels

- The label has a QR code with a link to the object, the name, and below it the details: model and serial number of a device,
  both ends of a cable, otherwise what the object belongs to and its serial number or description.
- Text does not grow with the tape, so labels stay short. 6 mm tape has no space for the QR code, 3.5 mm tape only for the
  name.
- Cables get two labels by default. Up to 12 mm they are *flags*: the cable is in the middle and both halves are stuck
  together. From 18 mm they are *wrapped around* the cable. Both depend on the diameter of the cable.
- Another tape, no tape or an open cover is an error and nothing is printed. If the printer does not answer the request for its
  tape, a warning is shown and printing is still possible. The printer itself refuses labels for another tape.
- NetBox only knows that the data was sent, not that the label came out.

## Development

Needs Podman. The login for the local NetBox is generated in `dev/.env`.

    dev/netbox.sh up      # NetBox on http://127.0.0.1:8003
    dev/netbox.sh test
    dev/netbox.sh down    # also deletes the local data

Please report problems at <https://github.com/Selfnet/netbox-ptouch/issues>.

## License

MIT, see `LICENSE`. The font on the labels is Lato under the SIL Open Font License, see `netbox_ptouch/fonts/OFL.txt`.
