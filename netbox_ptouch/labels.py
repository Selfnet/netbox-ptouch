"""
Labels for Brother P-touch printers in the network.

Follows the Brother "Raster Command Reference" for PT-E550W/P750W/P710BT and PT-P900/P900W/P950NW/P910BT.
"""
import io
import math
import socket
from dataclasses import dataclass
from functools import lru_cache
from pathlib import Path
from urllib.parse import quote

import segno
from PIL import Image, ImageChops, ImageDraw, ImageFont

from netbox.plugins import get_plugin_config

from .printer_status import read_status

TIMEOUT = 5
THRESHOLD = 128
MM_PER_INCH = 25.4
FONTS = Path(__file__).parent / 'fonts'

# All sizes in mm. Text does not grow with the tape: a wide tape holds more lines, which makes the label shorter.
NAME_HEIGHT = 5.5
LINE_HEIGHT = 2.8
MIN_LINE_HEIGHT = 1.6
MAX_NAME_LENGTH = 45
MAX_LENGTH = 100  # of a label or one side of a flag
QR_SIZE = 12.5
MIN_MODULE = 0.25  # smaller dots of a QR code are hard to scan
GAP = 1.5
OVERLAP = 5  # of a label that is wrapped around a cable
FULL_HEIGHT = 18  # print area of the 24 mm tape, everything is larger on a wider tape

FLAG, WRAP = 'flag', 'wrap'
LAYOUTS = {FLAG: 'Flag', WRAP: 'Wrap around'}
MIN_WRAP_WIDTH = 18


class LabelError(Exception):
    pass


@dataclass(frozen=True)
class Label:
    name: str
    lines: tuple = ()
    codes: tuple = ()  # contents for the QR code, the first one that fits is used

    title_height: float = NAME_HEIGHT
    line_height: float = LINE_HEIGHT
    bold: bool = True
    logo: bytes | None = None
    boxes: dict | None = None
    length: int = 50
    elements: list | None = None


def apply_design(label, design, logo):
    if design is None:
        return Label(label.name, label.lines, label.codes, logo=logo)
    values = dict(zip(('name', 'line1', 'line2'), (label.name, *label.lines, '', ''), strict=False))
    title = design.title.format_map(values).strip()
    if not title:
        raise LabelError('the design produces an empty title')
    lines = tuple(line.format_map(values).strip() for line in design.details.splitlines())
    if not design.boxes:
        lines = tuple(filter(None, lines))
    return Label(title, lines, label.codes if design.qr else (), design.title_height, design.line_height,
                 design.bold, logo, design.boxes, design.length)


def _logo(label, size):
    if label.logo:
        with Image.open(io.BytesIO(label.logo)) as image:
            return image.resize((size, size), Image.Resampling.LANCZOS)


@dataclass(frozen=True)
class Family:
    dpi: int
    invalidate: int
    margin: int  # in front of and behind the label, 2 mm
    min_length: int
    max_length: int
    last_page: int
    tapes: dict  # width in mm: (pins of the margin at the first byte, pins of the print area)
    pins: int


PT_700 = Family(180, 100, 14, 31, 7086, 1, {
    3: (52, 24), 6: (48, 32), 9: (39, 50), 12: (29, 70), 18: (8, 112), 24: (0, 128)}, 128)
PT_900 = Family(360, 200, 28, 57, 14173, 2, {
    3: (264, 48), 6: (256, 64), 9: (235, 106), 12: (213, 150), 18: (171, 234), 24: (128, 320), 36: (61, 454)}, 560)
FAMILIES = {'PT-E550W': PT_700, 'PT-P750W': PT_700, 'PT-P900W': PT_900, 'PT-P950NW': PT_900}
TAPES = {3: '3.5 mm', 6: '6 mm', 9: '9 mm', 12: '12 mm', 18: '18 mm', 24: '24 mm', 36: '36 mm'}


def _cable_end(terminations):
    # the text of a port may include its label, which makes the printed label too long
    names = (f'{getattr(end, "parent_object", None) or ""} {getattr(end, "name", end)}'.strip()
             for end in terminations)
    return ', '.join(names) or '-'


def _get_cable_path(cable):
    if path := get_plugin_config('netbox_ptouch', 'cable_url'):
        return path.replace('{label}', quote(cable.label))
    return cable.get_absolute_url()


def _get(obj, *names):
    """First of these attributes that is filled"""
    return next((value for name in names if (value := getattr(obj, name, None))), None)


