"""ToUnicode 正常解码失败后，按当前字体验证并补充内存映射。"""

import hashlib
from io import BytesIO

from pdfminer.cmapdb import FileUnicodeMap
from pdfminer.pdfinterp import PDFResourceManager
from pdfminer.pdffont import PDFUnicodeNotDefined
from pdfminer.pdftypes import dict_value, list_value, resolve1, stream_value
from pdfminer.psparser import literal_name

from .font_index import (
    FontIndex, blank_unicode, build_font_index, choose_unicode,
    glyph_signatures, reference_indexes,
)


class _FontRecovery:
    def __init__(self, font, spec, objid, audit):
        self.font = font
        self.spec = spec
        self.audit = audit
        self.initialized = False
        self.attempted = set()
        self.references = []
        self.ttf = None
        self.gids = None
        self.known = {}
        self.record = {
            "font_object": objid if isinstance(objid, int) else str(objid),
            "font_name": str(font.basefont),
            "status": "unresolved",
            "known_mapping_count": 0,
            "validated_mapping_count": 0,
            "references": [], "recovered": [], "unresolved": [],
        }

    def _gid(self, cid):
        return self.gids.get(cid, 0) if self.gids is not None else cid

    def _initialize(self):
        from fontTools.ttLib import TTFont

        self.initialized = True
        self.audit.append(self.record)
        if not isinstance(self.font.unicode_map, FileUnicodeMap) or "ToUnicode" not in self.spec:
            self.record["reason"] = "no_existing_tounicode_evidence"
            return
        self.known = dict(self.font.unicode_map.cid2unichr)
        self.record["known_mapping_count"] = len(self.known)
        if not self.known:
            self.record["reason"] = "no_existing_tounicode_evidence"
            return
        descendant = dict_value(list_value(self.spec["DescendantFonts"])[0])
        if literal_name(descendant.get("Subtype")) != "CIDFontType2":
            self.record["reason"] = "unsupported_font_program"
            return
        descriptor = dict_value(descendant.get("FontDescriptor", {}))
        if "FontFile2" not in descriptor:
            self.record["reason"] = "font_not_embedded"
            return
        raw = stream_value(descriptor["FontFile2"]).get_data()
        self.record["embedded_font_sha256"] = hashlib.sha256(raw).hexdigest()
        self.ttf = TTFont(BytesIO(raw))
        gidmap = resolve1(descendant.get("CIDToGIDMap"))
        if gidmap is not None and hasattr(gidmap, "get_data"):
            data = gidmap.get_data()
            if len(data) % 2:
                raise ValueError("odd CIDToGIDMap byte count")
            self.gids = {i // 2: int.from_bytes(data[i:i + 2], "big") for i in range(0, len(data), 2)}
        elif gidmap is not None and literal_name(gidmap) != "Identity":
            self.record["reason"] = "unsupported_cid_to_gid_map"
            return
        signatures = {cid: glyph_signatures(self.ttf, self._gid(cid)) for cid in self.known}
        if not any(value and value[0] != "blank" for value in signatures.values()):
            self.record["reason"] = "no_visible_validation_evidence"
            return

        def candidates():
            if "cmap" in self.ttf and self.ttf.getBestCmap():
                yield FontIndex(build_font_index(self.ttf, {
                    "id": "embedded:" + self.record["embedded_font_sha256"],
                    "source": "pdf_embedded_cmap",
                }))
            yield from reference_indexes(self.font.basefont)

        rejected = []
        for reference in candidates():
            accepted_mode = None
            best_failures = None
            # 先验证整个字体的 GID 对应关系；编号不同才改用轮廓匹配。
            # 不拼接多个参考字体的局部成功项来宣称全部通过。
            modes = ("gid",) if reference.metadata.get("source") == "pdf_embedded_cmap" else ("gid", "outline")
            for mode in modes:
                failures = []
                for cid, text in self.known.items():
                    signature = signatures[cid]
                    values = reference.candidates(self._gid(cid), signature, mode)
                    if (not signature or (signature[0] == "blank" and not blank_unicode(text)) or text not in values):
                        failures.append(cid)
                if not failures:
                    accepted_mode = mode
                    break
                if best_failures is None or len(failures) < len(best_failures):
                    best_failures = failures
            if accepted_mode:
                self.references.append((reference, accepted_mode))
                self.record["references"].append({
                    **reference.metadata,
                    "mode": accepted_mode,
                })
                if reference.metadata.get("source") == "pdf_embedded_cmap":
                    break
            else:
                rejected.append({"reference_id": reference.metadata["id"],
                                 "mismatch_count": len(best_failures or []),
                                 "example_cids": (best_failures or [])[:10]})
        if not self.references:
            self.record["reason"] = "existing_mapping_not_verified" if rejected else "no_reference_font"
            self.record["rejected_references"] = rejected
            return
        self.record["validated_mapping_count"] = len(self.known)

    def recover(self, cid):
        if cid in self.attempted:
            return
        self.attempted.add(cid)
        try:
            if not self.initialized:
                self._initialize()
            values = set()
            if self.references:
                signatures = glyph_signatures(self.ttf, self._gid(cid))
                for reference, mode in self.references:
                    values.update(reference.candidates(self._gid(cid), signatures, mode))
            text = choose_unicode(values)
            if text is not None:
                # 仅补当前实际遇到的缺失项；已有 ToUnicode 永远不覆盖。
                self.font.unicode_map.cid2unichr.setdefault(cid, text)
                self.record["recovered"].append({"cid": cid, "unicode": text, "candidates": sorted(values)})
                self.record["status"] = "partial" if self.record["unresolved"] else "recovered"
            else:
                self.record["unresolved"].append({"cid": cid, "candidates": sorted(values)})
                if self.record["recovered"]:
                    self.record["status"] = "partial"
        except Exception as exc:
            # 字体损坏、索引缺失或不支持时仍走 pdfminer 原有未解码路径；
            # 错误进入审计，不把一次补偿失败扩大成整个文件打不开。
            if not self.initialized:
                self.initialized = True
                self.audit.append(self.record)
            self.references = []
            self.record["reason"] = "font_recovery_error"
            self.record["error_type"] = type(exc).__name__
            self.record["unresolved"].append({"cid": cid, "candidates": []})
            if self.record["recovered"]:
                self.record["status"] = "partial"


class RecoveryResourceManager(PDFResourceManager):
    """每个 PDF 单独持有恢复状态，不修改 pdfminer 的全局类或共享码表。"""

    def __init__(self, caching=True):
        super().__init__(caching=caching)
        self.unicode_recovery = []
        self._recovery_fonts = {}

    def get_font(self, objid, spec):
        font = super().get_font(objid, spec)
        if (literal_name(spec.get("Subtype")) != "Type0"
                or literal_name(spec.get("Encoding")) not in ("Identity-H", "Identity-V")
                or id(font) in self._recovery_fonts):
            return font
        recovery = _FontRecovery(font, spec, objid, self.unicode_recovery)
        self._recovery_fonts[id(font)] = recovery
        original = font.to_unichr

        def decode(cid):
            try:
                return original(cid)
            except PDFUnicodeNotDefined:
                recovery.recover(cid)
                return original(cid)

        font.to_unichr = decode
        return font


def enable_unicode_recovery(pdf):
    """仅在首次布局之前装配；正常字符解码不会访问参考字体索引。"""
    pdf.rsrcmgr = RecoveryResourceManager(caching=pdf.rsrcmgr.caching)
    pdf.unicode_recovery = pdf.rsrcmgr.unicode_recovery
    return pdf


def add_recovery_evidence(pdf, route_info):
    evidence = getattr(pdf, "unicode_recovery", None)
    return {**route_info, "pdf_unicode_recovery": evidence} if evidence else route_info
