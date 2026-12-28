from django.core.exceptions import ValidationError
from django.core.validators import MaxValueValidator, MinValueValidator, RegexValidator
from django.db import models

from netbox.models import NetBoxModel
from netbox.plugins import get_plugin_config

from .labels import FAMILIES, TAPES


class LabelPrinter(NetBoxModel):
    """Brother P-touch at a location"""
    location = models.OneToOneField('dcim.Location', on_delete=models.PROTECT, related_name='+')
    host = models.CharField(max_length=255, help_text='Host name or IP address',
                            validators=[RegexValidator(r'^[A-Za-z0-9._:-]+\Z', 'Enter a host name or IP address.')])
    port = models.PositiveIntegerField(default=9100, validators=[MinValueValidator(1), MaxValueValidator(65535)])
    model = models.CharField(max_length=20, choices=[(name, name) for name in FAMILIES])
    tape_width = models.PositiveSmallIntegerField(
        choices=list(TAPES.items()), default=12, help_text='The printer refuses labels for another tape')
    enabled = models.BooleanField(default=True)

    class Meta:
        ordering = ('location__site__name', 'location__name', 'pk')
        permissions = [('print', 'Print labels')]

    def __str__(self):
        return ' / '.join(str(part) for part in (self.location.site, *self.get_locations()))

    def get_locations(self):
        """The location and what it is in, outermost first"""
        locations = [self.location]
        while locations[0].parent:
            locations.insert(0, locations[0].parent)
        return locations

    def destination_allowed(self):
        allowed = get_plugin_config('netbox_ptouch', 'allowed_printers')
        ports = allowed.get(self.host) if isinstance(allowed, dict) else None
        return isinstance(ports, (list, tuple)) and self.port in ports

    def clean(self):
        super().clean()
        if not self.destination_allowed():
            raise ValidationError({'host': 'This printer host and port are not allowed by the server configuration.'})
        if self.model in FAMILIES and self.tape_width not in FAMILIES[self.model].tapes:
            raise ValidationError({'tape_width': f'{self.model} does not support this tape.'})
