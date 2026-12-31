"""
Metadata removal from HEIC and AVIF.

AVIF files here are encoded and decoded by Pillow. Pillow has no HEIC decoder,
in production either, so HEIC files are put together box by box from made-up
tile data: what is pinned is that every byte a decoder needs is still there,
at the same place, and that nothing else is.
"""
import json
import struct
import tracemalloc
from io import BytesIO

import pytest
from PIL import ExifTags, Image, ImageCms, ImageSequence, UnidentifiedImageError

from django.core.files.uploadedfile import SimpleUploadedFile
from django.urls import reverse

from dj.apps.uploads.heif_metadata import copy_heif
from dj.apps.uploads.icc_profile import colour_only
from dj.apps.uploads.image_metadata import _OutputFile, remove_metadata
from dj.apps.uploads.models import GenericFile

SRGB = ImageCms.ImageCmsProfile(ImageCms.createProfile("sRGB")).tobytes()
SECRET = b"CameraMaker"
XMP = b"<x:xmpmeta><exif:GPSLatitude>35,7.05N CameraMaker</x:xmpmeta>"
EXIF = b"\0\0\0\0MM\0*\0\0\0\x08" + SECRET + bytes(9)


@pytest.fixture(autouse=True)
def _local_media(settings, tmp_path):
    settings.STORAGES = {
        **settings.STORAGES,
        "default": {
            "BACKEND": "django.core.files.storage.FileSystemStorage",
        },
    }
    settings.MEDIA_ROOT = str(tmp_path)


def _strip(data):
    out = remove_metadata(BytesIO(data))
    return None if out is None else out.read()


# ---------------------------------------------------------------------------
# Building files
# ---------------------------------------------------------------------------

def _box(kind, *parts):
    body = b"".join(parts)
    return struct.pack(">I", 8 + len(body)) + kind + body


def _full(kind, version, *parts):
    return _box(kind, bytes([version, 0, 0, 0]), *parts)


def _hdlr(handler):
    return _full(b"hdlr", 0, bytes(4), handler, bytes(12), SECRET + b"\0")


def _infe(item, kind, extra=b"", wide=False):
    number = struct.pack(">I" if wide else ">H", item)
    return _full(
        b"infe", 3 if wide else 2, number, bytes(2), kind,
        SECRET + b"\0" + extra)


TILES = [b"tile-one" * 9, b"tile-two" * 11]
GRID = b"\0\0\0\1\0\x40\0\x20"
PROPERTIES = (
    _box(b"hvcC", b"decoder configuration")
    + _full(b"ispe", 0, struct.pack(">II", 64, 32))
    + _box(b"irot", b"\3")
)