def get_label(obj, base):
    """What is on the label of an object. Base is the URL of NetBox."""
    kind = obj._meta.model_name
    if kind == 'cable':
        codes = (base + _get_cable_path(obj), obj.label) if obj.label else (base + obj.get_absolute_url(),)
        return Label(str(obj), (_cable_end(obj.a_terminations), _cable_end(obj.b_terminations)), codes)
    codes = (base + obj.get_absolute_url(),)
    if kind == 'device':
        # without the place, which is wrong after a move. The QR code leads to it.
        return Label(str(obj), (obj.device_type.model, *([f'SN {obj.serial}'] if obj.serial else ())), codes)
    parent = _get(obj, 'parent_object', 'device', 'virtual_machine', 'rack', 'location', 'site')
    # components include their label in the text
    name = obj.name if getattr(obj, 'parent_object', None) else str(obj)
    detail = _get(obj, 'serial', 'description')
    return Label(name, (str(parent or obj._meta.verbose_name), *([detail] if detail else ())), codes)


def get_places(obj):
    """IDs of the locations and sites an object is in"""
    kind = obj._meta.model_name
    if kind == 'cable':
        ends = obj.terminations.values_list('_location', '_site')
        return {location for location, _ in ends}, {site for _, site in ends}
    parts = [part for part in (obj, _get(obj, 'parent_object', 'device'), _get(obj, 'rack')) if part]
    locations = {_get(part, 'location_id', '_location_id') for part in parts}
    sites = {_get(part, 'site_id', '_site_id') for part in parts}
    if kind in ('location', 'site'):
        (locations if kind == 'location' else sites).add(obj.pk)
    return locations - {None}, sites - {None}


@lru_cache(maxsize=256)
def _get_font(size, bold, family='lato'):
    if family == 'aileron':
        return ImageFont.load_default(size=size)
    return ImageFont.truetype(FONTS / ('Lato-Bold.woff2' if bold else 'Lato-Regular.woff2'), size)


def _measure(text, size, bold, family='lato'):
    font = _get_font(size, bold, family)
    top, bottom = font.getbbox('Ägjp|')[1::2]
    return math.ceil(font.getlength(text)) + 1, bottom - top, top


def _fit(text, height, width=None, bold=False, family='lato'):
    """Largest font size for a line of this height and width"""
    reference = _measure(text, 100, bold, family)
    if not reference[1]:
        raise LabelError('a line contains no printable characters')
    factor = height / reference[1]
    if width is not None:
        factor = min(factor, width / reference[0])
    size = max(int(100 * factor) + 1, 1)
    while size > 1:
        found = _measure(text, size, bold, family)
        if found[1] <= height and (width is None or found[0] <= width):
            break
        size -= 1
    return size


def _draw_line(text, size, bold=False, family='lato'):
    width, height, top = _measure(text, size, bold, family)
    image = Image.new('L', (width, height))
    stroke = max(1, round(size / 45)) if family == 'aileron' and bold else 0
    ImageDraw.Draw(image).text((0, -top), text, fill=255, font=_get_font(size, bold, family), stroke_width=stroke)
    return image


