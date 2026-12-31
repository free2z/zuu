"""
Remove the metadata of a HEIC or AVIF file without decoding it.

Both are ISO base media files: a `meta` box lists the items of the file (the
picture's tiles, its alpha plane, its EXIF, its XMP) and where the bytes of
each one are in `mdat`; an image sequence describes its frames in `moov` the
same way. Those addresses are absolute, so nothing is moved here. Whatever is
not needed to show the picture is overwritten with zeros where it stands, and
its box or item is renamed to `free`, which readers skip.

As in `image_metadata`, the lists below say what is kept. Orientation is one
of the kept properties (`irot`, `imir`); the EXIF tag has no effect on how
these formats are displayed.

Pillow reads AVIF and has no HEIC decoder, so neither format is decoded. A
file that is not laid out as expected raises instead of being copied.
"""
import sys
from array import array
from bisect import bisect_right

from .icc_profile import colour_only

# `meta` and `moov` are read whole. An album of tiles needs a few kilobytes
# and ten thousand frames a few hundred.
_MAX_HEADER_BYTES = 2 * 1024 * 1024
_MAX_TOP_LEVEL_BOXES = 1000
_BLOCK = 1024 * 1024

# Not `jpeg` or `j2k1`: such an item is a complete file of that format, with
# room for metadata of its own.
_IMAGE_ITEMS = frozenset({
    b'hvc1', b'hev1', b'lhv1', b'hvt1', b'av01', b'avc1', b'vvc1', b'evc1',
    b'unci', b'tili', b'grid', b'iovl', b'iden', b'tmap', b'mski',
})

_META_BOXES = frozenset({b'pitm', b'iloc', b'iref', b'grpl', b'dinf'})
_PROPERTIES = frozenset({
    b'hvcC', b'lhvC', b'av1C', b'avcC', b'vvcC', b'evcC', b'uncC', b'cmpd',
    b'tilC', b'mskC', b'ispe', b'pixi', b'irot', b'imir', b'iscl', b'clap',
    b'pasp', b'auxC', b'rloc', b'lsel', b'a1op', b'a1lx', b'oinf', b'tols',
    b'clli', b'mdcv', b'cclv', b'amve', b'ndwt', b'reve',
})

_MOVIE_CONTAINERS = frozenset({b'mdia', b'minf', b'stbl', b'edts'})
_MOVIE_BOXES = frozenset({
    b'vmhd', b'nmhd', b'dinf', b'elst', b'tref', b'stts', b'ctts', b'cslg',
    b'stss', b'stsh', b'sdtp', b'stsc', b'stsz', b'stco', b'co64', b'sgpd',
    b'sbgp', b'subs', b'saiz', b'saio', b'trgr', b'elng',
})
_TIMED_HEADERS = frozenset({b'mvhd', b'tkhd', b'mdhd'})
_PICTURE_TRACKS = frozenset({b'pict', b'auxv', b'vide'})
_SAMPLE_ENTRY_BOXES = _PROPERTIES | {b'ccst', b'auxi', b'btrt', b'fiel'}


def copy_heif(source, output):
    """
    Write `source` to `output` with its metadata blanked, and return where the
    picture's data is, as `picture_ranges` does.
    """
    boxes, headers, kept = _read_layout(source)
    # Nothing refers to what comes after the last box that is kept.
    while boxes[-1][0] not in (b'ftyp', b'meta', b'moov', b'mdat'):
        boxes.pop()
    for kind, start, body, end in boxes:
        if kind in headers:
            header = headers[kind]
            if kind == b'meta':
                _blank_unused_item_data(header, start, kept)
            output.write(header)
            continue
        source.seek(start)
        prefix = bytearray(source.read(body - start))
        if kind not in (b'ftyp', b'mdat'):
            prefix[4:8] = b'free'
        output.write(prefix)
        if kind == b'ftyp':
            copy_bytes(source, output, end - body)
        elif kind == b'mdat':
            _copy_kept(source, output, body, end, kept)
        else:
            _write_zeros(output, end - body)
    return kept


def picture_ranges(source):
    """
    `[[start, end], ...]` for the encoded pictures in the file, in order and
    without overlaps. Raises if the file is not laid out as expected.
    """
    return _read_layout(source)[2]


def _read_layout(source):
    """The file's boxes, its `meta` and `moov` cleaned, `picture_ranges`."""
    boxes = _top_level_boxes(source)
    headers = {}
    kept, dropped = [], []
    data = [(body, end) for kind, _, body, end in boxes if kind == b'mdat']
    has_picture = False
    for kind, start, _, end in boxes:
        if kind == b'moof':
            raise ValueError('unsupported fragments')
        if kind not in (b'meta', b'moov'):
            continue
        if kind in headers or end - start > _MAX_HEADER_BYTES:
            raise ValueError(f'unusable {kind.decode()} box')
        source.seek(start)
        header = headers[kind] = bytearray(source.read(end - start))
        if kind == b'meta':
            has_picture |= _clean_meta(header, start, kept, dropped)
            data.extend(_item_data_boxes(header, start))
        else:
            has_picture |= _clean_movie(header, kept)
    if not has_picture:
        raise ValueError('no picture')
    kept = _merged(kept)
    _check_places(kept, dropped, sorted(data))
    return boxes, headers, kept


