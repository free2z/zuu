"""
Metadata removal and the pixel bound on uploaded images.

Three things are pinned here: a stored photo is the right way up and carries
no location, whatever else the file relied on to render (colour profile,
transparency, animation) is still there, and an image past
`UPLOAD_MAX_IMAGE_PIXELS` is refused from its header, before any pixels are
decoded. The memory test keeps the cost of an ordinary photo a small multiple
of its bitmap.
"""
import json
import struct
import tracemalloc
import zlib
from io import BytesIO

import pytest
from PIL import ExifTags, Image, ImageChops, ImageCms, ImageOps, ImageSequence

from django.core.files.uploadedfile import SimpleUploadedFile
from django.urls import reverse

from dj.apps.kyc.validation import IDENTITY_PHOTO_TYPES, validate_kyc_upload
from dj.apps.uploads.image_metadata import remove_exif_data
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
    out = remove_exif_data(BytesIO(data))
    return None if out is None else out.getvalue()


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
        assert not {"xmp", "XML:com.adobe.xmp", "comment"} & image.info.keys()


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
        assert image.info["icc_profile"] == SRGB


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


@pytest.mark.parametrize("fmt", ["JPEG", "PNG", "WEBP"])
def test_a_file_without_exif_is_stored_as_it_came(fmt):
    assert _strip(_encoded(_picture(), fmt)) is None


def test_a_multi_picture_jpeg_keeps_only_the_photo():
    stored = _strip(_encoded(
        _picture(), "MPO", save_all=True, append_images=[_picture("L")],
        exif=_exif(6)))
    _assert_no_metadata(stored)
    with Image.open(BytesIO(stored)) as image:
        assert (image.format, image.size) == ("JPEG", (16, 32))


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
        remove_exif_data(BytesIO(_encoded(_picture(), "PNG", exif=_exif(6))))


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
        remove_exif_data(BytesIO(data))
        _, peak = tracemalloc.get_traced_memory()
    finally:
        tracemalloc.stop()
    assert peak < 1024 * 1024
