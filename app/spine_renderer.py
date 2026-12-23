"""Pure-Python Spine 3.8 binary (.skel) & JSON parser, setup-pose renderer, and part hit-tester."""

from __future__ import annotations

import json
import math
import struct
from dataclasses import dataclass, field
from pathlib import Path
from typing import Dict, List, Optional, Tuple

from PIL import Image, ImageChops, ImageFilter

from app.spine_ops import parse_atlas_pages


# ---------------------------------------------------------------------------
# Atlas Region Parsing
# ---------------------------------------------------------------------------

@dataclass
class AtlasRegion:
    name: str
    page_index: int
    x: int
    y: int
    width: int   # logical unrotated width
    height: int  # logical unrotated height
    orig_w: int
    orig_h: int
    offset_x: int
    offset_y: int
    rotate: int = 0  # 0 or 90 (Spine rotate: true means 90 degrees CCW packed in atlas)

    @property
    def packed_rect(self) -> Tuple[int, int, int, int]:
        """Return (x, y, w, h) rectangle as packed on the atlas PNG."""
        if self.rotate in (90, 270):
            return (self.x, self.y, self.height, self.width)
        return (self.x, self.y, self.width, self.height)

    def crop_from_page(self, page_img: Image.Image) -> Image.Image:
        """Crop and un-rotate this region from its atlas page into an RGBA image."""
        px, py, pw, ph = self.packed_rect
        sub = page_img.convert("RGBA").crop((px, py, px + pw, py + ph))
        if self.rotate == 90:
            # Spine packs rotated regions 90 deg CCW -> rotate 90 deg CW (-90) to restore upright
            sub = sub.transpose(Image.Transpose.ROTATE_270)
        elif self.rotate == 180:
            sub = sub.transpose(Image.Transpose.ROTATE_180)
        elif self.rotate == 270:
            sub = sub.transpose(Image.Transpose.ROTATE_90)
        return sub


def parse_atlas_regions(atlas_text: str) -> Tuple[List[str], Dict[str, AtlasRegion]]:
    """Parse all page names and region rects from a Spine .atlas file."""
    pages: List[str] = []
    regions: Dict[str, AtlasRegion] = {}

    lines = atlas_text.splitlines()
    n = len(lines)
    i = 0
    page_idx = -1

    while i < n:
        raw = lines[i]
        stripped = raw.strip()
        i += 1
        if not stripped:
            continue

        # Detect page header: next non-empty line starts with size:/format:/filter:/repeat:
        nxt = ""
        for j in range(i, min(n, i + 4)):
            if lines[j].strip():
                nxt = lines[j].strip()
                break

        if not raw.startswith((" ", "\t")) and (
            nxt.startswith(("size:", "format:", "filter:", "repeat:", "pma:", "scale:"))
        ):
            pages.append(stripped)
            page_idx = len(pages) - 1
            # Consume page properties
            while i < n:
                l = lines[i].strip()
                if not l:
                    i += 1
                    break
                if ":" in l and l.split(":", 1)[0].strip().lower() in (
                    "size", "format", "filter", "repeat", "pma", "scale", "bounds"
                ):
                    i += 1
                else:
                    break
            continue

        # Otherwise this non-indented line is a region name!
        if not raw.startswith((" ", "\t")) and page_idx >= 0:
            reg_name = stripped
            rx = ry = rw = rh = 0
            orig_w = orig_h = 0
            off_x = off_y = 0
            rot = 0
            while i < n:
                pl = lines[i]
                if not pl.strip():
                    i += 1
                    break
                if not pl.startswith((" ", "\t")) and ":" not in pl:
                    break
                s = pl.strip()
                if ":" not in s:
                    break
                k, v = s.split(":", 1)
                k = k.strip().lower()
                v = v.strip()
                if k == "rotate":
                    if v.lower() == "true":
                        rot = 90
                    elif v.lower() == "false":
                        rot = 0
                    else:
                        try:
                            rot = int(v)
                        except ValueError:
                            rot = 0
                elif k == "xy":
                    parts = [int(p.strip()) for p in v.split(",")]
                    if len(parts) >= 2:
                        rx, ry = parts[0], parts[1]
                elif k == "size":
                    parts = [int(p.strip()) for p in v.split(",")]
                    if len(parts) >= 2:
                        rw, rh = parts[0], parts[1]
                elif k == "orig":
                    parts = [int(p.strip()) for p in v.split(",")]
                    if len(parts) >= 2:
                        orig_w, orig_h = parts[0], parts[1]
                elif k == "offset":
                    parts = [int(p.strip()) for p in v.split(",")]
                    if len(parts) >= 2:
                        off_x, off_y = parts[0], parts[1]
                elif k == "bounds":
                    # Spine 4.x compatibility
                    parts = [int(p.strip()) for p in v.split(",")]
                    if len(parts) >= 4:
                        rx, ry, rw, rh = parts[0], parts[1], parts[2], parts[3]
                i += 1

            if orig_w == 0:
                orig_w = rw
            if orig_h == 0:
                orig_h = rh
            regions[reg_name] = AtlasRegion(
                name=reg_name,
                page_index=page_idx,
                x=rx,
                y=ry,
                width=rw,
                height=rh,
                orig_w=orig_w,
                orig_h=orig_h,
                offset_x=off_x,
                offset_y=off_y,
                rotate=rot,
            )

    return pages, regions


