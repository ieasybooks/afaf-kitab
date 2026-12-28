#!/usr/bin/env python3
"""Strict compatibility & regression matrix for the universal Rust/WASM Afaf OpenType patcher.

Tests ALL real Arabic fonts in `data/test_fonts/*.ttf` plus additional stress fixtures:
  1. Patches via `engine/target/release/afaf-patch --woff2` (native CLI + pure-Rust `woff2-rs`)
  2. Strict HarfBuzz verification (`uharfbuzz`):
     - Complete redaction (ZERO surviving visible original glyphs!) on:
       `شرموطة`, `كسمممممك`, `شــــرمــــوطــــة`, `مُعَرِّصٌ`, `ياكلب`, `كس`, `قلاوي`, `أحا`
     - Multi-word & overlapping 3-word curses (`ابن الكلب`, `يا حمار`, `أنت وسخة`, `أنت ملعون أبوك`, `يا ملعون أبوك`)
     - Safe rescues & benign Arabic (`شرم الشيخ`, `كلب أهل الكهف`, `يا كلب صيد`, `هو ابن ستين عامًا`, `كان الحصان يأكل التبن`, Quranic text)
     - `ss01` Strict mode, `ss02` Stars mode, `ss03` 1-letter Hint mode (verifies ONLY cluster 0 / 1st letter survives — no 2-letter ligature leak!), `ss04` Reveal parity (exact glyph/GPOS match against original font with `ss04` enabled on original too so host `ss04` alternates don't falsely mask real bugs!)
     - Variable fonts at `wght=700` (`gvar`/`HVAR`/`VVAR` integrity)
     - Exact GID-range leak check (`old_n <= gid < bar_gid_start`) — works even on `post` v3.0 fonts!
     - `name` table weight/subfamily preservation (no Bold -> `-Regular` collision!)
  3. True WOFF2 decompression & shaping verification (not just file size > 1KB!)
  4. Real headless Google Chrome OTS (`FontFace.load()`) validation on EVERY patched WOFF2!
  5. Extra stress gates:
     - Large multi-script TrueType font (`FreeSerif.ttf`, 13,477 glyphs)
     - Variable Font with GSUB `FeatureVariations` (`rvrn` at `wght=900`) & `LangSys.requiredFeatureIndex` (`rlig`)
     - Direct `afaf_engine.wasm` C-ABI round-trip test in Node.js (TTF + WOFF1 + WOFF2 + WOFF2 export + invalid input)

Exits with non-zero code on ANY failure!
"""
from __future__ import annotations

from concurrent.futures import ThreadPoolExecutor
import html as html_mod
import http.server
import io
import json
import os
import re
import subprocess
import sys
import tempfile
import threading
import time
from pathlib import Path

import uharfbuzz as hb
from fontTools.ttLib import TTFont
from fontTools.ttLib.tables import otTables as ot

ROOT = Path(__file__).resolve().parents[1]
PATCHER_BIN = ROOT / "engine/target/release/afaf-patch"
WASM_BIN = ROOT / "engine/target/wasm32-unknown-unknown/release/afaf_engine.wasm"
FONTS_DIR = ROOT / "data/test_fonts"
OUT_DIR = ROOT / "data/patched_test_fonts"
FREESERIF_PATH = Path("/usr/share/fonts/truetype/freefont/FreeSerif.ttf")


def shape(hbf: hb.Font, text: str, feats: dict[str, bool] | None = None):
    buf = hb.Buffer()
    buf.add_str(text)
    buf.guess_segment_properties()
    hb.shape(hbf, buf, feats or {})
    infos = [(i.codepoint, i.cluster) for i in buf.glyph_infos]
    pos = [(p.x_advance, p.x_offset, p.y_offset) for p in buf.glyph_positions]
    return infos, pos


def decode_woff2_bytes(w2_path: Path) -> bytes:
    ft = TTFont(str(w2_path))
    ft.flavor = None
    buf = io.BytesIO()
    ft.save(buf)
    ft.close()
    return buf.getvalue()


