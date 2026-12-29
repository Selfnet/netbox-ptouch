import base64
import io
from urllib.parse import urlencode

from django.apps import apps
from django.contrib import messages
from django.contrib.auth.mixins import PermissionRequiredMixin
from django.core.exceptions import PermissionDenied, ValidationError
from django.http import Http404, JsonResponse
from django.shortcuts import get_object_or_404, redirect, render
from django.urls import reverse
from django.views import View
from PIL import Image, ImageOps

from dcim.models import Cable
from extras.ui.panels import CustomFieldsPanel, TagsPanel
from netbox.models import NetBoxModel
from netbox.object_actions import AddObject, BulkDelete, BulkExport
from netbox.plugins import get_plugin_config
from netbox.ui import attrs, layout, panels
from netbox.views import generic
from utilities.views import register_model_view

from . import filtersets, forms, tables
from .design_fields import LabelFields, LabelValues, check_cable, preview_choices, visible_object
from .labels import (
    FAMILIES,
    LAYOUTS,
    MIN_LINE_HEIGHT,
    MIN_WRAP_WIDTH,
    MM_PER_INCH,
    WRAP,
    LabelError,
    apply_design,
    draw_label,
    draw_tape,
    find_problem,
    get_label,
    get_length,
    print_label,
    visual_layers,
    visual_size,
)
from .models import LabelDesign, LabelLogo, LabelPrinter
from .printer_status import read_status


def current_logo():
    return LabelLogo.objects.filter(pk=1).values_list('image', flat=True).first()


def preview(label, model, tape_width, shape):
    drawn = draw_label(label, model, tape_width, **shape)
    tape, output = draw_tape(drawn, model, tape_width), io.BytesIO()
    tape.save(output, 'PNG')
    length = get_length(tape, model)
    return {'image': base64.b64encode(output.getvalue()).decode(), 'length': length, 'width': 2 * length}


def render_content(request, design, obj, catalog=None):
    base = request.build_absolute_uri('/').rstrip('/')
    logo = current_logo()
    if design and design.elements:
        values = LabelValues(catalog or LabelFields(type(obj)), request.user, base, obj)
        return values.build(design, logo)
    original = get_label(obj, base) if obj is not None else LabelValues(catalog, request.user, base).original
    return apply_design(original, design, logo)


def layer_info(label, model, tape_width, shape, images=True):
    width, height = visual_size(label, model, tape_width, shape.get('layout'), shape.get('diameter'))
    mm = FAMILIES[model].dpi / MM_PER_INCH
    layers, warnings, qr_values = {}, [], []
    wrap = shape.get('layout') == WRAP
    small_text = set()
    for key, _, _, layer in visual_layers(label, width, height, mm, wrap=wrap):
        layers[key] = None
        if layer.info.get('line_height', MIN_LINE_HEIGHT) < MIN_LINE_HEIGHT:
            small_text.add(key)
        if images:
            output = io.BytesIO()
            ImageOps.invert(layer).save(output, 'PNG')
            layers[key] = base64.b64encode(output.getvalue()).decode()
    number = 0
    for index, item in enumerate(label.elements or ()):
        if item['type'] == 'logo' and not label.logo:
            continue
        number += 1
        if str(index) not in layers:
            kind = 'QR code' if item['type'] == 'qr' else item['type'].capitalize()
            reason = 'empty value' if not item['value'] and item['type'] in ('qr', 'field', 'text') else 'box too small'
            warnings.append(f'{kind} {number} omitted ({reason}).')
        elif str(index) in small_text:
            tip = 'Try Arrange or enlarge the box.' if wrap else 'Enlarge the box or shorten the text.'
            warnings.append(f'Text in element {number} is smaller than {MIN_LINE_HEIGHT} mm. {tip}')
        elif item['type'] == 'qr':
            qr_values.append(item['value'])
    return dict(layers=layers, w=width, h=height, mm=mm, warnings=warnings, qr_values=qr_values,
                values=[item['value'] for item in label.elements or ()])


def preview_id(value):
    if value and value.isdecimal() and len(value) <= 18:
        return int(value)
    return None


