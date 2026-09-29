"""使用独立生成的小字体验证补偿门禁，不依赖客户 PDF 或系统字体。"""

from io import BytesIO
from unittest.mock import patch

import pytest
from fontTools.fontBuilder import FontBuilder
from fontTools.pens.ttGlyphPen import TTGlyphPen
from fontTools.ttLib import TTFont
from pdfminer.pdffont import PDFUnicodeNotDefined
from pdfminer.pdftypes import PDFStream
from pdfminer.psparser import LIT

from ymb_standardization_core.readers.pdf.font_index import (
    FontIndex, build_font_index, choose_unicode, glyph_signatures, signatures_match,
)
from ymb_standardization_core.readers.pdf.unicode_recovery import RecoveryResourceManager


def make_font(cmap=None, order=None, same_shape=False):
    cmap = cmap or {65: "A", 66: "B", 67: "C"}
    order = order or [".notdef", "A", "B", "C"]
    builder = FontBuilder(2048, isTTF=True)
    builder.setupGlyphOrder(order)
    glyphs = {}
    for name in order:
        pen = TTGlyphPen(None)
        if name != ".notdef":
            width = 300 if same_shape else {"A": 300, "B": 500, "C": 700}[name]
            pen.moveTo((0, 0))
            pen.lineTo((width, 0))
            pen.lineTo((width, 1000))
            pen.lineTo((0, 1000))
            pen.closePath()
        glyphs[name] = pen.glyph()
    builder.setupGlyf(glyphs)
    builder.setupHorizontalMetrics({name: (1000, 0) for name in order})
    builder.setupHorizontalHeader(ascent=1500, descent=-400)
    builder.setupCharacterMap(cmap)
    builder.setupNameTable({"familyName": "AuditFont", "styleName": "Regular"})
    builder.setupOS2(sTypoAscender=1500, sTypoDescender=-400, usWinAscent=1500, usWinDescent=400)
    builder.setupPost()
    builder.font["maxp"].numGlyphs = len(order)
    return builder.font


def index_for(font, name="reference"):
    return FontIndex(build_font_index(font, {"id": name, "source": "test"}))


def pdf_spec(font, known, cid_to_gid=None, embedded_cmap=False):
    stream = BytesIO()
    font.save(stream)
    subset = TTFont(BytesIO(stream.getvalue()))
    if not embedded_cmap:
        del subset["cmap"]
    raw = BytesIO()
    subset.save(raw)
    descendant = {
        "Type": LIT("Font"), "Subtype": LIT("CIDFontType2"), "BaseFont": LIT("AuditFont"),
        "CIDSystemInfo": {"Registry": b"Adobe", "Ordering": b"Identity", "Supplement": 0},
        "FontDescriptor": {"FontName": LIT("AuditFont"), "FontBBox": [0, 0, 1000, 1500],
                           "FontFile2": PDFStream({}, raw.getvalue())},
        "CIDToGIDMap": LIT("Identity"),
    }
    if cid_to_gid is not None:
        gids = [cid_to_gid.get(cid, 0) for cid in range(max(cid_to_gid) + 1)]
        descendant["CIDToGIDMap"] = PDFStream({}, b"".join(gid.to_bytes(2, "big") for gid in gids))
    lines = [f"<{cid:04X}> <{text.encode('utf-16-be').hex()}>" for cid, text in known.items()]
    cmap = ("begincmap\n" + str(len(lines)) + " beginbfchar\n" + "\n".join(lines) + "\nendbfchar\nendcmap").encode()
    return {"Type": LIT("Font"), "Subtype": LIT("Type0"), "BaseFont": LIT("AuditFont"),
            "Encoding": LIT("Identity-H"), "DescendantFonts": [descendant],
            "ToUnicode": PDFStream({}, cmap)}


REFERENCE_PATH = "ymb_standardization_core.readers.pdf.unicode_recovery.reference_indexes"


def test_normal_tounicode_does_not_load_reference_indexes():
    manager = RecoveryResourceManager()
    with patch(REFERENCE_PATH, side_effect=AssertionError("正常解码不应访问字体库")):
        font = manager.get_font(1, pdf_spec(make_font(), {1: "A", 2: "B"}))
        assert font.to_unichr(1) == "A"
        assert font.to_unichr(2) == "B"
    assert manager.unicode_recovery == []


