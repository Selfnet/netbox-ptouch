"""Public label sources. Only server-defined fields may be read from a NetBox object."""
import json
from functools import cached_property

from django.core.exceptions import PermissionDenied, ValidationError
from django.db.models import ForeignKey, Q

from dcim.models import Cable
from extras.choices import CustomFieldTypeChoices, CustomFieldUIVisibleChoices
from extras.models import CustomField
from netbox.models import NetBoxModel

from .labels import Label, LabelError, get_label

# Explicit lists avoid exposing credentials, configuration blobs and arbitrary plugin attributes.
SCALARS = (
    'name', 'label', 'serial', 'asset_tag', 'description', 'status', 'model', 'part_number', 'slug',
    'address', 'dns_name', 'prefix', 'vid', 'asn', 'cid', 'identifier', 'facility', 'physical_address',
    'facility_id', 'latitude', 'longitude', 'position', 'face', 'type', 'color', 'length', 'length_unit',
    'speed', 'mtu', 'mac_address', 'mode', 'created', 'last_updated', 'comments',
)
RELATIONS = (
    'site', 'location', 'region', 'rack', 'role', 'device_type', 'manufacturer', 'platform', 'tenant',
    'device', 'virtual_machine', 'cluster', 'virtual_chassis', 'primary_ip4', 'primary_ip6', 'oob_ip',
    'vrf', 'vlan', 'untagged_vlan', 'provider', 'circuit', 'parent', 'group', 'wireless_lan',
)
NAMES = {
    'serial': 'Serial number', 'asset_tag': 'Asset tag', 'primary_ip4': 'Primary IPv4',
    'primary_ip6': 'Primary IPv6', 'oob_ip': 'Out-of-band IP', 'device_type': 'Device type',
}
SAMPLES = {
    'display': 'SW-01 (INV-123)', 'name': 'SW-01', 'label': 'C-101', 'serial': '12345', 'asset_tag': 'INV-123',
    'site': 'Campus', 'location': 'Basement', 'description': 'Access switch', 'device_type.model': 'Model 24',
    'device_type.manufacturer': 'Manufacturer', 'role': 'Switch', 'primary_ip4': '192.0.2.1/24',
    'primary_ip6': '2001:db8::1/64', 'oob_ip': '192.0.2.2/24', 'address': '192.0.2.1/24',
    'rack': 'Rack 01', 'id': '1',
}


def check_cable(obj, user):
    if isinstance(obj, Cable):
        for end in (*obj.a_terminations, *obj.b_terminations):
            for related in (end, getattr(end, 'parent_object', None)):
                if related is not None and not type(related).objects.restrict(
                        user, 'view').filter(pk=related.pk).exists():
                    raise PermissionDenied


def visible_object(model, user, pk):
    obj = model.objects.restrict(user, 'view').filter(pk=pk).first()
    if obj is None:
        raise PermissionDenied
    check_cable(obj, user)
    return obj


def preview_choices(model, user, query, selected):
    objects = model.objects.restrict(user, 'view')
    criteria = Q()
    if query:
        criteria = Q(pk=int(query)) if query.isdecimal() and len(query) < 19 else Q(pk__isnull=True)
        for field in model._meta.fields:
            if not field.is_relation and field.name in (
                    'name', 'label', 'serial', 'asset_tag', 'description', 'model', 'cid'):
                criteria |= Q(**{field.name + '__icontains': query})
    if selected:
        criteria |= Q(pk=selected)
    results = list(objects.filter(criteria).order_by('pk')[:50])
    if selected and not any(obj.pk == selected for obj in results):
        results.extend(objects.filter(pk=selected))
    return [{'id': str(obj.pk), 'name': str(obj)} for obj in results]


