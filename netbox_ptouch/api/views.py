from netbox.api.viewsets import NetBoxModelViewSet

from ..filtersets import LabelPrinterFilterSet
from ..models import LabelPrinter
from .serializers import LabelPrinterSerializer


class LabelPrinterViewSet(NetBoxModelViewSet):
    queryset = LabelPrinter.objects.select_related('location__site').prefetch_related('tags')
    serializer_class = LabelPrinterSerializer
    filterset_class = LabelPrinterFilterSet
