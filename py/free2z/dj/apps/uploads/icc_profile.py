"""
Reduce an ICC colour profile to the numbers that decide colour.

A profile made by a camera, scanner or display calibration can also name the
device, its serial number, its owner and the date. `colour_only` keeps the
tags a colour engine computes with and blanks everything else.
"""

_HEADER_BYTES = 128
_TAG_BYTES = 12
# Real profiles have up to a few dozen.
_MAX_TAGS = 200

_COLOUR_TAGS = frozenset({
    b'wtpt', b'bkpt', b'chad', b'cicp', b'lumi', b'gamt', b'chrm',
    b'rXYZ', b'gXYZ', b'bXYZ', b'rTRC', b'gTRC', b'bTRC', b'kTRC',
    b'A2B0', b'A2B1', b'A2B2', b'A2B3', b'B2A0', b'B2A1', b'B2A2', b'B2A3',
    b'D2B0', b'D2B1', b'D2B2', b'D2B3', b'B2D0', b'B2D1', b'B2D2', b'B2D3',
    b'rig0', b'rig2',
})
# The two text tags every profile must have. They stay, empty.
_REQUIRED_TEXT_TAGS = frozenset({b'desc', b'cprt'})
# The least that makes each text type valid; the rest of the tag is zeros.
_EMPTY_TEXT = {
    b'desc': b'desc\0\0\0\0\0\0\0\x01',  # an ASCII string of one NUL
    b'mluc': b'mluc\0\0\0\0\0\0\0\0\0\0\0\x0c',  # no translations
    b'text': b'text\0\0\0\0',
}


def colour_only(profile: bytes) -> bytes | None:
    """
    `profile` with only its colour data, or None if it is not a valid profile.

    The result has the same length and every tag stays at its offset, so it
    can replace the original inside a file whose layout must not change.
    """
    size = int.from_bytes(profile[:4], 'big')
    if (len(profile) < _HEADER_BYTES + 4 or profile[36:40] != b'acsp'
            or not _HEADER_BYTES + 4 <= size <= len(profile)):
        return None
    count = int.from_bytes(profile[128:132], 'big')
    if count > min(_MAX_TAGS, (size - _HEADER_BYTES - 4) // _TAG_BYTES):
        return None

    output = bytearray(len(profile))
    # Version, class and colour spaces; signature; flags; intent and
    # illuminant. The gaps are the maker, model, creator and profile ID.
    for start, end in ((0, 4), (8, 24), (36, 40), (44, 48), (64, 80)):
        output[start:end] = profile[start:end]
    # A creation date has to be a real one: midnight, 1 January 2000.
    output[24:36] = bytes.fromhex('07d0 0001 0001 0000 0000 0000')

    table = {}
    for index in range(count):
        position = 132 + index * _TAG_BYTES
        entry = profile[position:position + _TAG_BYTES]
        kind = entry[:4]
        start = int.from_bytes(entry[4:8], 'big')
        end = start + int.from_bytes(entry[8:12], 'big')
        if kind in table or (
                kind not in _COLOUR_TAGS and kind not in _REQUIRED_TEXT_TAGS):
            continue
        if not _HEADER_BYTES + 4 + count * _TAG_BYTES <= start <= end <= size:
            return None
        if kind in _COLOUR_TAGS:
            output[start:end] = profile[start:end]
        else:
            empty = _EMPTY_TEXT.get(profile[start:start + 4])
            if empty is None or len(empty) > end - start:
                continue
            output[start:start + len(empty)] = empty
        table[kind] = entry
    output[128:132] = len(table).to_bytes(4, 'big')
    output[132:132 + len(table) * _TAG_BYTES] = b''.join(
        table.values())
    return bytes(output)