def _check_places(kept, dropped, data):
    """
    Refuse a file whose picture would not come through: one that shares bytes
    with what is blanked, or is not all inside of a `data` box.
    """
    for start, end in kept:
        before = bisect_right(data, (start, float('inf'))) - 1
        if before < 0 or data[before][1] < end:
            raise ValueError('picture data outside of a data box')
    starts = [start for start, _ in kept]
    for start, end in dropped:
        before = bisect_right(starts, end - 1) - 1
        if start < end and before >= 0 and kept[before][1] > start:
            raise ValueError('metadata shares its bytes with the picture')


# ---------------------------------------------------------------------------
# Boxes
# ---------------------------------------------------------------------------

def _uint(data, start, length) -> int:
    if start + length > len(data):
        raise ValueError('box ends early')
    return int.from_bytes(data[start:start + length], 'big')


def _box_header(header, available):
    """`(kind, header length, box length)` from a box's first 16 bytes."""
    length, header_length = _uint(header, 0, 4), 8
    if length == 1:
        length, header_length = _uint(header, 8, 8), 16
    elif length == 0:
        length = available
    if length < header_length:
        raise ValueError('malformed box')
    return bytes(header[4:8]), header_length, length


def _top_level_boxes(source):
    """`[(kind, start, body, end), ...]`, none of it past the file's end."""
    source.seek(0, 2)
    size = source.tell()
    boxes, position = [], 0
    while position + 8 <= size:
        source.seek(position)
        try:
            kind, header_length, length = _box_header(
                source.read(16), size - position)
        except ValueError:
            break  # not a box, so nothing a reader can use from here on
        boxes.append(
            (kind, position, position + header_length, position + length))
        position += length
        if position > size:
            raise ValueError('box goes past the end of the file')
        if len(boxes) > _MAX_TOP_LEVEL_BOXES:
            raise ValueError('too many boxes')
    return boxes


def _boxes(data, start, end):
    """Yield `(kind, start, body, end)` for the boxes in `data[start:end]`."""
    while start < end:
        if end - start < 8:
            raise ValueError('malformed box')
        # Only a file's last box may be of unknown length.
        kind, header_length, length = _box_header(data[start:start + 16], 0)
        if length > end - start:
            raise ValueError('malformed box')
        yield kind, start, start + header_length, start + length
        start += length


def _zero(data, start, end):
    data[start:end] = bytes(max(end - start, 0))


def _blank_box(data, start, body, end):
    data[start + 4:start + 8] = b'free'
    _zero(data, body, end)


def _blank_handler_name(data, body, end) -> bytes:
    """Blank the free text of an `hdlr` box and return its handler type."""
    if end - body < 24:
        raise ValueError('hdlr box ends early')
    _zero(data, body + 24, end)
    return bytes(data[body + 8:body + 12])


# ---------------------------------------------------------------------------
# meta: still images
# ---------------------------------------------------------------------------

def _clean_meta(meta, offset, kept, dropped) -> bool:
    """
    Blank the metadata in a `meta` box found at `offset` in the file. Add the
    file ranges of image items to `kept` and of other items to `dropped`.
    Returns whether there is a picture to show.
    """
    primary, item_types, locations, item_data = None, {}, {}, None
    sources = []
    _, _, body, end = next(_boxes(meta, 0, len(meta)))
    for kind, start, body, end in _boxes(meta, body + 4, end):
        if kind == b'hdlr':
            if _blank_handler_name(meta, body, end) != b'pict':
                raise ValueError('not an image file')
        elif kind == b'iinf':
            item_types = _clean_item_infos(meta, body, end)
        elif kind == b'iprp':
            _clean_properties(meta, body, end)
        elif kind == b'idat':
            item_data = body
        elif kind in _META_BOXES:
            if kind == b'pitm':
                primary = _uint(meta, body + 4, 4 if meta[body] else 2)
            elif kind == b'iloc':
                locations = _item_locations(meta[body:end])
            elif kind == b'iref':
                sources = _derived_item_sources(meta, body, end)
        else:
            _blank_box(meta, start, body, end)

    for item, (method, external, extents) in locations.items():
        is_image = item_types.get(item) in _IMAGE_ITEMS
        if method == 1 and item_data is not None:
            base = offset + item_data
        elif method == 0 and not external:
            base = 0
        elif is_image:
            raise ValueError('unsupported item location')
        else:
            continue
        for start, length in extents:
            if is_image and not length:
                raise ValueError('image item of unknown length')
            (kept if is_image else dropped).append(
                (base + start, base + start + length))
    needed = [] if primary is None else [primary]
    for item, items in sources:
        if item_types.get(item) in _IMAGE_ITEMS:
            needed.extend(items)
    if any(item_types.get(item) not in _IMAGE_ITEMS for item in needed):
        raise ValueError('unsupported item type')
    return primary is not None