class LabelFields:
    def __init__(self, model):
        self.model = model
        self.names = {'display': 'Display name', 'url': 'NetBox object URL', 'id': 'Object ID'}
        self.custom = {}
        self.paths = {}
        self.hosts = {}
        if model is Cable:
            self.names.update(end_a='End A · device and port', end_b='End B · device and port')
        fields = {field.name: field for field in model._meta.fields}
        for name in SCALARS:
            if name in fields and not fields[name].is_relation:
                self.names[name] = NAMES.get(name, str(fields[name].verbose_name).capitalize())
                self.paths[name] = (name,)
                if name == 'address' and model._meta.label_lower == 'ipam.ipaddress':
                    self.names[name] = 'Address with prefix'
                    self.names['ip'] = 'Address only'
                    self.hosts['ip'] = name
        for key in RELATIONS:
            field = fields.get(key)
            if not isinstance(field, ForeignKey) or not issubclass(field.related_model, NetBoxModel):
                continue
            title = NAMES.get(key, str(field.verbose_name).capitalize())
            is_ip = field.related_model._meta.label_lower == 'ipam.ipaddress'
            if is_ip:
                self.names[f'{key}.ip'] = f'{title} · Address only'
                self.hosts[f'{key}.ip'] = f'{key}.address'
            self.names[key] = f'{title} · Display with prefix' if is_ip else title
            self.paths[key] = (key,)
            for child in field.related_model._meta.fields:
                if child.name in ('name', 'model', 'serial', 'asset_tag', 'description', 'address', 'slug', 'facility'):
                    if child.is_relation:
                        continue
                elif not (key == 'device_type' and child.name == 'manufacturer'):
                    continue
                source = f'{key}.{child.name}'
                self.paths[source] = (key, child.name)
                self.names[source] = f'{title} · {NAMES.get(child.name, str(child.verbose_name).capitalize())}'
                if is_ip and child.name == 'address':
                    self.names[source] = f'{title} · Address with prefix'
        for field in CustomField.objects.get_for_model(model):
            if field.ui_visible != CustomFieldUIVisibleChoices.HIDDEN:
                key = f'cf.{field.name}'
                self.custom[key] = field
                self.names[key] = f'Custom · {field.label or field.name}'

    def choices(self):
        return [{'key': key, 'name': name} for key, name in self.names.items()]

    def validate(self, elements):
        if not isinstance(elements, list):
            raise ValidationError('Invalid element list.')
        for item in elements:
            if not isinstance(item, dict) or item.get('type') not in ('field', 'text', 'qr', 'logo', 'line'):
                raise ValidationError('Unknown element type.')
            box = item.get('box')
            if not isinstance(box, list) or len(box) != 4 or any(type(n) is not int for n in box):
                raise ValidationError('Invalid element dimensions.')
            x, y, w, h = box
            if min(x, y) < 0 or min(w, h) < 10 or x + w > 1000 or y + h > 1000:
                raise ValidationError('Keep elements inside the label.')
            for attr, maximum in [('text', 500), ('prefix', 100), ('suffix', 100), ('source', 200)]:
                value = item.get(attr, '')
                if not isinstance(value, str) or len(value) > maximum or '\x00' in value:
                    raise ValidationError(f'Invalid {attr}.')
            if item['type'] in ('qr', 'field'):
                source = item.get('source')
                if source not in self.names and not (source == 'literal' and item['type'] == 'qr'):
                    raise ValidationError('Select a field available for this object type.')
            if item.get('font', 'lato') not in ('lato', 'aileron') or item.get('align', 'center') not in (
                    'left', 'center', 'right'):
                raise ValidationError('Invalid text style.')
            if type(item.get('bold', False)) is not bool or item.get('axis', 'horizontal') not in (
                    'horizontal', 'vertical'):
                raise ValidationError('Invalid element style.')
            size = item.get('size', 0)
            if type(size) not in (int, float) or not 0 <= size <= 100:
                raise ValidationError('Invalid font size or line thickness.')
        if sum(item['type'] == 'logo' for item in elements) > 1:
            raise ValidationError('Only one global logo is supported.')