class DesignView(PermissionRequiredMixin, View):
    permission_required = 'netbox_ptouch.design_labelprinter'

    def get(self, request, pk=None):
        if request.GET.get('action') == 'dialog' and pk:
            design = get_object_or_404(LabelDesign, pk=pk)
            selected = preview_id(request.GET.get('preview_object'))
            if not selected:
                raise Http404
            url = reverse('plugins:netbox_ptouch:label', args=[*design.object_type.split('.'), selected])
            params = dict(tape_width=design.tape_width, layout=design.layout, saved=design.pk,
                          diameter=request.GET.get('diameter', ''))
            if design.name:
                params['design'] = design.pk
            return redirect(f'{url}?{urlencode(params)}')
        if request.GET.get('action') == 'sources':
            try:
                model = apps.get_model(request.GET.get('type', ''))
            except (ValueError, LookupError) as error:
                raise Http404 from error
            if not issubclass(model, NetBoxModel):
                raise Http404
            query = request.GET.get('q', '').strip()[:100]
            selected = preview_id(request.GET.get('selected'))
            return JsonResponse({'fields': LabelFields(model).choices(),
                                 'objects': preview_choices(model, request.user, query, selected)})
        instance = get_object_or_404(LabelDesign, pk=pk) if pk else None
        return self.page(request, forms.DesignForm(instance=instance))

    def page(self, request, form, logo_form=None, **context):
        logo = current_logo()
        if logo:
            with Image.open(io.BytesIO(logo)) as image:
                image.thumbnail((96, 96))
                output = io.BytesIO()
                ImageOps.invert(image).save(output, 'PNG')
                context['logo'] = base64.b64encode(output.getvalue()).decode()
        return render(request, 'netbox_ptouch/designs.html', {
            'form': form, 'designs': LabelDesign.objects.all(), 'logo_form': logo_form or forms.LogoForm(),
            'selected_object': preview_id(request.POST.get('preview_object') or request.GET.get('preview_object')),
            'sample_model': request.GET.get('sample_model', 'PT-P900W'),
            'diameter': request.GET.get('diameter') or get_plugin_config('netbox_ptouch', 'cable_diameter'),
            **context})

    def post(self, request, pk=None):
        action = request.POST.get('action')
        target = 'plugins:netbox_ptouch:designs'
        if action in ('remove_logo', 'upload'):
            if action == 'remove_logo':
                LabelLogo.objects.filter(pk=1).delete()
            else:
                upload = forms.LogoForm(request.POST, request.FILES)
                if not upload.is_valid():
                    if request.POST.get('inline'):
                        return JsonResponse({'error': ' '.join(upload.errors['logo'])})
                    return self.page(request, forms.DesignForm(), upload)
                LabelLogo.objects.update_or_create(pk=1, defaults={'image': upload.cleaned_data['logo']})
            if request.POST.get('inline'):
                return JsonResponse({'logo': bool(current_logo())})
            return redirect(target)
        instance = get_object_or_404(LabelDesign, pk=pk) if pk else None
        if action == 'delete' and instance:
            instance.delete()
            messages.success(request, 'Design deleted.')
            return redirect(target)
        form = forms.DesignForm(request.POST, instance=None if action == 'copy' else instance)
        live = action == 'live'
        # A draft can share a name with an existing design until it is saved.
        if form.is_valid() or (live and set(form.errors) == {'__all__'}):
            if action == 'copy' and not form.cleaned_data.get('name'):
                form.add_error('name', 'Choose a name for the copy.')
                return self.page(request, form)
            selected = preview_id(request.POST.get('preview_object'))
            if action in ('save', 'copy'):
                design = form.save()
                messages.success(request, f'{design.name or "Default"} saved for {design.get_tape_width_display()}.')
                url = reverse('plugins:netbox_ptouch:edit_design', args=[design.pk])
                params = {'preview_object': selected} if selected else {}
                for key in ('sample_model', 'diameter'):
                    if request.POST.get(key):
                        params[key] = request.POST[key]
                return redirect(f'{url}?{urlencode(params)}' if params else url)
            design = form.instance
            try:
                model = request.POST.get('sample_model', 'PT-P900W')
                if model not in FAMILIES or design.tape_width not in FAMILIES[model].tapes:
                    raise LabelError('Choose a printer that supports this tape.')
                shape = {}
                if design.layout != 'plain':
                    diameter = forms.PrintLabelForm.base_fields['diameter'].clean(request.POST.get('diameter', 8))
                    shape = {'layout': design.layout, 'diameter': diameter}
                obj_type = apps.get_model(design.object_type)
                obj = visible_object(obj_type, request.user, selected) if selected else None
                catalog = getattr(form, 'catalog', None) or LabelFields(obj_type)
                label = render_content(request, design, obj, catalog)
                if live:
                    result = {}
                    if label.boxes or label.elements:
                        result = layer_info(label, model, design.tape_width, shape)
                    try:
                        result.update(preview(label, model, design.tape_width, shape))
                    except LabelError as error:
                        result['error'] = str(error)
                    return JsonResponse(result)
                return self.page(request, form, **preview(label, model, design.tape_width, shape))
            except PermissionDenied:
                form.add_error(None, 'You cannot view this object or a linked record.')
            except (LabelError, ValidationError) as error:
                form.add_error(None, str(error))
        if live:
            return JsonResponse({'error': ' '.join(msg for errors in form.errors.values() for msg in errors)})
        return self.page(request, form)


