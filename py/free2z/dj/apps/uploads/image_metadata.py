"""
Remove embedded metadata from an uploaded image.

A photograph's EXIF block carries where and with what it was taken, and the
same facts can be in its XMP, its IPTC record, a comment, the text fields of
its colour profile or a second picture behind the first. The only part of all
that a reader needs is which way up the picture is. `remove_metadata` keeps
that and everything that affects rendering: colour, transparency, palette,
animation.

Every format is copied part by part from a list of the parts that decide what
the picture looks like, so a metadata block nobody has thought of is dropped
too, and a file that cannot be decoded still loses its metadata. HEIC and AVIF
are in `heif_metadata`, colour profiles in `icc_profile`.

Three rules hold for all of them. A part that says it is longer than what it
is in, or than the file, is refused and not copied as far as it goes. The
result is written through one bounded file, `_OutputFile`. And it has to open
as the same picture, in the same number of frames, before it is returned.

Memory: a copy is streamed and holds no pixels. The exception is a JPEG or a
PNG that has to be turned upright. Its pixels only ever exist as Pillow's own
bitmap, 4 bytes per pixel, and as a second one while the rotation is applied.
They are never turned into Python objects. Together with the
`UPLOAD_MAX_IMAGE_PIXELS` bound that makes the cost of an upload a known
number.
"""
import io
import logging
import os
import re
import tempfile
import zlib

from django.conf import settings
from PIL import ExifTags, Image, ImageOps
from PIL.PngImagePlugin import putchunk

from .heif_metadata import copy_bytes, copy_heif, picture_ranges
from .icc_profile import colour_only
from .validation import SNIFF_BYTES, open_bounded_image, sniff_media_type

logger = logging.getLogger(__name__)

_ORIENTATION = ExifTags.Base.Orientation
_TURNS = {
    2: Image.Transpose.FLIP_LEFT_RIGHT,
    3: Image.Transpose.ROTATE_180,
    4: Image.Transpose.FLIP_TOP_BOTTOM,
    5: Image.Transpose.TRANSPOSE,
    6: Image.Transpose.ROTATE_270,
    7: Image.Transpose.TRANSVERSE,
    8: Image.Transpose.ROTATE_90,
}

SIDEWAYS_TURNS = frozenset(_TURNS[orientation] for orientation in range(5, 9))

# How much longer than the original a cleaned file may be. Leaving parts out
# makes it shorter; what can add a little is the block that holds only the
# orientation, and a colour profile that is compressed again.
OUTPUT_ALLOWANCE_BYTES = 4 * 1024

# How many parts of each kind a file may have before we stop reading it. Real
# files stay far below; the limits bound the time spent on one.
_MAX_JPEG_SEGMENTS = 10_000
_MAX_JPEG_SCANS = 100  # a progressive file has about ten
_MAX_GIF_BLOCKS = 100_000
_MAX_GIF_DATA_BLOCKS = 2_000_000  # a full one is 255 bytes
_MAX_CHUNKS = 1_000_000

_MAX_PROFILE_BYTES = 16 * 1024 * 1024
_MAX_EXIF_BYTES = 1024 * 1024

# Frame headers, tables, restart interval and scans.
_JPEG_RENDERING_MARKERS = frozenset(
    {*range(0xC0, 0xD0), 0xDA, 0xDB, 0xDC, 0xDD, 0xDE, 0xDF} - {0xC8})
_JPEG_BARE_MARKERS = frozenset({0x01, *range(0xD0, 0xD9)})
_JPEG_MARKER = re.compile(rb'\xff([^\x00\xff])')
_JPEG_MARKER_IN_SCAN = re.compile(rb'\xff([^\x00\xff\xd0-\xd7])')
_JPEG_PROFILE = b'ICC_PROFILE\0'

_PNG_RENDERING_CHUNKS = frozenset({
    b'IHDR', b'PLTE', b'IDAT', b'IEND', b'tRNS', b'bKGD', b'sBIT', b'hIST',
    b'pHYs',
    b'cHRM', b'gAMA', b'sRGB', b'cICP', b'mDCV', b'cLLI',
    b'acTL', b'fcTL', b'fdAT',
})