def test_single_font(ttf_path: Path) -> dict:
    out_ttf = OUT_DIR / ttf_path.name
    out_w2 = OUT_DIR / (ttf_path.stem + ".woff2")
    res = {
        "file": ttf_path.name,
        "patch_ok": False,
        "hb_ok": False,
        "woff2_ok": False,
        "is_vf": False,
        "patch_ms": 0.0,
        "errors": [],
    }

    # 1. Run native Rust patcher (producing BOTH .ttf and pure-Rust woff2-rs .woff2!)
    proc = subprocess.run(
        [str(PATCHER_BIN), str(ttf_path), str(out_ttf), "--woff2", str(out_w2)],
        capture_output=True,
        text=True,
        timeout=90,
    )
    if proc.returncode != 0:
        res["errors"].append(f"patch_fail: {(proc.stderr or proc.stdout).strip()[:240]}")
        return res

    meta = json.loads(proc.stdout.strip())
    st = meta["stats"]
    res["patch_ok"] = True
    res["patch_ms"] = meta["elapsed_ms"]
    res["is_vf"] = st["is_variable"]
    res["family"] = st["family_name"]
    res["subfamily"] = st.get("subfamily_name", "Regular")
    res["orig_glyphs"] = st["original_glyphs"]
    res["total_glyphs"] = st["total_glyphs"]

    old_n = st["original_glyphs"]
    blank_gid = st["blank_gid"]
    bar_start = st["bar_gid_start"]
    star_gid = st["star_gid"]
    total_n = st["total_glyphs"]

    # Exact GID-range sets (100% independent of post v2 vs v3 glyph names!)
    # Exclude the zero-width empty `blank_gid` from internal leak alerts (verified empty & 0-adv below!)
    # Also include any helper glyphs after `star_gid` (e.g. `af_colr_reset_*`) so they can never leak into GSUB output.
    internal_gid_set = (set(range(old_n, bar_start)) - {blank_gid}) | set(range(star_gid + 1, total_n))
    bar_gids = set(range(bar_start, star_gid))
    star_gids = {star_gid}

    # Verify GSUB FeatureList is strictly alphabetically sorted + check name table weight preservation
    ft_out = TTFont(str(out_ttf))
    ft_orig = TTFont(str(ttf_path), lazy=True)
    glyf_out = ft_out["glyf"]
    hmtx_out = ft_out["hmtx"]
    gorder = ft_out.getGlyphOrder()
    errs = []

    ftags = [fr.FeatureTag for fr in ft_out["GSUB"].table.FeatureList.FeatureRecord]
    if ftags != sorted(ftags):
        errs.append("unsorted_feature_list")

    # OpenType GSUB spec prohibits MultipleSubst glyphCount == 0.
    # Verify Afaf adds ZERO empty MultipleSubst entries beyond any pre-existing ones in the host font.
    def count_empty_ms(ft):
        if "GSUB" not in ft:
            return 0
        return sum(
            1
            for lk in ft["GSUB"].table.LookupList.Lookup
            for st in lk.SubTable
            for inner in [st.ExtSubTable if lk.LookupType == 7 else st]
            if (st.ExtensionLookupType if lk.LookupType == 7 else lk.LookupType) == 2
            for v in inner.mapping.values()
            if len(v) == 0
        )

    empty_ms_out = count_empty_ms(ft_out)
    empty_ms_orig = count_empty_ms(ft_orig)
    if empty_ms_out > empty_ms_orig:
        errs.append(f"afaf_added_empty_multiple_subst({empty_ms_out - empty_ms_orig})")
    blank_name = gorder[blank_gid]
    if glyf_out[blank_name].numberOfContours != 0 or hmtx_out[blank_name][0] != 0:
        errs.append(f"non_empty_blank_gid({blank_gid})")

    if st.get("has_colr_palettes"):
        if "COLR" not in ft_out or total_n <= star_gid + 1:
            errs.append("missing_colr_or_reset_glyph")
        else:
            colr_layers = ft_out["COLR"].ColorLayers
            vmtx_out = ft_out["vmtx"] if "vmtx" in ft_out else None
            reset_names = {gorder[gid] for gid in range(star_gid + 1, total_n)}
            expected_colr = len(bar_gids) + 1
            colr_ok = len(colr_layers) == expected_colr
            for g, ls in colr_layers.items():
                if (
                    len(ls) != 2
                    or ls[0].name != g
                    or ls[0].colorID != (1 if g == gorder[star_gid] else 0)
                    or ls[1].name not in reset_names
                    or ls[1].colorID != 0xFFFF
                ):
                    colr_ok = False
                    break
                rg_name = ls[1].name
                rg = glyf_out[rg_name]
                bg = glyf_out[g]
                rg.recalcBounds(glyf_out)
                bg.recalcBounds(glyf_out)
                if (
                    rg.numberOfContours != 2
                    or hmtx_out[rg_name][0] != hmtx_out[g][0]
                    or not (bg.xMin <= rg.xMin < rg.xMax <= bg.xMax and bg.yMin <= rg.yMin < rg.yMax <= bg.yMax)
                ):
                    colr_ok = False
                    break
                if vmtx_out is not None:
                    b_vadv, b_tsb = vmtx_out[g]
                    r_vadv, r_tsb = vmtx_out[rg_name]
                    if r_vadv != b_vadv or (rg.yMax + r_tsb) != (bg.yMax + b_tsb):
                        colr_ok = False
                        break
            if not colr_ok:
                errs.append("bad_colr_reset_layers")

    orig_sub = ft_orig["name"].getDebugName(17) or ft_orig["name"].getDebugName(2) or "Regular"
    pat_ps = ft_out["name"].getDebugName(6) or ""
    if "bold" in orig_sub.lower() and "regular" in pat_ps.lower() and "bold" not in pat_ps.lower():
        errs.append(f"name_weight_collision({orig_sub}->{pat_ps})")
    ft_orig.close()

    # Precompute which original GIDs are visually non-empty (have outlines or positive advance)
    orig_visible_gids = set()
    for gid in range(old_n):
        gn = gorder[gid]
        if glyf_out[gn].numberOfContours != 0 or hmtx_out[gn][0] > 0:
            orig_visible_gids.add(gid)
    ft_out.close()

    # 2. True WOFF2 decompression & shaping parity check
    pat_ttf_bytes = out_ttf.read_bytes()
    orig_hb = hb.Font(hb.Face(hb.Blob(ttf_path.read_bytes())))
    pat_hb = hb.Font(hb.Face(hb.Blob(pat_ttf_bytes)))

    try:
        w2_decoded = decode_woff2_bytes(out_w2)
        w2_hb = hb.Font(hb.Face(hb.Blob(w2_decoded)))
        if shape(w2_hb, "هذا شرموطة وشرم الشيخ") != shape(pat_hb, "هذا شرموطة وشرم الشيخ"):
            errs.append("woff2_shape_mismatch")
        else:
            res["woff2_ok"] = True
            res["woff2_kb"] = round(out_w2.stat().st_size / 1024, 1)
    except Exception as e:
        errs.append(f"woff2_decode_fail:{e}")

    def check_leaks(lbl: str, infos):
        leaked = [g for g, _ in infos if g in internal_gid_set]
        if leaked:
            errs.append(f"leak({lbl}:{leaked[:3]})")

    def check_complete_word_redaction(lbl: str, word: str, feats={}):
        """Verify EVERY visible glyph in a standalone bad word is replaced by a bar (0 original outlines left!)."""
        infos, _ = shape(pat_hb, word, feats)
        check_leaks(lbl, infos)
        bars = [g for g, _ in infos if g in bar_gids]
        leftovers = [g for g, _ in infos if g in orig_visible_gids]
        if not bars:
            errs.append(f"no_bar({lbl})")
        if leftovers:
            errs.append(f"partial_redact({lbl}:{[gorder[g] for g in leftovers[:3]]})")

    def check_has_bar(lbl: str, text: str, feats={}):
        infos, _ = shape(pat_hb, text, feats)
        check_leaks(lbl, infos)
        if not any(g in bar_gids for g, _ in infos):
            errs.append(f"no_bar({lbl})")

    def check_no_redact(lbl: str, text: str, feats={}):
        infos, _ = shape(pat_hb, text, feats)
        check_leaks(lbl, infos)
        if any(g in bar_gids or g in star_gids for g, _ in infos):
            errs.append(f"false_redact({lbl})")

    # Complete single-word redaction (ZERO surviving visible outlines, tatweels, or ligated diacritics!)
    check_complete_word_redaction("full_sharmouta", "شرموطة")
    check_complete_word_redaction("full_elong", "كسمممممك")
    check_complete_word_redaction("full_tatweel", "شــــرمــــوطــــة")
    check_complete_word_redaction("full_harakat", "مُعَرِّصٌ")
    check_complete_word_redaction("full_trail_tatweel", "مُعَرِّصـٌ")
    check_complete_word_redaction("full_trail_tat_lig", "مُعَرِّصـٌـُ")
    check_complete_word_redaction("full_lead_tatweel", "ـمُعَرِّصٌ")
    check_complete_word_redaction("full_lead_tat_damma", "ـُمُعَرِّصٌ")
    check_complete_word_redaction("full_lead_tat_zb", "ـُزب")
    check_complete_word_redaction("full_mid_tat_damma", "مـُعرص")
    check_complete_word_redaction("full_yakalb", "ياكلب")
    check_complete_word_redaction("full_kus", "كس")
    check_complete_word_redaction("full_qlawi", "قلاوي")
    check_complete_word_redaction("full_aha", "أحا")

    # Multi-word & overlapping 3-word curses (verify ALL non-space words are redacted!)
    def check_all_words_redacted(lbl: str, text: str, expected_non_space_orig: int = 0):
        infos, _ = shape(pat_hb, text)
        check_leaks(lbl, infos)
        bars = [g for g, _ in infos if g in bar_gids]
        # Exclude only genuine whitespace clusters (`text[cl].isspace()`, handles localized `space.ar` & post v3!)
        orig_left = [
            g for g, cl in infos
            if g in orig_visible_gids and not (0 <= cl < len(text) and text[cl].isspace())
        ]
        if not bars or len(orig_left) > expected_non_space_orig:
            errs.append(f"incomplete_multi({lbl}:bars={len(bars)},left={[gorder[g] for g in orig_left[:4]]})")

    check_all_words_redacted("multi_ibn", "ابن الكلب", 0)
    check_has_bar("multi_voc", "يا حمار")
    check_has_bar("overlap_wasikha", "أنت وسخة")
    check_has_bar("overlap_maloon_anta", "أنت ملعون أبوك")
    check_has_bar("overlap_maloon_ya", "يا ملعون أبوك")
    check_all_words_redacted("overlap_yalan_ukht_kalb", "يلعن أخت الكلب", 0)
    check_all_words_redacted("overlap_sex_nik_ummak", "سكس نيك أمك", 0)

    # Clean & safe rescues
    check_no_redact("safe_sharm", "سافرت إلى شرم الشيخ")
    check_no_redact("safe_kalb", "كلب أهل الكهف وكلب صيد")
    check_no_redact("safe_ya_kalb_sayd", "يا كلب صيد مدرب")
    check_no_redact("safe_ibn_sitteen", "هو ابن ستين عامًا")
    check_no_redact("safe_horse_hay", "كان الحصان يأكل التبن")
    check_no_redact("safe_quran", "بِسْمِ اللَّهِ الرَّحْمَٰنِ الرَّحِيمِ وَالْعَيْنَ بِالْعَيْنِ")
    check_no_redact("t2_off_def", "أنت غبي وتافه وحقير")

    # ss01 Strict
    check_has_bar("ss01_strict", "أنت غبي وتافه وحقير", {"ss01": True})

    # ss02 Stars (complete redaction into stars only!)
    inf_st, _ = shape(pat_hb, "شرموطة", {"ss02": True})
    check_leaks("ss02", inf_st)
    if not any(g in star_gids for g, _ in inf_st) or any(g in bar_gids for g, _ in inf_st) or any(g in orig_visible_gids for g, _ in inf_st):
        errs.append("ss02_fail")

    # ss03 Hint: MUST keep ONLY letter 1 (cluster == 0, NOT a 2-letter ligature!) + bars!
    inf_h, _ = shape(pat_hb, "شرموطة", {"ss03": True})
    check_leaks("ss03", inf_h)
    kept_orig = [(g, cl) for g, cl in inf_h if g in orig_visible_gids]
    bar_clusters = {cl for g, cl in inf_h if g in bar_gids}
    if not kept_orig or not bar_clusters or any(cl > 0 for _, cl in kept_orig) or sum(1 for g, _ in inf_h if g in bar_gids) < 5:
        errs.append(f"ss03_fail(kept={[(gorder[g], cl) for g, cl in kept_orig]},bars={sum(1 for g, _ in inf_h if g in bar_gids)})")

    # Verify isolated-letter identity on Amiri & Noto Naskh Arabic (catches Type-2 `init` contextual leak!)
    if ttf_path.name.startswith(("Amiri__", "Noto_Naskh_Arabic__")):
        isol_sheen_infos, _ = shape(orig_hb, "ش")
        isol_sheen_gids = {g for g, _ in isol_sheen_infos}
        kept_gids = {g for g, _ in kept_orig}
        if not (kept_gids & isol_sheen_gids):
            errs.append(f"ss03_not_isolated_sheen(kept={kept_gids},expected={isol_sheen_gids})")

    # Short 2-letter word in ss03, ss02+ss03, and leading tatweel `ـزب` in ss03!
    inf_zb, _ = shape(pat_hb, "زب", {"ss03": True})
    check_leaks("ss03_zb", inf_zb)
    zb_kept = [(g, cl) for g, cl in inf_zb if g in orig_visible_gids]
    if not zb_kept or any(cl > 0 for _, cl in zb_kept) or not any(g in bar_gids for g, _ in inf_zb):
        errs.append(f"ss03_zb_fail(kept={[(gorder[g], cl) for g, cl in zb_kept]})")

    # Collect exact host tatweel + leading-damma + `.notdef` GIDs from the original font so we catch
    # EVERY surviving contextual tatweel (e.g. Amiri `glyph04883`), `.notdef` (Blaka/Gulzar), or floating
    # damma (`uni064F`/`dammaar`/`DammaNS`) while allowing valid decomposed isolated `ز` (`Reh` + `DotAbove`)!
    forbidden_lead_gids = (
        {0}
        | {g for g, cl in shape(orig_hb, "ـزب")[0] if cl == 0}
        | {g for g, cl in shape(orig_hb, "ـُزب")[0] if cl == 0}
    )
    orig_z_gids = {g for g, _ in shape(orig_hb, "ز")[0]}
    for label, txt, b_cl in [("ss03_lead_tat_zb", "ـزب", 2), ("ss03_lead_tat_damma_zb", "ـُزب", 3)]:
        inf_lzb, _ = shape(pat_hb, txt, {"ss03": True})
        check_leaks(label, inf_lzb)
        lzb_kept = [(g, cl) for g, cl in inf_lzb if g in orig_visible_gids]
        bad_lead = any(g in forbidden_lead_gids or cl >= b_cl for g, cl in lzb_kept)
        bad_isol_amiri = ttf_path.name.startswith(("Amiri__", "Noto_Naskh_Arabic__")) and any(
            g not in orig_z_gids for g, _ in lzb_kept
        )
        if not lzb_kept or bad_lead or bad_isol_amiri or not any(g in bar_gids for g, _ in inf_lzb):
            errs.append(f"{label}_fail(kept={[(gorder[g], cl) for g, cl in lzb_kept]})")

    inf_zb_st, _ = shape(pat_hb, "زب", {"ss02": True, "ss03": True})
    check_leaks("ss02_ss03_zb", inf_zb_st)
    zbs_kept = [(g, cl) for g, cl in inf_zb_st if g in orig_visible_gids]
    if not zbs_kept or any(cl > 0 for _, cl in zbs_kept) or not any(g in star_gids for g, _ in inf_zb_st):
        errs.append(f"ss02_ss03_zb_fail(kept={[(gorder[g], cl) for g, cl in zbs_kept]})")

    # ss04 Reveal: exact parity with original font (with ss04 enabled on orig too, since host fonts like IBM Plex may define ss04 for digits)
    sample = "تعليق شرموطة وابن الكلب ويا حمار وسليم شرم الشيخ"
    i_o, p_o = shape(orig_hb, sample, {"ss04": True})
    i_r, p_r = shape(pat_hb, sample, {"ss04": True})
    check_leaks("ss04", i_r)
    if list(zip(i_r, p_r)) != list(zip(i_o, p_o)):
        errs.append(f"ss04_parity_diff({len(i_r)}vs{len(i_o)})")

    # Clean text default parity (ZERO shaping changes on clean Arabic!)
    clean_sample = "بِسْمِ اللَّهِ الرَّحْمَٰنِ الرَّحِيمِ — شرم الشيخ وكلب أهل الكهف"
    ci_o, cp_o = shape(orig_hb, clean_sample)
    ci_p, cp_p = shape(pat_hb, clean_sample)
    if list(zip(ci_p, cp_p)) != list(zip(ci_o, cp_o)):
        errs.append(f"clean_parity_diff({len(ci_p)}vs{len(ci_o)})")

    # Variable font axis variation test
    if res["is_vf"]:
        try:
            pat_hb.set_variations({"wght": 700})
            inf_vf, _ = shape(pat_hb, "يا حمار وشرم الشيخ")
            check_leaks("vf_700", inf_vf)
            if not any(g in bar_gids for g, _ in inf_vf):
                errs.append("vf_wght700_no_bar")
        except Exception as e:
            errs.append(f"vf_var_err:{e}")

    res["errors"].extend(errs)
    res["hb_ok"] = len(errs) == 0 and res["woff2_ok"]
    return res