# ---------------------------------------------------------------------------
# Spine 3.8 Skeleton Data Structures
# ---------------------------------------------------------------------------

@dataclass
class BoneData:
    index: int
    name: str
    parent: int = -1
    rotation: float = 0.0
    x: float = 0.0
    y: float = 0.0
    scale_x: float = 1.0
    scale_y: float = 1.0
    shear_x: float = 0.0
    shear_y: float = 0.0
    length: float = 0.0
    transform_mode: int = 0
    # Computed world matrix (Spine 2D affine: wx = a*lx + b*ly + world_x, wy = c*lx + d*ly + world_y)
    a: float = 1.0
    b: float = 0.0
    c: float = 0.0
    d: float = 1.0
    world_x: float = 0.0
    world_y: float = 0.0


@dataclass
class SlotData:
    index: int
    name: str
    bone_index: int
    color: Tuple[float, float, float, float] = (1.0, 1.0, 1.0, 1.0)
    attachment_name: Optional[str] = None
    blend_mode: int = 0


@dataclass
class RegionAttachment:
    name: str
    path: str
    x: float = 0.0
    y: float = 0.0
    rotation: float = 0.0
    scale_x: float = 1.0
    scale_y: float = 1.0
    width: float = 0.0
    height: float = 0.0
    color: Tuple[float, float, float, float] = (1.0, 1.0, 1.0, 1.0)


@dataclass
class MeshAttachment:
    name: str
    path: str
    uvs: List[float] = field(default_factory=list)
    triangles: List[int] = field(default_factory=list)
    # If bones is empty: vertices = [x0, y0, x1, y1, ...] in slot's bone local space.
    # If bones is non-empty: Spine weighted vertex format:
    #   for each vertex: count = bones[idx], then count entries of (bone_idx, vx, vy, weight)
    bones: List[int] = field(default_factory=list)
    vertices: List[float] = field(default_factory=list)
    color: Tuple[float, float, float, float] = (1.0, 1.0, 1.0, 1.0)


@dataclass
class LinkedMeshRef:
    name: str
    path: str
    skin_name: str
    parent_name: str
    color: Tuple[float, float, float, float] = (1.0, 1.0, 1.0, 1.0)


@dataclass
class SkeletonModel:
    version: str = ""
    bones: List[BoneData] = field(default_factory=list)
    slots: List[SlotData] = field(default_factory=list)
    # attachments[slot_index][attachment_key] = RegionAttachment | MeshAttachment
    attachments: Dict[int, Dict[str, object]] = field(default_factory=dict)


# ---------------------------------------------------------------------------
# Spine 3.8 Binary Reader
# ---------------------------------------------------------------------------

