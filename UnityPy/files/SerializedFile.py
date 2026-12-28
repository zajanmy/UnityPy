from __future__ import annotations

from ntpath import basename
from typing import TYPE_CHECKING, Dict, List, Optional, Tuple

from attrs import define

from .. import config
from ..enums import BuildTarget, ClassIDType
from ..helpers.ContainerHelper import ContainerHelper
from ..helpers.Tpk import get_common_strings
from ..helpers.TypeTreeNode import TypeTreeNode, TypeTreeNodeInfoHandler
from ..helpers.UnityVersion import UnityVersion
from ..streams import EndianBinaryWriter
from . import BundleFile, File
from .ObjectReader import ObjectReader

if TYPE_CHECKING:
    from ..classes import AssetBundle, Object
    from ..files import ObjectReader
    from ..streams.EndianBinaryReader import EndianBinaryReader


@define(slots=True)
class SerializedFileHeader:
    metadata_size: int
    file_size: int
    version: int
    data_offset: int
    endian: str
    reserved: bytes

    def __init__(self, reader: EndianBinaryReader):
        (
            self.metadata_size,
            self.file_size,
            self.version,
            self.data_offset,
        ) = reader.read_u_int_array(4)


@define(slots=True)
class LocalSerializedObjectIdentifier:  # script type
    local_serialized_file_index: int
    local_identifier_in_file: int

    def __init__(self, header: SerializedFileHeader, reader: EndianBinaryReader):
        self.local_serialized_file_index = reader.read_int()
        if header.version < 14:
            self.local_identifier_in_file = reader.read_int()
        else:
            reader.align_stream()
            self.local_identifier_in_file = reader.read_long()

    def write(self, header: SerializedFileHeader, writer: EndianBinaryWriter):
        writer.write_int(self.local_serialized_file_index)
        if header.version < 14:
            writer.write_int(self.local_identifier_in_file)
        else:
            writer.align_stream()
            writer.write_long(self.local_identifier_in_file)


@define(slots=True)
class FileIdentifier:  # external
    path: str
    temp_empty: Optional[str] = None
    guid: Optional[bytes] = None
    type: Optional[int] = None
    # enum { kNonAssetType = 0, kDeprecatedCachedAssetType = 1, kSerializedAssetType = 2, kMetaAssetType = 3 };

    @property
    def name(self):
        return basename(self.path)

    def __repr__(self):
        return f"<{self.__class__.__name__}({self.path})>"

    def __init__(self, header: SerializedFileHeader, reader: EndianBinaryReader):
        if header.version >= 6:
            self.temp_empty = reader.read_string_to_null()
        if header.version >= 5:
            self.guid = reader.read_bytes(16)
            self.type = reader.read_int()
        self.path = reader.read_string_to_null()

    def write(self, header: SerializedFileHeader, writer: EndianBinaryWriter):
        if header.version >= 6:
            assert self.temp_empty is not None
            writer.write_string_to_null(self.temp_empty)
        if header.version >= 5:
            assert self.guid is not None and self.type is not None
            writer.write_bytes(self.guid)
            writer.write_int(self.type)
        writer.write_string_to_null(self.path)


