import base64
import io
import math
import re
import socket
from dataclasses import replace
from unittest import mock

import segno
from django.conf import settings as django_settings
from django.contrib.auth import get_user_model
from django.contrib.contenttypes.models import ContentType
from django.core.exceptions import ValidationError
from django.test import SimpleTestCase, TestCase
from django.urls import reverse
from PIL import Image, ImageChops

from dcim.models import Cable, Device, DeviceRole, DeviceType, Interface, Location, Manufacturer, Site
from ipam.models import VLAN
from users.models import ObjectPermission

from netbox_ptouch import PTouchConfig
from netbox_ptouch.labels import (
    FAMILIES,
    FLAG,
    WRAP,
    Label,
    LabelError,
    draw_label,
    draw_qr,
    draw_tape,
    encode_job,
    get_label,
    get_length,
)
from netbox_ptouch.models import LabelPrinter
from netbox_ptouch.printer_status import Status, build_request, parse_status, read_status

from .printer import FakePrinter, FakeStatus, parse, status

TEXT = Label('C-04217', ('rtr-core-1 xe-0/0/1', 'sw-acc-02 xe-0/1/0'), (
    'https://netbox.example.com/dcim/cables/12345/', 'C-04217'))


def free_port():
    with socket.socket(socket.AF_INET, socket.SOCK_DGRAM) as unused:
        unused.bind(('127.0.0.1', 0))
        return unused.getsockname()[1]