def test_vf_feature_variations_and_required_feature() -> tuple[bool, str]:
    """Build a synthetic Estedad VF fixture containing BOTH:
    1. A GSUB `FeatureVariations` `rvrn` conditional substitution active at `wght >= 800`, AND
    2. A `LangSys.ReqFeatureIndex` pointing to `rlig` (required lam-alef feature).
    Verify BOTH survive patching intact!
    """
    src_vf = FONTS_DIR / "Estedad__VF.ttf"
    if not src_vf.exists():
        return False, "Missing Estedad__VF.ttf"

    with tempfile.TemporaryDirectory() as td:
        fix_in = Path(td) / "estedad_fv_req.ttf"
        fix_out = Path(td) / "estedad_fv_req_afaf.ttf"
        ft = TTFont(str(src_vf))
        gsub = ft["GSUB"].table
        cmap = ft.getBestCmap()

        # 1. Create a SingleSubst lookup mapping 'ب' -> 'ت' for rvrn at wght >= 800
        g_a, g_b = cmap[0x0628], cmap[0x062A]
        st_sub = ot.SingleSubst()
        st_sub.Format = 2
        st_sub.mapping = {g_a: g_b}
        lk_rvrn = ot.Lookup()
        lk_rvrn.LookupType = 1
        lk_rvrn.LookupFlag = 0
        lk_rvrn.SubTable = [st_sub]
        lk_rvrn.SubTableCount = 1
        rvrn_lk_idx = len(gsub.LookupList.Lookup)
        gsub.LookupList.Lookup.append(lk_rvrn)
        gsub.LookupList.LookupCount = len(gsub.LookupList.Lookup)

        # Insert empty `rvrn` feature in sorted order (and find `rlig` index)
        recs = list(gsub.FeatureList.FeatureRecord)
        f_rvrn = ot.FeatureRecord()
        f_rvrn.FeatureTag = "rvrn"
        f_rvrn.Feature = ot.Feature()
        f_rvrn.Feature.FeatureParams = None
        f_rvrn.Feature.LookupListIndex = []
        f_rvrn.Feature.LookupCount = 0
        pos = next((i for i, r in enumerate(recs) if r.FeatureTag > "rvrn"), len(recs))
        recs.insert(pos, f_rvrn)
        gsub.FeatureList.FeatureRecord = recs
        gsub.FeatureList.FeatureCount = len(recs)
        for srec in gsub.ScriptList.ScriptRecord:
            for ls in [srec.Script.DefaultLangSys] + [lr.LangSys for lr in srec.Script.LangSysRecord]:
                if ls:
                    ls.FeatureIndex = sorted([fi + 1 if fi >= pos else fi for fi in ls.FeatureIndex] + [pos])
                    ls.FeatureCount = len(ls.FeatureIndex)

        # 2. Set ReqFeatureIndex to `rlig` on all LangSyses!
        rlig_idx = next(i for i, r in enumerate(gsub.FeatureList.FeatureRecord) if r.FeatureTag == "rlig")
        for srec in gsub.ScriptList.ScriptRecord:
            for ls in [srec.Script.DefaultLangSys] + [lr.LangSys for lr in srec.Script.LangSysRecord]:
                if ls:
                    ls.ReqFeatureIndex = rlig_idx
                    ls.FeatureIndex = [fi for fi in ls.FeatureIndex if fi != rlig_idx]
                    ls.FeatureCount = len(ls.FeatureIndex)

        # 3. Attach FeatureVariations (wght >= 800 -> alternate rvrn with rvrn_lk_idx!)
        cond = ot.ConditionTable()
        cond.Format = 1
        cond.AxisIndex = 0  # wght
        cond.FilterRangeMinValue = 0.7
        cond.FilterRangeMaxValue = 1.0
        cset = ot.ConditionSet()
        cset.ConditionTable = [cond]
        cset.ConditionCount = 1

        alt_feat = ot.Feature()
        alt_feat.FeatureParams = None
        alt_feat.LookupListIndex = [rvrn_lk_idx]
        alt_feat.LookupCount = 1
        fts_rec = ot.FeatureTableSubstitutionRecord()
        fts_rec.FeatureIndex = pos
        fts_rec.Feature = alt_feat
        fts = ot.FeatureTableSubstitution()
        fts.Version = 0x00010000
        fts.SubstitutionRecord = [fts_rec]
        fts.SubstitutionCount = 1

        fvr = ot.FeatureVariationRecord()
        fvr.ConditionSet = cset
        fvr.FeatureTableSubstitution = fts
        fv = ot.FeatureVariations()
        fv.Version = 0x00010000
        fv.FeatureVariationRecord = [fvr]
        fv.FeatureVariationCount = 1
        gsub.FeatureVariations = fv
        gsub.Version = 0x00010001

        ft.save(str(fix_in))
        ft.close()

        proc = subprocess.run([str(PATCHER_BIN), str(fix_in), str(fix_out)], capture_output=True, text=True, timeout=30)
        if proc.returncode != 0:
            return False, f"patch failed: {proc.stderr}"

        meta = json.loads(proc.stdout.strip())
        old_n = meta["stats"]["original_glyphs"]
        bar_start = meta["stats"]["bar_gid_start"]

        ohb = hb.Font(hb.Face(hb.Blob(fix_in.read_bytes())))
        phb = hb.Font(hb.Face(hb.Blob(fix_out.read_bytes())))

        # Test rvrn at wght=900 ('ب' -> 'ت'!)
        ohb.set_variations({"wght": 900})
        phb.set_variations({"wght": 900})
        i_o, _ = shape(ohb, "ب")
        i_p, _ = shape(phb, "ب")
        if i_p != i_o:
            return False, f"rvrn at wght=900 broke: orig={i_o} pat={i_p}"

        # Test required rlig lam-alef ("لا") parity!
        la_o, lp_o = shape(ohb, "لا")
        la_p, lp_p = shape(phb, "لا")
        if (la_p, lp_p) != (la_o, lp_o):
            return False, f"required rlig lam-alef broke: orig={la_o} pat={la_p}"

        # Test Afaf redaction still works at wght=900 with 0 leaks!
        inf_bad, _ = shape(phb, "شرموطة")
        if any(old_n <= g < bar_start for g, _ in inf_bad) or not any(g >= bar_start for g, _ in inf_bad):
            return False, f"Afaf redaction broke at wght=900: {inf_bad}"

        return True, "OK (rvrn wght=900 + required rlig + Afaf redaction verified)"