def heic_file(*, wide=False, meta_first=True, tile=b"hvc1", primary=1,
          file_grid=False, method=1, exif_at=None, extra_boxes=b"",
          brand=b"heic", extra_ipco=b"", tiles=TILES, tile_overrun=0):
    """
    A 2 x 1 grid (item 1) of two tiles (2, 3) with EXIF (4), XMP (5) and an
    item of an application's own (6).
    """
    data = [*tiles, EXIF, XMP, SECRET]
    kinds = [
        (1, b"grid", b""), (2, tile, b""), (3, tile, b""),
        (4, b"Exif", b""), (5, b"mime", b"application/rdf+xml\0"),
        (6, b"uri ", b"tag:example.com,2026:CameraMaker\0"),
    ]
    ftyp = _box(b"ftyp", brand, bytes(4), b"mif1", brand)
    number = ">I" if wide else ">H"

    def meta(mdat_body):
        """Extents are absolute, so they need to know where `mdat` is."""
        position, extents = mdat_body, {}
        for item, value in enumerate(data, 2):
            extents[item] = (0, position, len(value))
            position += len(value)
        extents[1] = (method, 0, len(GRID))
        extents[3] = (*extents[3][:2], extents[3][2] + tile_overrun)
        if exif_at is not None:
            extents[4] = (0, extents[exif_at][1] + 4, 8)
        iloc = [b"\x44\x00", struct.pack(number, len(extents))]
        for item, (how, start, length) in sorted(extents.items()):
            iloc.append(
                struct.pack(number, item) + struct.pack(">H", how) + bytes(2)
                + struct.pack(">HII", 1, start, length))
        infos = [_infe(*kind, wide=wide) for kind in kinds]
        count = struct.pack(">I" if wide else ">H", len(infos))
        return _full(
            b"meta", 0,
            _hdlr(b"pict"),
            _full(b"pitm", int(wide), struct.pack(number, primary)),
            _full(b"iinf", int(wide), count, *infos),
            _full(b"iref", int(wide), _box(
                b"dimg", struct.pack(number, 1), b"\0\2",
                struct.pack(number, 2), struct.pack(number, 3)), _box(
                b"cdsc", struct.pack(number, 4), b"\0\1",
                struct.pack(number, 1))),
            _box(b"iprp", _box(
                b"ipco", PROPERTIES,
                _box(b"colr", b"prof", SRGB),
                _box(b"colr", b"nclx", b"\0\1\0\1\0\1\x80"),
                _full(b"udes", 0, b"en\0", SECRET + b"\0"),
                _box(b"uuid", bytes(16), SECRET),
                extra_ipco,
            ), _full(b"ipma", 0, b"\0\0\0\1", b"\0\1\3\1\2\3")),
            _full(b"iloc", 2 if wide else 1, *iloc),
            _box(b"idat", GRID, SECRET),
            _box(b"uuid", bytes(16), SECRET),
        )

    mdat = _box(b"mdat", *data)
    if not meta_first:
        return ftyp + mdat + meta(len(ftyp) + 8) + extra_boxes
    offset = len(ftyp) + len(meta(0)) + 8
    return ftyp + meta(offset) + mdat + extra_boxes


def _differences(before, after):
    """`before` with every byte that `after` changed as a dot."""
    assert len(after) <= len(before)
    return bytes(
        old if old == new else 0x2E
        for old, new in zip(before, after, strict=False))


# ---------------------------------------------------------------------------
# Still images
# ---------------------------------------------------------------------------

@pytest.mark.parametrize("options", [
    {}, {"wide": True}, {"meta_first": False}, {"brand": b"avif"},
], ids=str)
def test_only_the_picture_is_left_and_nothing_has_moved(options):
    source = heic_file(**options)
    assert source.count(SECRET) == 15

    stored = _strip(source)

    assert len(stored) == len(source)
    assert SECRET not in stored
    assert b"rdf+xml" not in stored
    assert b"example.com" not in stored
    # The EXIF block is gone whole, not only the text in it.
    assert EXIF[4:12] in source
    assert EXIF[4:12] not in stored
    changed = _differences(source, stored)
    for part in (*TILES, PROPERTIES, b"nclx\0\1\0\1\0\1\x80",
                 _box(b"idat", GRID, SECRET)[:16]):
        assert part in changed
    for kind in (b"pitm", b"iloc", b"iref", b"ipma"):
        at = source.index(kind) - 4
        length = struct.unpack(">I", source[at:at + 4])[0]
        assert stored[at:at + length] == source[at:at + length]
    at = source.index(b"colrprof") + 8
    assert stored[at:at + len(SRGB)] == colour_only(SRGB)
    # Items and boxes keep their number; the ones left out are renamed.
    assert stored.count(b"infe") == 6
    assert not {b"Exif", b"mime", b"uuid", b"udes"} & {
        stored[at:at + 4] for at in range(len(stored))}


def test_a_second_pass_changes_nothing():
    assert _strip(_strip(heic_file())) is None


def test_boxes_after_the_picture_are_removed():
    """A phone's motion photo has a video there, with metadata of its own."""
    video = _box(b"mpvd", _box(b"ftyp", b"mp42"), SECRET * 1000)
    assert _strip(heic_file(extra_boxes=video)) == _strip(heic_file())
    # Neither has a trailer to be a box.
    assert _strip(heic_file(extra_boxes=b"\0\0\0\1SEFT")) == _strip(heic_file())
    assert _strip(heic_file(extra_boxes=b"\0\0\0\2SEFT" + SECRET)) \
        == _strip(heic_file())


