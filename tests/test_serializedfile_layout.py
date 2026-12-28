"""Regression tests for Unity 6 SerializedFile.save() layout preservation.

These tests build minimal synthetic SerializedFiles (no type trees) so they stay
self-contained and do not depend on proprietary Unity 6 asset samples.
"""

from __future__ import annotations

from typing import List, Optional, Sequence, Tuple

import pytest

from UnityPy.enums import BuildTarget
from UnityPy.files.SerializedFile import SerializedFile
from UnityPy.streams import EndianBinaryReader, EndianBinaryWriter

# (path_id, type_id/class_id, payload)
ObjectSpec = Tuple[int, int, bytes]


def _align(value: int, alignment: int) -> int:
    return (value + alignment - 1) & ~(alignment - 1)


def _write_type(meta: EndianBinaryWriter, class_id: int, version: int) -> None:
    meta.write_int(class_id)
    if version >= 16:
        meta.write_boolean(False)  # is_stripped_type
    if version >= 17:
        meta.write_short(-1)  # script_type_index
    if version >= 13:
        # MonoBehaviour (114) stores an extra script_id Hash128 before old_type_hash
        if (version < 16 and class_id < 0) or (version >= 16 and class_id == 114):
            meta.write_bytes(b"\0" * 16)  # script_id
        meta.write_bytes(b"\0" * 16)  # old_type_hash


def _write_object_info(
    meta: EndianBinaryWriter,
    version: int,
    path_id: int,
    rel_offset: int,
    size: int,
    type_id: int,
) -> None:
    if version >= 14:
        meta.align_stream()
        meta.write_long(path_id)
    else:
        meta.write_int(path_id)

    if version >= 22:
        meta.write_long(rel_offset)
    else:
        meta.write_u_int(rel_offset)

    meta.write_u_int(size)
    meta.write_int(type_id)

    if version < 16:
        meta.write_u_short(type_id)


def build_serialized_file(
    *,
    version: int,
    unity_version: str,
    objects: Sequence[ObjectSpec],
    object_alignment: int = 8,
    data_offset: Optional[int] = None,
    trailing: bytes = b"",
    # physical data order; defaults to table order
    data_order: Optional[Sequence[int]] = None,
    # object-table order; defaults to `objects` order
    table_order: Optional[Sequence[int]] = None,
    endian: str = "<",
) -> bytes:
    """Build a minimal SerializedFile with controllable layout knobs."""
    if version < 14:
        raise ValueError("builder supports version >= 14")

    by_id = {path_id: (type_id, payload) for path_id, type_id, payload in objects}
    table_ids: List[int] = list(table_order) if table_order is not None else [o[0] for o in objects]
    phys_ids: List[int] = list(data_order) if data_order is not None else list(table_ids)

    # Lay out object payloads first so relative offsets are known.
    data = EndianBinaryWriter(endian=endian)
    placed = {}
    for path_id in phys_ids:
        data.align_stream(object_alignment)
        type_id, payload = by_id[path_id]
        placed[path_id] = (data.Position, len(payload), type_id)
        data.write(payload)
    if trailing:
        data.write(trailing)
    data_bytes = data.bytes

    # Unique types in first-seen table order.
    type_ids: List[int] = []
    type_index = {}
    for path_id in table_ids:
        type_id = by_id[path_id][0]
        if type_id not in type_index:
            type_index[type_id] = len(type_ids)
            type_ids.append(type_id)

    meta = EndianBinaryWriter(endian=endian)
    meta.write_string_to_null(unity_version)
    meta.write_int(int(BuildTarget.Android))
    meta.write_boolean(False)  # disable type tree
    meta.write_int(len(type_ids))
    for class_id in type_ids:
        _write_type(meta, class_id, version)

    meta.write_int(len(table_ids))
    for path_id in table_ids:
        rel, size, type_id = placed[path_id]
        _write_object_info(meta, version, path_id, rel, size, type_index[type_id])

    if version >= 11:
        meta.write_int(0)  # script types
    meta.write_int(0)  # externals
    if version >= 20:
        meta.write_int(0)  # ref types
    if version >= 26:
        meta.write_int(0)  # shared subtrees
    if version >= 5:
        meta.write_string_to_null("")

    meta_bytes = meta.bytes
    metadata_size = len(meta_bytes)

    header_size = 16 + (4 if version < 22 else 4 + 28)
    min_data_offset = _align(header_size + metadata_size, 16)
    if data_offset is None:
        data_offset = min_data_offset
    elif data_offset < min_data_offset:
        raise ValueError(f"data_offset {data_offset} < minimum {min_data_offset}")

    file_size = data_offset + len(data_bytes)

    out = EndianBinaryWriter(endian=">")  # header ints are big-endian by convention in writer
    # SerializedFile headers are written with the default writer endian (big);
    # match save()'s EndianBinaryWriter() which defaults to ">".
    if version < 22:
        out.write_u_int(metadata_size)
        out.write_u_int(file_size)
        out.write_u_int(version)
        out.write_u_int(data_offset)
        out.write_boolean(endian == ">")
        out.write_bytes(b"\0\0\0")
    else:
        out.write_u_int(0)
        out.write_u_int(0)
        out.write_u_int(version)
        out.write_u_int(0)
        out.write_boolean(endian == ">")
        out.write_bytes(b"\0\0\0")
        out.write_u_int(metadata_size)
        out.write_long(file_size)
        out.write_long(data_offset)
        out.write_long(0)

    out.write_bytes(meta_bytes)
    if data_offset > out.Length:
        out.write(b"\0" * (data_offset - out.Length))
    out.write_bytes(data_bytes)
    return out.bytes


