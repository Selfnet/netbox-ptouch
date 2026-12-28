from django import forms

from dcim.models import Location
from netbox.forms import NetBoxModelForm
from utilities.forms.fields import DynamicModelChoiceField

from .labels import FAMILIES, FLAG, LAYOUTS, MIN_WRAP_WIDTH, TAPES, WRAP, get_places
from .models import LabelPrinter

LAST_PRINTER = 'netbox_ptouch_printer'
MAX_COPIES = 10


class LabelPrinterForm(NetBoxModelForm):
    location = DynamicModelChoiceField(queryset=Location.objects.all())

    class Meta:
        model = LabelPrinter
        fields = ('location', 'host', 'port', 'model', 'tape_width', 'enabled', 'tags')


def get_printers(user):
    return LabelPrinter.objects.restrict(user, 'print').filter(enabled=True).select_related(
        'location__site', 'location__parent')


def suggest_printer(printers, obj, last_used):
    """Last used printer, otherwise the one in the room or site of the object"""
    locations, sites = get_places(obj)
    ranked = sorted(printers, key=lambda printer: (
        printer.pk != last_used,
        locations.isdisjoint(part.pk for part in printer.get_locations()), printer.location.site_id not in sites))
    if ranked and (ranked[0].pk == last_used or ranked[0].location.site_id in sites):
        return ranked[0]
    return None


class PrintLabelForm(forms.Form):
    printer = forms.ModelChoiceField(queryset=LabelPrinter.objects.none(), label='Printer',
                                     widget=forms.Select(attrs={'class': 'form-select'}))
    tape_width = forms.TypedChoiceField(coerce=int, label='Tape', widget=forms.Select(attrs={'class': 'form-select'}))
    copies = forms.IntegerField(min_value=1, max_value=MAX_COPIES, label='Labels',
                                widget=forms.NumberInput(attrs={'class': 'form-control'}))

    layout = forms.ChoiceField(choices=LAYOUTS.items, label='Layout',
                               widget=forms.Select(attrs={'class': 'form-select'}))
    diameter = forms.FloatField(min_value=1, max_value=100, label='Cable diameter (mm)',
                                widget=forms.NumberInput(attrs={'class': 'form-control', 'step': 'any'}))

    def __init__(self, *args, printers, printer=None, inserted=None, cable=False, tape_width=None, **kwargs):
        super().__init__(*args, auto_id='id_label_%s', **kwargs)
        if not cable:
            del self.fields['layout'], self.fields['diameter']
        elif tape_width and tape_width < MIN_WRAP_WIDTH:
            self.fields['layout'].choices = [(FLAG, LAYOUTS[FLAG])]
        self.fields['printer'].queryset = printers
        self.fields['tape_width'].choices = [
            (width, text + (' (in the printer)' if width == inserted else ''))
            for width, text in TAPES.items() if printer and width in FAMILIES[printer.model].tapes]


def suggest_layout(tape_width):
    return WRAP if tape_width >= MIN_WRAP_WIDTH else FLAG
