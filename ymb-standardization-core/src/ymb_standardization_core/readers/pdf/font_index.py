"""从字体 cmap 与轮廓构建可随包发布的紧凑索引，不保存源 PDF 正文。"""

import gzip
import hashlib
import json
import math
import re
import unicodedata
from collections import defaultdict
from functools import lru_cache
from pathlib import Path


INDEX_VERSION = 1
INDEX_ROOT = Path(__file__).resolve().parents[2] / "config" / "pdf_fonts"


def font_family(name):
    name = re.sub(r"^[A-Z]{6}\+", "", str(name).lstrip("/"))
    return re.sub(r"[^a-z0-9]", "", name.lower()).replace("nsimsun", "simsun")


def _digest(value):
    return hashlib.sha256(json.dumps(value, separators=(",", ":")).encode()).hexdigest()


def glyph_signatures(font, gid):
    """保留轮廓拓扑；量化签名只容纳小于 1/1024 em 的坐标微差。"""
    if not 0 < gid < font["maxp"].numGlyphs or "glyf" not in font:
        return None
    glyph = font["glyf"][font.getGlyphName(gid)]
    coords, ends, flags = glyph.getCoordinates(font["glyf"])
    if not coords or len(set(coords)) <= 1:
        return ("blank", "blank", "blank")
    upem = font["head"].unitsPerEm
    topology = [list(ends), [int(flag) & 1 for flag in flags]]
    exact = _digest([upem, topology, [(float(x), float(y)) for x, y in coords]])
    # 两种网格偏移避免单个控制点恰好跨越量化边界；不修改实际字形。
    nearby = tuple(
        _digest([topology, [
            (math.floor((x * 2048 / upem + shift) / 2),
             math.floor((y * 2048 / upem + shift) / 2))
            for x, y in coords
        ]])
        for shift in (0, 1)
    )
    return (exact, *nearby)


def signatures_match(left, right):
    return bool(left and right) and any(a == b for a, b in zip(left, right))


def blank_unicode(text):
    return bool(text) and all(char.isspace() or unicodedata.category(char) in ("Cc", "Cf") for char in text)


def build_font_index(font, metadata):
    """Unicode→GID 允许多对一；空白占位不为缺失的汉字提供候选。"""
    reverse = defaultdict(set)
    for codepoint, name in (font.getBestCmap() or {}).items():
        reverse[font.getGlyphID(name)].add(chr(codepoint))
    glyphs = {}
    for gid, values in reverse.items():
        signatures = glyph_signatures(font, gid)
        if signatures is None:
            continue
        if signatures[0] == "blank":
            values = {value for value in values if blank_unicode(value)}
        if values:
            glyphs[str(gid)] = [sorted(values), list(signatures)]
    return {"schema_version": INDEX_VERSION, **metadata, "glyphs": glyphs}


class FontIndex:
    def __init__(self, payload):
        if payload.get("schema_version") != INDEX_VERSION:
            raise ValueError("unsupported font index version")
        self.metadata = {k: v for k, v in payload.items() if k != "glyphs"}
        self.glyphs = payload["glyphs"]
        self.shapes = [defaultdict(set) for _ in range(3)]
        for values, signatures in self.glyphs.values():
            for position, signature in enumerate(signatures):
                self.shapes[position][signature].update(values)

    def candidates(self, gid, signatures, mode):
        if not signatures:
            return set()
        if mode == "gid":
            values, expected = self.glyphs.get(str(gid), ([], None))
            return set(values) if signatures_match(signatures, expected) else set()
        # 精确匹配优先；只有精确索引未命中，才尝试微差匹配。
        exact = self.shapes[0].get(signatures[0], set())
        if exact:
            return set(exact)
        return set().union(*(self.shapes[i].get(signatures[i], set()) for i in (1, 2)))


@lru_cache(maxsize=1)
def reference_manifest():
    return json.loads((INDEX_ROOT / "manifest.json").read_text(encoding="utf-8"))


@lru_cache(maxsize=3)
def _load_index(filename, checksum):
    raw = (INDEX_ROOT / filename).read_bytes()
    if hashlib.sha256(raw).hexdigest() != checksum:
        raise ValueError("font index checksum mismatch")
    return FontIndex(json.loads(gzip.decompress(raw)))


def reference_indexes(name):
    family = font_family(name)
    for item in reference_manifest()["references"]:
        if family in {font_family(value) for value in item["families"]}:
            yield _load_index(item["file"], item["index_sha256"])


def choose_unicode(candidates):
    """保留唯一原字符；同义兼容字符按 NFKC 归一，不合并不同文字的同形字。"""
    values = {value for value in candidates if value and not any(unicodedata.category(c) in ("Cc", "Cf") for c in value)}
    if len(values) == 1:
        return next(iter(values))
    normalized = {unicodedata.normalize("NFKC", value) for value in values}
    return next(iter(normalized)) if len(normalized) == 1 else None