# Besides these, `VP8X` (the flags), `ANMF` (a frame, with chunks of its own)
# and `ICCP` are rewritten.
_WEBP_RENDERING_CHUNKS = frozenset({b'VP8 ', b'VP8L', b'ALPH', b'ANIM'})
_WEBP_XMP_FLAG = 0x04
_WEBP_EXIF_FLAG = 0x08
_WEBP_PROFILE_FLAG = 0x20

_GIF_LOOP_EXTENSIONS = frozenset({b'NETSCAPE2.0', b'ANIMEXTS1.0'})


class OutputTooLargeError(ValueError):
    """The cleaned file is longer than the original allows."""


class _OutputFile(tempfile.SpooledTemporaryFile):
    """
    Where every cleaned file is written: in memory while small, like the
    upload itself, and never longer than `limit`. A write that would go past
    it raises before anything is stored.
    """

    def __init__(self, limit: int):
        super().__init__(
            max_size=settings.FILE_UPLOAD_MAX_MEMORY_SIZE,
            dir=settings.FILE_UPLOAD_TEMP_DIR)
        self.limit = limit

    def write(self, data):
        if self.tell() + len(data) > self.limit:
            raise OutputTooLargeError(
                f'the cleaned file is longer than {self.limit} bytes')
        return super().write(data)

    def writelines(self, lines):
        for line in lines:
            self.write(line)

    def fileno(self):
        # Pillow writes to a descriptor directly when there is one.
        raise io.UnsupportedOperation('fileno')


def remove_metadata(fileobj):
    """
    `fileobj`'s image without its metadata, as a file object, or None when it
    carries none and can be stored as it is. Raises when the file is not laid
    out as its format says, or when the result would not be the same picture.

    A JPEG with EXIF is rotated upright and re-encoded at Pillow's default
    quality, as uploads always have been. So is a still PNG that is not
    already upright.

    Everything else is copied with no change to its pixels, and so is a JPEG
    or PNG that Pillow cannot decode or would make longer than it was. If such
    an image is not upright, an EXIF block holding only the orientation keeps
    it displayed the way it was. That covers animations, where a rotation
    would mean decoding every frame, and WebP, where re-encoding would lose
    quality and is much slower than for the other formats.
    """
    limit = _length(fileobj) + OUTPUT_ALLOWANCE_BYTES
    kind = _sniff(fileobj)
    if kind in ('image/heic', 'image/avif'):
        output = _OutputFile(limit)
        kept = copy_heif(fileobj, output)
        same_picture = picture_ranges(output) == kept
    else:
        output, expected = _remove_with_pillow(fileobj, limit)
        output.seek(0)
        with open_bounded_image(output) as image:
            same_picture = _description(image) == expected
    if not same_picture or _sniff(output) != kind:
        raise ValueError('the cleaned file is not the same picture')
    if _same_bytes(fileobj, output):
        return None
    output.seek(0)
    return output


def _remove_with_pillow(fileobj, limit: int):
    """The cleaned file, and the `_description` it has to have."""
    fileobj.seek(0)
    with open_bounded_image(fileobj) as image:
        file_format = _file_format(image)
        orientation = _read_orientation(image, fileobj)
        output = _OutputFile(limit)
        _COPIERS[file_format](fileobj, output, orientation or 1)
        # After the copy, which has bounded how much there is to go through.
        expected = _description(image)
        if (file_format == 'JPEG' and orientation is not None) or (
                file_format == 'PNG' and orientation not in (None, 1)
                and not image.is_animated):
            if _same_bytes(fileobj, output):
                return output, expected  # copied here before
            upright = _OutputFile(limit)
            try:
                _reencode(image, orientation, file_format, upright)
                return upright, (file_format, image.size, 1)
            except Exception as exc:
                # Cut short, damaged, or shorter as it is: whatever can be
                # shown of it is kept.
                logger.info(
                    'could not re-encode a %s upload, copying it: %s',
                    file_format, exc)
        return output, expected