class _BinReader:
    def __init__(self, data: bytes) -> None:
        self.data = data
        self.pos = 0
        self.n = len(data)
        self.strings: List[str] = []

    def read_byte(self) -> int:
        b = self.data[self.pos]
        self.pos += 1
        return b

    def read_sbyte(self) -> int:
        v = struct.unpack_from(">b", self.data, self.pos)[0]
        self.pos += 1
        return v

    def read_bool(self) -> bool:
        return self.read_byte() != 0

    def read_short(self) -> int:
        v = struct.unpack_from(">h", self.data, self.pos)[0]
        self.pos += 2
        return v

    def read_int(self) -> int:
        v = struct.unpack_from(">i", self.data, self.pos)[0]
        self.pos += 4
        return v

    def read_uint(self) -> int:
        v = struct.unpack_from(">I", self.data, self.pos)[0]
        self.pos += 4
        return v

    def read_float(self) -> float:
        v = struct.unpack_from(">f", self.data, self.pos)[0]
        self.pos += 4
        return v

    def read_varint(self, optimize_positive: bool = True) -> int:
        b = self.read_byte()
        result = b & 0x7F
        if b & 0x80:
            b = self.read_byte()
            result |= (b & 0x7F) << 7
            if b & 0x80:
                b = self.read_byte()
                result |= (b & 0x7F) << 14
                if b & 0x80:
                    b = self.read_byte()
                    result |= (b & 0x7F) << 21
                    if b & 0x80:
                        b = self.read_byte()
                        result |= (b & 0x7F) << 28
        if not optimize_positive:
            result = (result >> 1) ^ -(result & 1)
        return result

    def read_string(self) -> Optional[str]:
        byte_count = self.read_varint(True)
        if byte_count == 0:
            return None
        if byte_count == 1:
            return ""
        byte_count -= 1
        raw = self.data[self.pos : self.pos + byte_count]
        self.pos += byte_count
        return raw.decode("utf-8", errors="replace")

    def read_string_ref(self) -> Optional[str]:
        idx = self.read_varint(True)
        if idx == 0:
            return None
        return self.strings[idx - 1]

    def read_float_array(self, count: int) -> List[float]:
        vals = list(struct.unpack_from(f">{count}f", self.data, self.pos))
        self.pos += 4 * count
        return vals

    def read_short_array(self) -> List[int]:
        n = self.read_varint(True)
        vals = list(struct.unpack_from(f">{n}H", self.data, self.pos))
        self.pos += 2 * n
        return vals

    def read_color(self) -> Tuple[float, float, float, float]:
        rgba = self.read_uint()
        return (
            ((rgba >> 24) & 0xFF) / 255.0,
            ((rgba >> 16) & 0xFF) / 255.0,
            ((rgba >> 8) & 0xFF) / 255.0,
            (rgba & 0xFF) / 255.0,
        )

    def read_vertices(self, vertex_count: int) -> Tuple[List[int], List[float]]:
        if not self.read_bool():
            return [], self.read_float_array(vertex_count * 2)
        bones: List[int] = []
        verts: List[float] = []
        for _ in range(vertex_count):
            bc = self.read_varint(True)
            bones.append(bc)
            for _ in range(bc):
                bones.append(self.read_varint(True))
                verts.append(self.read_float())
                verts.append(self.read_float())
                verts.append(self.read_float())
        return bones, verts


def _read_skin_binary(
    r: _BinReader,
    default_skin: bool,
    nonessential: bool,
    linked_meshes: List[Tuple[int, str, LinkedMeshRef]],
) -> Dict[int, Dict[str, object]]:
    skin_attachments: Dict[int, Dict[str, object]] = {}
    if default_skin:
        slot_count = r.read_varint(True)
    else:
        _name = r.read_string_ref()
        bone_count = r.read_varint(True)
        for _ in range(bone_count):
            r.read_varint(True)
        ik_count = r.read_varint(True)
        for _ in range(ik_count):
            r.read_varint(True)
        tf_count = r.read_varint(True)
        for _ in range(tf_count):
            r.read_varint(True)
        path_count = r.read_varint(True)
        for _ in range(path_count):
            r.read_varint(True)
        slot_count = r.read_varint(True)

    for _ in range(slot_count):
        slot_idx = r.read_varint(True)
        att_count = r.read_varint(True)
        slot_map = skin_attachments.setdefault(slot_idx, {})
        for _ in range(att_count):
            key_name = r.read_string_ref() or ""
            att = _read_attachment_binary(r, key_name, nonessential, slot_idx, linked_meshes)
            if att is not None:
                slot_map[key_name] = att
    return skin_attachments


