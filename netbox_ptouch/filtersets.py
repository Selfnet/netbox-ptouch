import django_filters
from django.db.models import Q

from dcim.models import Site
from netbox.filtersets import NetBoxModelFilterSet

from .models import LabelPrinter


class LabelPrinterFilterSet(NetBoxModelFilterSet):
    site_id = django_filters.ModelMultipleChoiceFilter(field_name='location__site', queryset=Site.objects.all())

    class Meta:
        model = LabelPrinter
        fields = ('id', 'location', 'host', 'model', 'tape_width', 'enabled')

    def search(self, queryset, name, value):
        return queryset.filter(Q(location__name__icontains=value) | Q(location__site__name__icontains=value)
                               | Q(host__icontains=value))
