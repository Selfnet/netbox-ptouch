from netbox.plugins import PluginMenu, PluginMenuButton, PluginMenuItem

menu = PluginMenu(
    label='P-touch',
    icon_class='mdi mdi-printer',
    groups=(
        ('Labels', (
            PluginMenuItem(
                link='plugins:netbox_ptouch:labelprinter_list', link_text='Label printers',
                permissions=['netbox_ptouch.view_labelprinter'],
                buttons=[PluginMenuButton(
                    link='plugins:netbox_ptouch:labelprinter_add', title='Add', icon_class='mdi mdi-plus-thick',
                    permissions=['netbox_ptouch.add_labelprinter'])]),
            PluginMenuItem(link="plugins:netbox_ptouch:designs", link_text="Label designs",
                           permissions=["netbox_ptouch.design_labelprinter"]),
        )),
    ),
)