class LabelView(PermissionRequiredMixin, View):
    """Dialog that shows the label of an object as the chosen printer prints it, and prints it"""
    permission_required = 'netbox_ptouch.print_labelprinter'

    def dispatch(self, request, *args, app_label, model, pk):
        if self.has_permission():
            try:
                model = apps.get_model(app_label, model)
            except LookupError as error:
                raise Http404 from error
            if not issubclass(model, NetBoxModel):
                raise Http404
            self.object = get_object_or_404(model.objects.restrict(request.user, 'view'), pk=pk)
            check_cable(self.object, request.user)
            self.printers = forms.get_printers(request.user)
        return super().dispatch(request, *args)

    def find_printer(self, value):
        return next((printer for printer in self.printers if str(printer.pk) == value), None)

    @property
    def is_cable(self):
        return isinstance(self.object, Cable)

    def designs(self, width, layout):
        return LabelDesign.objects.filter(object_type=self.object._meta.label_lower,
                                          tape_width=width, layout=layout or 'plain')

    def get_label(self, request, designs, selected):
        if selected:
            design = designs.exclude(name='').filter(pk=selected).first()
            if not design:
                raise LabelError('design unavailable for this label')
        else:
            design = designs.filter(name='').first()
        return render_content(request, design, self.object)

    def get(self, request):
        if 'printer' in request.GET:
            printer = self.find_printer(request.GET['printer'])
        else:
            printer = forms.suggest_printer(self.printers, self.object, request.session.get(forms.LAST_PRINTER))
        if printer and not printer.destination_allowed():
            raise PermissionDenied
        status = read_status(printer.host) if printer else None
        # a cable gets one label at each end
        initial = {'printer': printer, 'copies': request.GET.get('copies') or (2 if self.is_cable else 1)}
        context, tape_width = {'object': self.object, 'printer': printer, 'status': status}, None
        if printer:
            tapes = FAMILIES[printer.model].tapes
            chosen = request.GET.get('tape_width', '')
            tape_width = next((width for width in tapes if str(width) == chosen), None) or (
                status.tape_width if status and status.tape_width in tapes else printer.tape_width)
            available = list(LabelDesign.objects.filter(
                object_type=self.object._meta.label_lower, tape_width__in=tapes).exclude(name=''))
            selected = next((item for item in available if str(item.pk) == request.GET.get('design')), None)
            switch = selected if request.GET.get('choose_design') else None
            if switch:
                tape_width = switch.tape_width
            initial['tape_width'] = tape_width
            shape = self.get_shape(request, tape_width) if self.is_cable else {}
            if switch and self.is_cable:
                shape['layout'] = switch.layout
            initial |= shape
            context['problem'] = find_problem(status, tape_width)
            designs = self.designs(tape_width, shape.get('layout'))
            custom, others = [], []
            for item in available:
                if item.tape_width == tape_width and item.layout == shape.get('layout', 'plain'):
                    custom.append(item)
                else:
                    others.append(item)
            selected = selected.pk if selected in custom else None
            if saved := preview_id(request.GET.get('saved')):
                expected = designs.filter(pk=saved).first()
                if not expected or (expected.name and selected != saved):
                    context['problem'] = 'This printer or tape does not support the selected design.'
            context.update(designs=custom, other_designs=others, selected=selected)
            try:
                label = self.get_label(request, designs, selected)
                context |= preview(label, printer.model, tape_width, shape)
                if label.elements:
                    info = layer_info(label, printer.model, tape_width, shape, images=False)
                    context.update(qr_values=info['qr_values'], warnings=info['warnings'])
            except LabelError as error:
                context['error'] = error
        context['form'] = forms.PrintLabelForm(
            printers=self.printers, printer=printer, inserted=status.tape_width if status else None,
            cable=self.is_cable, tape_width=tape_width, initial=initial)
        return render(request, 'netbox_ptouch/label.html', context)

    @staticmethod
    def get_shape(request, tape_width):
        layout = request.GET.get('layout')
        if layout not in LAYOUTS or (layout == WRAP and tape_width < MIN_WRAP_WIDTH):
            layout = forms.suggest_layout(tape_width)
        try:
            diameter = forms.PrintLabelForm.base_fields['diameter'].clean(request.GET.get('diameter'))
        except ValidationError:
            diameter = get_plugin_config('netbox_ptouch', 'cable_diameter')
        return {'layout': layout, 'diameter': int(diameter) if diameter == int(diameter) else diameter}

    def post(self, request):
        printer = self.find_printer(request.POST.get('printer'))
        form = forms.PrintLabelForm(request.POST, printers=self.printers, printer=printer, cable=self.is_cable)
        success = False
        if form.is_valid():
            request.session[forms.LAST_PRINTER] = printer.pk
            data = form.cleaned_data
            try:
                designs = self.designs(data['tape_width'], data.get('layout'))
                label = self.get_label(request, designs, data['design'])
                print_label(printer, label, data['tape_width'], data['copies'], data.get('layout'),
                            data.get('diameter'))
                success = True
                message = f'Label sent to {printer}'
            except LabelError as error:
                message = f'Label not printed: {error}'
        else:
            problems = '; '.join(message for field in form.errors.values() for message in field)
            message = f'Label not printed: {problems}'
        if request.headers.get('Accept') == 'application/json':
            return JsonResponse({'success': success, 'message': message})
        messages.add_message(request, messages.SUCCESS if success else messages.ERROR, message)
        return redirect(self.object.get_absolute_url())