def load_sf(data: bytes) -> SerializedFile:
    return SerializedFile(EndianBinaryReader(data), name="test")


def object_rel_offsets(sf: SerializedFile) -> List[int]:
    do = sf.header.data_offset
    return [sf.objects[pid].byte_start - do for pid in sf._orig_object_order]


# ---------------------------------------------------------------------------
# Alignment detection & preservation
# ---------------------------------------------------------------------------


@pytest.mark.parametrize(
    "alignment,unity_version",
    [
        (8, "6000.2.7f2"),
        (16, "6000.2.7f2"),
        (8, "2019.3.0f1"),
    ],
)
def test_detect_object_alignment(alignment: int, unity_version: str):
    # Two objects where the second start distinguishes 8 vs 16:
    # first size 1 -> need8=8, need16=16.
    raw = build_serialized_file(
        version=22 if unity_version.startswith("6000") else 21,
        unity_version=unity_version,
        objects=[
            (2, 28, b"A"),
            (1, 28, b"BBBB"),
        ],
        object_alignment=alignment,
    )
    sf = load_sf(raw)
    assert sf._object_alignment == alignment
    assert sf._get_object_alignment() == alignment


@pytest.mark.parametrize("alignment", [8, 16])
def test_roundtrip_preserves_alignment_unchanged(alignment: int):
    raw = build_serialized_file(
        version=22,
        unity_version="6000.3.27f1",
        objects=[
            (10, 28, b"X"),
            (20, 28, b"YYYYYYYY"),
            (5, 114, b"mono"),
        ],
        object_alignment=alignment,
        # table order != path_id sort order
        table_order=[10, 20, 5],
    )
    sf = load_sf(raw)
    assert sf._get_object_alignment() == alignment
    saved = sf.save()
    assert saved == raw

    sf2 = load_sf(saved)
    assert sf2._get_object_alignment() == alignment
    assert list(sf2.objects.keys()) == [10, 20, 5]


@pytest.mark.parametrize("alignment", [8, 16])
def test_modified_object_size_relayout_uses_detected_alignment(alignment: int):
    raw = build_serialized_file(
        version=22,
        unity_version="6000.2.7f2",
        objects=[
            (1, 28, b"A"),
            (2, 28, b"B"),
        ],
        object_alignment=alignment,
    )
    sf = load_sf(raw)
    assert sf._get_object_alignment() == alignment

    # Grow first object so keep_layout becomes False and save re-packs.
    sf.objects[1].set_raw_data(b"A" * 3)
    saved = sf.save()
    sf2 = load_sf(saved)

    offsets = sorted(o.byte_start - sf2.header.data_offset for o in sf2.objects.values())
    # First object at 0; second must land on the chosen alignment after size 3.
    assert offsets[0] == 0
    assert offsets[1] == _align(3, alignment)
    assert sf2._get_object_alignment() == alignment


# ---------------------------------------------------------------------------
# data_offset padding
# ---------------------------------------------------------------------------


def test_preserve_data_offset_padding_unchanged_layout():
    raw = build_serialized_file(
        version=22,
        unity_version="6000.2.7f2",
        objects=[(1, 28, b"payload")],
        object_alignment=8,
        data_offset=4096,
    )
    sf = load_sf(raw)
    assert sf.header.data_offset == 4096
    assert sf._orig_data_offset == 4096
    saved = sf.save()
    assert saved == raw
    assert load_sf(saved).header.data_offset == 4096


def test_preserve_data_offset_when_metadata_size_unchanged_after_edit():
    # Editing object *content* of the same size keeps metadata size identical,
    # so the 4096-byte data_offset padding must still be preserved.
    raw = build_serialized_file(
        version=22,
        unity_version="6000.2.7f2",
        objects=[(1, 28, b"ABCDEFGH")],
        object_alignment=16,
        data_offset=4096,
    )
    sf = load_sf(raw)
    sf.objects[1].set_raw_data(b"abcdefgh")  # same length
    saved = sf.save()
    sf2 = load_sf(saved)
    assert sf2.header.data_offset == 4096
    assert sf2.objects[1].get_raw_data() == b"abcdefgh"