def test_recovery_is_lazy_preserves_known_and_only_adds_encountered_cid():
    source = make_font()
    manager = RecoveryResourceManager()
    with patch(REFERENCE_PATH, return_value=[index_for(source)]) as loader:
        font = manager.get_font(1, pdf_spec(source, {1: "A"}))
        assert font.to_unichr(2) == "B"
        assert font.to_unichr(2) == "B"
        assert font.unicode_map.cid2unichr == {1: "A", 2: "B"}
        assert loader.call_count == 1
    evidence = manager.unicode_recovery[0]
    assert evidence["validated_mapping_count"] == 1
    assert evidence["references"][0]["mode"] == "gid"
    assert evidence["recovered"] == [{"cid": 2, "unicode": "B", "candidates": ["B"]}]


@pytest.mark.parametrize("known", [{1: "C"}, {1: "A", 9: "C"}])
def test_any_existing_mapping_mismatch_blocks_entire_font_even_if_unused(known):
    source = make_font()
    manager = RecoveryResourceManager()
    with patch(REFERENCE_PATH, return_value=[index_for(source)]):
        font = manager.get_font(1, pdf_spec(source, known))
        with pytest.raises(PDFUnicodeNotDefined):
            font.to_unichr(2)
    assert font.unicode_map.cid2unichr == known
    assert manager.unicode_recovery[0]["reason"] == "existing_mapping_not_verified"


def test_reordered_subset_gids_use_outline_only_after_whole_font_validation():
    reference = make_font()
    subset = make_font(order=[".notdef", "B", "A", "C"])
    manager = RecoveryResourceManager()
    with patch(REFERENCE_PATH, return_value=[index_for(reference)]):
        font = manager.get_font(1, pdf_spec(subset, {10: "A"}, {10: 2, 11: 1}))
        assert font.to_unichr(11) == "B"
    assert manager.unicode_recovery[0]["references"][0]["mode"] == "outline"


def test_same_outline_different_gid_can_be_disambiguated():
    source = make_font(cmap={65: "A", 80: "B", 0x3A1: "C"}, same_shape=True)
    manager = RecoveryResourceManager()
    with patch(REFERENCE_PATH, return_value=[index_for(source)]):
        font = manager.get_font(1, pdf_spec(source, {1: "A"}))
        assert font.to_unichr(2) == "P"
    assert manager.unicode_recovery[0]["recovered"][0]["candidates"] == ["P"]


def test_same_gid_different_scripts_remain_unresolved():
    source = make_font(cmap={65: "A", 80: "B", 0x3A1: "B"})
    manager = RecoveryResourceManager()
    with patch(REFERENCE_PATH, return_value=[index_for(source)]):
        font = manager.get_font(1, pdf_spec(source, {1: "A"}))
        with pytest.raises(PDFUnicodeNotDefined):
            font.to_unichr(2)
    assert manager.unicode_recovery[0]["unresolved"][0]["candidates"] == ["P", "Ρ"]


def test_same_gid_semantic_compatibility_normalizes_common_character():
    source = make_font(cmap={65: "A", 0x4E00: "B", 0x2F00: "B"})
    manager = RecoveryResourceManager()
    with patch(REFERENCE_PATH, return_value=[index_for(source)]):
        font = manager.get_font(1, pdf_spec(source, {1: "A"}))
        assert font.to_unichr(2) == "一"
    assert choose_unicode({" ", "\u00a0", "\x7f"}) == " "


def test_separate_fonts_and_documents_do_not_share_missing_cids():
    first, second = make_font(), make_font(cmap={65: "A", 89: "B", 90: "C"})
    manager = RecoveryResourceManager()
    with patch(REFERENCE_PATH, side_effect=[[index_for(first)], [index_for(second)]]):
        one = manager.get_font(1, pdf_spec(first, {1: "A"}))
        two = manager.get_font(2, pdf_spec(second, {1: "A"}))
        assert one.to_unichr(2) == "B"
        assert two.to_unichr(2) == "Y"
    other = RecoveryResourceManager()
    untouched = other.get_font(1, pdf_spec(first, {1: "A"}))
    assert 2 not in untouched.unicode_map.cid2unichr
    assert len(manager.unicode_recovery) == 2 and other.unicode_recovery == []