def _read_attachment_binary(
    r: _BinReader,
    key_name: str,
    nonessential: bool,
    slot_idx: int,
    linked_meshes: List[Tuple[int, str, LinkedMeshRef]],
) -> Optional[object]:
    name = r.read_string_ref() or key_name
    att_type = r.read_byte()

    if att_type == 0:  # Region
        path = r.read_string_ref() or name
        rotation = r.read_float()
        x = r.read_float()
        y = r.read_float()
        scale_x = r.read_float()
        scale_y = r.read_float()
        width = r.read_float()
        height = r.read_float()
        color = r.read_color()
        return RegionAttachment(
            name=name,
            path=path,
            x=x,
            y=y,
            rotation=rotation,
            scale_x=scale_x,
            scale_y=scale_y,
            width=width,
            height=height,
            color=color,
        )

    if att_type == 1:  # BoundingBox
        vc = r.read_varint(True)
        r.read_vertices(vc)
        if nonessential:
            r.read_int()
        return None

    if att_type == 2:  # Mesh
        path = r.read_string_ref() or name
        color = r.read_color()
        vc = r.read_varint(True)
        uvs = r.read_float_array(vc * 2)
        triangles = r.read_short_array()
        bones, verts = r.read_vertices(vc)
        _hull_len = r.read_varint(True)
        if nonessential:
            r.read_short_array()  # edges
            r.read_float()  # width
            r.read_float()  # height
        return MeshAttachment(
            name=name,
            path=path,
            uvs=uvs,
            triangles=triangles,
            bones=bones,
            vertices=verts,
            color=color,
        )

    if att_type == 3:  # LinkedMesh
        path = r.read_string_ref() or name
        color = r.read_color()
        skin_name = r.read_string_ref() or "default"
        parent_name = r.read_string_ref() or ""
        _deform = r.read_bool()
        if nonessential:
            r.read_float()
            r.read_float()
        ref = LinkedMeshRef(
            name=name,
            path=path,
            skin_name=skin_name,
            parent_name=parent_name,
            color=color,
        )
        linked_meshes.append((slot_idx, key_name, ref))
        return ref

    if att_type == 4:  # Path
        _closed = r.read_bool()
        _const_speed = r.read_bool()
        vc = r.read_varint(True)
        r.read_vertices(vc)
        r.read_float_array(vc // 3)
        if nonessential:
            r.read_int()
        return None

    if att_type == 5:  # Point
        r.read_float()
        r.read_float()
        r.read_float()
        if nonessential:
            r.read_int()
        return None

    if att_type == 6:  # Clipping
        _end_slot = r.read_varint(True)
        vc = r.read_varint(True)
        r.read_vertices(vc)
        if nonessential:
            r.read_int()
        return None

    raise ValueError(f"Unsupported Spine attachment type: {att_type}")


def parse_spine38_binary(data: bytes) -> SkeletonModel:
    """Parse a Spine 3.8 .skel binary file into a SkeletonModel ready for setup-pose rendering."""
    r = _BinReader(data)
    _hash = r.read_string()
    version = r.read_string() or ""
    _x = r.read_float()
    _y = r.read_float()
    _w = r.read_float()
    _h = r.read_float()
    nonessential = r.read_bool()
    if nonessential:
        _fps = r.read_float()
        _images_path = r.read_string()
        _audio_path = r.read_string()

    # Strings table
    str_count = r.read_varint(True)
    r.strings = [r.read_string() or "" for _ in range(str_count)]

    # Bones
    bone_count = r.read_varint(True)
    bones: List[BoneData] = []
    for i in range(bone_count):
        bname = r.read_string() or f"bone_{i}"
        parent = -1 if i == 0 else r.read_varint(True)
        rot = r.read_float()
        bx = r.read_float()
        by = r.read_float()
        sx = r.read_float()
        sy = r.read_float()
        shx = r.read_float()
        shy = r.read_float()
        length = r.read_float()
        tmode = r.read_varint(True)
        _skin_req = r.read_bool()
        if nonessential:
            r.read_int()
        bones.append(
            BoneData(
                index=i,
                name=bname,
                parent=parent,
                rotation=rot,
                x=bx,
                y=by,
                scale_x=sx,
                scale_y=sy,
                shear_x=shx,
                shear_y=shy,
                length=length,
                transform_mode=tmode,
            )
        )

    # Slots
    slot_count = r.read_varint(True)
    slots: List[SlotData] = []
    for i in range(slot_count):
        sname = r.read_string() or f"slot_{i}"
        bone_idx = r.read_varint(True)
        color = r.read_color()
        _dark = r.read_int()
        att_name = r.read_string_ref()
        blend = r.read_varint(True)
        slots.append(
            SlotData(
                index=i,
                name=sname,
                bone_index=bone_idx,
                color=color,
                attachment_name=att_name,
                blend_mode=blend,
            )
        )

    # IK constraints (skip)
    for _ in range(r.read_varint(True)):
        r.read_string()
        r.read_varint(True)
        r.read_bool()
        for _ in range(r.read_varint(True)):
            r.read_varint(True)
        r.read_varint(True)
        r.read_float()
        r.read_float()
        r.read_sbyte()
        r.read_bool()
        r.read_bool()
        r.read_bool()

    # Transform constraints (skip)
    for _ in range(r.read_varint(True)):
        r.read_string()
        r.read_varint(True)
        r.read_bool()
        for _ in range(r.read_varint(True)):
            r.read_varint(True)
        r.read_varint(True)
        r.read_bool()
        r.read_bool()
        for _ in range(10):
            r.read_float()

    # Path constraints (skip)
    for _ in range(r.read_varint(True)):
        r.read_string()
        r.read_varint(True)
        r.read_bool()
        for _ in range(r.read_varint(True)):
            r.read_varint(True)
        r.read_varint(True)
        r.read_varint(True)
        r.read_varint(True)
        r.read_varint(True)
        for _ in range(5):
            r.read_float()

    # Default skin
    linked: List[Tuple[int, str, LinkedMeshRef]] = []
    default_atts = _read_skin_binary(r, True, nonessential, linked)

    # Additional skins (merge any fallback if needed)
    extra_skin_count = r.read_varint(True)
    for _ in range(extra_skin_count):
        try:
            extra = _read_skin_binary(r, False, nonessential, linked)
            for s_idx, smap in extra.items():
                dest = default_atts.setdefault(s_idx, {})
                for k, v in smap.items():
                    dest.setdefault(k, v)
        except Exception:
            break

    # Resolve LinkedMeshes against parent MeshAttachments
    for s_idx, key_name, ref in linked:
        parent = default_atts.get(s_idx, {}).get(ref.parent_name)
        if isinstance(parent, MeshAttachment):
            default_atts[s_idx][key_name] = MeshAttachment(
                name=ref.name,
                path=ref.path,
                uvs=parent.uvs,
                triangles=parent.triangles,
                bones=parent.bones,
                vertices=parent.vertices,
                color=ref.color,
            )

    model = SkeletonModel(version=version, bones=bones, slots=slots, attachments=default_atts)
    compute_world_transforms(model)
    return model


def parse_spine38_json(data: bytes) -> SkeletonModel:
    """Parse a Spine 3.8 .json skeleton file into a SkeletonModel."""
    raw = json.loads(data.decode("utf-8", errors="replace"))
    version = str((raw.get("skeleton") or {}).get("spine") or "")

    bones: List[BoneData] = []
    bone_idx_map: Dict[str, int] = {}
    for i, b in enumerate(raw.get("bones") or []):
        bname = str(b.get("name") or f"bone_{i}")
        parent_name = b.get("parent")
        parent = bone_idx_map.get(parent_name, -1) if parent_name else -1
        bone_idx_map[bname] = i
        bones.append(
            BoneData(
                index=i,
                name=bname,
                parent=parent,
                rotation=float(b.get("rotation", 0.0)),
                x=float(b.get("x", 0.0)),
                y=float(b.get("y", 0.0)),
                scale_x=float(b.get("scaleX", 1.0)),
                scale_y=float(b.get("scaleY", 1.0)),
                shear_x=float(b.get("shearX", 0.0)),
                shear_y=float(b.get("shearY", 0.0)),
                length=float(b.get("length", 0.0)),
            )
        )

    slots: List[SlotData] = []
    slot_idx_map: Dict[str, int] = {}
    for i, s in enumerate(raw.get("slots") or []):
        sname = str(s.get("name") or f"slot_{i}")
        slot_idx_map[sname] = i
        bidx = bone_idx_map.get(str(s.get("bone") or ""), 0)
        slots.append(
            SlotData(
                index=i,
                name=sname,
                bone_index=bidx,
                attachment_name=s.get("attachment"),
            )
        )

    attachments: Dict[int, Dict[str, object]] = {}
    skins = raw.get("skins") or []
    skin_entries = (
        [(sk.get("attachments") or {}) for sk in skins if isinstance(sk, dict)]
        if isinstance(skins, list)
        else list(skins.values())
    )
    for skin_map in skin_entries:
        if not isinstance(skin_map, dict):
            continue
        for sname, att_dict in skin_map.items():
            s_idx = slot_idx_map.get(sname)
            if s_idx is None or not isinstance(att_dict, dict):
                continue
            dest = attachments.setdefault(s_idx, {})
            for key_name, cfg in att_dict.items():
                if not isinstance(cfg, dict) or key_name in dest:
                    continue
                atype = str(cfg.get("type") or "region").lower()
                path = str(cfg.get("path") or cfg.get("name") or key_name)
                if atype == "region":
                    dest[key_name] = RegionAttachment(
                        name=key_name,
                        path=path,
                        x=float(cfg.get("x", 0.0)),
                        y=float(cfg.get("y", 0.0)),
                        rotation=float(cfg.get("rotation", 0.0)),
                        scale_x=float(cfg.get("scaleX", 1.0)),
                        scale_y=float(cfg.get("scaleY", 1.0)),
                        width=float(cfg.get("width", 0.0)),
                        height=float(cfg.get("height", 0.0)),
                    )
                elif atype == "mesh":
                    uvs = [float(v) for v in (cfg.get("uvs") or [])]
                    tris = [int(v) for v in (cfg.get("triangles") or [])]
                    raw_v = [float(v) for v in (cfg.get("vertices") or [])]
                    if len(raw_v) > len(uvs):
                        b_arr: List[int] = []
                        v_arr: List[float] = []
                        idx = 0
                        while idx < len(raw_v):
                            bc = int(raw_v[idx])
                            idx += 1
                            b_arr.append(bc)
                            for _ in range(bc):
                                b_arr.append(int(raw_v[idx]))
                                v_arr.extend(raw_v[idx + 1 : idx + 4])
                                idx += 4
                        dest[key_name] = MeshAttachment(
                            name=key_name, path=path, uvs=uvs, triangles=tris, bones=b_arr, vertices=v_arr
                        )
                    else:
                        dest[key_name] = MeshAttachment(
                            name=key_name, path=path, uvs=uvs, triangles=tris, vertices=raw_v
                        )

    model = SkeletonModel(version=version, bones=bones, slots=slots, attachments=attachments)
    compute_world_transforms(model)
    return model


def compute_world_transforms(model: SkeletonModel) -> None:
    """Compute Spine 2D world affine matrices for all bones in setup pose."""
    for b in model.bones:
        rad_x = math.radians(b.rotation + b.shear_x)
        rad_y = math.radians(b.rotation + 90.0 + b.shear_y)
        la = math.cos(rad_x) * b.scale_x
        lb = math.cos(rad_y) * b.scale_y
        lc = math.sin(rad_x) * b.scale_x
        ld = math.sin(rad_y) * b.scale_y

        if b.parent < 0 or b.parent >= len(model.bones):
            b.a, b.b, b.c, b.d = la, lb, lc, ld
            b.world_x, b.world_y = b.x, b.y
        else:
            p = model.bones[b.parent]
            b.world_x = p.a * b.x + p.b * b.y + p.world_x
            b.world_y = p.c * b.x + p.d * b.y + p.world_y
            b.a = p.a * la + p.b * lc
            b.b = p.a * lb + p.b * ld
            b.c = p.c * la + p.d * lc
            b.d = p.c * lb + p.d * ld


# ---------------------------------------------------------------------------
# Assembled Setup-Pose Geometry & Part Mapping
# ---------------------------------------------------------------------------

@dataclass
class RenderablePart:
    """One visible slot attachment with both its world geometry and atlas region link."""

    slot_index: int
    slot_name: str
    attachment_name: str
    region: AtlasRegion
    kind: str  # "region" or "mesh"
    # World-space 2D points (Spine Y-up):
    # - for region: 4 corners [BL, TL, TR, BR]
    # - for mesh: list of all transformed vertices [(wx, wy), ...]
    world_points: List[Tuple[float, float]]
    # Mesh triangles (indices into world_points) and atlas-space pixel UVs [(ax, ay), ...]
    triangles: List[Tuple[int, int, int]] = field(default_factory=list)
    atlas_uvs: List[Tuple[float, float]] = field(default_factory=list)
    # Alpha tint from slot * attachment
    alpha: float = 1.0


@dataclass
class AssembledSpine:
    parts: List[RenderablePart]
    regions: Dict[str, AtlasRegion]
    bounds: Tuple[float, float, float, float]  # (min_x, min_y, max_x, max_y) in Spine Y-up space


def _compute_region_world_quad(att: RegionAttachment, bone: BoneData, reg: AtlasRegion) -> List[Tuple[float, float]]:
    """Compute Spine RegionAttachment 4 world corners [BL, TL, TR, BR] in Spine Y-up space."""
    scale_x = att.scale_x * (att.width / reg.orig_w if reg.orig_w > 0 else 1.0)
    scale_y = att.scale_y * (att.height / reg.orig_h if reg.orig_h > 0 else 1.0)

    local_x = -att.width / 2.0 * att.scale_x + reg.offset_x * scale_x
    local_y = -att.height / 2.0 * att.scale_y + reg.offset_y * scale_y
    local_x2 = local_x + reg.width * scale_x
    local_y2 = local_y + reg.height * scale_y

    rad = math.radians(att.rotation)
    cos_r = math.cos(rad)
    sin_r = math.sin(rad)

    corners_local = [
        (local_x, local_y),    # BL
        (local_x, local_y2),   # TL
        (local_x2, local_y2),  # TR
        (local_x2, local_y),   # BR
    ]
    out: List[Tuple[float, float]] = []
    for lx, ly in corners_local:
        rx = lx * cos_r - ly * sin_r + att.x
        ry = lx * sin_r + ly * cos_r + att.y
        wx = bone.a * rx + bone.b * ry + bone.world_x
        wy = bone.c * rx + bone.d * ry + bone.world_y
        out.append((wx, wy))
    return out


def _compute_mesh_world_verts(att: MeshAttachment, slot_bone: BoneData, bones: List[BoneData]) -> List[Tuple[float, float]]:
    out: List[Tuple[float, float]] = []
    if not att.bones:
        for i in range(0, len(att.vertices) - 1, 2):
            vx, vy = att.vertices[i], att.vertices[i + 1]
            wx = slot_bone.a * vx + slot_bone.b * vy + slot_bone.world_x
            wy = slot_bone.c * vx + slot_bone.d * vy + slot_bone.world_y
            out.append((wx, wy))
        return out

    b_idx = 0
    v_idx = 0
    b_len = len(att.bones)
    while b_idx < b_len:
        count = att.bones[b_idx]
        b_idx += 1
        wx = 0.0
        wy = 0.0
        for _ in range(count):
            bone_i = att.bones[b_idx]
            b_idx += 1
            vx = att.vertices[v_idx]
            vy = att.vertices[v_idx + 1]
            w = att.vertices[v_idx + 2]
            v_idx += 3
            if 0 <= bone_i < len(bones):
                b = bones[bone_i]
                wx += (b.a * vx + b.b * vy + b.world_x) * w
                wy += (b.c * vx + b.d * vy + b.world_y) * w
        out.append((wx, wy))
    return out


def _mesh_uvs_to_atlas_pixels(uvs: List[float], reg: AtlasRegion) -> List[Tuple[float, float]]:
    """Convert Spine 3.8 MeshAttachment regionUVs [0..1] to atlas PNG pixel coordinates.

    Matches Spine 3.8 MeshAttachment.updateUVs() accounting for whitespace trim (orig/offset)
    and rotate == 90 (packed 90 deg CCW in atlas: region top maps to atlas left, region left maps to atlas bottom).
    """
    pts: List[Tuple[float, float]] = []
    # Trimmed margin from top of original sprite:
    top_trim = reg.orig_h - reg.offset_y - reg.height
    for i in range(0, len(uvs) - 1, 2):
        u, v = uvs[i], uvs[i + 1]
        if reg.rotate == 90:
            # Spine 3.8 MeshAttachment.updateUVs (degrees == 90):
            #   u_base = reg.x - top_trim
            #   v_base = reg.y - (reg.orig_w - reg.offset_x - reg.width)
            #   atlas_x = u_base + v * reg.orig_h
            #   atlas_y = v_base + (1.0 - u) * reg.orig_w   -- wait: let's check both signs visually!
            # Actually in Spine 3.8 (CCW 90 deg packed):
            #   top of sprite (v=0) is at atlas left (x = reg.x), bottom (v=1) is at atlas right (x = reg.x + reg.height)
            #   left of sprite (u=0) is at atlas bottom (y = reg.y + reg.width), right (u=1) is at atlas top (y = reg.y)
            # Therefore:
            #   atlas_x = (reg.x - top_trim) + v * reg.orig_h
            #   atlas_y = (reg.y + reg.width + reg.offset_x) - u * reg.orig_w
            ax = (reg.x - top_trim) + v * reg.orig_h
            ay = (reg.y + reg.width + reg.offset_x) - u * reg.orig_w
        else:
            ax = (reg.x - reg.offset_x) + u * reg.orig_w
            ay = (reg.y - top_trim) + v * reg.orig_h
        pts.append((ax, ay))
    return pts


def assemble_spine_setup_pose(
    skel_bytes: bytes,
    skel_ext: str,
    atlas_text: str,
) -> AssembledSpine:
    """Parse skeleton + atlas and compute all renderable parts in setup pose draw order."""
    _, regions = parse_atlas_regions(atlas_text)
    if skel_ext.lower() == ".json":
        model = parse_spine38_json(skel_bytes)
    else:
        model = parse_spine38_binary(skel_bytes)

    parts: List[RenderablePart] = []
    min_x = float("inf")
    min_y = float("inf")
    max_x = float("-inf")
    max_y = float("-inf")

    for slot in model.slots:
        if not slot.attachment_name:
            continue
        if slot.color[3] <= 0.01:
            continue
        att = model.attachments.get(slot.index, {}).get(slot.attachment_name)
        if att is None:
            continue
        if not (0 <= slot.bone_index < len(model.bones)):
            continue
        bone = model.bones[slot.bone_index]

        if isinstance(att, RegionAttachment):
            reg = regions.get(att.path) or regions.get(att.name)
            if reg is None:
                continue
            alpha = slot.color[3] * att.color[3]
            if alpha <= 0.01:
                continue
            quad = _compute_region_world_quad(att, bone, reg)
            for wx, wy in quad:
                min_x = min(min_x, wx)
                min_y = min(min_y, wy)
                max_x = max(max_x, wx)
                max_y = max(max_y, wy)
            parts.append(
                RenderablePart(
                    slot_index=slot.index,
                    slot_name=slot.name,
                    attachment_name=att.name,
                    region=reg,
                    kind="region",
                    world_points=quad,
                    alpha=alpha,
                )
            )
        elif isinstance(att, MeshAttachment):
            reg = regions.get(att.path) or regions.get(att.name)
            if reg is None:
                continue
            alpha = slot.color[3] * att.color[3]
            if alpha <= 0.01:
                continue
            verts = _compute_mesh_world_verts(att, bone, model.bones)
            if not verts:
                continue
            for wx, wy in verts:
                min_x = min(min_x, wx)
                min_y = min(min_y, wy)
                max_x = max(max_x, wx)
                max_y = max(max_y, wy)
            tris = [
                (att.triangles[i], att.triangles[i + 1], att.triangles[i + 2])
                for i in range(0, len(att.triangles) - 2, 3)
            ]
            atlas_uvs = _mesh_uvs_to_atlas_pixels(att.uvs, reg)
            parts.append(
                RenderablePart(
                    slot_index=slot.index,
                    slot_name=slot.name,
                    attachment_name=att.name,
                    region=reg,
                    kind="mesh",
                    world_points=verts,
                    triangles=tris,
                    atlas_uvs=atlas_uvs,
                    alpha=alpha,
                )
            )

    if min_x == float("inf"):
        bounds = (-100.0, 0.0, 100.0, 200.0)
    else:
        bounds = (min_x, min_y, max_x, max_y)

    return AssembledSpine(parts=parts, regions=regions, bounds=bounds)


def build_region_contour_overlay(
    page_img: Image.Image,
    reg: AtlasRegion,
    outline_color: Tuple[int, int, int, int] = (235, 185, 92, 255),
) -> Image.Image:
    """Create a crisp silhouette contour image for an atlas region's actual non-transparent pixels."""
    px, py, pw, ph = reg.packed_rect
    sub = page_img.convert("RGBA").crop((px, py, px + pw, py + ph))
    alpha = sub.getchannel("A")
    # Binary mask of solid pixels in this part
    mask = alpha.point(lambda p: 255 if p >= 24 else 0)
    # Dilate by 3px and subtract original -> clean crisp silhouette outline!
    dilated = mask.filter(ImageFilter.MaxFilter(5))
    edge = ImageChops.subtract(dilated, mask)

    overlay = Image.new("RGBA", (pw, ph), (0, 0, 0, 0))
    fill_tint = Image.new("RGBA", (pw, ph), (outline_color[0], outline_color[1], outline_color[2], 55))
    overlay.paste(fill_tint, (0, 0), mask)
    edge_img = Image.new("RGBA", (pw, ph), outline_color)
    overlay.paste(edge_img, (0, 0), edge)
    return overlay