def _join(images, gap=0, vertical=False):
    """Images below each other, or beside each other and centered"""
    images = [image for image in images if image]
    space = gap * (len(images) - 1)
    if vertical:
        joined = Image.new('L', (max(image.width for image in images), sum(image.height for image in images) + space))
    else:
        joined = Image.new('L', (sum(image.width for image in images) + space, max(image.height for image in images)))
    position = 0
    for image in images:
        joined.paste(image, (0, position) if vertical else (position, (joined.height - image.height) // 2))
        position += (image.height if vertical else image.width) + gap
    return joined


def draw_qr(codes, size, dpi):
    """QR code with the first content that fits, None if all of them need more space"""
    for code in codes:
        matrix = segno.make(code, error='l', micro=False).matrix
        scale = size // len(matrix)
        if scale / dpi * MM_PER_INCH >= MIN_MODULE:
            image = Image.new('L', (len(matrix),) * 2)
            image.putdata([255 if module else 0 for row in matrix for module in row])
            return image.resize((len(matrix) * scale,) * 2, Image.Resampling.NEAREST)
    return None


def _split(line):
    """Two lines of similar length"""
    # never cuts off a few characters such as "SN"
    spaces = [index for index, char in enumerate(line) if char == ' ' and 4 <= index <= len(line) - 5]
    if not spaces:
        return [line]
    middle = min(spaces, key=lambda index: abs(index - len(line) / 2))
    return [line[:middle], line[middle + 1:]]


def _split_all(lines):
    return [part for line in lines for part in _split(line)]


def _element_image(item, label, width, height, mm, wrap=False):
    kind, text = item['type'], item['value']
    size = item.get('size', 0)
    if kind == 'logo':
        return _logo(label, min(width, height))
    if kind == 'line':
        thickness = max(1, round((size or 0.3) * mm))
        if item.get('axis') == 'vertical':
            width = min(width, thickness)
        else:
            height = min(height, thickness)
        return Image.new('L', (width, height), 255)
    if not text.strip():
        return None
    if kind == 'qr':
        return draw_qr((text,), min(width, height), mm * MM_PER_INCH)
    family, bold = item.get('font', 'lato'), item.get('bold', False)
    limit = min(height, max(1, round(size * mm))) if size else height
    text = ' '.join(text.splitlines())
    best = _fit(text, limit, width, bold, family)
    lines = [text]
    if wrap and _measure(text, best, bold, family)[1] < LINE_HEIGHT * mm:
        # Try two to four lines at word boundaries without splitting port numbers.
        parts = lines
        for _ in range(2):
            split = _split_all(parts)
            if split == parts:
                break
            parts = split
            row = min(limit, height // len(parts))
            fit = min(_fit(part, row, width, bold, family) for part in parts)
            if fit > best:
                best, lines = fit, parts
    images = [_draw_line(line, best, bold, family) for line in lines]
    if len(images) == 1:
        return images[0]
    block = Image.new('L', (width, sum(image.height for image in images)))
    for i, image in enumerate(images):
        space = width - image.width
        offset = {'left': 0, 'right': space}.get(item.get('align'), space // 2)
        block.paste(image, (offset, i * image.height))
    block.info['line_height'] = images[0].height
    return block


def _element_layers(label, width, height, mm, wrap):
    for index, item in enumerate(label.elements):
        x, y, w, h = item['box']
        left, top = round(x * width / 1000), round(y * height / 1000)
        dx = round((x + w) * width / 1000) - left
        dy = round((y + h) * height / 1000) - top
        if min(dx, dy) < 1:
            continue
        image = _element_image(item, label, dx, dy, mm, wrap)
        if image is None or image.width > dx or image.height > dy:
            continue
        layer = Image.new('L', (dx, dy))
        if item['type'] in ('field', 'text'):
            layer.info['line_height'] = image.info.get('line_height', image.height) / mm
        space = dx - image.width
        offset = {'left': 0, 'right': space}.get(item.get('align'), space // 2)
        layer.paste(image, (offset, (dy - image.height) // 2))
        yield str(index), left, top, layer


def visual_layers(label, width, height, mm, wrap=False):
    """Render each element inside its box, in thousandths of the printable area."""
    if label.elements:
        yield from _element_layers(label, width, height, mm, wrap)
        return
    texts = dict(zip(('title', 'line1', 'line2'), (label.name, *label.lines), strict=False))
    for key, (x, y, w, h) in label.boxes.items():
        left, top = round(x * width / 1000), round(y * height / 1000)
        dx = round((x + w) * width / 1000) - left
        dy = round((y + h) * height / 1000) - top
        if key == 'logo' and not label.logo or key == 'qr' and not label.codes:
            continue
        if key in ('logo', 'qr'):
            size = min(dx, dy)
            if size < 1:
                raise LabelError(f'enlarge the {key} box')
            image = _logo(label, size) if key == 'logo' else draw_qr(label.codes, size, mm * MM_PER_INCH)
            if image is None:
                continue
        elif text := texts.get(key):
            bold = key == 'title' and label.bold
            image = _draw_line(text, _fit(text, dy, dx, bold), bold)
        else:
            continue
        if image.width > dx or image.height > dy:
            raise LabelError(f'enlarge the {key} box')
        layer = Image.new('L', (dx, dy))
        layer.paste(image, ((dx - image.width) // 2, (dy - image.height) // 2))
        yield key, left, top, layer


def _visual_block(label, width, height, mm, wrap=False):
    block = Image.new('L', (width, height))
    for _, x, y, layer in visual_layers(label, width, height, mm, wrap):
        area = block.crop((x, y, x + layer.width, y + layer.height))
        block.paste(ImageChops.lighter(area, layer), (x, y))
    return block


def visual_size(label, model, tape_width, layout, diameter):
    family = FAMILIES[model]
    mm = family.dpi / MM_PER_INCH
    height = family.tapes[tape_width][1]
    if layout == WRAP:
        return height, min(round(label.length * mm), round(math.pi * diameter * mm) - family.margin)
    return int(label.length * mm), height


def _draw_block(label, height, mm):
    """QR code, name and details in the height of the tape, as short as possible"""
    if label.boxes or label.elements:
        return _visual_block(label, int(label.length * mm), height, mm)
    scale = max(1, height / mm / FULL_HEIGHT)
    logo = _logo(label, min(height, round(QR_SIZE * mm)))
    lines = [line for line in label.lines if line]
    if height < 4 * mm:
        # there is only space for the name
        lines = []
    if height < 6 * mm:
        # one line, the details in half the height beside it
        size = _fit(label.name, min(height, int(label.title_height * mm)), MAX_NAME_LENGTH * mm, bold=label.bold)
        name = _draw_line(label.name, size, bold=label.bold)
        details = [_draw_line(line, _fit(line, min(height // 2, int(label.line_height * mm)))) for line in lines]
        return _join([logo, name, _join(details, vertical=True) if details else None], round(GAP * mm))
    name_share = 1.3  # the name is at least this much higher than a line
    line_height = int(min(label.line_height * scale * mm, height / (len(lines) + name_share)))

    def draw(lines):
        name_height = int(min(label.title_height * scale * mm, height - len(lines) * line_height))
        size = max(_fit(label.name, name_height, MAX_NAME_LENGTH * scale * mm, bold=label.bold),
                   _fit(label.name, min(line_height, int(label.title_height * scale * mm)), bold=label.bold))
        return _join([_draw_line(label.name, size, bold=label.bold),
                      *(_draw_line(line, _fit(line, line_height)) for line in lines)], vertical=True)

    choices = [lines]
    if height >= (len(_split_all(lines)) + name_share) * line_height:
        choices.append(_split_all(lines))
    text = min(map(draw, choices), key=lambda image: image.width)
    code = draw_qr(label.codes, int(min(height, QR_SIZE * scale * mm)), mm * MM_PER_INCH)
    return _join([logo, code, text], round(GAP * mm))


def _draw_wrapped_block(label, width, height, mm):
    """Lines along the cable, None if they do not fit into this height around it"""
    if label.boxes or label.elements:
        return _visual_block(label, width, min(height, round(label.length * mm)), mm, wrap=True)
    minimum, gap = MIN_LINE_HEIGHT * mm, round(GAP * mm)
    logo = _logo(label, max(1, int(min(width / 4, height / 2, 6 * mm))))
    if logo:
        width -= logo.width + gap
    for code in (draw_qr(label.codes, int(min(QR_SIZE * mm, 0.6 * height, width / 2)), mm * MM_PER_INCH), None):
        name_width = width - (code.width + gap if code else 0)
        rest = height - (code.height + gap // 2 if code else 0)
        # with a code the name is beside it, otherwise above the lines
        rows = len(label.lines) + (0 if code and label.lines else 1.3)
        line_height = int(min(label.line_height * mm, rest / rows))
        name_height = code.height if code else rest - len(label.lines) * line_height
        if line_height < minimum:
            continue
        name = _fit(label.name, int(min(label.title_height * mm, name_height)), name_width, bold=label.bold)
        if not label.lines:
            if _measure('x', name, label.bold)[1] < minimum:
                continue
            head = _join([code, _draw_line(label.name, name, bold=label.bold)], gap)
            return _join([logo, head], gap)
        choices = [label.lines]
        if rest >= len(_split_all(label.lines)) * line_height:
            choices.append(_split_all(label.lines))
        size, lines = max(((min(_fit(line, line_height, width) for line in lines), lines) for lines in choices),
                          key=lambda choice: choice[0])
        if min(_measure('x', size, False)[1], _measure('x', name, label.bold)[1]) < minimum:
            continue
        head = _join([code, _draw_line(label.name, name, bold=label.bold)], gap)
        text = _join([_draw_line(line, size) for line in lines], vertical=True)
        block = _join([head, text], gap // 2 if code else 0, vertical=True)
        return _join([logo, block], gap)
    return None


def _draw_flag(label, height, diameter, mm):
    """The same text at both ends of the tape, which are stuck together behind the cable"""
    side = _draw_block(label, height, mm)
    return _join([side, side], round(math.pi * diameter * mm)), side.width


def _draw_wrap(label, height, diameter, family, mm):
    """Fits around the cable. The end of the tape covers its beginning, which therefore stays empty."""
    around, overlap = round(math.pi * diameter * mm), round(OVERLAP * mm)
    # the printer adds its margin at both ends
    start, end = overlap - family.margin, around + overlap - 2 * family.margin
    block = _draw_wrapped_block(label, height, end - start, mm) if end > start else None
    if not block:
        raise LabelError('the cable is too thin to wrap this text around it, print a flag instead')
    image = Image.new('L', (end, height))
    # on a thick cable the text is readable from all sides
    count = max((end - start) // (block.height + round(2 * GAP * mm)), 1)
    step = (end - start) / count
    for number in range(count):
        position = start + int(number * step + (step - block.height) / 2)
        image.paste(block.transpose(Image.Transpose.ROTATE_90), (position, (height - block.width) // 2))
    return image


def draw_label(label, model, tape_width, layout=None, diameter=None):
    """Black is 1. Layout and diameter in mm are for cables."""
    family = FAMILIES[model]
    height, mm = family.tapes[tape_width][1], family.dpi / MM_PER_INCH
    if layout == WRAP:
        if tape_width < MIN_WRAP_WIDTH:
            raise LabelError(f'only a tape of at least {MIN_WRAP_WIDTH} mm can be wrapped around a cable')
        drawn, length = _draw_wrap(label, height, diameter, family, mm), 0
    elif layout == FLAG:
        drawn, length = _draw_flag(label, height, diameter, mm)
    else:
        drawn = _draw_block(label, height, mm)
        length = drawn.width
    if label.elements and drawn.getbbox() is None:
        raise LabelError('No printable content. Check empty values and element sizes.')
    if length > MAX_LENGTH * mm or drawn.width + 2 * family.margin > family.max_length:
        raise LabelError('the text is too long')
    image = Image.new('L', (max(drawn.width, family.min_length), height))
    image.paste(drawn, (0, (height - drawn.height) // 2))
    return image.point(lambda value: 255 if value >= THRESHOLD else 0, mode='1')


def draw_tape(label, model, tape_width):
    """Preview: the label in black on the whole piece of tape"""
    family = FAMILIES[model]
    height = round((3.5 if tape_width == 3 else tape_width) / MM_PER_INCH * family.dpi)
    tape = Image.new('1', (label.width + 2 * family.margin, height), 1)
    tape.paste(0, (family.margin, (height - label.height) // 2), label)
    return tape


def get_length(tape, model):
    """Length in mm"""
    return round(tape.width / FAMILIES[model].dpi * MM_PER_INCH)


def encode_job(label, model, tape_width, copies):
    family = FAMILIES[model]
    offset, _ = family.tapes[tape_width]
    # one row per raster line: the label moves through the printer lengthwise, its upper edge is the first byte
    lines = Image.new('1', (family.pins, label.width))
    lines.paste(label.transpose(Image.Transpose.TRANSPOSE), (offset, 0))
    size, data = family.pins // 8, lines.tobytes()
    raster = b''
    for start in range(0, len(data), size):
        line = data[start:start + size]
        # compression is required, but a line may be sent as one uncompressed run
        raster += b'G' + (size + 1).to_bytes(2, 'little') + bytes((size - 1,)) + line if any(line) else b'Z'

    job = bytes(family.invalidate) + b'\x1b@'
    for page in range(copies):
        last = page == copies - 1
        number = family.last_page if last and family.last_page == 2 else min(page, 1)
        media_width = 4 if tape_width == 3 else tape_width
        job += b'\x1bia\x01'  # raster mode
        # the printer refuses the job if another tape is inserted
        job += b'\x1biz\x84\x00' + bytes((media_width, 0)) + label.width.to_bytes(4, 'little') + bytes((number, 0))
        job += b'\x1biM\x40\x1biA\x01\x1biK\x0c'  # cut every label, half cut, feed after the last one
        job += b'\x1bid' + family.margin.to_bytes(2, 'little')
        job += b'M\x02' + raster + (b'\x1a' if last else b'\x0c')
    return job


def find_problem(status, tape_width):
    """Why the printer cannot print on this tape, None if it can or does not tell"""
    if status is None:
        return None
    if status.errors:
        return ', '.join(status.errors)
    if status.tape_width != tape_width:
        return f'{TAPES.get(status.tape_width, "unknown")} tape is in the printer, but {TAPES[tape_width]} is chosen'
    return None


def print_label(printer, label, tape_width, copies, layout=None, diameter=None):
    if not printer.destination_allowed():
        raise LabelError('printer destination is not allowed')
    label = draw_label(label, printer.model, tape_width, layout, diameter)
    if problem := find_problem(read_status(printer.host), tape_width):
        raise LabelError(problem)
    job = encode_job(label, printer.model, tape_width, copies)
    try:
        with socket.create_connection((printer.host, printer.port), timeout=TIMEOUT) as connection:
            connection.sendall(job)
    except OSError as error:
        raise LabelError(f'{printer} cannot be reached: {error}') from error