def _file_format(image) -> str:
    # MPO is a JPEG with extra frames (depth and gain maps); only the photo
    # itself is kept.
    return 'JPEG' if image.format == 'MPO' else image.format


def _description(image):
    """Format, size and number of frames, from the headers alone."""
    file_format = _file_format(image)
    frames = 1 if file_format == 'JPEG' else getattr(image, 'n_frames', 1)
    return file_format, image.size, frames


def _length(fileobj) -> int:
    fileobj.seek(0, os.SEEK_END)
    return fileobj.tell()


def _sniff(fileobj) -> str | None:
    fileobj.seek(0)
    return sniff_media_type(fileobj.read(SNIFF_BYTES))


def _same_bytes(left, right) -> bool:
    if _length(left) != _length(right):
        return False
    left.seek(0)
    right.seek(0)
    while block := left.read(1024 * 1024):
        if block != right.read(len(block)):
            return False
    return True


# ---------------------------------------------------------------------------
# Orientation
# ---------------------------------------------------------------------------

def _read_orientation(image, fileobj) -> int | None:
    """The EXIF orientation (1 is upright), or None if there is no EXIF."""
    if image.format == 'PNG' and 'exif' not in image.info:
        # A PNG's eXIf chunk may follow the pixel data, where Pillow would
        # only find it by decoding the picture.
        if exif := _find_png_exif(fileobj):
            image.info['exif'] = b'Exif\0\0' + exif
    if not image.info.keys() & {'exif', 'Raw profile type exif'}:
        return None
    try:
        if 'exif' in image.info:
            value = _exif_orientation(image.info['exif'])
        else:
            # Hex in a text chunk. Without XMP, see `_exif_orientation`.
            for key in ('xmp', 'XML:com.adobe.xmp'):
                image.info.pop(key, None)
            value = image.getexif().get(_ORIENTATION)
    except Exception:
        # Unreadable EXIF is still EXIF: drop it, and rotate nothing.
        return 1
    return int(value) if value in range(2, 9) else 1


def _exif_orientation(data: bytes):
    """
    The orientation in an EXIF block. `Image.getexif` falls back to one found
    in XMP; viewers do not, and an image is to keep displaying the way it did.
    """
    exif = Image.Exif()
    exif.load(data)
    return exif.get(_ORIENTATION)


def _orientation_only_exif(orientation: int) -> bytes:
    """A TIFF-headed EXIF block, as PNG and WebP store it."""
    exif = Image.Exif()
    exif[_ORIENTATION] = orientation
    return exif.tobytes().removeprefix(b'Exif\0\0')


def upright_turn(image):
    """
    The `Image.Transpose` that makes `image` stand the way viewers show it, or
    None when it already does. Reads the header only.
    """
    try:
        return _TURNS.get(_exif_orientation(image.info['exif']))
    except Exception:
        return None


def _reencode(image, orientation: int, file_format: str, output):
    if orientation != 1:
        # Reduce the EXIF to its orientation first: `exif_transpose` writes
        # the other tags back out, which fails on some cameras' values.
        image.getexif().load(_orientation_only_exif(orientation))
        ImageOps.exif_transpose(image, in_place=True)
    # Dropping the colour profile would shift the colours of a wide-gamut
    # photo. Everything else Pillow might copy across from `info` is metadata.
    profile = image.info.get('icc_profile')
    image.info = {
        key: value for key, value in image.info.items()
        if key == 'transparency'
    }
    image.save(
        output,
        format=file_format,
        icc_profile=colour_only(profile) if profile else None,
    )


# ---------------------------------------------------------------------------
# JPEG
# ---------------------------------------------------------------------------