class LabelPrinterPanel(panels.ObjectAttributesPanel):
    location = attrs.NestedObjectAttr('location', linkify=True)
    host = attrs.TextAttr('host')
    port = attrs.TextAttr('port')
    model = attrs.ChoiceAttr('model')
    tape_width = attrs.ChoiceAttr('tape_width')
    enabled = attrs.BooleanAttr('enabled')


@register_model_view(LabelPrinter)
class LabelPrinterView(generic.ObjectView):
    queryset = LabelPrinter.objects.all()
    template_name = 'generic/object.html'
    layout = layout.SimpleLayout(left_panels=[LabelPrinterPanel()], right_panels=[CustomFieldsPanel(), TagsPanel()])


@register_model_view(LabelPrinter, 'list', path='', detail=False)
class LabelPrinterListView(generic.ObjectListView):
    queryset = LabelPrinter.objects.select_related('location__site')
    table = tables.LabelPrinterTable
    filterset = filtersets.LabelPrinterFilterSet
    actions = (AddObject, BulkExport, BulkDelete)


@register_model_view(LabelPrinter, 'add', detail=False)
@register_model_view(LabelPrinter, 'edit')
class LabelPrinterEditView(generic.ObjectEditView):
    queryset = LabelPrinter.objects.all()
    form = forms.LabelPrinterForm


@register_model_view(LabelPrinter, 'delete')
class LabelPrinterDeleteView(generic.ObjectDeleteView):
    queryset = LabelPrinter.objects.all()


@register_model_view(LabelPrinter, 'bulk_delete', path='delete', detail=False)
class LabelPrinterBulkDeleteView(generic.BulkDeleteView):
    queryset = LabelPrinter.objects.all()
    table = tables.LabelPrinterTable
    filterset = filtersets.LabelPrinterFilterSet
