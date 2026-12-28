from rest_framework import serializers

from dcim.api.serializers import LocationSerializer
from netbox.api.serializers import NetBoxModelSerializer

from ..models import LabelPrinter


class LabelPrinterSerializer(NetBoxModelSerializer):
    url = serializers.HyperlinkedIdentityField(view_name='plugins-api:netbox_ptouch-api:labelprinter-detail')
    location = LocationSerializer(nested=True)

    class Meta:
        model = LabelPrinter
        fields = ('id', 'url', 'display', 'location', 'host', 'port', 'model', 'tape_width', 'enabled', 'tags',
                  'custom_fields', 'created', 'last_updated')
        brief_fields = ('id', 'url', 'display', 'location')
