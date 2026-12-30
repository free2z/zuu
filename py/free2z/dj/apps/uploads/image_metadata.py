"""
Remove embedded metadata from an uploaded image that carries EXIF.

A photograph's EXIF block carries where and with what it was taken; the only
part of it a reader needs is which way up the picture is. `remove_exif_data`
keeps that, drops the rest along with any XMP and text beside it, and leaves
alone everything that affects rendering: colour profile, transparency,
palette, animation.

Memory: the pixels only ever exist as Pillow's own bitmap, 4 bytes per pixel,
and as a second one while a rotation is applied. They are never turned into
Python objects. Together with the `UPLOAD_MAX_IMAGE_PIXELS` bound that makes
the cost of an upload a known number.
"""
import os
from io import BytesIO

from PIL import ExifTags, Image, ImageOps
from PIL.PngImagePlugin import putchunk

from .validation import open_bounded_image

_ORIENTATION = ExifTags.Base.Orientation

# Chunks that decide what the picture looks like. A stripped file is rebuilt
# from these alone, so a metadata chunk nobody has thought of is dropped too.
_PNG_RENDERING_CHUNKS = frozenset({
    b'IHDR', b'PLTE', b'IDAT', b'IEND', b'tRNS', b'bKGD', b'sBIT', b'hIST',
    b'sPLT', b'pHYs',
    b'cHRM', b'gAMA', b'iCCP', b'sRGB', b'cICP', b'mDCV', b'cLLI',
    b'acTL', b'fcTL', b'fdAT',
})
_WEBP_RENDERING_CHUNKS = frozenset({
    b'VP8X', b'VP8 ', b'VP8L', b'ALPH', b'ICCP', b'ANIM', b'ANMF',
})
_WEBP_XMP_FLAG = 0x04
_WEBP_EXIF_FLAG = 0x08


def remove_exif_data(fileobj):
    """
    `fileobj`'s image without its metadata, as a `BytesIO`, or None when it
    carries no EXIF and can be stored as it is.

    A JPEG is rotated upright and re-encoded at Pillow's default quality, as
    uploads always have been. So is a still PNG that is not already upright.

    Everything else is copied chunk by chunk, with no change to its pixels. If
    it is not upright, an EXIF block holding only the orientation keeps it
    displayed the way it was. That covers animations, where a rotation would
    mean decoding every frame, and WebP, where re-encoding would lose quality
    and is much slower than for the other formats.
    """
    fileobj.seek(0)
    with open_bounded_image(fileobj) as image:
        if image.format == 'PNG' and 'exif' not in image.info:
            # A PNG's eXIf chunk may follow the pixel data.
            image.load()
        orientation = _read_orientation(image)
        if orientation is None:
            return None
        if image.format == 'WEBP':
            output = _copy_webp(fileobj, orientation)
        elif image.format == 'PNG' and (
                orientation == 1 or image.is_animated):
            output = _copy_png(fileobj, orientation)
        else:
            output = _reencode(image, orientation)
    output.seek(0)
    return output


def _read_orientation(image) -> int | None:
    """The EXIF orientation (1 is upright), or None if there is no EXIF."""
    if not image.info.keys() & {'exif', 'Raw profile type exif'}:
        return None
    if image.format == 'WEBP':
        # Pillow falls back to an orientation found in XMP. Viewers do not,
        # and a WebP is to keep displaying the way it did.
        image.info.pop('xmp', None)
    try:
        value = image.getexif().get(_ORIENTATION)
    except Exception:
        # Unreadable EXIF is still EXIF: drop it, and rotate nothing.
        return 1
    return int(value) if value in range(2, 9) else 1


def _orientation_only_exif(orientation: int) -> bytes:
    """A TIFF-headed EXIF block, as PNG and WebP store it."""
    exif = Image.Exif()
    exif[_ORIENTATION] = orientation
    return exif.tobytes().removeprefix(b'Exif\0\0')


def _reencode(image, orientation: int) -> BytesIO:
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
    output = BytesIO()
    # MPO is a JPEG with extra frames (depth and gain maps); only the photo
    # itself is kept.
    image.save(
        output,
        format='JPEG' if image.format == 'MPO' else image.format,
        icc_profile=profile,
    )
    return output


def _copy(source, output, count: int):
    while count > 0 and (block := source.read(min(count, 1024 * 1024))):
        output.write(block)
        count -= len(block)


def _copy_png(source, orientation: int) -> BytesIO:
    source.seek(0)
    output = BytesIO()
    _copy(source, output, 8)  # signature
    while len(header := source.read(8)) == 8:
        length, kind = int.from_bytes(header[:4], 'big'), header[4:]
        if kind in _PNG_RENDERING_CHUNKS:
            output.write(header)
            _copy(source, output, length + 4)  # data and CRC
        else:
            source.seek(length + 4, os.SEEK_CUR)
        if kind == b'IHDR' and orientation != 1:
            putchunk(output, b'eXIf', _orientation_only_exif(orientation))
        if kind == b'IEND':
            break
    return output


def _webp_chunks(source):
    """
    Yield `(header, padded_length)` for each top-level chunk, with `source`
    at the start of the chunk's data.
    """
    source.seek(4)
    end = 8 + int.from_bytes(source.read(4), 'little')
    position = 12
    while position < end:
        source.seek(position)
        header = source.read(8)
        if len(header) < 8:
            return
        length = int.from_bytes(header[4:], 'little')
        length += length & 1
        yield header, length
        position += 8 + length


def _copy_webp(source, orientation: int) -> BytesIO:
    output = BytesIO()
    output.write(b'RIFF\0\0\0\0WEBP')
    for header, length in _webp_chunks(source):
        kind = header[:4]
        if kind not in _WEBP_RENDERING_CHUNKS:
            continue
        output.write(header)
        if kind == b'VP8X':
            flags = source.read(1)[0] & ~(_WEBP_XMP_FLAG | _WEBP_EXIF_FLAG)
            if orientation != 1:
                flags |= _WEBP_EXIF_FLAG
            output.write(bytes([flags]))
            length -= 1
        _copy(source, output, length)
    if orientation != 1:
        exif = _orientation_only_exif(orientation)
        output.write(b'EXIF' + len(exif).to_bytes(4, 'little') + exif)
        output.write(b'\0' * (len(exif) & 1))
    size = output.tell() - 8
    output.seek(4)
    output.write(size.to_bytes(4, 'little'))
    return output