# ---------------------------------------------------------------------------
# Trailing bytes
# ---------------------------------------------------------------------------


def test_preserve_trailing_bytes_on_unchanged_layout():
    trailing = b"\xde\xad\xbe\xef\x00\x01\x02\x03"
    raw = build_serialized_file(
        version=22,
        unity_version="6000.2.7f2",
        objects=[(1, 28, b"OBJ")],
        object_alignment=8,
        trailing=trailing,
    )
    sf = load_sf(raw)
    assert sf._orig_trailing == trailing
    saved = sf.save()
    assert saved == raw
    assert saved.endswith(trailing)


# ---------------------------------------------------------------------------
# Object-table order vs physical data order
# ---------------------------------------------------------------------------


def test_preserve_distinct_table_and_physical_order():
    # Table order: 3, 1, 2
    # Physical order: 2, 3, 1  (not sorted by path_id, not table order)
    payloads = {
        1: b"one-one",
        2: b"two",
        3: b"three!!",
    }
    raw = build_serialized_file(
        version=22,
        unity_version="6000.3.27f1",
        objects=[(pid, 28, payloads[pid]) for pid in (3, 1, 2)],
        object_alignment=16,
        table_order=[3, 1, 2],
        data_order=[2, 3, 1],
    )
    sf = load_sf(raw)
    assert sf._orig_object_order == [3, 1, 2]
    assert sf._orig_data_order == [2, 3, 1]

    # Physical starts must follow data_order.
    do = sf.header.data_offset
    assert [sf.objects[pid].byte_start for pid in (2, 3, 1)] == sorted(o.byte_start for o in sf.objects.values())
    assert sf.objects[2].byte_start - do == 0

    saved = sf.save()
    assert saved == raw

    sf2 = load_sf(saved)
    assert list(sf2.objects.keys()) == [3, 1, 2]
    assert sf2._orig_data_order == [2, 3, 1]
    for pid, payload in payloads.items():
        assert sf2.objects[pid].get_raw_data() == payload


def test_added_object_appends_without_dropping_original_order():
    raw = build_serialized_file(
        version=22,
        unity_version="6000.2.7f2",
        objects=[(5, 28, b"keep"), (1, 28, b"also")],
        object_alignment=8,
        table_order=[5, 1],
    )
    sf = load_sf(raw)
    # Clone an existing reader into a new path_id via set_raw_data on a shallow copy path:
    # simplest: mutate objects dict with a duplicated ObjectReader-like entry by reusing write path.
    from copy import copy

    new_obj = copy(sf.objects[5])
    new_obj.path_id = 99
    new_obj.data = b"new-object-data"
    new_obj.byte_size = len(new_obj.data)
    sf.objects[99] = new_obj
    sf.mark_changed()

    saved = sf.save()
    sf2 = load_sf(saved)
    assert list(sf2.objects.keys()) == [5, 1, 99]
    assert sf2.objects[99].get_raw_data() == b"new-object-data"


def test_removed_object_keeps_remaining_table_order():
    raw = build_serialized_file(
        version=22,
        unity_version="6000.2.7f2",
        objects=[(7, 28, b"a"), (3, 28, b"b"), (9, 28, b"c")],
        object_alignment=16,
        table_order=[7, 3, 9],
        data_order=[9, 7, 3],
    )
    sf = load_sf(raw)
    del sf.objects[3]
    sf.mark_changed()
    saved = sf.save()
    sf2 = load_sf(saved)
    assert list(sf2.objects.keys()) == [7, 9]


# ---------------------------------------------------------------------------
# Older SerializedFile versions must not regress
# ---------------------------------------------------------------------------


def test_v21_roundtrip_byte_identical():
    raw = build_serialized_file(
        version=21,
        unity_version="2019.3.0f1",
        objects=[
            (100, 28, b"tex"),
            (50, 1, b"gameobject-data"),
        ],
        object_alignment=8,
        table_order=[100, 50],
    )
    sf = load_sf(raw)
    assert sf.header.version == 21
    assert sf._get_object_alignment() == 8
    assert sf.save() == raw


def test_empty_object_list_saves():
    raw = build_serialized_file(
        version=22,
        unity_version="6000.2.7f2",
        objects=[],
        object_alignment=8,
    )
    sf = load_sf(raw)
    assert sf.objects == {}
    saved = sf.save()
    sf2 = load_sf(saved)
    assert sf2.objects == {}
    assert sf2.header.version == 22