class LabelTest(SimpleTestCase):
    def test_job_prints_exactly_the_label(self):
        # first pin of the print area counted from the first byte, height of the print area
        for model, width, invalidate, offset, height in (
                ('PT-E550W', 12, 100, 29, 70), ('PT-P750W', 24, 100, 0, 128), ('PT-P750W', 3, 100, 52, 24),
                ('PT-P900W', 12, 200, 213, 150), ('PT-P950NW', 36, 200, 61, 454)):
            with self.subTest(model=model, width=width):
                label = draw_label(TEXT, model=model, tape_width=width)
                self.assertEqual(label.height, height)
                (params, image), = parse(encode_job(label, model, width, copies=1), invalidate)
                area = image.crop((0, offset, image.width, offset + height))
                self.assertEqual(area.tobytes(), label.tobytes())
                self.assertEqual(image.getbbox()[1] >= offset and image.getbbox()[3] <= offset + height, True)
                self.assertEqual((params['a'], params['M'], params['compression']), (b'\x01', b'\x40', 2))
                self.assertEqual(params['z'][:4], bytes((0x84, 0, 4 if width == 3 else width, 0)))

    def test_every_copy_is_cut_and_only_the_last_is_fed(self):
        for model, pages in (('PT-P750W', [0, 1, 1]), ('PT-P900W', [0, 1, 2])):
            job = parse(encode_job(draw_label(TEXT, model=model, tape_width=12), model, 12, copies=3),
                        100 if model == 'PT-P750W' else 200)
            self.assertEqual([params['z'][8] for params, _ in job], pages)
            self.assertEqual([params['last'] for params, _ in job], [False, False, True])
            self.assertEqual({params['A'] for params, _ in job}, {b'\x01'})

    def test_label_has_the_minimum_length_and_a_limit(self):
        self.assertGreaterEqual(draw_label(Label('1'), model='PT-P900W', tape_width=6).width, 57)
        with self.assertRaises(LabelError):
            draw_label(Label('W' * 100), model='PT-P900W', tape_width=36)

    def test_preview_shows_the_printed_label_on_the_whole_tape(self):
        for model, width, height in (('PT-P750W', 12, 85), ('PT-P750W', 3, 25), ('PT-P950NW', 36, 510)):
            with self.subTest(model=model, width=width):
                label, margin = draw_label(TEXT, model=model, tape_width=width), FAMILIES[model].margin
                tape = draw_tape(label, model, width)
                self.assertEqual(tape.size, (label.width + 2 * margin, height))
                # black text on white tape
                dark = ImageChops.invert(tape.convert('L'))
                top = (height - label.height) // 2
                self.assertEqual(dark.crop((margin, top, margin + label.width, top + label.height)).tobytes(),
                                 label.convert('L').tobytes())

    def test_every_text_is_on_the_label(self):
        for layout, width in ((None, 6), (None, 12), (FLAG, 12), (WRAP, 24)):
            full = draw_label(TEXT, 'PT-P750W', width, layout, 8)
            for change in ({'name': 'x y'}, {'lines': ('x y', TEXT.lines[1])}, {'lines': (TEXT.lines[0], 'x y')}):
                with self.subTest(layout=layout, width=width, change=change):
                    other = draw_label(replace(TEXT, **change), 'PT-P750W', width, layout, 8)
                    self.assertNotEqual((full.size, full.tobytes()), (other.size, other.tobytes()))

    def test_umlauts_are_in_the_font(self):
        def draw(char):
            return draw_label(Label(char, (char,)), 'PT-P900W', 24).tobytes()
        missing = {draw(char) for char in '\ue000\ue001'}
        self.assertEqual(len(missing), 1)
        drawn = {draw(char) for char in 'äöüÄÖÜßéaou'}
        self.assertFalse(missing & drawn)
        self.assertEqual(len(drawn), 11)

    def test_label_is_short_on_every_tape(self):
        device = Label('rtr-core-1', ('Model 48-T', 'SN FL1234567890'), ('https://netbox.example.com/dcim/devices/1234/',))
        for model, family in FAMILIES.items():
            for width in family.tapes:
                with self.subTest(model=model, width=width):
                    limit = 70 if width == 36 else 50
                    self.assertLessEqual(get_length(draw_tape(draw_label(device, model, width), model, width), model),
                                         limit)
                    flag = draw_label(TEXT, model, width, FLAG, 6)
                    self.assertLessEqual(get_length(draw_tape(flag, model, width), model), 2 * limit + 19)

    def test_label_does_not_grow_with_the_tape(self):
        narrow, wide = (draw_label(TEXT, 'PT-P750W', width, FLAG, 6).width for width in (12, 24))
        self.assertLess(wide, 1.15 * narrow)

    def test_long_lines_are_split_on_a_wide_tape_but_not_after_a_few_characters(self):
        def length(text, width):
            return draw_label(Label('x', (text,)), 'PT-P750W', width).width
        self.assertLess(length('rtr-core-1 xe-0/0/1', 24), 0.7 * length('rtr-core-1-xe-0/0/1', 24))
        self.assertGreater(length('SN FL1234567890', 24), length('FL1234567890', 24))

    # QR code

    def test_qr_code_holds_the_link_or_only_the_id_if_the_tape_is_narrow(self):
        link, ident = TEXT.codes
        for size, code in ((70, link), (50, ident), (30, None)):
            with self.subTest(size):
                found = draw_qr(TEXT.codes, size, 180)
                if code is None:
                    self.assertIsNone(found)
                    continue
                modules = [[int(bool(module)) for module in row]
                           for row in segno.make(code, error='l', micro=False).matrix]
                scale = found.width // len(modules)
                self.assertEqual(found.size, (len(modules) * scale,) * 2)
                self.assertLessEqual(found.width, size)
                self.assertEqual([[int(found.getpixel((x * scale, y * scale)) > 0) for x in range(len(modules))]
                                  for y in range(len(modules))], modules)

    def test_qr_code_is_on_every_layout(self):
        for layout, width in ((None, 12), (FLAG, 12), (WRAP, 24)):
            with self.subTest(layout):
                label = draw_label(TEXT, 'PT-P750W', width, layout, 8)
                without = draw_label(replace(TEXT, codes=()), 'PT-P750W', width, layout, 8)
                self.assertNotEqual((label.size, label.tobytes()), (without.size, without.tobytes()))

    # labels for cables

    def test_flag_has_the_same_text_on_both_sides_of_the_cable(self):
        for diameter in (3, 6, 12.5):
            label = draw_label(TEXT, 'PT-P750W', 12, FLAG, diameter)
            around = round(math.pi * diameter / 25.4 * 180)
            side = (label.width - around) // 2
            self.assertEqual(2 * side + around, label.width)
            left, middle, right = (label.crop((start, 0, end, label.height)) for start, end in (
                (0, side), (side, side + around), (side + around, label.width)))
            self.assertEqual(left.tobytes(), right.tobytes())
            self.assertIsNone(middle.getbbox())
            self.assertIsNotNone(left.getbbox())

    def test_wrapped_label_fits_around_the_cable_with_an_overlap(self):
        for diameter in (5, 6, 10, 20):
            with self.subTest(diameter):
                label = draw_label(TEXT, 'PT-P900W', 24, WRAP, diameter)
                around, overlap = (round(length / 25.4 * 360) for length in (math.pi * diameter, 5))
                # the printer adds the margin in front of and behind the label
                self.assertEqual(draw_tape(label, 'PT-P900W', 24).width, around + overlap)
                # nothing is printed on the end that disappears below the other one
                self.assertGreaterEqual(label.getbbox()[0] + FAMILIES['PT-P900W'].margin, overlap)

    def test_wrapped_label_is_repeated_on_a_thick_cable(self):
        def dark(diameter):
            return draw_label(TEXT, 'PT-P900W', 24, WRAP, diameter).convert('L').histogram()[255]
        self.assertGreater(dark(40), 1.8 * dark(12))

    def test_wrapped_label_needs_a_wide_tape_and_a_cable_that_is_not_too_thin(self):
        for tape_width, diameter, message in ((12, 6, '18 mm'), (24, 1, 'too thin')):
            with self.assertRaisesRegex(LabelError, message):
                draw_label(TEXT, 'PT-P900W', tape_width, WRAP, diameter)


