import django_tables2 as tables

from netbox.tables import NetBoxTable, columns

from .models import LabelPrinter


class LabelPrinterTable(NetBoxTable):
    location = tables.Column(linkify=lambda record: record.get_absolute_url())
    enabled = columns.BooleanColumn()

    def render_location(self, record):
        return str(record)

    class Meta(NetBoxTable.Meta):
        model = LabelPrinter
        fields = ('pk', 'id', 'location', 'host', 'port', 'model', 'tape_width', 'enabled')
        default_columns = ('pk', 'location', 'host', 'model', 'tape_width', 'enabled')