def test_wasm_abi_in_node() -> tuple[bool, str]:
    """Directly invoke `afaf_engine.wasm` in Node.js on ACTUAL TTF, WOFF1, AND WOFF2 inputs,
    export WOFF2, decode it back to TTF, and verify HarfBuzz shaping parity in Python!"""
    if not WASM_BIN.exists():
        return False, f"Missing WASM binary: {WASM_BIN}"
    script = r"""
const fs = require('fs');
(async () => {
  const wasmBytes = fs.readFileSync(process.argv[1]);
  const { instance } = await WebAssembly.instantiate(wasmBytes, {});
  const w = instance.exports;
  const readStr = (p, l) => new TextDecoder().decode(new Uint8Array(w.memory.buffer.slice(p, p + l)));
  const readBuf = (p, l) => new Uint8Array(w.memory.buffer.slice(p, p + l));

  function runPatch(path) {
    const inp = fs.readFileSync(path);
    const p = w.afaf_alloc(inp.length);
    if (!p) throw new Error('alloc failed for ' + path);
    new Uint8Array(w.memory.buffer, p, inp.length).set(inp);
    const rc = w.afaf_patch_font(p, inp.length);
    w.afaf_free(p, inp.length);
    if (rc !== 0) throw new Error('patch failed for ' + path + ': ' + readStr(w.afaf_error_ptr(), w.afaf_error_len()));
    const st = JSON.parse(readStr(w.afaf_stats_ptr(), w.afaf_stats_len()));
    const ttf = readBuf(w.afaf_result_ptr(), w.afaf_result_len());
    return { st, ttf };
  }

  // 1. TTF input + WOFF2 encode output
  const rTtf = runPatch(process.argv[2]);
  const rcW2 = w.afaf_encode_last_woff2();
  if (rcW2 !== 0) throw new Error('WOFF2 encode failed: ' + readStr(w.afaf_error_ptr(), w.afaf_error_len()));
  const w2Out = readBuf(w.afaf_woff2_ptr(), w.afaf_woff2_len());
  fs.writeFileSync(process.argv[5], rTtf.ttf);
  fs.writeFileSync(process.argv[6], w2Out);

  // 2. WOFF1 input
  const rW1 = runPatch(process.argv[3]);
  fs.writeFileSync(process.argv[7], rW1.ttf);

  // 3. WOFF2 input
  const rW2 = runPatch(process.argv[4]);
  fs.writeFileSync(process.argv[8], rW2.ttf);

  // 4. Reject invalid input cleanly without trapping
  const bad = Buffer.from('not a font');
  const pb = w.afaf_alloc(bad.length);
  new Uint8Array(w.memory.buffer, pb, bad.length).set(bad);
  const rcBad = w.afaf_patch_font(pb, bad.length);
  w.afaf_free(pb, bad.length);
  if (rcBad === 0) throw new Error('Bad font unexpectedly succeeded');

  // 5. Reject oversized allocation (> 32 MB) cleanly by returning 0 (null)
  if (w.afaf_alloc(40 * 1024 * 1024) !== 0) throw new Error('Oversized alloc did not return null');

  console.log(JSON.stringify({ ok: true, family: rW2.st.family_name, ttf_family: rTtf.st.family_name, w2_kb: Math.round(w2Out.length / 102.4) / 10 }));
})();
"""
    with tempfile.TemporaryDirectory() as td:
        td_p = Path(td)
        ttf_src = FONTS_DIR / "Estedad__w400_full.ttf"
        w1_path = td_p / "estedad.woff"
        out_ttf = td_p / "wasm_estedad.ttf"
        out_w2 = td_p / "wasm_estedad.woff2"
        out_w1_ttf = td_p / "wasm_from_woff1.ttf"
        out_w2_ttf = td_p / "wasm_from_woff2.ttf"
        ft = TTFont(str(ttf_src))
        ft.flavor = "woff"
        ft.save(str(w1_path))
        ft.close()

        proc = subprocess.run(
            [
                "node", "-e", script,
                str(WASM_BIN),
                str(ttf_src),
                str(w1_path),
                str(ROOT / "web/fonts/IBMPlexSansArabic-Regular.woff2"),
                str(out_ttf),
                str(out_w2),
                str(out_w1_ttf),
                str(out_w2_ttf),
            ],
            capture_output=True,
            text=True,
            timeout=45,
        )
        if proc.returncode != 0:
            return False, (proc.stderr or proc.stdout).strip()[:300]

        # Verify HarfBuzz shaping parity across ALL THREE WASM input containers (TTF, WOFF1, WOFF2) AND exported WOFF2!
        sample_s = "يلعن أخت الكلب وشرم الشيخ"
        ttf_hb = hb.Font(hb.Face(hb.Blob(out_ttf.read_bytes())))
        w2_hb = hb.Font(hb.Face(hb.Blob(decode_woff2_bytes(out_w2))))
        w1_hb = hb.Font(hb.Face(hb.Blob(out_w1_ttf.read_bytes())))
        plex_hb = hb.Font(hb.Face(hb.Blob(out_w2_ttf.read_bytes())))
        if shape(ttf_hb, sample_s) != shape(w2_hb, sample_s):
            return False, "WASM TTF vs exported WOFF2 shaping mismatch"
        if shape(ttf_hb, sample_s) != shape(w1_hb, sample_s):
            return False, "WASM TTF vs WOFF1-input shaping mismatch"
        p_inf, _ = shape(plex_hb, "ـُمُعَرِّصٌ")
        if not p_inf or any(g < 1706 for g, _ in p_inf):
            return False, f"WASM WOFF2-input IBM Plex redaction failed: {p_inf}"
        return True, proc.stdout.strip()