def test_a_box_before_the_picture_is_blanked():
    source = heic_file(
        meta_first=False, extra_boxes=_box(b"uuid", bytes(16), SECRET))
    source += _box(b"mdat", SECRET)
    stored = _strip(source)
    assert len(stored) == len(source)
    assert SECRET not in stored
    assert b"uuid" not in stored


def test_a_damaged_profile_is_blanked():
    stored = _strip(heic_file(extra_ipco=_box(b"colr", b"rICC", SECRET * 20)))
    assert SECRET not in stored
    assert b"rICC" not in stored


def _without(source, kind):
    """`source` with the first box of a kind renamed."""
    return source.replace(kind, b"skip", 1)


@pytest.mark.parametrize("source,reason", [
    (_box(b"ftyp", b"heic", bytes(4), b"mif1"), "no picture"),
    (_without(heic_file(), b"meta"), "no picture"),
    (_without(heic_file(), b"pitm"), "no picture"),
    (_without(heic_file(), b"iinf"), "unsupported item type"),
    (heic_file().replace(b"pict", b"meta", 1), "not an image file"),
    # Items that are files with metadata of their own.
    (heic_file(tile=b"jpeg"), "unsupported item type"),
    (heic_file(primary=4), "unsupported item type"),
    (heic_file(method=2), "unsupported item location"),
    (heic_file(exif_at=2), "shares its bytes"),
    # Picture data in a box that is not kept, and frames in fragments.
    (heic_file().replace(b"mdat", b"imda"), "outside of a data box"),
    (heic_file(extra_boxes=_box(b"moof")), "unsupported fragments"),
    (heic_file(tiles=[b"", b"tile"]), "unknown length"),
    (heic_file()[:300], "past the end of the file"),
    (heic_file()[:-1], "past the end of the file"),
    (heic_file(meta_first=False)[:-1], "past the end of the file"),
    (heic_file(extra_boxes=b"\0\0\0\x09free"), "past the end of the file"),
    # A tile that goes on past its box, into what is behind it.
    (heic_file(tile_overrun=1000, extra_boxes=_box(b"mdat", bytes(2000))),
     "outside of a data box"),
    (heic_file() + heic_file(), "unusable meta box"),
    # A box that says it is longer than the one it is in, or endless.
    (heic_file().replace(b"\x1dhvcC", b"\xffhvcC"), "malformed box"),
    (heic_file().replace(b"\x1dhvcC", b"\x00hvcC"), "malformed box"),
    (heic_file(extra_boxes=_box(b"free") * 1001 + _box(b"mdat")),
     "too many boxes"),
])
def test_a_file_laid_out_in_another_way_is_refused(source, reason):
    with pytest.raises(ValueError, match=reason):
        remove_metadata(BytesIO(source))


def test_a_large_header_is_refused_unread():
    source = heic_file(extra_ipco=_box(b"hvcC", bytes(5 * 1024 * 1024)))
    with pytest.raises(ValueError, match="unusable meta box"):
        remove_metadata(BytesIO(source))


# ---------------------------------------------------------------------------
# AVIF, decoded
# ---------------------------------------------------------------------------

def _frames(data):
    with Image.open(BytesIO(data)) as image:
        return [
            (frame.convert("RGBA").tobytes(), frame.info.get("duration"))
            for frame in ImageSequence.Iterator(image)
        ]


def _avif(image):
    exif = Image.Exif()
    exif[ExifTags.Base.Make] = SECRET.decode()
    exif[ExifTags.Base.Orientation] = 6
    exif.get_ifd(ExifTags.IFD.GPSInfo)[ExifTags.GPS.GPSLatitude] = (
        35.0, 7.0, 3.0)
    out = BytesIO()
    image.save(out, "AVIF", exif=exif, xmp=XMP, icc_profile=SRGB)
    return out.getvalue()