class StatusTest(SimpleTestCase):
    def test_request_is_the_one_net_snmp_sends(self):
        # snmpget -v1 -c public HOST 1.3.6.1.4.1.2435.3.3.9.1.6.1.0, with request ID 1
        self.assertEqual(build_request().hex(), '302c02010004067075626c6963a01f020101020100020100'
                                                '30143012060e2b060104019303030309010601000500')

    def test_status_contains_tape_and_errors(self):
        for answer, expected in ((status(24), Status(24)), (status(4), Status(3)),
                                 (status(0, (0x01, 0x10)), Status(0, ('no tape inserted', 'cover open'))),
                                 (b'', None), (b'no status', None), (status()[:-9], None)):
            self.assertEqual(parse_status(answer), expected)

    def test_lost_request_is_repeated_and_a_silent_printer_has_no_status(self):
        with FakeStatus(18, lost=1) as fake:
            self.assertEqual(read_status('127.0.0.1'), Status(18))
            self.assertEqual(fake.requests, [build_request()] * 2)
        with FakeStatus(lost=9):
            self.assertIsNone(read_status('127.0.0.1'))
        self.assertIsNone(read_status('printer.invalid'))


class PrintTest(TestCase):
    def setUp(self):
        # no printer answers unless a test wants it
        patch = mock.patch('netbox_ptouch.printer_status.SNMP_PORT', free_port())
        patch.start()
        self.addCleanup(patch.stop)
        # independent of the configuration of the NetBox the tests run in
        config = {**django_settings.PLUGINS_CONFIG, 'netbox_ptouch': {
            **PTouchConfig.default_settings,
            'allowed_printers': {'127.0.0.1': [9100], 'p1.example': [9100], 'p2.example': [9100]},
        }}
        settings = self.settings(PLUGINS_CONFIG=config)
        settings.enable()
        self.addCleanup(settings.disable)
        self.allowed = config['netbox_ptouch']['allowed_printers']

    @classmethod
    def setUpTestData(cls):
        users = get_user_model().objects
        cls.admin = users.create_superuser(username='admin')
        cls.user, cls.reader = users.create_user(username='user'), users.create_user(username='reader')
        cls.site = Site.objects.create(name='Campus', slug='campus')
        cls.room, cls.other = (Location.objects.create(site=cls.site, name=name, slug=name.lower())
                               for name in ('Basement', 'Rooftop'))
        base = {
            'site': cls.site, 'location': cls.room, 'role': DeviceRole.objects.create(name='Switch', slug='switch'),
            'device_type': DeviceType.objects.create(
                manufacturer=Manufacturer.objects.create(name='M', slug='m'), model='T', slug='t')}
        cls.ports = [Interface.objects.create(device=Device.objects.create(name=name, **base), name='xe-0/0/1',
                                              type='10gbase-x-sfpp') for name in ('sw-a', 'sw-b')]
        cls.cable = Cable(label='C-04217', a_terminations=cls.ports[:1], b_terminations=cls.ports[1:])
        cls.cable.save()
        cls.printer = cls.add_printer(cls.room)
        for name, actions, model, members in (('cables', ['view'], Cable, (cls.user, cls.reader)),
                                              ('ports', ['view'], Interface, (cls.user,)),
                                              ('devices', ['view'], Device, (cls.user,)),
                                              ('print', ['print'], LabelPrinter, (cls.user,))):
            permission = ObjectPermission.objects.create(name=name, actions=actions)
            permission.object_types.add(ContentType.objects.get_for_model(model))
            permission.users.add(*members)

    @staticmethod
    def add_printer(location, **fields):
        return LabelPrinter.objects.create(
            **{'location': location, 'host': '127.0.0.1', 'model': 'PT-P750W', 'tape_width': 12} | fields)

    @staticmethod
    def url(obj):
        return reverse('plugins:netbox_ptouch:label', args=[obj._meta.app_label, obj._meta.model_name, obj.pk])

    def dialog(self, obj=None, user=None, **data):
        self.client.force_login(user or self.user)
        response = self.client.get(self.url(obj or self.cable), data)
        self.assertEqual(response.status_code, 200)
        return response.content.decode()

    def send(self, user=None, obj=None, **data):
        self.client.force_login(user or self.user)
        return self.client.post(self.url(obj or self.cable),
                                {'printer': self.printer.pk, 'tape_width': 12, 'copies': 2, 'layout': 'flag',
                                 'diameter': 6} | data, follow=True)

    def cable_label(self):
        ident = Cable.objects.get(pk=self.cable.pk).label
        return Label(ident, ('sw-a xe-0/0/1', 'sw-b xe-0/0/1'),
                     (f'http://testserver/dcim/cables/{self.cable.pk}/', ident))

    def test_label_comes_out_of_the_chosen_printer(self):
        with FakePrinter() as fake:
            self.allowed['127.0.0.1'].append(fake.port)
            LabelPrinter.objects.filter(pk=self.printer.pk).update(port=fake.port)
            response = self.send()
        self.assertContains(response, 'Label sent to Campus / Basement')
        pages = parse(fake.data, 100)
        expected = draw_label(self.cable_label(), 'PT-P750W', 12, FLAG, 6)
        self.assertEqual([image.crop((0, 29, image.width, 99)).tobytes() for _, image in pages],
                         [expected.tobytes()] * 2)

    def test_label_of_a_cable_shows_both_ends_and_leads_to_the_cable(self):
        link = f'https://nb/dcim/cables/{self.cable.pk}/'
        ends = ('sw-a xe-0/0/1', 'sw-b xe-0/0/1')
        cable = Cable.objects.get(pk=self.cable.pk)
        self.assertEqual(get_label(cable, 'https://nb'), Label('C-04217', ends, (link, 'C-04217')))
        cable.label = ''
        self.assertEqual(get_label(cable, 'https://nb'), Label(f'#{cable.pk}', ends, (link,)))

    def test_label_of_a_cable_shows_open_ends(self):
        cable = Cable(pk=self.cable.pk + 1, label='A', a_terminations=self.ports, b_terminations=[])
        self.assertEqual(get_label(cable, '').lines, ('sw-a xe-0/0/1, sw-b xe-0/0/1', '-'))

    def test_link_of_cables_can_be_configured(self):
        settings = {**django_settings.PLUGINS_CONFIG['netbox_ptouch'], 'cable_url': '/plugins/other/c/{label}'}
        with self.settings(PLUGINS_CONFIG={'netbox_ptouch': settings}):
            cable = Cable(pk=7, label='A/1 b')
            self.assertEqual(get_label(cable, 'https://nb').codes, ('https://nb/plugins/other/c/A/1%20b', 'A/1 b'))
            cable.label = ''
            self.assertEqual(get_label(cable, 'https://nb').codes, ('https://nb/dcim/cables/7/',))

    def test_label_of_a_port_is_not_printed(self):
        Interface.objects.filter(pk=self.ports[0].pk).update(label='PATCH-17')
        self.assertEqual(get_label(Cable.objects.get(), '').lines[0], 'sw-a xe-0/0/1')

    def test_unreachable_printer_is_reported(self):
        with socket.create_server(('127.0.0.1', 0)) as server:
            port = server.getsockname()[1]
        self.allowed['127.0.0.1'].append(port)
        LabelPrinter.objects.filter(pk=self.printer.pk).update(port=port)
        self.assertContains(self.send(), 'Campus / Basement cannot be reached')

    def test_dropdown_lists_enabled_printers_and_preselects_the_room_of_the_cable(self):
        second = self.add_printer(self.other)
        html = self.dialog()
        self.assertInHTML(f'<option value="{self.printer.pk}" selected>Campus / Basement</option>', html)
        self.assertInHTML(f'<option value="{second.pk}">Campus / Rooftop</option>', html)
        LabelPrinter.objects.filter(pk=second.pk).update(enabled=False)
        self.assertNotIn('Campus / Rooftop', self.dialog())

    def test_server_room_inside_the_building_of_the_cable_is_preselected(self):
        self.add_printer(self.other)
        self.printer.delete()
        room = Location.objects.create(site=self.site, parent=self.room, name='Server room', slug='server-room')
        printer = self.add_printer(room)
        self.assertInHTML(f'<option value="{printer.pk}" selected>Campus / Basement / Server room</option>',
                          self.dialog())

    def test_last_used_printer_is_preselected(self):
        with socket.create_server(('127.0.0.1', 0)) as server:
            second = self.add_printer(self.other, port=server.getsockname()[1])
            self.allowed['127.0.0.1'].append(second.port)
            self.send(printer=second.pk)
        self.assertInHTML(f'<option value="{second.pk}" selected>Campus / Rooftop</option>', self.dialog())

    def test_restricted_cable_details(self):
        for name in ('ports', 'devices'):
            permission = ObjectPermission.objects.get(name=name)
            permission.users.remove(self.user)
            self.client.force_login(self.user)
            self.assertEqual(self.client.get(self.url(self.cable)).status_code, 403)
            self.assertEqual(self.send().status_code, 403)
            permission.users.add(self.user)

    def test_unapproved_destination(self):
        self.printer.port = 25
        with self.assertRaises(ValidationError):
            self.printer.full_clean()
        self.allowed.clear()
        self.client.force_login(self.user)
        with mock.patch('socket.getaddrinfo') as resolve:
            self.assertEqual(self.client.get(self.url(self.cable)).status_code, 403)
            self.assertContains(self.send(), 'printer destination is not allowed')
            resolve.assert_not_called()

    def test_printing_needs_the_permission(self):
        self.client.force_login(self.reader)
        self.assertNotIn(self.url(self.cable), self.client.get(self.cable.get_absolute_url()).content.decode())
        self.assertEqual(self.client.get(self.url(self.cable)).status_code, 403)
        self.assertEqual(self.send(self.reader).status_code, 403)

    def test_disabled_printer_and_bad_copies_are_rejected(self):
        self.assertContains(self.send(copies=0), 'Label not printed')
        self.assertContains(self.send(copies=99), 'Label not printed')
        LabelPrinter.objects.filter(pk=self.printer.pk).update(enabled=False)
        self.assertContains(self.send(), 'Label not printed')

    # preview

    @staticmethod
    def image(html):
        return Image.open(io.BytesIO(base64.b64decode(re.search(r'data:image/png;base64,([^"]+)"', html)[1])))

    def test_preview_requests_exclude_csrf_token(self):
        html = self.dialog()
        self.assertIn('name="csrfmiddlewaretoken"', html)
        requests = re.findall(r'<[^>]+hx-get="[^"]+"[^>]*>', html)
        self.assertTrue(requests)
        for tag in requests:
            if 'hx-include="closest form"' in tag:
                self.assertIn('hx-params="printer,tape_width,copies,layout,diameter"', tag)
            else:
                self.assertIn('hx-include="#id_label_printer', tag)

    def test_preview_is_what_the_printer_gets(self):
        html = self.dialog()
        found, label = self.image(html), draw_label(self.cable_label(), 'PT-P750W', 12, FLAG, 6)
        self.assertEqual(found.convert('1').tobytes(), draw_tape(label, 'PT-P750W', 12).tobytes())
        self.assertIn('%d mm long' % round(found.width / 180 * 25.4), html)

    def test_preview_reports_a_text_that_does_not_fit(self):
        Cable.objects.filter(pk=self.cable.pk).update(label='W' * 100)
        html = self.dialog(tape_width=24, layout='flag')
        self.assertIn('the text is too long', html)
        self.assertRegex(html, r'<button type="submit"[^>]* disabled')

    def test_no_preview_without_a_usable_printer(self):
        for printer in ('', 'x', 9999):
            with self.subTest(printer):
                self.assertNotIn('<img', self.dialog(printer=printer))

    # tape

    def test_tape_of_the_printer_is_preselected_and_all_its_tapes_are_offered(self):
        html = self.dialog()
        self.assertInHTML('<option value="12" selected>12 mm</option>', html)
        self.assertInHTML('<option value="24">24 mm</option>', html)
        self.assertNotIn('36 mm', html)
        wide = self.add_printer(self.other, model='PT-P900W', tape_width=24)
        html = self.dialog(printer=wide.pk)
        self.assertInHTML('<option value="24" selected>24 mm</option>', html)
        self.assertInHTML('<option value="36">36 mm</option>', html)

    def test_preview_and_label_use_the_chosen_tape(self):
        self.assertEqual(self.image(self.dialog(tape_width=24)).height, 170)
        with FakePrinter() as fake:
            self.allowed['127.0.0.1'].append(fake.port)
            LabelPrinter.objects.filter(pk=self.printer.pk).update(port=fake.port)
            self.send(tape_width=24, copies=1)
        (params, _), = parse(fake.data, 100)
        self.assertEqual(params['z'][2], 24)

    def test_tape_the_printer_does_not_support_is_rejected(self):
        self.assertContains(self.send(tape_width=36), 'Label not printed')

    # tape in the printer

    def test_inserted_tape_is_preselected(self):
        with FakeStatus(18):
            html = self.dialog()
        self.assertInHTML('<option value="18" selected>18 mm (in the printer)</option>', html)
        self.assertNotIn('alert-danger', html)
        self.assertNotRegex(html, r'<button type="submit"[^>]* disabled')

    def test_other_tape_than_the_inserted_one_is_an_error_and_not_printed(self):
        with FakeStatus(18), FakePrinter() as fake:
            self.allowed['127.0.0.1'].append(fake.port)
            LabelPrinter.objects.filter(pk=self.printer.pk).update(port=fake.port)
            html = self.dialog(tape_width=12)
            self.assertIn('18 mm tape is in the printer, but 12 mm is chosen', html)
            self.assertRegex(html, r'<button type="submit"[^>]* disabled')
            self.assertContains(self.send(tape_width=12), 'Label not printed: 18 mm tape is in the printer')
            self.assertEqual(fake.data, b'')
            fake.server.close()

    def test_problem_of_the_printer_is_an_error(self):
        with FakeStatus(0, (0x01, 0)):
            self.assertIn('no tape inserted', self.dialog())
            self.assertContains(self.send(), 'Label not printed: no tape inserted')

    def test_printer_without_status_can_still_print(self):
        with FakeStatus(lost=9):
            html = self.dialog()
        self.assertIn('does not report its tape', html)
        self.assertNotRegex(html, r'<button type="submit"[^>]* disabled')

    # everything else than cables

    def test_every_object_has_a_button_and_a_label(self):
        device = self.ports[0].device
        port, vlan = self.ports[0], VLAN.objects.create(vid=100, name='srv')
        self.client.force_login(self.admin)
        for obj in (self.cable, device, port, vlan, self.site, self.room, device.device_type):
            with self.subTest(obj):
                self.assertContains(self.client.get(obj.get_absolute_url()), self.url(obj))
                self.assertIn('<img', self.dialog(obj, self.admin, printer=self.printer.pk))

    def test_label_of_a_device(self):
        # the place is not on it, it would be wrong after a move
        device = self.ports[0].device
        codes = (f'https://nb/dcim/devices/{device.pk}/',)
        self.assertEqual(get_label(device, 'https://nb'), Label('sw-a', ('T',), codes))
        device.serial = 'SN1'
        self.assertEqual(get_label(device, 'https://nb'), Label('sw-a', ('T', 'SN SN1'), codes))

    def test_label_of_other_objects_names_the_parent_and_a_detail(self):
        Interface.objects.filter(pk=self.ports[0].pk).update(label='PATCH-17', description='Uplink')
        vlan = VLAN.objects.create(vid=100, name='srv', description='Server')
        for obj, expected in (
                (Interface.objects.get(pk=self.ports[0].pk), ('xe-0/0/1', ('sw-a', 'Uplink'))),
                (self.room, ('Basement', ('Campus',))), (vlan, ('srv (100)', ('VLAN', 'Server')))):
            with self.subTest(obj):
                label = get_label(obj, '')
                self.assertEqual((label.name, label.lines), expected)

    # layout of cable labels

    def test_layout_and_diameter_are_offered_for_cables_only(self):
        html = self.dialog()
        self.assertInHTML('<option value="flag" selected>Flag</option>', html)
        self.assertNotIn('value="wrap"', html)
        self.assertRegex(html, 'name="diameter" value="6"')
        self.assertNotIn('name="diameter"', self.dialog(self.site, self.admin))

    def test_default_diameter_can_be_configured(self):
        settings = {**django_settings.PLUGINS_CONFIG['netbox_ptouch'], 'cable_diameter': 4.5}
        with self.settings(PLUGINS_CONFIG={'netbox_ptouch': settings}):
            self.assertRegex(self.dialog(), 'name="diameter" value="4.5"')

    def test_wide_tape_is_wrapped_around_by_default(self):
        html = self.dialog(tape_width=24)
        self.assertInHTML('<option value="wrap" selected>Wrap around</option>', html)
        self.assertInHTML('<option value="flag">Flag</option>', html)
        self.assertInHTML('<option value="flag" selected>Flag</option>', self.dialog(tape_width=24, layout='flag'))

    def test_chosen_layout_and_diameter_are_shown_and_printed(self):
        label = draw_label(self.cable_label(), 'PT-P750W', 12, FLAG, 10)
        self.assertEqual(self.image(self.dialog(diameter=10)).tobytes(), draw_tape(label, 'PT-P750W', 12).tobytes())
        with FakePrinter() as fake:
            self.allowed['127.0.0.1'].append(fake.port)
            LabelPrinter.objects.filter(pk=self.printer.pk).update(port=fake.port)
            self.send(tape_width=24, layout='wrap', diameter=10, copies=1)
        (_, image), = parse(fake.data, 100)
        self.assertEqual(image.tobytes(), draw_label(self.cable_label(), 'PT-P750W', 24, WRAP, 10).tobytes())

    def test_bad_diameter_or_layout_is_rejected(self):
        for data in ({'diameter': 0}, {'diameter': 'x'}, {'layout': 'wrap'}):
            with self.subTest(data):
                self.assertContains(self.send(**data), 'Label not printed')
        self.assertIn('<img', self.dialog(diameter='x'))

    def test_printer_in_the_room_of_a_device_or_port_is_preselected(self):
        self.add_printer(self.other)
        for obj in (self.ports[0].device, self.ports[0], self.room):
            with self.subTest(obj):
                self.assertInHTML(f'<option value="{self.printer.pk}" selected>Campus / Basement</option>',
                                  self.dialog(obj, self.admin))

    def test_one_label_except_for_cables(self):
        for obj, copies in ((self.cable, 2), (self.site, 1)):
            self.assertRegex(self.dialog(obj, self.admin), f'name="copies" value="{copies}"')

    def test_objects_the_user_must_not_see_and_other_models_are_not_found(self):
        self.client.force_login(self.user)
        self.assertEqual(self.client.get(self.url(self.site)).status_code, 404)
        self.client.force_login(self.admin)
        self.assertEqual(self.client.get(self.url(self.admin)).status_code, 404)
        self.assertEqual(self.client.get('/plugins/ptouch/labels/dcim/nope/1/').status_code, 404)

    # maintenance

    def test_tape_must_fit_the_printer(self):
        printer = LabelPrinter(location=self.other, host='p1.example', model='PT-P750W', tape_width=36)
        with self.assertRaises(ValidationError) as caught:
            printer.full_clean()
        self.assertIn('tape_width', caught.exception.message_dict)
        printer.model = 'PT-P900W'
        printer.full_clean()

    def test_only_admins_maintain_printers(self):
        add = reverse('plugins:netbox_ptouch:labelprinter_add')
        data = {'location': self.other.pk, 'host': 'p2.example', 'port': 9100, 'model': 'PT-P900W', 'tape_width': 24,
                'enabled': 'on'}
        self.client.force_login(self.user)
        self.assertEqual(self.client.post(add, data).status_code, 403)
        self.client.force_login(self.admin)
        self.assertEqual(self.client.get(add).status_code, 200)
        self.assertEqual(self.client.post(add, data).status_code, 302)
        printer = LabelPrinter.objects.get(location=self.other)
        for url in (printer.get_absolute_url(), reverse('plugins:netbox_ptouch:labelprinter_list'),
                    reverse('plugins:netbox_ptouch:labelprinter_changelog', args=[printer.pk])):
            self.assertContains(self.client.get(url), 'Rooftop')

    def test_list_shows_the_whole_room_and_only_existing_actions(self):
        self.client.force_login(self.admin)
        html = self.client.get(reverse('plugins:netbox_ptouch:labelprinter_list')).content.decode()
        self.assertIn('Campus / Basement</a>', html)
        self.assertNotRegex(html, r'</i>\s*(Import|Edit Selected)\b')

    def test_api_rejects_unapproved_host(self):
        self.client.force_login(self.admin)
        url = f'/api/plugins/ptouch/label-printers/{self.printer.pk}/'
        response = self.client.patch(url, {'host': 'unapproved.example'}, content_type='application/json')
        self.assertEqual(response.status_code, 400)
        self.assertIn('host', response.json())
        self.printer.refresh_from_db()
        self.assertEqual(self.printer.host, '127.0.0.1')

    def test_api(self):
        self.client.force_login(self.admin)
        response = self.client.get('/api/plugins/ptouch/label-printers/?site_id=%d' % self.site.pk)
        self.assertEqual([entry['location']['name'] for entry in response.json()['results']], ['Basement'])
        self.client.force_login(self.user)
        self.assertEqual(self.client.get('/api/plugins/ptouch/label-printers/').status_code, 403)