def validate_all_in_real_chrome(woff2_files: list[Path]) -> dict[str, str]:
    """Load EVERY patched WOFF2 font in real headless Google Chrome (strict OTS check!)."""
    if not woff2_files:
        return {"_error": "no_woff2_files"}

    html_path = OUT_DIR / "_ots_harness.html"
    names = [p.name for p in woff2_files]
    html = f"""<!doctype html>
<html><head><meta charset="utf-8"></head><body>
<pre id="out">LOADING...</pre>
<script>
(async () => {{
  const files = {json.dumps(names)};
  const results = {{}};
  const batchSize = 20;
  for (let i = 0; i < files.length; i += batchSize) {{
    const slice = files.slice(i, i + batchSize);
    await Promise.all(slice.map(async (fn, idx) => {{
      try {{
        const ff = new FontFace('af_' + (i + idx), 'url(/' + fn + ')');
        await ff.load();
        document.fonts.add(ff);
        results[fn] = 'OK';
      }} catch (e) {{
        results[fn] = 'FAIL: ' + String(e);
      }}
    }}));
  }}
  document.getElementById('out').textContent = JSON.stringify(results);
  document.title = 'DONE';
}})();
</script>
</body></html>
"""
    html_path.write_text(html, encoding="utf-8")

    class QuietHandler(http.server.SimpleHTTPRequestHandler):
        def __init__(self, *args, **kwargs):
            super().__init__(*args, directory=str(OUT_DIR), **kwargs)
        def log_message(self, format, *args):
            pass

    srv = http.server.ThreadingHTTPServer(("127.0.0.1", 0), QuietHandler)
    port = srv.server_address[1]
    threading.Thread(target=srv.serve_forever, daemon=True).start()

    try:
        proc = subprocess.run(
            [
                "google-chrome",
                "--headless=new",
                "--disable-gpu",
                "--no-sandbox",
                "--virtual-time-budget=25000",
                "--dump-dom",
                f"http://127.0.0.1:{port}/_ots_harness.html",
            ],
            capture_output=True,
            text=True,
            timeout=45,
        )
        m = re.search(r'<pre id="out">(.*?)</pre>', proc.stdout, re.S)
        if not m:
            return {"_chrome_error": f"No JSON output (rc={proc.returncode})"}
        return json.loads(html_mod.unescape(m.group(1)))
    finally:
        srv.shutdown()
        html_path.unlink(missing_ok=True)