def _picture(mode="RGB"):
    image = Image.linear_gradient("L").resize((64, 32))
    channels = [image, image.transpose(Image.Transpose.ROTATE_180),
                Image.radial_gradient("L").resize((64, 32)), image]
    return Image.merge(mode, channels[:len(mode)])


@pytest.mark.parametrize("mode", ["RGB", "RGBA"])
def test_an_avif_keeps_its_pixels_and_its_orientation(mode):
    source = _avif(_picture(mode))
    assert SECRET in source

    stored = _strip(source)

    assert SECRET not in stored
    assert _frames(stored) == _frames(source)
    with Image.open(BytesIO(stored)) as image:
        assert image.mode == mode
        assert "xmp" not in image.info
        assert image.info["icc_profile"] == colour_only(SRGB)
        # Pillow makes this one up from the file's own rotation.
        assert dict(image.getexif()) == {ExifTags.Base.Orientation: 6}


@pytest.mark.parametrize("mode", ["RGB", "RGBA"])
def test_an_avif_sequence_keeps_every_frame(mode):
    picture, source = _picture(mode), BytesIO()
    # Without EXIF: Pillow 13.0.0 can crash writing it to a sequence.
    picture.save(
        source, "AVIF", save_all=True, duration=[100, 200, 300],
        append_images=[picture.rotate(90), picture.rotate(180)])
    source = source.getvalue()
    assert b"moov" in source

    stored = _strip(source)

    assert len(_frames(source)) == 3
    assert _frames(stored) == _frames(source)
    assert _strip(stored) is None


# ---------------------------------------------------------------------------
# Image sequences
# ---------------------------------------------------------------------------

FRAMES = [b"frame-1", b"frame--2", b"frame---3", b"frame----4", b"frame-----5"]


def _sample_tables(offsets, *, wide, sizes=None):
    """Five samples in three chunks, of 2, 2 and 1."""
    sizes = sizes or [len(frame) for frame in FRAMES]
    return (
        _full(b"stsz", 0, struct.pack(">II5I", 0, 5, *sizes)),
        _full(b"stsc", 0, struct.pack(">I6I", 2, 1, 2, 1, 3, 1, 1)),
        _full(b"co64" if wide else b"stco", 0, struct.pack(
            ">I3Q" if wide else ">I3I", 3, *offsets)),
    )


def _track(handler, offsets, **options):
    entry = _box(
        b"hvc1", bytes(42), SECRET, bytes(32 - len(SECRET)), bytes(4),
        _box(b"hvcC", b"decoder configuration"),
        _box(b"colr", b"prof", SRGB), _box(b"uuid", bytes(16), SECRET))
    return _box(
        b"trak",
        _full(b"tkhd", 0, SECRET[:8], bytes(72)),
        _box(b"mdia",
             _full(b"mdhd", 1, SECRET + SECRET[:5], bytes(16)),
             _hdlr(handler),
             _box(b"minf", _box(
                 b"stbl", _full(b"stsd", 0, b"\0\0\0\1", entry),
                 *_sample_tables(offsets, **options)))),
        _box(b"udta", SECRET))


def heic_sequence(*, wide=False, brand=b"hevc", **options):
    ftyp = _box(b"ftyp", brand, bytes(4), b"msf1", brand)
    chunks = [
        b"".join(FRAMES[:2]), b"".join(FRAMES[2:4]), FRAMES[4]]
    samples = [b"timed metadata"[:len(frame)] for frame in FRAMES]
    others = [
        b"".join(samples[:2]), b"".join(samples[2:4]), samples[4]]
    mdat, offsets, other_offsets = b"", [], []
    start = len(ftyp) + 8
    for chunk, other in zip(chunks, others, strict=True):
        mdat += SECRET
        offsets.append(start + len(mdat))
        mdat += chunk
        other_offsets.append(start + len(mdat))
        mdat += other
    return ftyp + _box(b"mdat", mdat) + _box(
        b"moov",
        _full(b"mvhd", 0, SECRET[:8], bytes(88)),
        _track(b"meta", other_offsets, wide=wide,
               sizes=[len(sample) for sample in samples]),
        _track(b"pict", offsets, wide=wide, **options),
        _box(b"udta", SECRET),
        _full(b"meta", 0, _hdlr(b"mdta"), SECRET),
    )