def with_logo(items, logo):
    """Make room for a logo uploaded after the design was saved."""
    if not logo or not items or any(item['type'] == 'logo' for item in items):
        return items
    result = []
    for item in items:
        x, y, w, h = item['box']
        left = round(0.84 * x)
        result.append({**item, 'box': [160 + left, y, round(0.84 * (x + w)) - left, h]})
    return [*result, {'type': 'logo', 'box': [5, 50, 145, 900]}]


class LabelValues:
    def __init__(self, catalog, user, base, obj=None):
        self.catalog, self.user, self.base, self.obj = catalog, user, base, obj
        self.related = {}

    @cached_property
    def original(self):
        if self.obj is not None:
            return get_label(self.obj, self.base)
        if self.catalog.model is Cable:
            return Label('C-101', ('SW1 Gi1', 'SW2 Gi2'), ('https://netbox.example/1/',))
        return Label('SW-01', ('Switch', 'SN 12345'), ('https://netbox.example/1/',))

    def custom_value(self, field):
        value = self.obj.custom_field_data.get(field.name)
        if value is None:
            return ''
        if field.type in (CustomFieldTypeChoices.TYPE_OBJECT, CustomFieldTypeChoices.TYPE_MULTIOBJECT):
            model = field.related_object_type.model_class()
            if model is None or not hasattr(model.objects, 'restrict'):
                raise PermissionDenied
            ids = value if isinstance(value, list) else [value]
            entries = model.objects.restrict(self.user, 'view').in_bulk(ids)
            if any(pk not in entries for pk in ids):
                raise PermissionDenied
            return ', '.join(str(entries[pk]) for pk in ids)
        if field.type == CustomFieldTypeChoices.TYPE_JSON:
            return json.dumps(value, ensure_ascii=False)
        return ', '.join(map(str, value)) if isinstance(value, list) else value

    def read(self, source):
        if source not in self.catalog.names:
            raise LabelError('A selected field is no longer available. Edit this design.')
        if source in self.catalog.hosts:
            address = self.read(self.catalog.hosts[source])
            return str(address).partition('/')[0] if address else ''
        if source in ('end_a', 'end_b'):
            return self.original.lines[int(source == 'end_b')]
        if self.obj is None:
            if source == 'url':
                return self.original.codes[0]
            if source == 'display':
                return self.original.name
            if source.endswith('.address'):
                return SAMPLES.get(source.split('.')[0], SAMPLES['address'])
            return SAMPLES.get(source, self.catalog.names[source])
        if source == 'url':
            return self.base + self.obj.get_absolute_url()
        if source == 'display':
            return str(self.obj)
        if source == 'id':
            return str(self.obj.pk)
        if source in self.catalog.custom:
            return self.custom_value(self.catalog.custom[source])
        value = self.obj
        for key in self.catalog.paths[source]:
            field = value._meta.get_field(key)
            if field.is_relation:
                pk = getattr(value, field.attname)
                if pk is None:
                    return ''
                identity = (field.related_model, pk)
                if identity not in self.related:
                    self.related[identity] = visible_object(field.related_model, self.user, pk)
                value = self.related[identity]
            elif field.choices:
                value = getattr(value, f'get_{key}_display')()
            else:
                value = getattr(value, key)
        return value

    def build(self, design, logo):
        elements, resolved = [], {}
        for element in with_logo(design.elements, logo):
            source = element.get('source')
            if element['type'] in ('field', 'qr') and source != 'literal':
                if source not in resolved:
                    value = self.read(source)
                    resolved[source] = '' if value is None else str(value).strip()
                value = resolved[source]
                text = element.get('prefix', '') + value + element.get('suffix', '') if value else ''
            else:
                text = element.get('text', '')
            if element['type'] == 'qr' and len(text.encode('utf-8')) > 2900:
                raise LabelError('The selected value is too long for a QR code.')
            if len(text) > 1024:
                raise LabelError('Field value too long for a label (maximum 1024 characters).')
            elements.append({**element, 'value': text})
        return Label('', logo=logo, length=design.length, elements=elements)