def _copy_jpeg(source, output, orientation: int):
    """
    Copy the first picture in the file, up to its end marker. Of the
    application segments only JFIF's pixel density, Adobe's colour transform
    and the colour profile change what is shown.
    """
    source.seek(2)
    output.write(b'\xff\xd8')
    if orientation != 1:
        _write_jpeg_segment(
            output, 0xE1, b'Exif\0\0' + _orientation_only_exif(orientation))
    profile = {}
    scans = 0
    for _ in range(_MAX_JPEG_SEGMENTS):
        marker = _next_jpeg_marker(source, output if scans else None)
        if marker is None:
            break
        if marker == 0xD9:
            output.write(b'\xff\xd9')
            break
        if marker in _JPEG_BARE_MARKERS:
            continue
        size = source.read(2)
        length = int.from_bytes(size, 'big') - 2
        if length < 0:
            raise ValueError('malformed JPEG segment')
        if marker in _JPEG_RENDERING_MARKERS:
            output.write(bytes([0xFF, marker]) + size)
            copy_bytes(source, output, length)
            scans += marker == 0xDA
            if scans > _MAX_JPEG_SCANS:
                raise ValueError('too many JPEG scans')
            continue
        data = _read(source, length)
        if marker == 0xE0 and data.startswith(b'JFIF\0') and length >= 14:
            # Version and density, then a thumbnail of 0 x 0 pixels.
            _write_jpeg_segment(output, marker, data[:12] + b'\0\0')
        elif marker == 0xEE and data.startswith(b'Adobe'):
            _write_jpeg_segment(output, marker, data[:12])
        elif marker == 0xE2 and data.startswith(_JPEG_PROFILE):
            _add_jpeg_profile(output, profile, data[len(_JPEG_PROFILE):])
    else:
        raise ValueError('too many JPEG segments')
    if not scans:
        raise ValueError('no picture in this JPEG')


def _next_jpeg_marker(source, output) -> int | None:
    """
    Move `source` past the next marker and return its code, or None at the end
    of the file. What comes before it is a scan's pixel data, copied to
    `output`, or without one stray bytes between two segments.
    """
    pattern = _JPEG_MARKER_IN_SCAN if output else _JPEG_MARKER
    while block := source.read(64 * 1024):
        found = pattern.search(block)
        end = found.start() if found else len(block)
        # Any number of FF bytes may stand before a marker. They are left out,
        # or the last one would make a marker of whatever follows a marker
        # that is left out.
        data = block[:end].rstrip(b'\xff')
        if output:
            output.write(data)
        if found:
            source.seek(found.end() - len(block), os.SEEK_CUR)
            return found[1][0]
        if len(data) < len(block):
            if len(block) == 1:
                return None  # the file ends in one
            # The marker's second byte may be in the next block.
            source.seek(-1, os.SEEK_CUR)
    return None


def _read(source, length: int) -> bytes:
    data = source.read(length)
    if len(data) < length:
        raise ValueError('file ends early')
    return data


def _write_jpeg_segment(output, marker: int, data: bytes):
    output.write(bytes([0xFF, marker]) + (len(data) + 2).to_bytes(2, 'big'))
    output.write(data)