def test_reference_disagreement_does_not_pick_first_font():
    first, second = make_font(), make_font(cmap={65: "A", 89: "B", 90: "C"})
    manager = RecoveryResourceManager()
    with patch(REFERENCE_PATH, return_value=[index_for(first), index_for(second, "other")]):
        font = manager.get_font(1, pdf_spec(first, {1: "A"}))
        with pytest.raises(PDFUnicodeNotDefined):
            font.to_unichr(2)


def test_small_coordinate_difference_is_accepted_but_large_change_is_not():
    source = make_font()
    before = glyph_signatures(source, 1)
    source["glyf"]["A"].coordinates[1] = (301, 0)
    nearby = glyph_signatures(source, 1)
    assert before[0] != nearby[0]
    assert signatures_match(before, nearby)
    source["glyf"]["A"].coordinates[1] = (350, 0)
    assert not signatures_match(before, glyph_signatures(source, 1))


def test_missing_reference_keeps_original_failure_path_and_records_reason():
    manager = RecoveryResourceManager()
    with patch(REFERENCE_PATH, side_effect=FileNotFoundError):
        font = manager.get_font(1, pdf_spec(make_font(), {1: "A"}))
        with pytest.raises(PDFUnicodeNotDefined):
            font.to_unichr(2)
        assert font.to_unichr(1) == "A"
    assert manager.unicode_recovery[0]["error_type"] == "FileNotFoundError"


def test_embedded_cmap_is_usable_without_external_font_catalog():
    manager = RecoveryResourceManager()
    with patch(REFERENCE_PATH, side_effect=AssertionError("内嵌 cmap 通过后无需外部字体")):
        font = manager.get_font(1, pdf_spec(make_font(), {1: "A"}, embedded_cmap=True))
        assert font.to_unichr(2) == "B"
    assert manager.unicode_recovery[0]["references"][0]["source"] == "pdf_embedded_cmap"


def test_empty_existing_mapping_has_no_validation_evidence():
    manager = RecoveryResourceManager()
    with patch(REFERENCE_PATH, side_effect=AssertionError("无已知映射不得尝试参考补偿")):
        font = manager.get_font(1, pdf_spec(make_font(), {}))
        with pytest.raises(PDFUnicodeNotDefined):
            font.to_unichr(2)
    assert manager.unicode_recovery[0]["reason"] == "no_existing_tounicode_evidence"


def test_index_build_selects_only_requested_font_and_removes_old_publication(tmp_path):
    import hashlib
    import importlib.util
    import json
    from pathlib import Path

    source = tmp_path / "font.ttf"
    make_font().save(source)
    checksum = hashlib.sha256(source.read_bytes()).hexdigest()
    catalog = tmp_path / "catalog.json"
    entry = {"id": "chosen:0", "source": "local_system", "path": source.name,
             "sha256": checksum, "families": ["AuditFont"], "version": 1, "face": 0}
    catalog.write_text(json.dumps({"scope": {"dataset": "test"},
                                  "reference_candidates": [entry, {**entry, "id": "other:0", "path": "absent.ttf"}]}))
    output = tmp_path / "indexes"
    output.mkdir()
    (output / "old.json.gz").write_bytes(b"obsolete")
    (output / "README.md").write_text("keep")
    manifest = output / "manifest.json"
    manifest.write_text(json.dumps({"references": [{"file": "old.json.gz"}]}))
    script = Path(__file__).resolve().parents[1] / "tools/qa/build_pdf_font_indexes.py"
    spec = importlib.util.spec_from_file_location("font_index_builder", script)
    builder = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(builder)

    previous = manifest.read_bytes()
    with pytest.raises(ValueError):
        builder.build(catalog, output, ["not-in-catalog"])
    assert manifest.read_bytes() == previous and (output / "old.json.gz").exists()
    assert builder.build(catalog, output, ["chosen:0"]) == 1
    result = json.loads(manifest.read_text())
    assert result["font_families"] == ["AuditFont"]
    assert [item["id"] for item in result["references"]] == ["chosen:0"]
    assert not (output / "old.json.gz").exists()
    assert (output / "README.md").read_text() == "keep"
    assert len(list(output.glob("*.json.gz"))) == 1
