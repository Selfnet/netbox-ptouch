import io
import re

from django import forms
from django.apps import apps
from PIL import Image, ImageOps

from dcim.models import Location
from netbox.forms import NetBoxModelForm
from netbox.models import NetBoxModel
from utilities.forms.fields import DynamicModelChoiceField

from .design_fields import LabelFields
from .labels import FAMILIES, FLAG, LAYOUTS, MIN_WRAP_WIDTH, TAPES, WRAP, get_places
from .models import LabelDesign, LabelPrinter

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
    design = forms.IntegerField(required=False, min_value=1, max_value=2**63 - 1)
    printer = forms.ModelChoiceField(queryset=LabelPrinter.objects.none(), label='Printer',
                                     widget=forms.Select(attrs={'class': 'form-select'}))
    tape_width = forms.TypedChoiceField(coerce=int, label='Tape', widget=forms.Select(attrs={'class': 'form-select'}))
    copies = forms.IntegerField(min_value=1, max_value=MAX_COPIES, label='Labels',
                                widget=forms.NumberInput(attrs={'class': 'form-control', 'hx-preserve': 'true'}))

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


class DesignForm(forms.ModelForm):
    object_type = forms.ChoiceField()
    elements = forms.JSONField(required=False, widget=forms.HiddenInput)
    boxes = forms.JSONField(required=False, widget=forms.HiddenInput)
    length = forms.IntegerField(required=False, min_value=5, max_value=100, label='Length (mm)')
    details = forms.CharField(required=False, strip=False, widget=forms.Textarea(attrs={'rows': 2}), max_length=201)

    class Meta:
        model = LabelDesign
        fields = ('object_type', 'tape_width', 'layout', 'name', 'title', 'details', 'title_height',
                  'line_height', 'bold', 'qr', 'length', 'boxes', 'elements')
        labels = {'title_height': 'Title height (mm)', 'line_height': 'Line height (mm)', 'qr': 'QR code if it fits'}

    def __init__(self, *args, **kwargs):
        super().__init__(*args, **kwargs)
        if not self.instance.pk:
            self.initial.update(object_type='dcim.device', tape_width=12, layout='plain',
                                length=self.instance.length, details=self.instance.details)
        self.fields['object_type'].choices = sorted(
            (model._meta.label_lower, f'{str(model._meta.verbose_name).capitalize()} · {model._meta.label_lower}')
            for model in apps.get_models() if issubclass(model, NetBoxModel))
        for field in self.fields.values():
            field.widget.attrs['class'] = ('form-check-input' if isinstance(field, forms.BooleanField)
                                           else 'form-select' if isinstance(field, forms.ChoiceField)
                                           else 'form-control')
        # NetBox's Tom Select does not track the editor's programmatic changes.
        for name in ('layout', 'tape_width'):
            self.fields[name].widget.attrs['class'] += ' no-ts'

    def clean_elements(self):
        items = self.cleaned_data['elements']
        if items is None:
            return []
        if model := self.cleaned_data.get('object_type'):
            self.catalog = LabelFields(apps.get_model(model))
            self.catalog.validate(items)
        return items

    def clean_length(self):
        return self.cleaned_data['length'] or 50

    def clean_boxes(self):
        boxes = self.cleaned_data['boxes']
        if boxes is None or boxes == {}:
            return {}
        if not isinstance(boxes, dict) or set(boxes) != {'title', 'line1', 'line2', 'qr', 'logo'}:
            raise forms.ValidationError('Invalid design elements.')
        for box in boxes.values():
            if (not isinstance(box, list) or len(box) != 4 or
                    any(type(value) is not int or not 0 <= value <= 1000 for value in box)):
                raise forms.ValidationError('Invalid element dimensions.')
            x, y, width, height = box
            if min(width, height) < 20 or x + width > 1000 or y + height > 1000:
                raise forms.ValidationError('Keep elements inside the label.')
        return boxes

    def clean(self):
        data = super().clean()
        cable = data.get('object_type') == 'dcim.cable'
        if cable == (data.get('layout') == 'plain'):
            self.add_error('layout', 'Choose Flag or Wrap around for cables and Standard for other types.')
        if data.get('layout') == WRAP and data.get('tape_width', 0) < MIN_WRAP_WIDTH:
            self.add_error('tape_width', 'Wrap around requires at least 18 mm.')
        if data.get('elements'):
            data['boxes'] = {}
        if len(data.get('details', '').splitlines()) > 2:
            self.add_error('details', 'Use at most two lines.')
        for field in ('title', 'details'):
            literal = re.sub(r'\{(name|line1|line2)\}', '', data.get(field, ''))
            if '{' in literal or '}' in literal:
                self.add_error(field, 'Use only {name}, {line1} and {line2} as placeholders.')
        return data


class LogoForm(forms.Form):
    logo = forms.FileField(help_text='Square PNG or JPEG, up to 1024 × 1024 pixels and 1 MiB.')

    def clean_logo(self):
        upload = self.cleaned_data['logo']
        if upload.size > 1024 ** 2:
            raise forms.ValidationError('Maximum file size is 1 MiB.')
        try:
            with Image.open(upload, formats=('PNG', 'JPEG')) as image:
                if image.width != image.height or image.width > 1024:
                    raise forms.ValidationError('Choose a square image up to 1024 × 1024 pixels.')
                rgba = image.convert('RGBA')
                white = Image.new('RGBA', image.size, 'white')
                white.alpha_composite(rgba)
                ink = ImageOps.invert(white.convert('L'))
                if ink.getextrema()[1] < 128:
                    raise forms.ValidationError('The logo is too light to print.')
                output = io.BytesIO()
                ink.save(output, 'PNG')
                return output.getvalue()
        except (OSError, ValueError, Image.DecompressionBombError) as error:
            raise forms.ValidationError('Invalid PNG or JPEG.') from error