@define(slots=True, init=False)
class SerializedType:
    class_id: int
    is_stripped_type: Optional[bool] = None
    script_type_index: int = -1
    script_id: Optional[bytes] = None  # Hash128
    old_type_hash: Optional[bytes] = None  # Hash128
    node: Optional[TypeTreeNode] = None
    # ref type
    m_ClassName: Optional[str] = None
    m_NameSpace: Optional[str] = None
    m_AssemblyName: Optional[str] = None
    # 21+
    type_dependencies: Optional[Tuple[int, ...]] = None
    # 23+
    node_info_handler: Optional[TypeTreeNodeInfoHandler] = None

    def __init__(
        self,
        reader: EndianBinaryReader,
        serialized_file: SerializedFile,
        is_ref_type: bool,
    ):
        version = serialized_file.header.version
        self.class_id = reader.read_int()
        self.__attrs_init__(self.class_id)

        if version >= 16:
            self.is_stripped_type = reader.read_boolean()

        if version >= 17:
            self.script_type_index = reader.read_short()

        if version >= 13:
            if (
                (is_ref_type and self.script_type_index >= 0)
                or (version < 16 and self.class_id < 0)
                or (version >= 16 and self.class_id == 114)
            ):
                self.script_id = reader.read_bytes(16)
            self.old_type_hash = reader.read_bytes(16)

        if serialized_file._enable_type_tree:
            if version >= 23:
                self.node_info_handler = TypeTreeNodeInfoHandler.from_reader(reader)
                if self.node_info_handler.info is not None:
                    self.node = self.node_info_handler.info.node
            elif version >= 12 or version == 10:
                self.node = TypeTreeNode.parse_blob(reader, version)
            else:
                self.node = TypeTreeNode.parse(reader, version)

            if version >= 21:
                if is_ref_type:
                    self.m_ClassName = reader.read_string_to_null()
                    self.m_NameSpace = reader.read_string_to_null()
                    self.m_AssemblyName = reader.read_string_to_null()
                else:
                    self.type_dependencies = reader.read_int_array()

    def write(
        self,
        serialized_file: SerializedFile,
        writer: EndianBinaryWriter,
        is_ref_type: bool,
    ):
        version = serialized_file.header.version
        writer.write_int(self.class_id)

        if version >= 16:
            assert self.is_stripped_type is not None
            writer.write_boolean(self.is_stripped_type)

        if version >= 17:
            assert self.script_type_index is not None
            writer.write_short(self.script_type_index)

        if version >= 13:
            if (
                (is_ref_type and self.script_type_index >= 0)
                or (version < 16 and self.class_id < 0)
                or (version >= 16 and self.class_id == 114)
            ):
                assert self.script_id is not None
                writer.write_bytes(self.script_id)  # Hash128
            assert self.old_type_hash is not None
            writer.write_bytes(self.old_type_hash)  # Hash128

        if serialized_file._enable_type_tree:
            assert self.node is not None
            if version >= 23:
                assert self.node_info_handler is not None
                self.node_info_handler.to_writer(writer)

            elif version >= 12 or version == 10:
                if version >= 23:
                    blob_writer = EndianBinaryWriter(endian=writer.endian)
                    self.node.dump_blob(blob_writer, version)
                    blob_data = blob_writer.bytes
                    writer.write_int(len(blob_data))
                    writer.write(blob_data)
                else:
                    self.node.dump_blob(writer, version)
            else:
                serialized_file.dump(writer, version)

            if version >= 21:
                if is_ref_type:
                    assert (
                        self.m_ClassName is not None
                        and self.m_NameSpace is not None
                        and self.m_AssemblyName is not None
                    )
                    writer.write_string_to_null(self.m_ClassName)
                    writer.write_string_to_null(self.m_NameSpace)
                    writer.write_string_to_null(self.m_AssemblyName)
                else:
                    assert self.type_dependencies is not None
                    writer.write_int_array(self.type_dependencies, True)

    @property
    def nodes(self) -> Optional[TypeTreeNode]:
        # for compatibility with old versions
        return self.node