def main():
    OUT_DIR.mkdir(parents=True, exist_ok=True)
    ttfs = sorted(FONTS_DIR.glob("*.ttf"))
    if len(ttfs) < 171:
        print(f"FATAL: Expected >= 171 fonts in data/test_fonts/, found {len(ttfs)}", file=sys.stderr)
        sys.exit(1)
    if not FREESERIF_PATH.exists():
        print(f"FATAL: Missing required multi-script fixture {FREESERIF_PATH}", file=sys.stderr)
        sys.exit(1)
    ttfs.append(FREESERIF_PATH)

    print(f"Testing Rust afaf-patch strictly on {len(ttfs)} real Arabic fonts...")

    t0 = time.time()
    workers = min(8, max(2, os.cpu_count() or 4))
    with ThreadPoolExecutor(max_workers=workers) as ex:
        rows = list(ex.map(test_single_font, ttfs))

    n_patch = sum(1 for r in rows if r["patch_ok"])
    n_hb = sum(1 for r in rows if r["hb_ok"])
    n_w2 = sum(1 for r in rows if r["woff2_ok"])
    n_vf = sum(1 for r in rows if r["is_vf"])
    n_vf_ok = sum(1 for r in rows if r["is_vf"] and r["hb_ok"])
    avg_ms = sum(r["patch_ms"] for r in rows if r["patch_ok"]) / max(n_patch, 1)

    print(f"\n=== STRICT HARFBUZZ + PATCHER RESULTS ({time.time() - t0:.1f}s) ===")
    print(f"  Fonts tested:      {len(rows)} ({n_vf} Variable Fonts, {len(rows) - n_vf} Static Fonts)")
    print(f"  Patched cleanly:   {n_patch}/{len(rows)} (avg {avg_ms:.1f} ms/font incl. WOFF2)")
    print(f"  HarfBuzz 100% OK:  {n_hb}/{len(rows)} (VFs: {n_vf_ok}/{n_vf})")
    print(f"  WOFF2 decoded OK:  {n_w2}/{len(rows)}")

    failed_hb = [r for r in rows if not r["hb_ok"]]
    if failed_hb:
        print(f"\n  Failures ({len(failed_hb)}):")
        for r in failed_hb[:30]:
            print(f"    - {r['file']:42s} VF={str(r['is_vf']):5s} errs={r['errors']}")

    # Run REAL Chrome OTS validation on ALL successfully created WOFF2s!
    woff2s = [OUT_DIR / (Path(r["file"]).stem + ".woff2") for r in rows if r["woff2_ok"]]
    print(f"\nValidating ALL {len(woff2s)} patched WOFF2 fonts in REAL headless Google Chrome (OTS)...")
    ots_res = validate_all_in_real_chrome(woff2s)
    ots_ok = sum(1 for k, v in ots_res.items() if v == "OK")
    ots_fail = [(k, v) for k, v in ots_res.items() if v != "OK"]
    print(f"  Chrome OTS PASS:   {ots_ok}/{len(woff2s)}")
    for k, v in ots_fail[:20]:
        print(f"    OTS FAIL: {k} -> {v}")

    # Extra stress gates: VF FeatureVariations + ReqFeatureIndex, and direct WASM ABI in Node!
    fv_ok, fv_msg = test_vf_feature_variations_and_required_feature()
    print(f"\nExtra Gate 1 (VF FeatureVariations + ReqFeatureIndex): {'PASS' if fv_ok else 'FAIL'} — {fv_msg}")

    wasm_ok, wasm_msg = test_wasm_abi_in_node()
    print(f"Extra Gate 2 (Direct WASM ABI TTF/WOFF1/WOFF2/errors): {'PASS' if wasm_ok else 'FAIL'} — {wasm_msg}")

    report = {
        "total_fonts": len(rows),
        "variable_fonts": n_vf,
        "static_fonts": len(rows) - n_vf,
        "patch_passed": n_patch,
        "harfbuzz_passed": n_hb,
        "woff2_passed": n_w2,
        "chrome_ots_passed": ots_ok,
        "vf_feature_variations_passed": fv_ok,
        "wasm_abi_passed": wasm_ok,
        "avg_patch_ms": round(avg_ms, 1),
        "failures": failed_hb,
        "ots_failures": ots_fail,
        "fonts": rows,
    }
    report_path = ROOT / "dist/font_matrix_report.json"
    report_path.write_text(json.dumps(report, indent=2, ensure_ascii=False), encoding="utf-8")
    print(f"\nSaved full matrix report -> {report_path}")

    if n_hb != len(rows) or ots_ok != len(rows) or not fv_ok or not wasm_ok:
        sys.exit(1)


if __name__ == "__main__":
    main()