@pytest.mark.parametrize("wide", [False, True])
def test_a_sequence_keeps_its_frames_only(wide):
    source = heic_sequence(wide=wide)

    stored = _strip(source)

    assert len(stored) == len(source)
    assert SECRET not in stored
    assert SECRET[:5] not in stored
    assert b"timed" not in stored
    for frame in FRAMES:
        assert stored.index(frame) == source.index(frame)
    # The picture's track, the second of two, is described as it was.
    for kind in (b"stsz", b"stsc", b"co64" if wide else b"stco", b"hvcC"):
        at = source.rindex(kind) - 4
        length = struct.unpack(">I", source[at:at + 4])[0]
        assert stored[at:at + length] == source[at:at + length]
        assert stored.count(kind) == 1
    assert _strip(stored) is None


def test_a_sequence_with_damaged_tables_is_refused():
    source = heic_sequence()
    at = source.rindex(b"stsz") + 12
    damaged = source[:at] + b"\xff\xff\xff\xff" + source[at + 4:]
    with pytest.raises(ValueError, match="ends early"):
        remove_metadata(BytesIO(damaged))
    with pytest.raises(ValueError, match="unsupported sample table"):
        remove_metadata(BytesIO(source.replace(b"stsz", b"stz2")))


# ---------------------------------------------------------------------------
# Through the upload views
# ---------------------------------------------------------------------------

def _post(client, url_name, data, extension):
    file = SimpleUploadedFile(
        f"photo.{extension}", data, content_type=f"image/{extension}")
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
def test_a_heic_is_stored_without_metadata_or_a_decoder(
        client, creator_factory, url_name):
    data = heic_file()
    with pytest.raises(UnidentifiedImageError):
        Image.open(BytesIO(data))
    client.force_login(creator_factory(username="kevin"))
    response = _post(client, url_name, data, "heic")
    assert response.status_code == 201, response.content
    row = GenericFile.objects.get()
    assert row.mime_type == "image/heic"
    with row.file.open("rb") as handle:
        assert handle.read() == _strip(data)


@pytest.mark.django_db(transaction=True)
def test_an_avif_is_stored_without_metadata(client, creator_factory):
    data = _avif(_picture())
    client.force_login(creator_factory(username="kevin"))
    response = _post(client, "uploads_single_public", data, "avif")
    assert response.status_code == 201, response.content
    with GenericFile.objects.get().file.open("rb") as handle:
        stored = handle.read()
    assert SECRET not in stored
    assert _frames(stored) == _frames(data)


@pytest.mark.django_db(transaction=True)
@pytest.mark.parametrize("url_name", ["uploads_single_public", "uploads_handle"])
@pytest.mark.parametrize("extension", ["heic", "avif"])
def test_one_that_cannot_be_cleaned_gets_a_400_that_says_why(
        client, creator_factory, url_name, extension):
    client.force_login(creator_factory(username="kevin"))
    data = heic_file(brand=extension.encode(), exif_at=2)
    response = _post(client, url_name, data, extension)
    assert response.status_code == 400
    assert "could not be removed" in response.json()["detail"]
    assert not GenericFile.objects.exists()


# ---------------------------------------------------------------------------
# Memory
# ---------------------------------------------------------------------------

@pytest.mark.parametrize("meta_first", [True, False])
def test_the_cost_does_not_grow_with_the_file(settings, meta_first):
    size = 24 * 1024 * 1024
    source = BytesIO(heic_file(
        meta_first=meta_first,
        tiles=[b"\x55" * (size // 2), b"\xaa" * (size // 2)],
        extra_boxes=_box(b"free", bytes(size)) + _box(b"mdat")))
    output = _OutputFile(len(source.getvalue()))
    tracemalloc.start()
    try:
        copy_heif(source, output)
        _, peak = tracemalloc.get_traced_memory()
    finally:
        tracemalloc.stop()
    assert output.tell() == len(source.getvalue())
    assert peak < 8 * 1024 * 1024