class SerializedFile(File.File):
    reader: EndianBinaryReader
    version: UnityVersion
    unity_version: str
    target_platform: BuildTarget
    _enable_type_tree: bool
    types: List[SerializedType]
    script_types: List[LocalSerializedObjectIdentifier]
    externals: List[FileIdentifier]
    ref_types: Optional[List[SerializedType]]
    shared_subtrees: Optional[dict[bytes, TypeTreeNodeInfoHandler]]
    objects: Dict[int, ObjectReader]
    unknown: int
    header: SerializedFileHeader
    _m_target_platform: int
    big_id_enabled: int
    userInformation: Optional[str]
    assetbundle: Optional[AssetBundle]
    _cache: Dict[str, Object]

    @property
    def files(self):
        if self.objects:
            return self.objects
        return {}

    @files.setter
    def files(self, value):
        self.objects = value

    def __init__(self, reader: EndianBinaryReader, parent=None, name=None, **kwargs):
        super().__init__(parent=parent, name=name, **kwargs)
        self.reader = reader

        self.unity_version = "2.5.0f5"
        self.target_platform = BuildTarget.UnknownPlatform
        self._enable_type_tree = True
        self.types = []
        self.script_types = []
        self.externals = []
        self.ref_types = None
        self.shared_subtrees = None
        self.objects = {}
        # used to speed up mass asset extraction
        # some assets refer to each other, so by keeping the result
        # of specific assets cached the extraction can be speed up by a lot.
        # used by: Sprite (Texture2D (with alpha) cached),
        self._cache = {}
        self.unknown = 0

        # ReadHeader
        header = SerializedFileHeader(reader)
        self.header = header

        if header.version >= 9:
            header.endian = ">" if reader.read_boolean() else "<"
            header.reserved = reader.read_bytes(3)
            if header.version >= 22:
                header.metadata_size = reader.read_u_int()
                header.file_size = reader.read_long()
                header.data_offset = reader.read_long()
                self.unknown = reader.read_long()  # unknown
        else:
            reader.Position = header.file_size - header.metadata_size
            header.endian = ">" if reader.read_boolean() else "<"

        reader.endian = header.endian

        if header.version >= 7:
            unity_version = reader.read_string_to_null()
            self.set_version(unity_version)

        if header.version >= 8:
            self._m_target_platform = reader.read_int()
            self.target_platform = BuildTarget(self._m_target_platform)

        if header.version >= 13:
            self._enable_type_tree = reader.read_boolean()

        # ReadTypes
        type_count = reader.read_int()
        self.types = [SerializedType(reader, self, False) for _ in range(type_count)]

        self.big_id_enabled = 0
        if 7 <= header.version < 14:
            self.big_id_enabled = reader.read_int()

        # ReadObjects
        object_count = reader.read_int()
        self.objects = {}
        for _ in range(object_count):
            obj = ObjectReader.from_reader(self, reader)
            self.objects[obj.path_id] = obj

        # Read Scripts
        if header.version >= 11:
            script_count = reader.read_int()
            self.script_types = [LocalSerializedObjectIdentifier(header, reader) for _ in range(script_count)]

        # Read Externals
        externals_count = reader.read_int()
        self.externals = [FileIdentifier(header, reader) for _ in range(externals_count)]

        if header.version >= 20:
            ref_type_count = reader.read_int()
            self.ref_types = [SerializedType(reader, self, True) for _ in range(ref_type_count)]

        if header.version >= 26:
            subtrees = {}
            shared_subtree_count = reader.read_int()
            for _ in range(shared_subtree_count):
                info_handler = TypeTreeNodeInfoHandler.from_reader(reader)
                subtrees[info_handler.hash] = info_handler
            self.shared_subtrees = subtrees
            self._resolve_shared_subtrees()

        if config.SERIALIZED_FILE_PARSE_TYPETREE is False:
            self._enable_type_tree = False

        if header.version >= 5:
            self.userInformation = reader.read_string_to_null()

        # Remember the original on-disk layout so that save() can reproduce it
        # (object order, per-file object alignment, data_offset padding and
        # trailing bytes). See _capture_layout().
        self._capture_layout()

        # read the asset_bundles to get the containers
        for obj in self.objects.values():
            if obj.type == ClassIDType.AssetBundle:
                self.assetbundle = obj.parse_as_object()
                self._container = ContainerHelper(self.assetbundle)
                break
        else:
            self.assetbundle = None
            self._container = ContainerHelper([])

    def _resolve_shared_subtrees(self):
        subtrees = self.shared_subtrees
        assert subtrees is not None, "Trying to resolve shared subtrees but none are set!"
        resolved: dict[bytes, List[TypeTreeNode]] = {}

        def resolve_subtree_node(node: TypeTreeNode, hashes: List[bytes]) -> TypeTreeNode:
            # ensure that the children are all handled
            for subnode in list(node.traverse())[1:]:
                if subnode.m_TypeFlags & 32:
                    resolve_subtree_node(subnode, hashes)
            # nothing to do here
            if node.m_TypeFlags is None or node.m_TypeFlags & 32 == 0:
                return node
            # resolve the reference to a shared tree
            ref_type_idx = node.m_RefTypeHash
            if ref_type_idx is None:
                raise ValueError("Assempting to resolve subtrees, but got a m_RefTypeHash of type None")
            ref_type_hash = hashes[node.m_RefTypeHash]
            # check if we already resolved that shared subtree
            if ref_type_hash not in resolved:
                info_handler = subtrees[ref_type_hash]
                if info_handler.info:
                    resolved_node = resolve_subtree_node(info_handler.info.node, info_handler.info.ref_hashes)
                    # cache children
                    resolved[ref_type_hash] = resolved_node.m_Children
                else:
                    resolved[ref_type_hash] = []
            # assign subtree to node
            node.m_Children = resolved[ref_type_hash]
            return node

        for typ in self.types:
            if typ.node_info_handler and typ.node_info_handler.info:
                info = typ.node_info_handler.info
                typ.node = resolve_subtree_node(info.node, info.ref_hashes)
        for typ in self.ref_types or []:
            if typ.node_info_handler and typ.node_info_handler.info:
                info = typ.node_info_handler.info
                typ.node = resolve_subtree_node(info.node, info.ref_hashes)

    @property
    def container(self):
        return self._container

    def load_dependencies(self, possible_dependencies: Optional[list] = None):
        """Load all external dependencies.

        Parameters
        ----------
        possible_dependencies : list
            List of possible dependencies for cases
            where the target file is not listed as external.
        """
        for file_id in self.externals:
            self.environment.load_file(file_id.path, is_dependency=True)

        if possible_dependencies is None:
            return

        for dependency in possible_dependencies:
            try:
                self.environment.load_file(dependency, is_dependency=True)
            except FileNotFoundError:
                pass

    def set_version(self, string_version: str):
        self.unity_version = string_version
        if not string_version or string_version == "0.0.0":
            # weird case, but apparently can happen?
            # check "cant read Texture2D by 2020.3.13 f1 AssetBundle #77" for details
            if isinstance(self.parent, BundleFile.BundleFile):
                string_version = self.parent.version_engine
            if not string_version or string_version == "0.0.0":
                string_version = config.get_fallback_version()
        self.version = UnityVersion.from_str(string_version)

    def get_writeable_cab(self, name: str = "CAB-UnityPy_Mod.resS"):
        """
        Creates a new cab file in the bundle that contains the given data.
        This is usefull for asset types that use resource files.
        """
        if not isinstance(self.parent, (File.BundleFile.BundleFile, File.WebFile.WebFile)):
            return None

        cab = self.parent.get_writeable_cab(name)
        cab.path = f"archive:/{self.name}/{name}"
        if not any(cab.path == x.path for x in self.externals):
            # register as external
            class FileIdentifierFake:
                pass

            file_identifier = FileIdentifierFake()
            file_identifier.__class__ = FileIdentifier
            file_identifier.temp_empty = ""
            import uuid

            file_identifier.guid = uuid.uuid1().urn[-16:].encode("ascii")
            file_identifier.path = cab.path
            file_identifier.type = 0
            self.externals.append(file_identifier)

        return cab

    def _capture_layout(self) -> None:
        """Record layout details of the file as it was read.

        Unity does not use one single object alignment: most versions align
        object data to 8 bytes, but Unity 6 files may align to 16 bytes, and
        even within one Unity 6 build some files use 8 and others 16. Some
        files also pad the data section start (data_offset) to 4096 instead of
        16. Re-deriving these values on save corrupts such files, so the
        original layout is detected here and reused by save().
        """
        header = self.header
        self._orig_object_order = list(self.objects.keys())
        # physical order of object data (may differ from the object table order)
        self._orig_data_order = [o.path_id for o in sorted(self.objects.values(), key=lambda o: o.byte_start)]
        self._orig_object_pos = {}
        self._orig_data_offset = header.data_offset
        self._orig_metadata_size = header.metadata_size
        self._orig_trailing = b""
        align = None
        try:
            data_offset = header.data_offset
            by_offset = sorted(self.objects.values(), key=lambda o: o.byte_start)
            prev_end = 0
            saw_8_only = False
            saw_16_only = False
            for obj in by_offset:
                rel = obj.byte_start - data_offset
                self._orig_object_pos[obj.path_id] = (rel, obj.byte_size)
                if rel % 8:
                    continue
                if rel % 16 == 8:
                    saw_8_only = True
                need8 = (prev_end + 7) & ~7
                need16 = (prev_end + 15) & ~15
                if rel == need16 and need16 != need8:
                    saw_16_only = True
                prev_end = rel + obj.byte_size
            if saw_8_only:
                align = 8
            elif saw_16_only:
                align = 16
            if by_offset:
                last_end = max(o.byte_start + o.byte_size for o in by_offset)
                file_len = header.file_size or self.reader.Length
                if last_end <= file_len <= self.reader.Length:
                    pos = self.reader.Position
                    self.reader.Position = last_end
                    self._orig_trailing = self.reader.read_bytes(file_len - last_end)
                    self.reader.Position = pos
        except Exception:
            align = None
        self._object_alignment = align

    def _get_object_alignment(self) -> int:
        align = getattr(self, "_object_alignment", None)
        if align:
            return align
        # Ambiguous (no gap proves 8 or 16): keep UnityPy's historical 8-byte
        # alignment for older versions; Unity 6 files that are ambiguous are
        # written with 16 only if every original object start is 16-aligned
        # and the Unity version is 6000 or newer. Otherwise use 8.
        try:
            major = self.version.major
        except Exception:
            major = 0
        if major >= 6000 and self.objects:
            do = self.header.data_offset
            if all((o.byte_start - do) % 16 == 0 for o in self.objects.values()):
                return 16
        return 8

    def _layout_unchanged(self, order) -> bool:
        """True if all objects keep their original size and the set is unchanged."""
        orig = getattr(self, "_orig_object_pos", None)
        if not orig or len(orig) != len(self.objects):
            return False
        for pid in order:
            obj = self.objects[pid]
            info = orig.get(pid)
            if info is None:
                return False
            size = len(obj.data) if obj.data is not None else obj.byte_size
            if size != info[1]:
                return False
        return True

    @staticmethod
    def _order_by(objects, order):
        if order is None:
            return sorted(objects.values(), key=lambda x: x.path_id)
        seen = set()
        result = []
        for pid in order:
            obj = objects.get(pid)
            if obj is not None and pid not in seen:
                result.append(obj)
                seen.add(pid)
        for pid in sorted(objects.keys()):
            if pid not in seen:
                result.append(objects[pid])
        return result

    def _ordered_objects(self):
        """Objects in the original object-table order."""
        return self._order_by(self.objects, getattr(self, "_orig_object_order", None))

    def _data_ordered_objects(self):
        """Objects in the original physical (data offset) order."""
        order = getattr(self, "_orig_data_order", None)
        if order is None:
            order = getattr(self, "_orig_object_order", None)
        return self._order_by(self.objects, order)

    @staticmethod
    def _object_data(obj) -> bytes:
        if obj.data is not None:
            return obj.data
        obj.reset()
        return obj.reader.read(obj.byte_size)

    def _write_object_info(self, obj, header, writer, rel: int, size: int) -> None:
        """Write one object-table entry (same layout as ObjectReader.write)."""
        if obj.assets_file.big_id_enabled:
            writer.write_long(obj.path_id)
        elif header.version < 14:
            writer.write_int(obj.path_id)
        else:
            writer.align_stream()
            writer.write_long(obj.path_id)

        if header.version >= 22:
            writer.write_long(rel)
        else:
            writer.write_u_int(rel)

        writer.write_u_int(size)
        writer.write_int(obj.type_id)

        if header.version < 16:
            writer.write_u_short(obj.class_id)

        if header.version < 11:
            assert obj.is_destroyed is not None
            writer.write_u_short(obj.is_destroyed)

        if 11 <= header.version < 17:
            assert obj.serialized_type is not None
            writer.write_short(obj.serialized_type.script_type_index)

        if header.version == 15 or header.version == 16:
            assert obj.is_stripped is not None
            writer.write_byte(obj.is_stripped)

    def save(self, packer: Optional[str] = None) -> bytes:
        # 1. header -> has to be delayed until the very end
        # 2. data -> types, objects, scripts, ...

        # so write the data first
        header = self.header
        meta_writer = EndianBinaryWriter(endian=header.endian)
        data_writer = EndianBinaryWriter(endian=header.endian)

        if header.version >= 7:
            meta_writer.write_string_to_null(self.unity_version)

        if header.version >= 8:
            meta_writer.write_int(self._m_target_platform)

        if header.version >= 13:
            meta_writer.write_boolean(self._enable_type_tree)

        # ReadTypes
        meta_writer.write_int(len(self.types))
        for typ in self.types:
            typ.write(self, meta_writer, False)

        if 7 <= header.version < 14:
            meta_writer.write_int(self.big_id_enabled)

        # ReadObjects
        meta_writer.write_int(len(self.objects))
        ordered = self._ordered_objects()  # object table order
        data_ordered = self._data_ordered_objects()  # physical order
        keep_layout = self._layout_unchanged([o.path_id for o in ordered])
        alignment = self._get_object_alignment()
        orig_pos = getattr(self, "_orig_object_pos", {}) or {}
        # lay out object data in physical order
        placed = {}  # path_id -> (relative offset, size)
        for obj in data_ordered:
            if keep_layout:
                # identical object sizes: restore the original offsets exactly
                target = orig_pos[obj.path_id][0]
                if target > data_writer.Position:
                    data_writer.write(b"\0" * (target - data_writer.Position))
            else:
                data_writer.align_stream(alignment)
            data = self._object_data(obj)
            placed[obj.path_id] = (data_writer.Position, len(data))
            data_writer.write(data)
        if keep_layout:
            orig_end = (self.header.file_size or 0) - self._orig_data_offset
            trailing = getattr(self, "_orig_trailing", b"")
            if orig_end > data_writer.Position and trailing:
                data_writer.write(trailing[: orig_end - data_writer.Position])
        # write the object table in table order
        for obj in ordered:
            rel, size = placed[obj.path_id]
            self._write_object_info(obj, header, meta_writer, rel, size)

        # Read Scripts
        if header.version >= 11:
            meta_writer.write_int(len(self.script_types))
            for script_type in self.script_types:
                script_type.write(header, meta_writer)

        # Read Externals
        meta_writer.write_int(len(self.externals))
        for external in self.externals:
            external.write(header, meta_writer)

        if header.version >= 20:
            assert self.ref_types is not None
            meta_writer.write_int(len(self.ref_types))
            for ref_type in self.ref_types:
                ref_type.write(self, meta_writer, True)

        if header.version >= 26:
            assert self.shared_subtrees is not None
            meta_writer.write_int(len(self.shared_subtrees))
            for info in self.shared_subtrees.values():
                info.to_writer(meta_writer)

        if header.version >= 5:
            assert self.userInformation is not None
            meta_writer.write_string_to_null(self.userInformation)

        # prepare header
        writer = EndianBinaryWriter()
        header_size = 16  # 4*4
        metadata_size = meta_writer.Length
        data_size = data_writer.Length
        if header.version >= 9:
            # 1 bool + 3 reserved + extra header 4 + 3*8
            header_size += 4 if header.version < 22 else 4 + 28
            data_offset = header_size + metadata_size
            # align data_offset
            data_offset += (16 - data_offset % 16) % 16
            file_size = data_offset + data_size
            if header.version < 22:
                writer.write_u_int(metadata_size)
                writer.write_u_int(file_size)
                writer.write_u_int(header.version)
                # reader.Position = header.file_size - header.metadata_size
                # so data follows right after this header -> after 32
                writer.write_u_int(data_offset)
                writer.write_boolean(">" == header.endian)
                writer.write_bytes(header.reserved)
            else:
                # old header
                writer.write_u_int(0)
                writer.write_u_int(0)
                writer.write_u_int(header.version)
                writer.write_u_int(0)
                writer.write_boolean(">" == header.endian)
                writer.write_bytes(header.reserved)
                writer.write_u_int(metadata_size)
                writer.write_long(file_size)
                writer.write_long(data_offset)
                writer.write_long(self.unknown)

            writer.write_bytes(meta_writer.bytes)
            orig_do = getattr(self, "_orig_data_offset", None)
            if (
                orig_do is not None
                and orig_do > data_offset
                and orig_do >= writer.Position
                and (keep_layout or metadata_size == getattr(self, "_orig_metadata_size", None))
            ):
                # e.g. data section padded to 4096 in some files
                data_offset = orig_do
                file_size = data_offset + data_size
                # patch the header fields written above
                end_pos = writer.Position
                if header.version < 22:
                    writer.Position = 4
                    writer.write_u_int(file_size)
                    writer.Position = 12
                    writer.write_u_int(data_offset)
                else:
                    writer.Position = 24
                    writer.write_long(file_size)
                    writer.Position = 32
                    writer.write_long(data_offset)
                writer.Position = end_pos
            if data_offset > writer.Position:
                writer.write(b"\0" * (data_offset - writer.Position))
            else:
                writer.align_stream(16)
            writer.write_bytes(data_writer.bytes)

        else:
            metadata_size += 1  # endian boolean
            file_size = header_size + metadata_size + data_size
            writer.write_u_int(metadata_size)
            writer.write_u_int(file_size)
            writer.write_u_int(header.version)
            # reader.Position = header.file_size - header.metadata_size
            # so data follows right after this header -> after 32
            writer.write_u_int(32)
            writer.write_bytes(data_writer.bytes)
            writer.write_boolean(">" == header.endian)
            writer.write_bytes(meta_writer.bytes)

        return writer.bytes


def read_string(string_buffer_reader: EndianBinaryReader, value: int) -> str:
    is_offset = (value & 0x80000000) == 0
    if is_offset:
        string_buffer_reader.Position = value
        return string_buffer_reader.read_string_to_null()

    offset = value & 0x7FFFFFFF
    return get_common_strings().get(offset, str(offset))
