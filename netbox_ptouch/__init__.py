from netbox.plugins import PluginConfig


class PTouchConfig(PluginConfig):
    name = 'netbox_ptouch'
    verbose_name = 'P-touch labels'
    description = 'Prints labels directly on Brother P-touch network printers'
    version = '0.1.0'
    base_url = 'ptouch'
    min_version = '4.7.0'
    max_version = '4.7.99'
    default_settings = {
        'allowed_printers': {},  # trusted host names or IP addresses mapped to TCP port lists
        # mm, preselected for the labels of cables
        'cable_diameter': 6,
        # path in the QR code of cables that have a label, e.g. '/plugins/example/{label}'. None: page of the cable
        'cable_url': None,
    }


config = PTouchConfig
