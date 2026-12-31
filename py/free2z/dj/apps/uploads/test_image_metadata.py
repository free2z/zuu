"""
Metadata removal and the pixel bound on uploaded images.

Three things are pinned here: a stored photo is the right way up and carries
no location, whatever else the file relied on to render (colour profile,
transparency, animation) is still there, and an image past
`UPLOAD_MAX_IMAGE_PIXELS` is refused from its header, before any pixels are
decoded. The memory tests keep the cost of an ordinary photo a small multiple
of its bitmap, and the cost of a copy independent of its size.

HEIC and AVIF have a file of their own, `test_heif_metadata.py`.
"""
import json
import struct
import time
import tracemalloc
import zlib
from io import BytesIO

import pytest
from PIL import ExifTags, Image, ImageChops, ImageCms, ImageOps, ImageSequence

from django.core.files.base import ContentFile
from django.core.files.storage import FileSystemStorage, default_storage
from django.core.files.uploadedfile import SimpleUploadedFile
from django.core.management import call_command
from django.urls import reverse

from dj.apps.kyc.validation import IDENTITY_PHOTO_TYPES, validate_kyc_upload
from dj.apps.uploads.icc_profile import colour_only
from dj.apps.uploads.image_metadata import remove_metadata
from dj.apps.uploads.models import GenericFile
from dj.apps.uploads.validation import (
    ImageTooLargeError,
    UploadTypeError,
    validate_upload,
)

ORIENTATION = ExifTags.Base.Orientation
GPS = ExifTags.IFD.GPSInfo
SRGB = ImageCms.ImageCmsProfile(ImageCms.createProfile("sRGB")).tobytes()
RED, GREEN, BLUE, WHITE = (
    (255, 0, 0), (0, 255, 0), (0, 0, 255), (255, 255, 255))


@pytest.fixture(autouse=True)
def _local_media(settings, tmp_path):
    settings.STORAGES = {
        **settings.STORAGES,
        "default": {
            "BACKEND": "django.core.files.storage.FileSystemStorage",
        },
    }
    settings.MEDIA_ROOT = str(tmp_path)


def _exif(orientation):
    exif = Image.Exif()
    exif[ORIENTATION] = orientation
    exif[ExifTags.Base.Make] = "CameraMaker"
    exif.get_ifd(GPS)[ExifTags.GPS.GPSLatitude] = (35.0, 7.0, 3.0)
    return exif


def _picture(mode="RGB", colors=(RED, GREEN, BLUE, WHITE)):
    """32x16, a different colour in each quadrant, so any turn shows."""
    image = Image.new("RGB", (32, 16))
    for color, corner in zip(
            colors, ((0, 0), (16, 0), (0, 8), (16, 8)), strict=True):
        image.paste(color, (*corner, corner[0] + 16, corner[1] + 8))
    return image.convert(mode)


def _encoded(image, fmt, **options):
    out = BytesIO()
    image.save(out, format=fmt, **options)
    return out.getvalue()


def _strip(data):
    out = remove_metadata(BytesIO(data))
    return None if out is None else out.read()


def _upright(image):
    return ImageOps.exif_transpose(image).convert("RGB")


def _same(left, right, tolerance=0):
    assert left.size == right.size
    difference = ImageChops.difference(left, right)
    return max(high for _, high in difference.getextrema()) <= tolerance


def _assert_no_metadata(data, *, orientation=None):
    """No tag survives except, where the format keeps one, orientation."""
    assert b"CameraMaker" not in data
    with Image.open(BytesIO(data)) as image:
        image.load()
        exif = image.getexif()
        assert dict(exif) == ({ORIENTATION: orientation} if orientation else {})
        assert not exif.get_ifd(GPS)
        assert not {
            "xmp", "XML:com.adobe.xmp", "comment", "photoshop",
        } & image.info.keys()


# ---------------------------------------------------------------------------
# Orientation and metadata
# ---------------------------------------------------------------------------