def _clean_item_infos(meta, body, end) -> dict:
    """Blank item names and the type of every item that is not an image."""
    types = {}
    first = body + (8 if meta[body] else 6)
    for kind, _, body, end in _boxes(meta, first, end):
        if kind != b'infe' or end - body < 12 or meta[body] not in (2, 3):
            raise ValueError('unsupported item information')
        wide = 2 if meta[body] == 3 else 0
        item = _uint(meta, body + 4, 2 + wide)
        position = body + 8 + wide
        item_type = bytes(meta[position:position + 4])
        if item_type not in _IMAGE_ITEMS:
            meta[position:position + 4] = b'free'
        _zero(meta, position + 4, end)
        types[item] = item_type
    return types


def _derived_item_sources(meta, body, end):
    """Yield `(item, the items it is made from)`, a grid and its tiles."""
    width = 4 if meta[body] else 2
    for kind, _, body, end in _boxes(meta, body + 4, end):
        count = _uint(meta, body + width, 2)
        if body + 2 + width * (count + 1) > end:
            raise ValueError('box ends early')
        if kind == b'dimg':
            yield _uint(meta, body, width), [
                _uint(meta, body + 2 + width * index, width)
                for index in range(1, count + 1)]


def _item_locations(iloc) -> dict:
    """`{item: (construction method, is external, [(start, length)])}`"""
    version = iloc[0]
    if version > 2:
        raise ValueError('unsupported iloc version')
    sizes = _uint(iloc, 4, 2)
    offset_size, length_size, base_size, index_size = (
        sizes >> 12, sizes >> 8 & 15, sizes >> 4 & 15, sizes & 15)
    if version == 0:
        index_size = 0
    if length_size not in (4, 8) or not {
            offset_size, base_size, index_size} <= {0, 4, 8}:
        raise ValueError('unsupported iloc field sizes')

    position = 6

    def take(length):
        nonlocal position
        value = _uint(iloc, position, length)
        position += length
        return value

    locations = {}
    for _ in range(take(4 if version == 2 else 2)):
        item = take(4 if version == 2 else 2)
        method = take(2) & 15 if version else 0
        external = take(2) != 0
        base = take(base_size)
        extents = []
        for _ in range(take(2)):
            take(index_size)
            start = base + take(offset_size)
            extents.append((start, take(length_size)))
        locations[item] = (method, external, extents)
    return locations


def _clean_properties(meta, body, end):
    for kind, start, body, end in _boxes(meta, body, end):
        if kind == b'ipco':
            _clean_property_list(meta, body, end, _PROPERTIES)
        elif kind != b'ipma':
            _blank_box(meta, start, body, end)


def _clean_property_list(data, body, end, allowed):
    for kind, start, body, end in _boxes(data, body, end):
        if kind == b'colr':
            if data[body:body + 4] in (b'nclx', b'nclc'):
                continue
            # 'prof' or 'rICC'
            profile = colour_only(bytes(data[body + 4:end]))
            if profile is not None:
                data[body + 4:end] = profile
                continue
        elif kind in allowed:
            continue
        _blank_box(data, start, body, end)


# ---------------------------------------------------------------------------
# moov: image sequences
# ---------------------------------------------------------------------------

def _clean_movie(moov, kept) -> bool:
    """`_clean_meta` for a `moov` box; the ranges are those of the frames."""
    has_picture = False
    _, _, body, end = next(_boxes(moov, 0, len(moov)))
    for kind, start, body, end in _boxes(moov, body, end):
        if kind == b'mvhd':
            _blank_times(moov, body)
        elif kind == b'trak' and _handler(moov, body, end) in _PICTURE_TRACKS:
            tables = _clean_track(moov, body, end, {})
            kept.extend(_frame_ranges(moov, tables))
            has_picture = True
        else:
            _blank_box(moov, start, body, end)
    return has_picture


def _handler(moov, body, end) -> bytes | None:
    for kind, _, body, end in _boxes(moov, body, end):
        if kind == b'mdia':
            for kind, _, body, end in _boxes(moov, body, end):
                if kind == b'hdlr':
                    return _blank_handler_name(moov, body, end)
            break
    return None


