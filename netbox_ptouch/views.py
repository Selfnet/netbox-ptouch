import base64
import io

from django.apps import apps
from django.contrib import messages
from django.contrib.auth.mixins import PermissionRequiredMixin
from django.core.exceptions import PermissionDenied, ValidationError
from django.http import Http404
from django.shortcuts import get_object_or_404, redirect, render
from django.views import View

from dcim.models import Cable
from extras.ui.panels import CustomFieldsPanel, TagsPanel
from netbox.models import NetBoxModel
from netbox.object_actions import AddObject, BulkDelete, BulkExport
from netbox.plugins import get_plugin_config
from netbox.ui import attrs, layout, panels
from netbox.views import generic
from utilities.views import register_model_view

from . import filtersets, forms, tables
from .labels import (
    FAMILIES,
    LAYOUTS,
    MIN_WRAP_WIDTH,
    WRAP,
    LabelError,
    draw_label,
    draw_tape,
    find_problem,
    get_label,
    get_length,
    print_label,
)
from .models import LabelPrinter
from .printer_status import read_status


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
            if self.is_cable:
                for end in (*self.object.a_terminations, *self.object.b_terminations):
                    for related in (end, getattr(end, 'parent_object', None)):
                        if related is not None and not type(related).objects.restrict(
                                request.user, 'view').filter(pk=related.pk).exists():
                            raise PermissionDenied
            self.printers = forms.get_printers(request.user)
        return super().dispatch(request, *args)

    def find_printer(self, value):
        return next((printer for printer in self.printers if str(printer.pk) == value), None)

    @property
    def is_cable(self):
        return isinstance(self.object, Cable)

    def get_label(self, request):
        return get_label(self.object, request.build_absolute_uri('/').rstrip('/'))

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
            initial['tape_width'] = tape_width
            shape = self.get_shape(request, tape_width) if self.is_cable else {}
            initial |= shape
            context['problem'] = find_problem(status, tape_width)
            context |= self.draw(request, printer.model, tape_width, shape)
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

    def draw(self, request, model, tape_width, shape):
        try:
            label = draw_label(self.get_label(request), model, tape_width, **shape)
        except LabelError as error:
            return {'error': error}
        tape, output = draw_tape(label, model, tape_width), io.BytesIO()
        tape.save(output, 'PNG')
        length = get_length(tape, model)
        # twice the real size is readable on a screen
        return {'image': base64.b64encode(output.getvalue()).decode(), 'length': length, 'width': 2 * length}

    def post(self, request):
        printer = self.find_printer(request.POST.get('printer'))
        form = forms.PrintLabelForm(request.POST, printers=self.printers, printer=printer, cable=self.is_cable)
        if form.is_valid():
            request.session[forms.LAST_PRINTER] = printer.pk
            data = form.cleaned_data
            try:
                print_label(printer, self.get_label(request), data['tape_width'], data['copies'], data.get('layout'),
                            data.get('diameter'))
                messages.success(request, f'Label sent to {printer}')
            except LabelError as error:
                messages.error(request, f'Label not printed: {error}')
        else:
            problems = '; '.join(message for field in form.errors.values() for message in field)
            messages.error(request, f'Label not printed: {problems}')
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