@pytest.mark.parametrize("orientation", range(1, 9))
def test_jpeg_is_turned_upright_and_loses_its_metadata(orientation):
    source = _encoded(
        _picture(), "JPEG", quality=95, subsampling=0,
        exif=_exif(orientation), comment=b"note", xmp=b"<x:xmpmeta/>")
    expected = _upright(Image.open(BytesIO(source)))

    stored = _strip(source)

    _assert_no_metadata(stored)
    with Image.open(BytesIO(stored)) as image:
        assert image.format == "JPEG"
        # Chroma subsampling blurs the edges between quadrants; their middles
        # say which way round the picture is.
        for x in (image.width // 4, image.width * 3 // 4):
            for y in (image.height // 4, image.height * 3 // 4):
                got, want = image.getpixel((x, y)), expected.getpixel((x, y))
                assert max(abs(a - b) for a, b in zip(got, want)) < 40


@pytest.mark.parametrize("orientation", range(1, 9))
@pytest.mark.parametrize("mode", ["RGB", "RGBA", "P", "L"])
def test_png_is_turned_upright_and_loses_its_metadata(mode, orientation):
    source = _encoded(_picture(mode), "PNG", exif=_exif(orientation))
    expected = _upright(Image.open(BytesIO(source)))

    stored = _strip(source)

    _assert_no_metadata(stored)
    with Image.open(BytesIO(stored)) as image:
        assert image.format == "PNG"
        assert image.mode == mode
        assert _same(image.convert("RGB"), expected)


@pytest.mark.parametrize("orientation", range(1, 9))
@pytest.mark.parametrize("lossless", [True, False])
def test_webp_keeps_its_pixels_and_only_its_orientation(lossless, orientation):
    source = _encoded(
        _picture(), "WEBP", lossless=lossless, exif=_exif(orientation),
        xmp=b"<x:xmpmeta/>")

    stored = _strip(source)

    _assert_no_metadata(
        stored, orientation=orientation if orientation != 1 else None)
    with Image.open(BytesIO(source)) as before, \
            Image.open(BytesIO(stored)) as after:
        assert after.format == "WEBP"
        assert _same(after.convert("RGB"), before.convert("RGB"))
        assert _same(_upright(after), _upright(before))


def test_webp_does_not_take_an_orientation_from_xmp():
    exif = Image.Exif()
    exif[ExifTags.Base.Make] = "CameraMaker"
    stored = _strip(_encoded(
        _picture(), "WEBP", exif=exif, xmp=b'<x tiff:Orientation="6"/>'))
    _assert_no_metadata(stored)


@pytest.mark.parametrize("orientation", [1, 6])
@pytest.mark.parametrize("fmt", ["PNG", "WEBP"])
def test_an_animation_keeps_every_frame(fmt, orientation):
    frames = [
        _picture(colors=colors) for colors in (
            (RED, GREEN, BLUE, WHITE),
            (WHITE, RED, GREEN, BLUE),
            (BLUE, WHITE, RED, GREEN),
        )
    ]
    options = {"lossless": True} if fmt == "WEBP" else {}
    source = _encoded(
        frames[0], fmt, save_all=True, append_images=frames[1:],
        duration=[100, 200, 300], loop=2, exif=_exif(orientation), **options)

    stored = _strip(source)

    _assert_no_metadata(
        stored, orientation=orientation if orientation != 1 else None)

    def read(data):
        with Image.open(BytesIO(data)) as image:
            return image.info["loop"], [
                (_upright(frame).tobytes(), frame.info["duration"])
                for frame in ImageSequence.Iterator(image)
            ]

    assert read(stored) == read(source)
    assert [duration for _, duration in read(stored)[1]] == [100, 200, 300]


@pytest.mark.parametrize("orientation", [1, 6])
@pytest.mark.parametrize("fmt", ["JPEG", "PNG", "WEBP"])
def test_the_colour_profile_is_kept(fmt, orientation):
    stored = _strip(_encoded(
        _picture(), fmt, icc_profile=SRGB, exif=_exif(orientation)))
    with Image.open(BytesIO(stored)) as image:
        assert image.info["icc_profile"] == colour_only(SRGB)


@pytest.mark.parametrize("orientation", [1, 6])
@pytest.mark.parametrize("fmt", ["PNG", "WEBP"])
def test_alpha_is_kept(fmt, orientation):
    picture = _picture("RGBA")
    picture.putalpha(Image.linear_gradient("L").resize(picture.size))
    options = {"lossless": True, "exact": True} if fmt == "WEBP" else {}
    source = _encoded(picture, fmt, exif=_exif(orientation), **options)
    with Image.open(BytesIO(source)) as before, \
            Image.open(BytesIO(_strip(source))) as after:
        assert ImageOps.exif_transpose(after).tobytes() \
            == ImageOps.exif_transpose(before).tobytes()


@pytest.mark.parametrize("orientation", [1, 6])
def test_palette_transparency_is_kept(orientation):
    source = _encoded(
        _picture("P"), "PNG", transparency=0, exif=_exif(orientation))
    with Image.open(BytesIO(source)) as before, \
            Image.open(BytesIO(_strip(source))) as after:
        assert after.mode == "P"
        assert _same(
            after.convert("RGBA"),
            ImageOps.exif_transpose(before).convert("RGBA"))


def _png_chunk(kind, data):
    return (struct.pack(">I", len(data)) + kind + data
            + struct.pack(">I", zlib.crc32(kind + data)))


def test_png_metadata_after_the_pixels_is_found():
    plain = _encoded(_picture(), "PNG")
    end = _png_chunk(b"IEND", b"")
    assert plain.endswith(end)
    exif = _exif(1).tobytes().removeprefix(b"Exif\0\0")
    stored = _strip(
        plain.removesuffix(end) + _png_chunk(b"eXIf", exif)
        + _png_chunk(b"tEXt", b"Comment\0CameraMaker") + end)
    assert stored == plain


def test_exif_that_cannot_be_written_back_does_not_stop_the_removal():
    """Pillow reads some malformed values that it then refuses to encode."""
    # Two entries: orientation 6, and a ResolutionUnit too big for its type.
    entries = struct.pack("<HHHII", 2, 274, 3, 1, 6)
    entries += struct.pack("<HHII", 296, 4, 1, 70000)
    exif = (b"Exif\0\0II*\0" + struct.pack("<I", 8) + entries
            + b"\0\0\0\0")
    source = _encoded(_picture(), "JPEG", exif=exif)
    with pytest.raises(struct.error), Image.open(BytesIO(source)) as image:
        ImageOps.exif_transpose(image)

    stored = _strip(source)

    _assert_no_metadata(stored)
    with Image.open(BytesIO(stored)) as image:
        assert image.size == (16, 32)


def test_unreadable_exif_is_still_removed():
    source = _encoded(
        _picture(), "JPEG", exif=b"Exif\0\0not a TIFF header CameraMaker")
    _assert_no_metadata(_strip(source))


@pytest.mark.parametrize("fmt", ["JPEG", "PNG", "WEBP", "GIF"])
def test_a_file_without_metadata_is_stored_as_it_came(fmt):
    assert _strip(_encoded(_picture(), fmt)) is None


def test_a_multi_picture_jpeg_keeps_only_the_photo():
    stored = _strip(_encoded(
        _picture(), "MPO", save_all=True, append_images=[_picture("L")],
        exif=_exif(6)))
    _assert_no_metadata(stored)
    with Image.open(BytesIO(stored)) as image:
        assert (image.format, image.size) == ("JPEG", (16, 32))


# ---------------------------------------------------------------------------
# Metadata outside EXIF
# ---------------------------------------------------------------------------

XMP = b"<x:xmpmeta><exif:GPSLatitude>35,7.05N CameraMaker</x:xmpmeta>"
IPTC = b"Photoshop 3.0\x008BIM\x04\x04\0\0\0\x0bCameraMaker\0"


def _jpeg_segment(marker, data):
    return bytes([0xFF, marker]) + struct.pack(">H", len(data) + 2) + data


def _after(data, prefix_length, *parts):
    return data[:prefix_length] + b"".join(parts) + data[prefix_length:]


def _jpeg_with_everything(**options):
    """Every segment a camera or an editor adds, and a file behind it."""
    plain = _encoded(
        _picture(), "JPEG", quality=95, icc_profile=SRGB, **options)
    assert plain[2:4] == b"\xff\xe0"  # JFIF, 18 bytes with its marker
    return _after(
        plain, 20,
        _jpeg_segment(0xE0, b"JFXX\0\x10CameraMaker"),
        _jpeg_segment(0xE1, b"http://ns.adobe.com/xap/1.0/\0" + XMP),
        _jpeg_segment(0xE1, b"http://ns.adobe.com/xmp/extension/\0" + XMP),
        _jpeg_segment(0xE2, b"MPF\0CameraMaker"),
        _jpeg_segment(0xEB, b"JP\0\0CameraMaker"),
        _jpeg_segment(0xED, IPTC),
        _jpeg_segment(0xFE, b"CameraMaker"),
    ) + b"\0\0\0\x18ftypmp42 CameraMaker"


@pytest.mark.parametrize("progressive", [False, True])
def test_a_jpeg_without_exif_loses_the_rest_and_keeps_its_pixels(
        progressive):
    source = _jpeg_with_everything(progressive=progressive)
    assert b"CameraMaker" in source

    stored = _strip(source)

    assert stored == _encoded(
        _picture(), "JPEG", quality=95, progressive=progressive,
        icc_profile=colour_only(SRGB))


def test_a_comment_between_two_scans_is_found():
    plain = _encoded(_picture(), "JPEG", progressive=True)
    second_scan = plain.index(b"\xff\xda", plain.index(b"\xff\xda") + 2)
    source = _after(plain, second_scan, _jpeg_segment(0xFE, b"CameraMaker"))
    assert _strip(source) == plain


@pytest.mark.parametrize("restart_marker_blocks", [0, 1])
def test_jpeg_pixel_data_is_copied_across_blocks(restart_marker_blocks):
    """The scan is searched in 64 KiB steps; its markers may straddle two."""
    noise = Image.effect_noise((700, 700), 90)
    plain = _encoded(
        noise, "JPEG", quality=100,
        restart_marker_blocks=restart_marker_blocks)
    assert len(plain) > 5 * 64 * 1024
    for padding in range(4):
        comment = _jpeg_segment(0xFE, bytes(padding + 65000))
        assert _strip(_after(plain, 2, comment)) == plain
    scan = plain.index(b"\xff\xda") + 10
    for extra in range(4):
        fill = b"\x11" * (2 * 64 * 1024 - 3 + extra - (len(plain) - 2 - scan)
                          % (64 * 1024))
        source = plain[:-2] + fill + b"\xff\xd9"
        assert _strip(source + b"CameraMaker") == source


def test_a_profile_in_several_jpeg_segments_is_kept():
    table = b"mft2" + bytes(range(256)) * 600
    profile = _profile({b"A2B0": table, b"desc": b"desc" + bytes(100)})
    assert len(profile) > 2 * 0xFFFF
    source = _encoded(_picture(), "JPEG", icc_profile=profile)
    with Image.open(BytesIO(_strip(source))) as image:
        assert image.info["icc_profile"] == colour_only(profile)
        assert table in image.info["icc_profile"]


def test_png_text_and_time_are_removed():
    from PIL.PngImagePlugin import PngInfo
    text = PngInfo()
    text.add_text("Comment", "CameraMaker")
    text.add_text("Raw profile type iptc", "CameraMaker", zip=True)
    text.add_itxt("XML:com.adobe.xmp", XMP.decode())
    source = _encoded(_picture(), "PNG", pnginfo=text, icc_profile=SRGB)
    source = _after(
        source, 33, _png_chunk(b"tIME", bytes(7)),
        _png_chunk(b"sPLT", b"CameraMaker\0\x08"),
        _png_chunk(b"caBX", b"CameraMaker"))
    stored = _strip(source + b"CameraMaker")
    assert stored == _encoded(
        _picture(), "PNG", icc_profile=colour_only(SRGB))


def test_webp_metadata_is_removed_inside_frames_too():
    frames = [_picture(), _picture(colors=(WHITE, RED, GREEN, BLUE))]
    source = _encoded(
        frames[0], "WEBP", save_all=True, append_images=frames[1:],
        lossless=True, xmp=XMP)
    extra = b"META" + struct.pack("<I", 11) + b"CameraMaker\0"
    start = source.index(b"ANMF")
    length = struct.unpack("<I", source[start + 4:start + 8])[0]
    source = (
        source[:start + 4] + struct.pack("<I", length + len(extra))
        + source[start + 8:start + 8 + length] + extra
        + source[start + 8 + length:])
    source = b"RIFF" + struct.pack("<I", len(source) - 8) + source[8:]

    stored = _strip(source)

    _assert_no_metadata(stored)
    assert stored == _encoded(
        frames[0], "WEBP", save_all=True, append_images=frames[1:],
        lossless=True)


def test_gif_comments_and_xmp_are_removed():
    frames = [
        _picture("P"), _picture("P", colors=(WHITE, RED, GREEN, BLUE))]
    plain = _encoded(
        frames[0], "GIF", save_all=True, append_images=frames[1:],
        duration=[100, 200], loop=3)
    with_comment = _encoded(
        frames[0], "GIF", save_all=True, append_images=frames[1:],
        duration=[100, 200], loop=3, comment=b"CameraMaker" * 40)
    assert b"NETSCAPE2.0" in plain
    # XMP in a GIF is not in blocks. It ends in 256 bytes that, read as a
    # block length at any point, lead to the end.
    xmp = (b"\x21\xff\x0bXMP DataXMP" + XMP + b"\x01"
           + bytes(range(255, -1, -1)) + b"\0")
    end = plain.index(b"\x21\xf9")
    text = b"\x21\x01\x0c" + bytes(12) + b"\x0bCameraMaker\0"

    assert _strip(with_comment) == plain
    assert _strip(_after(plain, end, xmp)) == plain
    assert _strip(_after(plain, end, text)) == plain
    assert _strip(plain + b"CameraMaker") == plain


@pytest.mark.parametrize("fmt", ["JPEG", "PNG", "WEBP", "GIF"])
def test_a_second_pass_changes_nothing(fmt):
    options = {} if fmt == "GIF" else {"icc_profile": SRGB, "xmp": XMP}
    source = _encoded(_picture(), fmt, comment=b"CameraMaker", **options)
    stored = _strip(source)
    assert _strip(stored or source) is None


# ---------------------------------------------------------------------------
# Colour profiles
# ---------------------------------------------------------------------------

def _profile(tags):
    """A version 2 RGB display profile."""
    table, data = b"", b""
    offset = 132 + 12 * len(tags)
    for kind, value in tags.items():
        table += kind + struct.pack(">II", offset + len(data), len(value))
        data += value + bytes(-len(value) % 4)
    header = bytearray(SRGB[:128])
    header[:4] = struct.pack(">I", offset + len(data))
    header[48:56] = b"MAKRMODL"
    header[80:84] = b"ownr"
    return bytes(header) + struct.pack(">I", len(tags)) + table + data


def test_a_colour_profile_keeps_its_numbers_and_no_names():
    tags = {
        b"desc": b"desc\0\0\0\0\0\0\0\x0cCameraMaker" + bytes(80),
        b"cprt": b"text\0\0\0\0CameraMaker\0",
        b"mmod": b"mmod\0\0\0\0CameraMaker",
        b"dmnd": b"desc\0\0\0\0\0\0\0\x0cCameraMaker" + bytes(80),
        b"wtpt": b"XYZ \0\0\0\0" + bytes(range(12)),
        b"rTRC": b"curv\0\0\0\0\0\0\0\x01\x02\x33",
    }
    source = _profile(tags)

    kept = colour_only(source)

    assert len(kept) == len(source)
    assert colour_only(kept) == kept
    for text in (b"CameraMaker", b"MAKR", b"MODL", b"ownr", b"mmod", b"dmnd"):
        assert text not in kept
    assert kept[24:36] == struct.pack(">6H", 2000, 1, 1, 0, 0, 0)
    found = {
        kept[at:at + 4]: struct.unpack(">II", kept[at + 4:at + 12])
        for at in range(132, 132 + 12 * int.from_bytes(kept[128:132]), 12)
    }
    assert found.keys() == {b"desc", b"cprt", b"wtpt", b"rTRC"}
    for kind in (b"wtpt", b"rTRC"):
        start, length = found[kind]
        assert kept[start:start + length] == tags[kind]


def test_a_reduced_profile_converts_colours_the_same_way():
    image = _picture()
    lab = ImageCms.createProfile("LAB")

    def convert(profile):
        return ImageCms.profileToProfile(
            image, ImageCms.ImageCmsProfile(BytesIO(profile)), lab,
            outputMode="LAB").tobytes()

    assert b"sRGB" not in colour_only(SRGB)
    assert convert(colour_only(SRGB)) == convert(SRGB)


@pytest.mark.parametrize("data", [
    b"", b"CameraMaker" * 30, SRGB[:200], SRGB[:131],
    SRGB[:128] + b"\xff\xff\xff\xff" + SRGB[132:],
])
def test_a_damaged_colour_profile_is_dropped(data):
    assert colour_only(data) is None
    for fmt in ("JPEG", "PNG", "WEBP"):
        stored = _strip(_encoded(_picture(), fmt, icc_profile=data))
        if data:
            with Image.open(BytesIO(stored)) as image:
                assert "icc_profile" not in image.info
                image.load()


# ---------------------------------------------------------------------------
# Files that cannot be decoded
# ---------------------------------------------------------------------------

@pytest.mark.parametrize("orientation", [1, 6])
def test_a_jpeg_that_is_cut_short_loses_its_metadata(
        orientation, monkeypatch):
    noise = Image.effect_noise((320, 160), 60).convert("RGB")
    source = _encoded(
        noise, "JPEG", quality=95, exif=_exif(orientation), xmp=XMP,
        icc_profile=SRGB)
    source = source[:len(source) // 2]
    with pytest.raises(OSError), Image.open(BytesIO(source)) as image:
        image.load()

    stored = _strip(source)

    monkeypatch.setattr("PIL.ImageFile.LOAD_TRUNCATED_IMAGES", True)
    _assert_no_metadata(
        stored, orientation=orientation if orientation != 1 else None)
    with Image.open(BytesIO(source)) as before, \
            Image.open(BytesIO(stored)) as after:
        assert after.info["icc_profile"] == colour_only(SRGB)
        assert _same(_upright(after), _upright(before))


@pytest.mark.parametrize("orientation", [1, 6])
@pytest.mark.parametrize("damage", ["cut", "changed"])
def test_a_png_that_cannot_be_decoded_loses_its_metadata(
        damage, orientation):
    source = _encoded(
        Image.effect_noise((64, 64), 60), "PNG", exif=_exif(orientation))
    if damage == "cut":
        source = source[:-200]
    else:
        at = source.index(b"IDAT") + 100
        source = source[:at] + b"\xff" * 50 + source[at + 50:]
        # The metadata may also be at the end of a file like that.
        source = _after(
            source, len(source) - 12, _png_chunk(b"tEXt", b"a\0CameraMaker"))
    with pytest.raises((OSError, SyntaxError)), \
            Image.open(BytesIO(source)) as image:
        image.load()

    stored = _strip(source)

    assert b"CameraMaker" not in stored
    with Image.open(BytesIO(stored)) as image:
        assert image.size == (64, 64)
        assert "exif" in image.info or orientation == 1
        if orientation == 6:
            assert dict(image.getexif()) == {ORIENTATION: 6}


def test_a_gif_that_is_cut_short_loses_its_metadata():
    source = _encoded(
        Image.effect_noise((64, 64), 60), "GIF", comment=b"CameraMaker")
    assert b"CameraMaker" in source
    stored = _strip(source[:-1000])
    assert b"CameraMaker" not in stored
    with Image.open(BytesIO(stored)) as image:
        assert image.size == (64, 64)


def test_a_jpeg_without_a_picture_is_refused():
    header = _encoded(_picture(), "JPEG", exif=_exif(1))
    header = header[:header.index(b"\xff\xda")]
    with pytest.raises(ValueError, match="no picture"):
        remove_metadata(BytesIO(header))


@pytest.mark.parametrize("limit,fmt", [
    ("_MAX_JPEG_SEGMENTS", "JPEG"),
    ("_MAX_CHUNKS", "PNG"),
    ("_MAX_CHUNKS", "WEBP"),
    ("_MAX_GIF_BLOCKS", "GIF"),
])
def test_a_file_in_too_many_parts_is_refused(limit, fmt, monkeypatch):
    options = {} if fmt == "GIF" else {"xmp": XMP}
    source = _encoded(_picture(), fmt, **options)
    monkeypatch.setattr(f"dj.apps.uploads.image_metadata.{limit}", 1)
    with pytest.raises(ValueError, match="too many"):
        remove_metadata(BytesIO(source))


def _seconds(function, *args):
    """Processor time, which a busy machine does not stretch."""
    start = time.process_time()
    function(*args)
    return time.process_time() - start


def test_a_long_run_of_fill_bytes_is_read_once():
    plain = _encoded(_picture(), "JPEG", comment=b"CameraMaker")
    fill = b"\xff" * (4 * 1024 * 1024)
    for source in (plain[:-2] + fill + plain[-2:], _after(plain, 2, fill)):
        assert _seconds(_strip, source) < 5


def test_a_profile_with_too_many_tags_is_dropped_unread():
    size = 12 * 1024 * 1024
    count = (size - 132) // 12
    profile = bytearray(SRGB[:128].ljust(size, b"\1"))
    profile[:4] = struct.pack(">I", size)
    profile[128:132] = struct.pack(">I", count)
    assert _seconds(colour_only, bytes(profile)) < 5
    assert colour_only(bytes(profile)) is None


def test_a_repeated_tag_or_profile_counts_once():
    tag = b"XYZ \0\0\0\0" + bytes(range(12))
    profile = bytearray(_profile({b"wtpt": tag, b"rXYZ": tag}))
    profile[144:148] = b"wtpt"
    assert colour_only(bytes(profile))[128:132] == b"\0\0\0\1"

    plain = _encoded(_picture(), "PNG", icc_profile=SRGB)
    chunk = _png_chunk(
        b"iCCP", b"CameraMaker\0\0" + zlib.compress(SRGB))
    assert _strip(_after(plain, 33, chunk * 3)) == _encoded(
        _picture(), "PNG", icc_profile=colour_only(SRGB))


# ---------------------------------------------------------------------------
# Files that are already stored
# ---------------------------------------------------------------------------

@pytest.fixture
def stored_photo(creator_factory):
    data = _encoded(_picture(), "PNG", exif=_exif(1))
    return GenericFile.objects.create(
        owner=creator_factory(username="kevin"), mime_type="image/png",
        file=ContentFile(data, name="photo.png"))


def _stored_names():
    return sorted(default_storage.listdir("kevin")[1])


@pytest.mark.django_db(transaction=True)
def test_the_command_replaces_a_stored_file_under_its_name(stored_photo):
    call_command("rm_exif")
    assert _stored_names() == ["photo.png"]
    with stored_photo.file.open("rb") as handle:
        assert handle.read() == _encoded(_picture(), "PNG")


@pytest.mark.django_db(transaction=True)
def test_a_replacement_that_fails_leaves_the_new_file_beside(
        stored_photo, monkeypatch, capsys):
    save = FileSystemStorage.save

    def fail(self, name, content, max_length=None):
        if name == stored_photo.file.name:
            raise OSError("storage is away")
        return save(self, name, content, max_length)

    monkeypatch.setattr(FileSystemStorage, "save", fail)
    call_command("rm_exif")
    assert "the new file is at kevin/photo.png.cleaned" in (
        capsys.readouterr().err)
    with default_storage.open("kevin/photo.png.cleaned") as handle:
        assert handle.read() == _encoded(_picture(), "PNG")


# ---------------------------------------------------------------------------
# The pixel bound
# ---------------------------------------------------------------------------

@pytest.fixture
def no_decoding(monkeypatch):
    """Fail the test if anything decodes a pixel."""
    from PIL import ImageFile, WebPImagePlugin

    def load(self):
        raise AssertionError(f"decoded a {self.size} {self.format}")

    for cls in (ImageFile.ImageFile, WebPImagePlugin.WebPImageFile):
        monkeypatch.setattr(cls, "load", load)


def _declared(width, height):
    """A PNG header claiming a size, with no pixels behind it."""
    return (
        b"\x89PNG\r\n\x1a\n"
        + _png_chunk(b"IHDR", struct.pack(">IIBBBBB", width, height, 8, 2, 0, 0, 0))
        + _png_chunk(b"IDAT", zlib.compress(b""))
        + _png_chunk(b"IEND", b""))


def _upload(data, name="photo.png", content_type="image/png"):
    return SimpleUploadedFile(name, data, content_type=content_type)


@pytest.mark.parametrize("size", [
    (8192, 6144),    # 50 MP phone
    (9504, 6336),    # 61 MP full-frame camera
    (16382, 3846),   # 63 MP panorama
    (9248, 6936),    # 64 MP phone
])
def test_large_photos_people_take_are_accepted(size, no_decoding):
    assert validate_upload(_upload(_declared(*size))) == "image/png"


@pytest.mark.parametrize("size", [
    (8126, 8000),     # just past the bound
    (12000, 9000),    # past Pillow's warning threshold
    (20000, 20000),   # past Pillow's error threshold
])
def test_an_image_past_the_bound_is_refused_before_decoding(size, no_decoding):
    with pytest.raises(ImageTooLargeError, match="65 megapixels"):
        validate_upload(_upload(_declared(*size)))


@pytest.mark.parametrize("fmt", ["JPEG", "PNG", "GIF", "WEBP"])
def test_every_raster_format_is_bounded(fmt, settings, no_decoding):
    data = _encoded(Image.new("RGB", (32, 16)), fmt)
    mime_type = f"image/{fmt.lower()}"
    settings.UPLOAD_MAX_IMAGE_PIXELS = 32 * 16 - 1
    with pytest.raises(ImageTooLargeError, match="32 x 16 pixels"):
        validate_upload(_upload(data, "a", mime_type))
    settings.UPLOAD_MAX_IMAGE_PIXELS = 32 * 16
    assert validate_upload(_upload(data, "a", mime_type)) == mime_type


def test_pillows_own_threshold_still_applies(settings, no_decoding):
    settings.UPLOAD_MAX_IMAGE_PIXELS = 10 ** 9
    with pytest.raises(ImageTooLargeError, match="89 megapixels"):
        validate_upload(_upload(_declared(12000, 9000)))


def test_metadata_removal_applies_the_bound_itself(settings, no_decoding):
    settings.UPLOAD_MAX_IMAGE_PIXELS = 100
    with pytest.raises(ImageTooLargeError):
        remove_metadata(BytesIO(_encoded(_picture(), "PNG", exif=_exif(6))))


def test_identity_documents_have_the_same_bound(no_decoding):
    with pytest.raises(UploadTypeError, match="65 megapixels"):
        validate_kyc_upload(
            _upload(_declared(12000, 9000)), IDENTITY_PHOTO_TYPES)


# ---------------------------------------------------------------------------
# Through the upload views
# ---------------------------------------------------------------------------

def _post(client, url_name, data, fmt="PNG"):
    file = _upload(data, f"photo.{fmt.lower()}", f"image/{fmt.lower()}")
    if url_name == "uploads_single_public":
        body = {"title": "t", "access": "public", "file": file}
    else:
        body = {
            "body": json.dumps([{"title": "t", "access": "public"}]),
            "files": [file],
        }
    return client.post(reverse(url_name), body)


@pytest.mark.django_db(transaction=True)
@pytest.mark.parametrize("url_name", ["uploads_single_public", "uploads_handle"])
def test_an_oversized_image_gets_a_400_that_says_why(
        client, creator_factory, url_name):
    client.force_login(creator_factory(username="kevin"))
    response = _post(client, url_name, _declared(12000, 9000))
    assert response.status_code == 400
    detail = response.json()["detail"]
    assert "12000 x 9000 pixels" in detail
    assert "65 megapixels" in detail
    assert not GenericFile.objects.exists()


@pytest.mark.django_db(transaction=True)
@pytest.mark.parametrize("url_name", ["uploads_single_public", "uploads_handle"])
@pytest.mark.parametrize("fmt", ["JPEG", "PNG", "WEBP"])
def test_an_uploaded_photo_is_stored_without_its_metadata(
        client, creator_factory, url_name, fmt):
    client.force_login(creator_factory(username="kevin"))
    data = _encoded(_picture(), fmt, exif=_exif(6))
    response = _post(client, url_name, data, fmt)
    assert response.status_code == 201, response.content
    with GenericFile.objects.get().file.open("rb") as handle:
        stored = handle.read()
    _assert_no_metadata(stored, orientation=6 if fmt == "WEBP" else None)
    with Image.open(BytesIO(stored)) as image:
        assert _upright(image).size == (16, 32)


@pytest.mark.django_db(transaction=True)
@pytest.mark.parametrize("url_name", ["uploads_single_public", "uploads_handle"])
@pytest.mark.parametrize("fmt", ["JPEG", "PNG", "WEBP", "GIF"])
def test_other_metadata_is_not_stored_either(
        client, creator_factory, url_name, fmt):
    client.force_login(creator_factory(username="kevin"))
    options = {"comment": b"CameraMaker"} if fmt == "GIF" else {"xmp": XMP}
    data = _encoded(_picture(), fmt, **options)
    if fmt == "PNG":
        data = _after(data, 33, _png_chunk(b"tEXt", b"a\0CameraMaker"))
    assert b"CameraMaker" in data
    response = _post(client, url_name, data, fmt)
    assert response.status_code == 201, response.content
    with GenericFile.objects.get().file.open("rb") as handle:
        stored = handle.read()
    _assert_no_metadata(stored)
    with Image.open(BytesIO(data)) as before, \
            Image.open(BytesIO(stored)) as after:
        assert _same(after.convert("RGB"), before.convert("RGB"))


@pytest.mark.django_db(transaction=True)
@pytest.mark.parametrize("url_name", ["uploads_single_public", "uploads_handle"])
def test_a_jpeg_that_is_cut_short_is_stored_without_its_metadata(
        client, creator_factory, url_name):
    client.force_login(creator_factory(username="kevin"))
    data = _encoded(
        Image.effect_noise((320, 160), 60), "JPEG", exif=_exif(6), xmp=XMP)
    response = _post(client, url_name, data[:len(data) // 2], "JPEG")
    assert response.status_code == 201, response.content
    with GenericFile.objects.get().file.open("rb") as handle:
        stored = handle.read()
    assert b"CameraMaker" not in stored
    with Image.open(BytesIO(stored)) as image:
        assert dict(image.getexif()) == {ORIENTATION: 6}


@pytest.mark.django_db(transaction=True)
@pytest.mark.parametrize("url_name", ["uploads_single_public", "uploads_handle"])
def test_an_image_that_cannot_be_cleaned_gets_a_400_that_says_why(
        client, creator_factory, url_name):
    client.force_login(creator_factory(username="kevin"))
    data = _encoded(_picture(), "JPEG", exif=_exif(1))
    response = _post(
        client, url_name, data[:data.index(b"\xff\xda")], "JPEG")
    assert response.status_code == 400
    assert "could not be removed" in response.json()["detail"]
    assert not GenericFile.objects.exists()


# ---------------------------------------------------------------------------
# Memory
# ---------------------------------------------------------------------------

def test_removal_never_turns_pixels_into_python_objects():
    """
    `tracemalloc` sees Python allocations and not Pillow's bitmap, so what it
    measures is exactly what must not grow with the pixel count: one object
    per pixel of this image is tens of megabytes.
    """
    data = _encoded(Image.new("RGB", (1000, 1000), RED), "JPEG", exif=_exif(6))
    tracemalloc.start()
    try:
        remove_metadata(BytesIO(data))
        _, peak = tracemalloc.get_traced_memory()
    finally:
        tracemalloc.stop()
    assert peak < 1024 * 1024


def _large(fmt, mebibytes):
    """A 63 megapixel image whose encoded pixels take up `mebibytes`."""
    size, filler = (9000, 7000), b"\x55" * (mebibytes * 1024 * 1024)
    if fmt == "PNG":
        plain = _declared(*size)
        return _after(
            plain, 33, _png_chunk(b"tEXt", b"a\0CameraMaker"),
            _png_chunk(b"IDAT", filler))
    if fmt == "JPEG":
        plain = bytearray(_encoded(_picture(), "JPEG", xmp=XMP))
        frame = plain.index(b"\xff\xc0")
        plain[frame + 5:frame + 9] = struct.pack(">HH", *reversed(size))
        return bytes(plain[:-2]) + filler + b"\xff\xd9"
    if fmt == "GIF":
        plain = _encoded(_picture(), "GIF", comment=b"CameraMaker")
        plain = plain[:6] + struct.pack("<HH", *size) + plain[10:-2]
        return plain + b"\xff" * (len(filler) // 256 * 256) + b"\0;"
    # WebP: a lossless picture's size is in its first bytes.
    header = b"\x2f" + struct.pack(
        "<I", (size[0] - 1) | (size[1] - 1) << 14)
    pixels = b"VP8L" + struct.pack("<I", len(filler) + 6) + header + filler
    pixels += b"\0"
    flags = b"VP8X" + struct.pack("<II", 10, 0x04)
    flags += struct.pack("<I", size[0] - 1)[:3]
    flags += struct.pack("<I", size[1] - 1)[:3]
    xmp = b"XMP " + struct.pack("<I", len(XMP)) + XMP + bytes(len(XMP) & 1)
    body = b"WEBP" + flags + pixels + xmp
    return b"RIFF" + struct.pack("<I", len(body)) + body


@pytest.mark.parametrize("fmt", ["JPEG", "PNG", "GIF", "WEBP"])
def test_a_copy_costs_the_same_memory_whatever_the_size(
        fmt, settings, monkeypatch, no_decoding):
    """No bitmap, and only a few blocks of the file at a time."""
    from dj.apps.uploads import image_metadata

    source = BytesIO(_large(fmt, 24))
    # Opening a WebP reads the whole file; that is Pillow's, and not new.
    output = image_metadata._new_file()
    tracemalloc.start()
    try:
        image_metadata._COPIERS[fmt](source, output, 1)
        _, peak = tracemalloc.get_traced_memory()
    finally:
        tracemalloc.stop()
    assert output.tell() > 24 * 1024 * 1024 or fmt == "WEBP"
    output.seek(0)
    assert b"CameraMaker" not in output.read()
    assert peak < 8 * 1024 * 1024
    # And the whole of it, which decides that a copy is what this needs.
    if fmt != "WEBP":
        assert b"CameraMaker" not in remove_metadata(source).read()