def _clean_track(moov, body, end, tables) -> dict:
    """Blank a track's metadata; returns where its sample tables are."""
    for kind, start, body, end in _boxes(moov, body, end):
        if kind in _MOVIE_CONTAINERS:
            _clean_track(moov, body, end, tables)
        elif kind in _TIMED_HEADERS:
            _blank_times(moov, body)
        elif kind == b'stsd':
            _clean_sample_entries(moov, body + 8, end)
        elif kind in _MOVIE_BOXES:
            tables[kind] = (body, end)
        elif kind != b'hdlr':
            _blank_box(moov, start, body, end)
    return tables


def _blank_times(moov, body):
    """Creation and modification times, 8 bytes each from version 1 on."""
    _uint(moov, body, 20)
    _zero(moov, body + 4, body + (20 if moov[body] else 12))


def _clean_sample_entries(moov, start, end):
    for _, _, body, end in _boxes(moov, start, end):
        if end - body < 78:
            raise ValueError('sample entry ends early')
        _zero(moov, body + 42, body + 74)  # compressor name
        _clean_property_list(moov, body + 78, end, _SAMPLE_ENTRY_BOXES)


def _frame_ranges(moov, tables):
    """Yield the file range of each chunk of frames in a track."""
    if b'stsz' not in tables or b'stsc' not in tables:
        raise ValueError('unsupported sample table')
    position, end = tables[b'stsz']
    frame_size, count = _uint(moov, position + 4, 4), _uint(
        moov, position + 8, 4)
    sizes = None if frame_size else _uint32s(moov, position + 12, end, count)

    position, end = tables[b'stsc']
    runs = _uint32s(
        moov, position + 8, end, 3 * _uint(moov, position + 4, 4))

    width = 8 if b'co64' in tables else 4
    position, end = tables.get(b'co64') or tables.get(b'stco') or (0, 0)
    chunks = _uint(moov, position + 4, 4) if end else 0
    if position + 8 + chunks * width > end > 0:
        raise ValueError('box ends early')

    frame, run = 0, 0
    for chunk in range(chunks):
        while run + 3 < len(runs) and runs[run + 3] <= chunk + 1:
            run += 3
        frames = min(runs[run + 1] if runs else 0, count - frame)
        length = (frames * frame_size if frame_size
                  else sum(sizes[frame:frame + frames]))
        frame += frames
        start = _uint(moov, position + 8 + chunk * width, width)
        yield start, start + length


def _uint32s(data, start, end, count):
    if start + 4 * count > end:
        raise ValueError('box ends early')
    values = array('I')
    values.frombytes(data[start:start + 4 * count])
    if sys.byteorder == 'little':
        values.byteswap()
    return values


# ---------------------------------------------------------------------------
# Item data
# ---------------------------------------------------------------------------

def _merged(ranges):
    merged = []
    for start, end in sorted(ranges):
        if merged and start <= merged[-1][1]:
            merged[-1][1] = max(merged[-1][1], end)
        elif start < end:
            merged.append([start, end])
    return merged


def _gaps_and_kept(start, end, kept):
    """Split `start..end` into `(is kept, length)` runs, in order."""
    index = max(bisect_right(kept, [start, float('inf')]) - 1, 0)
    while start < end and index < len(kept) and kept[index][0] < end:
        low, high = max(kept[index][0], start), min(kept[index][1], end)
        if low < high:
            yield False, low - start
            yield True, high - low
            start = high
        index += 1
    yield False, end - start


def _item_data_boxes(meta, offset):
    """Yield where the content of each `idat` box is in the file."""
    _, _, body, end = next(_boxes(meta, 0, len(meta)))
    for kind, _, body, end in _boxes(meta, body + 4, end):
        if kind == b'idat':
            yield offset + body, offset + end


def _blank_unused_item_data(meta, offset, kept):
    """Blank what no image item uses of the `idat` box inside `meta`."""
    for start, end in _item_data_boxes(meta, offset):
        position = start - offset
        for is_kept, length in _gaps_and_kept(start, end, kept):
            if not is_kept:
                _zero(meta, position, position + length)
            position += length


def _copy_kept(source, output, start, end, kept):
    source.seek(start)
    for is_kept, length in _gaps_and_kept(start, end, kept):
        if is_kept:
            copy_bytes(source, output, length)
        else:
            _write_zeros(output, length)
            source.seek(length, 1)


def copy_bytes(source, output, length):
    """Copy `length` bytes. Raises if `source` does not have that many."""
    while length > 0:
        block = source.read(min(length, _BLOCK))
        if not block:
            raise ValueError('file ends early')
        output.write(block)
        length -= len(block)


def _write_zeros(output, length):
    zeros = bytes(min(max(length, 0), _BLOCK))
    while length > 0:
        output.write(zeros[:length])
        length -= len(zeros)