def _add_jpeg_profile(output, parts: dict, data: bytes):
    """Collect a numbered part of the profile; write it once it is whole."""
    if len(data) < 2 or 0 in parts:
        return
    number, count = data[0], data[1]
    parts[number] = data[2:]
    if any(index not in parts for index in range(1, count + 1)):
        return
    profile = colour_only(
        b''.join(parts[index] for index in range(1, count + 1)))
    parts.clear()
    parts[0] = b''  # done
    if profile is None:
        return
    limit = 0xFFFF - 2 - len(_JPEG_PROFILE) - 2
    count = -(-len(profile) // limit)
    for index in range(count):
        _write_jpeg_segment(
            output, 0xE2, _JPEG_PROFILE + bytes([index + 1, count])
            + profile[index * limit:(index + 1) * limit])


# ---------------------------------------------------------------------------
# PNG
# ---------------------------------------------------------------------------

def _png_chunks(source):
    """
    Yield `(header, length)` for each chunk, with `source` at the start of its
    data.
    """
    end = _length(source)
    position = 8
    for _ in range(_MAX_CHUNKS):
        if position == end:
            return
        source.seek(position)
        header = source.read(8)
        length = int.from_bytes(header[:4], 'big')
        position += 12 + length
        if len(header) < 8 or position > end:
            raise ValueError('PNG chunk goes past the end of the file')
        yield header, length
        if header[4:] == b'IEND':
            return
    raise ValueError('too many PNG chunks')


def _find_png_exif(source) -> bytes | None:
    position = source.tell()
    try:
        for header, length in _png_chunks(source):
            if header[4:] == b'eXIf' and length <= _MAX_EXIF_BYTES:
                return _read(source, length)
        return None
    finally:
        source.seek(position)


def _copy_png(source, output, orientation: int):
    source.seek(0)
    copy_bytes(source, output, 8)  # signature
    has_profile = False
    for header, length in _png_chunks(source):
        kind = header[4:]
        if kind in _PNG_RENDERING_CHUNKS:
            output.write(header)
            copy_bytes(source, output, length + 4)  # data and CRC
        elif (kind == b'iCCP' and length <= _MAX_PROFILE_BYTES
                and not has_profile):
            has_profile = True
            if profile := _png_profile(_read(source, length)):
                putchunk(output, b'iCCP', profile)
        if kind == b'IHDR' and orientation != 1:
            putchunk(output, b'eXIf', _orientation_only_exif(orientation))


def _png_profile(chunk: bytes) -> bytes | None:
    """An `iCCP` chunk's data with its colour profile reduced, or None."""
    name, _, data = chunk.partition(b'\0')
    stream = zlib.decompressobj()
    try:
        original = stream.decompress(data[1:], _MAX_PROFILE_BYTES)
    except zlib.error:
        return None
    profile = colour_only(original)
    if profile is None:
        return None
    if (profile == original and name == b'ICC Profile' and stream.eof
            and not stream.unused_data):
        return chunk
    return b'ICC Profile\0\0' + zlib.compress(profile, 9)


# ---------------------------------------------------------------------------
# WebP
# ---------------------------------------------------------------------------

def _webp_chunks(source, position: int, end: int):
    """
    Yield `(kind, length)` for each chunk between two positions, with `source`
    at the start of the chunk's data. The length excludes the padding byte,
    which the last chunk may be without.
    """
    for _ in range(_MAX_CHUNKS):
        if position >= end:
            return
        source.seek(position)
        header = source.read(8)
        length = int.from_bytes(header[4:], 'little')
        position += 8 + length
        if len(header) < 8 or position > end:
            raise ValueError('WebP chunk goes past the end of what it is in')
        yield header[:4], length
        position += length & 1
    raise ValueError('too many WebP chunks')


def _write_webp_chunk(output, kind: bytes, data: bytes):
    output.write(kind + len(data).to_bytes(4, 'little') + data)
    output.write(b'\0' * (len(data) & 1))


def _copy_webp_chunk(source, output, kind: bytes, length: int):
    output.write(kind + length.to_bytes(4, 'little'))
    copy_bytes(source, output, length)
    output.write(b'\0' * (length & 1))


def _write_length(output, position: int):
    """Fill in the length field at `position` for what was written after it."""
    end = output.tell()
    output.seek(position)
    output.write((end - position - 4).to_bytes(4, 'little'))
    output.seek(end)


def _copy_webp(source, output, orientation: int):
    source.seek(4)
    end = 8 + int.from_bytes(source.read(4), 'little')
    if end > _length(source):
        raise ValueError('WebP goes past the end of the file')
    output.write(b'RIFF\0\0\0\0WEBP')
    flags = flags_position = None
    has_profile = False
    for kind, length in _webp_chunks(source, 12, end):
        if kind == b'VP8X' and flags is None:
            if length != 10:
                raise ValueError('malformed WebP header')
            data = _read(source, length)
            flags_position = output.tell() + 8
            flags = data[0] & ~(
                _WEBP_XMP_FLAG | _WEBP_EXIF_FLAG | _WEBP_PROFILE_FLAG)
            _write_webp_chunk(output, kind, data)
        elif (kind == b'ICCP' and length <= _MAX_PROFILE_BYTES
                and flags is not None and not has_profile):
            has_profile = True
            if profile := colour_only(_read(source, length)):
                flags |= _WEBP_PROFILE_FLAG
                _write_webp_chunk(output, kind, profile)
        elif kind == b'ANMF':
            _copy_webp_frame(source, output, length)
        elif kind in _WEBP_RENDERING_CHUNKS:
            _copy_webp_chunk(source, output, kind, length)
    if orientation != 1:
        if flags is not None:
            flags |= _WEBP_EXIF_FLAG
        _write_webp_chunk(
            output, b'EXIF', _orientation_only_exif(orientation))
    _write_length(output, 4)
    if flags is not None:
        output.seek(flags_position)
        output.write(bytes([flags]))


def _copy_webp_frame(source, output, length: int):
    """An animation's frame: 16 bytes of placement, then its own chunks."""
    if length < 16:
        raise ValueError('malformed WebP frame')
    end = source.tell() + length
    output.write(b'ANMF\0\0\0\0')
    start = output.tell()
    copy_bytes(source, output, 16)
    for kind, length in _webp_chunks(source, source.tell(), end):
        if kind in _WEBP_RENDERING_CHUNKS:
            _copy_webp_chunk(source, output, kind, length)
    _write_length(output, start - 4)


# ---------------------------------------------------------------------------
# GIF
# ---------------------------------------------------------------------------

def _copy_gif(source, output, orientation: int):
    """
    Copy the frames with their timing and the loop count. Comments, text and
    any other application's extension are left out. GIF has no orientation.
    """
    source.seek(0)
    header = _read(source, 13)
    output.write(header)
    _copy_gif_palette(source, output, header[10])
    data_blocks = 0
    for _ in range(_MAX_GIF_BLOCKS):
        kind = source.read(1)
        if kind == b',':
            frame = _read(source, 9)
            output.write(kind + frame)
            _copy_gif_palette(source, output, frame[8])
            copy_bytes(source, output, 1)  # LZW code size
            data_blocks += _copy_gif_data(source, output)
        elif kind == b'!':
            label = _read(source, 1)
            keep = label == b'\xf9'  # timing and transparency
            if label == b'\xff':
                name = _read(source, 12)
                keep = (name[:1] == b'\x0b'
                        and name[1:] in _GIF_LOOP_EXTENSIONS)
                if keep:
                    label += name
                else:
                    source.seek(-len(name), os.SEEK_CUR)
            if keep:
                output.write(kind + label)
            data_blocks += _copy_gif_data(source, output if keep else None)
        elif kind == b'\0':
            continue  # padding
        elif kind in (b';', b''):  # some files are without the trailer
            output.write(kind)
            return
        else:
            raise ValueError('malformed GIF block')
        if data_blocks > _MAX_GIF_DATA_BLOCKS:
            break
    raise ValueError('too many GIF blocks')


def _copy_gif_palette(source, output, flags: int):
    if flags & 0x80:
        copy_bytes(source, output, 6 << (flags & 7))


def _copy_gif_data(source, output) -> int:
    """
    Copy blocks of up to 255 bytes, each after its length, through the empty
    one that ends them, and return how many there were. Without `output`, skip
    them.
    """
    count = 0
    while count <= _MAX_GIF_DATA_BLOCKS:
        block = source.read(16 * 1024)
        if not block:
            raise ValueError('file ends early')
        position = 0
        while position < len(block) and block[position]:
            position += block[position] + 1
            count += 1
        if position < len(block):
            source.seek(position + 1 - len(block), os.SEEK_CUR)
            if output:
                output.write(block[:position + 1])
            break
        # The last one goes on past what was read.
        block += _read(source, position - len(block))
        if output:
            output.write(block)
    return count


_COPIERS = {
    'JPEG': _copy_jpeg,
    'PNG': _copy_png,
    'WEBP': _copy_webp,
    'GIF': _copy_gif,
}
