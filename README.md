# netbox-ptouch

NetBox plugin that prints labels on Brother P-touch printers in the network. NetBox sends the label directly to the printer:
no printer driver, no print dialog of the browser, no additional service. Tested with NetBox 4.7.7.

This is not a product of Brother. P-touch is a trademark of Brother Industries, Ltd.

## Features

- Button *Label* on the page of every object, with a preview that shows the label exactly as it is printed.
- Several printers, one per location. The one closest to the object is preselected, afterwards the last used one.
- Reads the inserted tape from the printer and refuses to print on another one.
- Labels for cables: as a flag or wrapped around the cable.
- Visual editor with reusable designs, a real-object preview, custom QR content, NetBox fields and a global logo.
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

- The built-in label has a QR code with a link to the object, the name, and below it the details: model and serial number of a device,
  both ends of a cable, otherwise what the object belongs to and its serial number or description.
- Text does not grow with the tape, so labels stay short. 6 mm tape has no space for the QR code, 3.5 mm tape only for the
  name.
- Cables get two labels by default. Up to 12 mm they are *flags*: the cable is in the middle and both halves are stuck
  together. From 18 mm they are *wrapped around* the cable. Both depend on the diameter of the cable.
- Another tape, no tape or an open cover is an error and nothing is printed. If the printer does not answer the request for its
  tape, a warning is shown and printing is still possible. The printer itself refuses labels for another tape.
- NetBox only knows that the data was sent, not that the label came out.

### Label designs

Run `python manage.py migrate netbox_ptouch` after upgrading. Grant the `design` action on label printers only to
users who should manage designs and the logo globally. Printing with a saved design requires no extra permission.

Open **P-touch → Label designs** and choose the NetBox object type, tape and layout. Choose Standard for ordinary
objects, Flag or Wrap around for cables. Leave the design name empty to set the default for this combination.
Give special designs a name to offer them in the print dialog. Open **Saved designs** in the header to edit one.
Deleting a default restores the built-in layout.

#### Example: device name, asset tag and serial number as a QR code

1. Choose **Device · dcim.device**, **Standard** and the tape width, then give the design a name.
2. Select a **Preview object**. Search by name, ID, serial number or asset tag to narrow the list.
   Choose a printer model to match its resolution. Only the field references are saved.
3. In **Free placement**, click **Clear canvas**. Add a **NetBox field**, then choose **Name** on the right.
   **Display name** uses NetBox's full display string, which can include the asset tag.
4. Add another **NetBox field** and select **Asset tag**. Set an optional prefix such as `Inventory `.
5. Add **QR code** and select **Serial number** under **QR content**. Check the value below the print preview.
   You can also encode the NetBox object URL, another field, or custom text. An empty value or a QR code that
   does not fit is omitted with a warning. A custom QR source never silently changes to another value.
6. Save the design. With a real preview object selected, click **Print saved design** to open the print dialog
   with the matching tape and design. Printing leaves the editor open and uses the saved version.
   Alternatively open the device, click **Label** and choose a design. The tape and layout adjust to match.

Select a text box and click **Change to NetBox field** to keep its position and styling while replacing the text.
Use **Change to text** to freeze a preview value as literal text. Visible custom fields appear under **Custom**. The field
list depends on the object type. For example, a device can use its site, location, rack, manufacturer or primary IP.
Choose **Primary IPv4 · Address only** for `192.0.2.12` or **Address with prefix** for `192.0.2.12/24`.
To preview and print linked data, the user must be able to view the linked record. Sample data is illustrative.
Verify real values in the preview, especially before printing on narrow tape.

Drag elements to move them, resize with the blue corner or enter measurements in mm. The positions are stored
relative to the printable area. Arrow keys move the selected element and Shift + arrows resize it.
Use **Arrange** to stack fields, **Undo** to revert a change and the element menu to select overlapping boxes.
If there is no space for a new element, the editor splits a suitable row or rearranges the boxes.
**Undo** restores the previous layout and selection.
Font height is a maximum, and text shrinks to fit. Logos and QR codes stay square inside their boxes.

For a cable, select **Cable · dcim.cable**. **End A** and **End B** include the device and port. Set the cable diameter
for preview and direct printing. Opening the label from the cable page uses the configured default diameter.
A flag repeats one face on each side of the cable. A wrap repeats the block as space
allows. Its height is limited by the configured maximum and the available circumference. Long text can wrap
at spaces inside its box. The preview warns when the fitted line height falls below 1.6 mm.

**Automatic layout** retains the original title and two detail lines. Here `{name}` is the display name,
`{line1}` and `{line2}` are the model and prefixed serial number for devices, or the two ends of a cable.
The original automatic cable QR rules including `cable_url` still apply in this mode.

Upload one square PNG or JPEG (up to 1024 × 1024 pixels and 1 MiB). Use a dark mark on white or transparency.
The normalized logo is stored in the database. Uploads and removal apply globally. Free layouts include a
movable logo box. Automatic layouts put the logo before each text block.

## Development

Needs Podman. The login for the local NetBox is generated in `dev/.env`.

    dev/netbox.sh up      # NetBox on http://127.0.0.1:8003
    dev/netbox.sh test
    dev/netbox.sh down    # also deletes the local data

Please report problems at <https://github.com/Selfnet/netbox-ptouch/issues>.

## License

MIT, see `LICENSE`. The font on the labels is Lato under the SIL Open Font License, see `netbox_ptouch/fonts/OFL.txt`.
