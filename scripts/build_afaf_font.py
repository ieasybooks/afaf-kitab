#!/usr/bin/env python3
"""Compile Afaf Kitab (عَفَاف كِتَاب): pure-OpenType Arabic profanity-hiding font.

Compiles the Afaf Hopcroft-minimized morphological DFA + cross-word context engine
(afaf_dfa.py / afaf_lexicon.py) into Kitab-Regular's OpenType GSUB + GDEF + COLR/CPAL
tables — zero JavaScript, zero server, zero text mutation.

Outputs:
  - dist/AfafKitab.ttf
  - dist/AfafKitab.woff2
  - dist/build_stats.json
  - dist/afaf_bundle.json  (portable font-agnostic symbolic IR for future universal patcher)

OpenType user controls (ordered in the post-shaping clig/ssXX stage):
  - Default: Unambiguous profanity + multi-word curses hidden behind seamless rounded COLR redaction bars
  - ss01:    Strict / Family mode (also hides Tier 2 mild insults & abusive epithets)
  - ss02:    Stars mode (replaces censored letters with crisp evenly spaced typographic stars)
  - ss03:    First-letter hint mode (keeps first letter visible in isolated form, masks the rest)
  - ss04:    Reveal / Raw Kitab mode (shows original joined Arabic untouched — ideal for CSS :hover spoilers)
  - CPAL:    Palette 0 = Warm Ink (light), 1 = Dark Mode Slate, 2 = Soft Mist, 3 = Crimson Alert
"""
from __future__ import annotations

import json
import math
import sys
import time
from collections import defaultdict
from pathlib import Path

from fontTools.colorLib.builder import buildCOLR, buildCPAL
from fontTools.otlLib.builder import buildCoverage, buildLookup
from fontTools.pens.ttGlyphPen import TTGlyphPen
from fontTools.ttLib import TTFont
from fontTools.ttLib.tables import otTables as ot
from fontTools.ttLib.tables._g_l_y_f import Glyph

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "scripts"))

from afaf_dfa import AfafDFA, build_afaf_dfa, export_symbolic_bundle
from afaf_lexicon import (
    CANON_LETTERS,
    CANON_TO_IDX,
    CHAR_TO_CANON,
    DIACRITIC_CPS,
    MULTI_WORD_RULES,
    TATWEEL_CP,
    ZERO_WIDTH_IGNORED_CPS,
)
from gsub_helpers import (
    build_chunked_chain_subtables,
    make_chain_fmt2_subtable,
    make_mult_lookup,
    make_single_lookup,
    shift_gsub_lookups,
)

FONT_VERSION = "2.200"
KITAB_SRC = ROOT / "base/Kitab-Regular.woff2"

# OpenType LookupFlags
FLAG_IGNORE_BASES_LIGA_MFS = 0x0002 | 0x0004 | 0x0010  # IGNORE_BASE_GLYPHS | IGNORE_LIGATURES | USE_MARK_FILTERING_SET
FLAG_MFS_ONLY = 0x0010                                 # USE_MARK_FILTERING_SET (bases & ligatures visible!)

# Width buckets (in Kitab 2048 UPM) for seamless zero-reflow redaction bars
BAR_WIDTHS = [320, 480, 660, 860, 1080, 1320, 1580, 1860, 2200]
STAR_ADV = 740


def wrap_extension_lookup(subtables, flags: int = 0, markFilterSet: int | None = None):
    exts = []
    for st in subtables:
        ext = ot.ExtensionSubst()
        ext.Format = 1
        ext.ExtSubTable = st
        exts.append(ext)
    return buildLookup(exts, flags=flags, markFilterSet=markFilterSet)


def make_rev8_lookup(
    gmap: dict[str, int],
    mapping: dict[str, str],
    la_glyphs: list[str],
    bt_glyphs: list[str] | None = None,
    flags: int = 0,
    mfs: int | None = None,
):
    """Build ReverseChainSingleSubst (LookupType 8)."""
    st = ot.ReverseChainSingleSubst()
    st.Format = 1
    pairs = sorted(mapping.items(), key=lambda kv: gmap[kv[0]])
    st.Coverage = buildCoverage([p[0] for p in pairs], gmap)
    st.BacktrackCoverage = [buildCoverage(bt_glyphs, gmap)] if bt_glyphs else []
    st.LookAheadCoverage = [buildCoverage(la_glyphs, gmap)] if la_glyphs else []
    st.Substitute = [p[1] for p in pairs]
    return buildLookup([st], flags=flags, markFilterSet=mfs)


# ---------------------------------------------------------------------------
# Visual Glyph Geometry Builders (Seamless Rounded Bars & 6-Point Arabic Stars)
# ---------------------------------------------------------------------------
def _draw_rounded_rect(pen: TTGlyphPen, x0: float, y0: float, x1: float, y1: float, r_left: float, r_right: float):
    """Draw a clockwise TrueType contour for a horizontal bar with optional rounded left/right caps."""
    rl = min(r_left, (y1 - y0) / 2.0, max(0.0, (x1 - x0) / 2.0))
    rr = min(r_right, (y1 - y0) / 2.0, max(0.0, (x1 - x0) / 2.0))
    pts: list[tuple[int, int]] = []

    def arc(cx: float, cy: float, r: float, a0: float, a1: float, steps: int = 6):
        for k in range(steps + 1):
            ang = a0 + (a1 - a0) * (k / steps)
            pts.append((round(cx + r * math.cos(ang)), round(cy + r * math.sin(ang))))

    # Clockwise: bottom-left -> top-left -> top-right -> bottom-right
    if rl > 0:
        arc(x0 + rl, y0 + rl, rl, -math.pi / 2, -math.pi, 5)
        arc(x0 + rl, y1 - rl, rl, math.pi, math.pi / 2, 5)
    else:
        pts.append((round(x0), round(y0)))
        pts.append((round(x0), round(y1)))

    if rr > 0:
        arc(x1 - rr, y1 - rr, rr, math.pi / 2, 0.0, 5)
        arc(x1 - rr, y0 + rr, rr, 0.0, -math.pi / 2, 5)
    else:
        pts.append((round(x1), round(y1)))
        pts.append((round(x1), round(y0)))

    # Deduplicate consecutive identical integer vertices
    clean = []
    for p in pts:
        if not clean or clean[-1] != p:
            clean.append(p)
    if len(clean) > 1 and clean[0] == clean[-1]:
        clean.pop()

    pen.moveTo(clean[0])
    for p in clean[1:]:
        pen.lineTo(p)
    pen.closePath()


def make_bar_glyph(adv: int, cap_mode: str, y0: int = -140, y1: int = 1000, radius: int = 200, overlap: int = 96) -> Glyph:
    """Build a redaction bar glyph for RTL Arabic.

    In RTL visual layout:
      - 'start'  (first logical letter = rightmost visually): rounded RIGHT cap, flat overlapped LEFT edge.
      - 'mid'    (middle letters):                            flat overlapped BOTH edges (zero subpixel cracks!).
      - 'end'    (last logical letter = leftmost visually):   flat overlapped RIGHT edge, rounded LEFT cap.
      - 'single' (1-glyph censored span):                     rounded BOTH caps.
    """
    pen = TTGlyphPen(None)
    pad = 40  # gentle visual breathing room on outer rounded edges
    if cap_mode == "start":
        _draw_rounded_rect(pen, -overlap, y0, max(adv - pad, 120), y1, r_left=0, r_right=radius)
    elif cap_mode == "mid":
        _draw_rounded_rect(pen, -overlap, y0, adv + overlap, y1, r_left=0, r_right=0)
    elif cap_mode == "end":
        _draw_rounded_rect(pen, min(pad, adv // 4), y0, adv + overlap, y1, r_left=radius, r_right=0)
    else:  # single
        _draw_rounded_rect(pen, min(pad, adv // 4), y0, max(adv - pad, 120), y1, r_left=radius, r_right=radius)
    return pen.glyph()


def make_star_glyph(adv: int = STAR_ADV, cy: int = 440, r_outer: int = 272, r_inner: int = 116, n_pts: int = 6) -> Glyph:
    """Build a crisp 6-point typographic star (∗) centered at (adv/2, cy)."""
    pen = TTGlyphPen(None)
    cx = adv / 2.0
    verts: list[tuple[int, int]] = []
    # Clockwise traversal for TrueType outer fill
    for i in range(n_pts * 2):
        ang = math.pi / 2.0 - i * (math.pi / n_pts)
        r = r_outer if i % 2 == 0 else r_inner
        verts.append((round(cx + r * math.cos(ang)), round(cy + r * math.sin(ang))))
    pen.moveTo(verts[0])
    for p in verts[1:]:
        pen.lineTo(p)
    pen.closePath()
    return pen.glyph()


def make_colr_reset_glyph(cx: int, cy: int) -> Glyph:
    """Build a zero-area, non-empty self-canceling 2x2 glyph for trailing COLR 0xFFFF reset layers.

    Workaround for Apple WebKit Bug #304249 / #281739 (affecting Safari 18.0-18.3, Safari
    26.2-26.3.1, and wide-gamut display-p3/oklch text colors even in Safari 27.0.1), where
    replaying a cached GlyphDisplayList ending on a COLR palette color leaks that fill color into
    subsequent lines/elements. Placing two identical opposite-winding contours (CW + CCW) centered
    at (cx, cy) inside the solid bar/star core gives a non-empty glyf/bbox/CGPath so CoreText emits
    SetState(foreground) without painting any pixel in antialiased NonZero (+1 - 1 = 0) or EvenOdd
    (2 mod 2 = 0) rasterizers (note: legacy 1-bit monochrome dropout modes may still ink it).
    """
    x0, y0, x1, y1 = cx - 1, cy - 1, cx + 1, cy + 1
    pen = TTGlyphPen(None)
    # Contour 0 (clockwise, winding +1)
    pen.moveTo((x0, y0))
    pen.lineTo((x0, y1))
    pen.lineTo((x1, y1))
    pen.lineTo((x1, y0))
    pen.closePath()
    # Contour 1 (counter-clockwise, winding -1)
    pen.moveTo((x0, y0))
    pen.lineTo((x1, y0))
    pen.lineTo((x1, y1))
    pen.lineTo((x0, y1))
    pen.closePath()
    return pen.glyph()


def update_name_table(font: TTFont, family: str, full_name: str, ps_name: str, version_str: str):
    name_tbl = font["name"]
    replacements = {
        1: family,
        2: "Regular",
        3: f"{version_str};IEB;{ps_name}",
        4: full_name,
        5: f"Version {version_str}",
        6: ps_name,
        16: family,
        17: "Regular",
    }
    for rec in name_tbl.names:
        if rec.nameID in replacements:
            rec.string = replacements[rec.nameID].encode(rec.getEncoding())


def pack_dfa_target_bins(dfa: AfafDFA) -> tuple[list[dict[int, int]], dict[int, int]]:
    """Greedy bin-packing of DFA destination states into SingleSubst lookup bins.

    States with disjoint sets of incoming characters share a single SingleSubst lookup,
    cutting helper lookup count by ~15-20x (from ~1,074 down to ~60-80 lookups!).
    """
    in_chars: dict[int, set[int]] = defaultdict(set)
    for s, edges in enumerate(dfa.transitions):
        for c, nxt in edges.items():
            in_chars[nxt].add(c)

    # Sort target states by descending number of incoming chars for tighter packing
    targets = sorted(in_chars.keys(), key=lambda t: (-len(in_chars[t]), t))
    bins: list[dict[int, int]] = []
    state_to_bin: dict[int, int] = {}

    for t in targets:
        chars = in_chars[t]
        placed = False
        for bi, b in enumerate(bins):
            if not any(c in b for c in chars):
                for c in chars:
                    b[c] = t
                state_to_bin[t] = bi
                placed = True
                break
        if not placed:
            nb = {c: t for c in chars}
            state_to_bin[t] = len(bins)
            bins.append(nb)

    return bins, state_to_bin


def build_accept_result_mapping(
    dfa: AfafDFA,
) -> tuple[list[str], dict[int, str], dict[str, set[str]], dict[str, str], set[str]]:
    """Create distinct result glyphs for every DFA accept class, plus role-preserving T1 clones.

    When a Pass 2b bigram rule promotes a context-role glyph (e.g. `أخت` = (P_FAMILY_OBJ, P_IBN)
    or `نيك` = (P_NICK_BARE)) to T1, rewriting it to `t1_upgrade[g]` preserves ALL its context
    roles so overlapping T1 chains (`يلعن أخت الكلب`, `سكس نيك أمك`) keep matching!
    """
    res_glyphs: list[str] = []
    cid_to_glyph: dict[int, str] = {}
    role_to_glyphs: dict[str, set[str]] = defaultdict(set)
    t1_upgrade: dict[str, str] = {}
    t1_res_glyphs: set[str] = set()

    RES_T1 = "af_res_t1"
    RES_T2 = "af_res_t2"
    res_glyphs.extend([RES_T1, RES_T2])
    role_to_glyphs["T1"].add(RES_T1)
    role_to_glyphs["T2"].add(RES_T2)
    t1_upgrade[RES_T1] = RES_T1
    t1_upgrade[RES_T2] = RES_T1
    t1_res_glyphs.add(RES_T1)

    for cid, cls in enumerate(dfa.accept_classes):
        if cid == 0:
            continue
        if cls == ("T1",):
            gn = RES_T1
        elif cls == ("T2",):
            gn = RES_T2
        else:
            gn = f"af_rc_{cid}"
            res_glyphs.append(gn)
        cid_to_glyph[cid] = gn
        for role in cls:
            role_to_glyphs[role].add(gn)

        if "T1" in cls:
            t1_upgrade[gn] = gn
            t1_res_glyphs.add(gn)
        elif gn == RES_T2:
            t1_upgrade[gn] = RES_T1
        else:
            # Allocate a role-preserving T1-promoted sibling glyph!
            gn_t1 = f"af_rc_{cid}_t1"
            res_glyphs.append(gn_t1)
            t1_upgrade[gn] = gn_t1
            t1_upgrade[gn_t1] = gn_t1
            t1_res_glyphs.add(gn_t1)
            role_to_glyphs["T1"].add(gn_t1)
            for role in cls:
                if role != "T2":
                    role_to_glyphs[role].add(gn_t1)

    return res_glyphs, cid_to_glyph, role_to_glyphs, t1_upgrade, t1_res_glyphs


def compile_afaf_font():
    t0 = time.time()
    print("1. Compiling Afaf Hopcroft-minimized morphological DFA...")
    dfa = build_afaf_dfa()
    bundle_path = ROOT / "dist" / "afaf_bundle.json"
    bundle = export_symbolic_bundle(dfa, bundle_path)
    n_states = dfa.num_states
    n_trans = bundle["stats"]["num_transitions"]
    print(
        f"   DFA: {dfa.raw_words:,} words -> {dfa.nfa_states:,} NFA -> {dfa.dfa_before_min:,} DFA "
        f"-> {n_states:,} min states, {n_trans:,} transitions ({bundle_path.stat().st_size / 1024:.1f} KB bundle)"
    )

    print("2. Loading Kitab-Regular base font & synthesizing glyphs...")
    font = TTFont(str(KITAB_SRC))
    font.flavor = None
    glyf = font["glyf"]
    hmtx = font["hmtx"]
    gdef = font["GDEF"].table
    cmap = font.getBestCmap()

    # Ensure every existing non-mark/non-ligature glyph has GDEF Class 1 (Base)
    cls_defs = gdef.GlyphClassDef.classDefs
    orig_glyphs = list(font.getGlyphOrder())
    for gn in orig_glyphs:
        if gn not in cls_defs or cls_defs[gn] == 0:
            cls_defs[gn] = 1

    # Capture original Kitab glyphs BEFORE adding Afaf glyphs
    orig_base_lig_glyphs = [gn for gn in orig_glyphs if cls_defs.get(gn) in (1, 2)]
    orig_mark_glyphs = [gn for gn in orig_glyphs if cls_defs.get(gn) == 3]

    # Discover init/medi/fina -> isol mapping from Kitab's joining features (for crisp ss03 First-Letter Hint,
    # including after a hidden leading tatweel like `ـزب` where letter 1 was shaped as `fina` or `medi`!)
    orig_gsub = font["GSUB"].table
    init_to_isol: dict[str, str] = {}
    for fr in orig_gsub.FeatureList.FeatureRecord:
        if fr.FeatureTag in ("init", "medi", "fina"):
            for lk_idx in fr.Feature.LookupListIndex:
                lk = orig_gsub.LookupList.Lookup[lk_idx]
                for st in lk.SubTable:
                    inner = st.ExtSubTable if hasattr(st, "ExtSubTable") else st
                    if hasattr(inner, "mapping"):
                        for src_g, dst_g in inner.mapping.items():
                            if dst_g not in init_to_isol:
                                init_to_isol[dst_g] = src_g

    # Helper to append glyphs cleanly
    new_glyph_order = list(orig_glyphs)

    def add_glyph(name: str, glyph_obj: Glyph, adv: int = 0, lsb: int | None = None, gdef_class: int = 3):
        new_glyph_order.append(name)
        glyf[name] = glyph_obj
        if lsb is None:
            if glyph_obj.numberOfContours != 0:
                glyph_obj.recalcBounds(glyf)
                lsb = int(glyph_obj.xMin)
            else:
                lsb = 0
        hmtx[name] = (adv, lsb)
        cls_defs[name] = gdef_class

    # --- Add invisible Afaf DFA & control Mark glyphs (GDEF Class 3) ---
    L_MARK = [f"af_l_{i}" for i in range(len(CANON_LETTERS))]
    for gn in L_MARK:
        add_glyph(gn, Glyph(), 0, 0, 3)

    Q = [f"af_q_{s}" for s in range(n_states)]
    for gn in Q:
        add_glyph(gn, Glyph(), 0, 0, 3)

    WEND = "af_wend"
    SEP = "af_sep"
    TAT_MARK = "af_tat"
    BLANK = "af_blank"
    HIDE_MARK = "af_hide_mk"
    for gn in [WEND, SEP, TAT_MARK, BLANK, HIDE_MARK]:
        add_glyph(gn, Glyph(), 0, 0, 3)

    # Result glyphs from DFA accept classes (including af_res_t1, af_res_t2 & role-preserving T1 siblings)
    res_glyphs, cid_to_res, role_to_res, t1_upgrade, t1_res_glyphs = build_accept_result_mapping(dfa)
    RES_T1 = "af_res_t1"
    RES_T2 = "af_res_t2"
    for gn in res_glyphs:
        add_glyph(gn, Glyph(), 0, 0, 3)

    # Word-level positional bad flags surviving into Kitab shaping -> clig/ssXX
    BAD_FIRST_T1 = "af_bf_t1"
    BAD_MID_T1 = "af_bm_t1"
    BAD_LAST_T1 = "af_bl_t1"
    BAD_SINGLE_T1 = "af_bs_t1"

    BAD_FIRST_T2 = "af_bf_t2"
    BAD_MID_T2 = "af_bm_t2"
    BAD_LAST_T2 = "af_bl_t2"
    BAD_SINGLE_T2 = "af_bs_t2"

    BAD_FIRST_STAR = "af_bf_st"
    BAD_MID_STAR = "af_bm_st"
    BAD_LAST_STAR = "af_bl_st"
    BAD_SINGLE_STAR = "af_bs_st"

    KEEP_FIRST_BAR = "af_kf_bar"
    KEEP_FIRST_STAR = "af_kf_st"

    ALL_BAD_MARKS = [
        BAD_FIRST_T1, BAD_MID_T1, BAD_LAST_T1, BAD_SINGLE_T1,
        BAD_FIRST_T2, BAD_MID_T2, BAD_LAST_T2, BAD_SINGLE_T2,
        BAD_FIRST_STAR, BAD_MID_STAR, BAD_LAST_STAR, BAD_SINGLE_STAR,
        KEEP_FIRST_BAR, KEEP_FIRST_STAR,
    ]
    for gn in ALL_BAD_MARKS:
        add_glyph(gn, Glyph(), 0, 0, 3)

    # --- Add Visible Visual Redaction Glyphs (GDEF Class 1 + COLR v0 + monochrome glyf fallback!) ---
    # Width-bucketed seamless bars (start / mid / end / single) + centered star + matching-advance
    # trailing 0xFFFF COLR reset layers (OpenType COLR v0 requires layer advance == base advance).
    BAR_GLYPHS: dict[tuple[str, int], str] = {}
    colr_map: dict[str, list[tuple[str, int]]] = {}

    for cap in ("start", "mid", "end", "single"):
        for w in BAR_WIDTHS:
            gn = f"af_bar_{cap}_{w}"
            g_obj = make_bar_glyph(w, cap)
            add_glyph(gn, g_obj, adv=w, gdef_class=1)
            BAR_GLYPHS[(cap, w)] = gn
            colr_map[gn] = [(gn, 0), (f"af_colr_reset_bar_{w}", 0xFFFF)]

    STAR_G = "af_star"
    add_glyph(STAR_G, make_star_glyph(STAR_ADV), adv=STAR_ADV, gdef_class=1)
    colr_map[STAR_G] = [(STAR_G, 1), ("af_colr_reset_star", 0xFFFF)]

    # Allocate per-width COLR 0xFFFF reset glyphs centered inside each bar/star interior
    bar_cy = (-140 + 1000) // 2
    for w in BAR_WIDTHS:
        add_glyph(f"af_colr_reset_bar_{w}", make_colr_reset_glyph(w // 2, bar_cy), adv=w, gdef_class=1)
    add_glyph("af_colr_reset_star", make_colr_reset_glyph(STAR_ADV // 2, 440), adv=STAR_ADV, gdef_class=1)

    # Finalize glyph order & build glyph-name -> GID map
    font.setGlyphOrder(new_glyph_order)
    gmap = font.getReverseGlyphMap()

    # --- Build COLR v0 + CPAL (4 curated palettes!) ---
    # Each palette: [bar_fill, star_fill] in (B, G, R, A) normalized floats or RGBA tuples (R, G, B, A)
    # Note: fontTools buildCPAL takes (R, G, B, A) tuples in 0.0..1.0!
    def rgba(hex_str: str, alpha: float = 1.0) -> tuple[float, float, float, float]:
        h = hex_str.lstrip("#")
        return (int(h[0:2], 16) / 255.0, int(h[2:4], 16) / 255.0, int(h[4:6], 16) / 255.0, alpha)

    palettes = [
        [rgba("#24221F"), rgba("#24221F")],  # 0: Warm Ink (Light paper default)
        [rgba("#D8D4CC"), rgba("#D8D4CC")],  # 1: Dark Mode Slate
        [rgba("#C4BEB4"), rgba("#8A847A")],  # 2: Soft Mist (calm, low-contrast veil)
        [rgba("#B91C1C"), rgba("#B91C1C")],  # 3: Crimson Alert (editorial review highlight)
    ]
    font["CPAL"] = buildCPAL(palettes)
    font["COLR"] = buildCOLR(colr_map)

    # --- Build GDEF MarkGlyphSetsDef (prepending Afaf sets and shifting Kitab's existing MFS indices!) ---
    # MFS 0 (DFA_SET): L_MARK + Q + WEND + SEP + res_glyphs  (ignores tatweel, harakat, ZWJ/ZWNJ, bases!)
    mfs_dfa = L_MARK + Q + [WEND, SEP] + res_glyphs
    # MFS 1 (CTX_SET): ONLY word-end result tags + WEND + SEP (sees [word1_res] [SEP] [word2_res]!)
    mfs_ctx = [WEND, SEP] + res_glyphs
    # MFS 2 (PROP_SET): Q + L_MARK + TAT_MARK + res_glyphs + WEND + SEP + BAD_* (for ReverseChain & tagging!)
    mfs_prop = Q + L_MARK + [TAT_MARK, WEND, SEP] + res_glyphs + ALL_BAD_MARKS
    # MFS 3 (BAD_ONLY_SET): ONLY ALL_BAD_MARKS (so post-shaping calt sees base/lig directly before BAD_*, ignoring hamza/harakat!)
    mfs_bad_only = list(ALL_BAD_MARKS)
    # MFS 4 (MARK_HIDE_SET): ALL_BAD_MARKS + HIDE_MARK + ALL original Kitab marks (for hiding harakat & decomposed hamzas!)
    mfs_mark_hide = ALL_BAD_MARKS + [HIDE_MARK] + orig_mark_glyphs
    # MFS 5 (BLANK_ONLY_SET): ONLY BLANK (so spec-compliant LigatureSubst absorbs BLANK without illegal MultipleSubst -> []!)
    mfs_blank_only = [BLANK]

    mgs = ot.MarkGlyphSetsDef()
    mgs.MarkSetTableFormat = 1
    mgs.Coverage = [
        buildCoverage(mfs_dfa, gmap),        # 0: DFA_SET
        buildCoverage(mfs_ctx, gmap),        # 1: CTX_SET
        buildCoverage(mfs_prop, gmap),       # 2: PROP_SET
        buildCoverage(mfs_bad_only, gmap),   # 3: BAD_ONLY_SET
        buildCoverage(mfs_mark_hide, gmap),  # 4: MARK_HIDE_SET
        buildCoverage(mfs_blank_only, gmap), # 5: BLANK_ONLY_SET
    ]
    mfs_offset = len(mgs.Coverage)
    if getattr(gdef, "MarkGlyphSetsDef", None) and gdef.MarkGlyphSetsDef.Coverage:
        mgs.Coverage += gdef.MarkGlyphSetsDef.Coverage
        for tag in ("GSUB", "GPOS"):
            if tag in font:
                for lk in font[tag].table.LookupList.Lookup:
                    if lk.LookupFlag & 0x0010:
                        lk.MarkFilteringSet += mfs_offset
    gdef.MarkGlyphSetsDef = mgs
    if gdef.Version < 0x00010002:
        gdef.Version = 0x00010002

    # -----------------------------------------------------------------------
    # Build Pre-Shaping GSUB Lookups (Prepended to Kitab's ccmp!)
    # -----------------------------------------------------------------------
    print("3. Compiling GSUB pipeline (Pass 0-3 + post-shaping ss01..ss04/clig)...")
    pre_lookups = []
    ccmp_main: list[int] = []

    def add_helper(lk) -> int:
        idx = len(pre_lookups)
        pre_lookups.append(lk)
        return idx

    def add_ccmp(lk) -> int:
        idx = len(pre_lookups)
        pre_lookups.append(lk)
        ccmp_main.append(idx)
        return idx

    # --- PASS 0a: Emit canonical shadow marks on Arabic letters, TAT_MARK on tatweel, SEP on non-Arabic bases ---
    arabic_glyph_to_lmark: dict[str, str] = {}
    for ch, canon in CHAR_TO_CANON.items():
        gn = cmap.get(ord(ch))
        if gn and gn not in arabic_glyph_to_lmark:
            arabic_glyph_to_lmark[gn] = L_MARK[CANON_TO_IDX[canon]]

    tatweel_g = cmap.get(TATWEEL_CP)
    zw_glyphs = {cmap[cp] for cp in ZERO_WIDTH_IGNORED_CPS if cp in cmap}
    diac_glyphs = {cmap[cp] for cp in DIACRITIC_CPS if cp in cmap}

    # Build Pass 0a MultipleSubst mapping
    p0_map: dict[str, list[str]] = {}
    for gn, lm in arabic_glyph_to_lmark.items():
        p0_map[gn] = [gn, lm]
    if tatweel_g:
        p0_map[tatweel_g] = [tatweel_g, TAT_MARK]

    # Every non-Arabic, non-tatweel, non-ZWJ/ZWNJ, non-mark base/ligature glyph emits SEP so ANY delimiter breaks words!
    for gn in orig_base_lig_glyphs:
        if gn in p0_map or gn in zw_glyphs or gn in diac_glyphs:
            continue
        p0_map[gn] = [gn, SEP]

    add_ccmp(make_mult_lookup(p0_map, flags=0))

    # --- PASS 0b: Insert Q[0] before the first letter of every word (start-of-buffer OR after SEP) [MFS 0] ---
    lk_prepend_q0 = add_helper(make_mult_lookup({lm: [Q[0], lm] for lm in L_MARK}))
    st_wstart = make_chain_fmt2_subtable(
        gmap,
        input_class_map={lm: 1 for lm in L_MARK},
        backtrack_class_map={lm: 1 for lm in L_MARK},
        lookahead_class_map={},
        rules_by_first_class={
            1: [
                ([1], [], [], []),                      # Preceded by L_MARK -> interior letter -> no-op!
                ([], [], [], [(0, lk_prepend_q0)]),     # Start of word -> prepend Q[0]!
            ]
        },
        coverage_glyphs=L_MARK,
    )
    add_ccmp(wrap_extension_lookup([st_wstart], flags=FLAG_IGNORE_BASES_LIGA_MFS, markFilterSet=0))

    # --- PASS 0c: Append WEND after the last letter of every word (end-of-buffer OR before SEP) [MFS 0] ---
    lk_append_wend = add_helper(make_mult_lookup({lm: [lm, WEND] for lm in L_MARK}))
    st_wend = make_chain_fmt2_subtable(
        gmap,
        input_class_map={lm: 1 for lm in L_MARK},
        backtrack_class_map={},
        lookahead_class_map={lm: 1 for lm in L_MARK},
        rules_by_first_class={
            1: [
                ([], [], [1], []),                      # Followed by L_MARK -> interior letter -> no-op!
                ([], [], [], [(0, lk_append_wend)]),    # End of word -> append WEND!
            ]
        },
        coverage_glyphs=L_MARK,
    )
    add_ccmp(wrap_extension_lookup([st_wend], flags=FLAG_IGNORE_BASES_LIGA_MFS, markFilterSet=0))

    # --- PASS 1: Execute Hopcroft-minimized sparse DFA in ONE single forward pass! [MFS 0] ---
    bins, state_to_bin = pack_dfa_target_bins(dfa)
    bin_lks = [
        add_helper(make_single_lookup({L_MARK[c]: Q[t] for c, t in b.items()}))
        for b in bins
    ]

    dfa_inp = {L_MARK[c]: c + 1 for c in range(len(CANON_LETTERS))}
    dfa_bt = {Q[s]: s + 1 for s in range(n_states)}
    dfa_buckets: dict[int, list] = defaultdict(list)
    for s, edges in enumerate(dfa.transitions):
        for c, nxt in edges.items():
            dfa_buckets[c + 1].append(([s + 1], [], [], [(0, bin_lks[state_to_bin[nxt]])]))

    st_dfa = build_chunked_chain_subtables(gmap, dfa_inp, dfa_bt, {}, dfa_buckets, max_bytes_est=42000)
    add_ccmp(wrap_extension_lookup(st_dfa, flags=FLAG_IGNORE_BASES_LIGA_MFS, markFilterSet=0))
    print(f"   Pass 1  (DFA): {n_states:,} states -> {len(bins)} packed SingleSubst bins, {len(st_dfa)} ChainContext subtables")

    # --- PASS 1b: Terminal Evaluation at WEND [MFS 0] ---
    # Replace WEND preceded by accepting Q[s] with its accept-class result glyph!
    res_lks: dict[str, int] = {}
    for rg in res_glyphs:
        res_lks[rg] = add_helper(make_single_lookup({WEND: rg}))

    term_buckets: dict[int, list] = {1: []}
    for s in range(n_states):
        cid = dfa.accept_id[s]
        if cid != 0:
            rg = cid_to_res[cid]
            term_buckets[1].append(([s + 1], [], [], [(0, res_lks[rg])]))

    st_term = build_chunked_chain_subtables(gmap, {WEND: 1}, dfa_bt, {}, term_buckets, max_bytes_est=42000)
    add_ccmp(wrap_extension_lookup(st_term, flags=FLAG_IGNORE_BASES_LIGA_MFS, markFilterSet=0))

    # --- PASS 2: Cross-Word Context Pass [MFS 1 = {WEND, SEP} + res_glyphs] ---
    # Step 2a: Collapse consecutive SEPs (e.g. double spaces or punctuation + space) so adjacent words
    #          separated by multiple spaces/punctuation still have a single SEP between them!
    lk_sep_to_blank = add_helper(make_single_lookup({SEP: BLANK}))
    st_sep_dedup = make_chain_fmt2_subtable(
        gmap, {SEP: 1}, {SEP: 1}, {},
        {1: [([1], [], [], [(0, lk_sep_to_blank)])]},
        [SEP],
    )
    add_ccmp(wrap_extension_lookup([st_sep_dedup], flags=FLAG_IGNORE_BASES_LIGA_MFS, markFilterSet=1))

    # Step 2b: Multi-word rules using role-preserving T1 promotion + 1-glyph-input LookAhead/Backtrack!
    #   Stage 1 (SAFE): 3-glyph safe-phrase rescues (`شرم الشيخ`, `كلب صيد`, `حمار وحشي`) -> WEND
    #   Stage 2 (T1):   2A LookAhead (word 1) then 2B Backtrack (word 2) using `t1_upgrade` so
    #                   arbitrary overlapping T1 chains (`يلعن أخت الكلب`, `سكس نيك أمك`, `يا ملعون أبوك`)
    #                   preserve EVERY shared word's context roles and never skip overlaps!
    #   Stage 3 (T2):   Backtrack-only mild pronoun rules (`أنت كلب`) on non-T1 targets only!
    lk_promote_t1 = add_helper(make_single_lookup(t1_upgrade))
    lk_promote_t2 = add_helper(make_single_lookup({rg: RES_T2 for rg in res_glyphs if rg not in t1_res_glyphs}))
    lk_any_to_safe = add_helper(make_single_lookup({rg: WEND for rg in res_glyphs}))

    p2_cls_map: dict[str, int] = {SEP: 1}
    for i, rg in enumerate(res_glyphs):
        p2_cls_map[rg] = i + 2

    safe_rules = [r for r in MULTI_WORD_RULES if r[2] == "SAFE" or r[3] == "SAFE"]
    t1_rules = [r for r in MULTI_WORD_RULES if (r[2] == "T1" or r[3] == "T1") and r not in safe_rules]
    t2_rules = [r for r in MULTI_WORD_RULES if r not in safe_rules and r not in t1_rules]

    n_p2_rules = 0

    # Stage 1: SAFE rescues ([g1, SEP, g2] -> WEND)
    safe_buckets: dict[int, list] = defaultdict(list)
    seen_safe: set[tuple[str, str]] = set()
    for role1, role2, out1, out2 in safe_rules:
        for g1 in sorted(role_to_res.get(role1, set())):
            for g2 in sorted(role_to_res.get(role2, set())):
                if (g1, g2) in seen_safe:
                    continue
                seen_safe.add((g1, g2))
                acts = []
                if out1 == "SAFE":
                    acts.append((0, lk_any_to_safe))
                if out2 == "SAFE":
                    acts.append((2, lk_any_to_safe))
                if acts:
                    safe_buckets[p2_cls_map[g1]].append(([], [1, p2_cls_map[g2]], [], acts))
                    n_p2_rules += 1
    if safe_buckets:
        st_s1 = build_chunked_chain_subtables(gmap, p2_cls_map, {}, {}, safe_buckets, max_bytes_est=42000)
        add_ccmp(wrap_extension_lookup(st_s1, flags=FLAG_IGNORE_BASES_LIGA_MFS, markFilterSet=1))

    # Stage 2A: T1 word-1 promotion via LookAhead (`Input=[g1], LookAhead=[SEP, g2] -> t1_upgrade[g1]`)
    t1_a_buckets: dict[int, list] = defaultdict(list)
    seen_t1_a: set[tuple[str, str]] = set()
    for role1, role2, out1, _ in t1_rules:
        if out1 != "T1":
            continue
        for g1 in sorted(role_to_res.get(role1, set())):
            if g1 in t1_res_glyphs:
                continue  # already T1!
            for g2 in sorted(role_to_res.get(role2, set())):
                if (g1, g2) in seen_t1_a:
                    continue
                seen_t1_a.add((g1, g2))
                t1_a_buckets[p2_cls_map[g1]].append(([], [], [1, p2_cls_map[g2]], [(0, lk_promote_t1)]))
                n_p2_rules += 1
    if t1_a_buckets:
        st_t1a = build_chunked_chain_subtables(gmap, p2_cls_map, {}, p2_cls_map, t1_a_buckets, max_bytes_est=42000)
        add_ccmp(wrap_extension_lookup(st_t1a, flags=FLAG_IGNORE_BASES_LIGA_MFS, markFilterSet=1))

    # Stage 2B: T1 word-2 promotion via Backtrack (`Backtrack=[SEP, g1], Input=[g2] -> t1_upgrade[g2]`)
    t1_b_buckets: dict[int, list] = defaultdict(list)
    seen_t1_b: set[tuple[str, str]] = set()
    for role1, role2, _, out2 in t1_rules:
        if out2 != "T1":
            continue
        for g1 in sorted(role_to_res.get(role1, set())):
            for g2 in sorted(role_to_res.get(role2, set())):
                if g2 in t1_res_glyphs:
                    continue  # already T1!
                if (g1, g2) in seen_t1_b:
                    continue
                seen_t1_b.add((g1, g2))
                t1_b_buckets[p2_cls_map[g2]].append(([1, p2_cls_map[g1]], [], [], [(0, lk_promote_t1)]))
                n_p2_rules += 1
    if t1_b_buckets:
        st_t1b = build_chunked_chain_subtables(gmap, p2_cls_map, p2_cls_map, {}, t1_b_buckets, max_bytes_est=42000)
        add_ccmp(wrap_extension_lookup(st_t1b, flags=FLAG_IGNORE_BASES_LIGA_MFS, markFilterSet=1))

    # Stage 3: T2 rules (only promote non-T1 glyphs; never downgrade T1!)
    t2_a_buckets: dict[int, list] = defaultdict(list)
    t2_b_buckets: dict[int, list] = defaultdict(list)
    seen_t2_a: set[tuple[str, str]] = set()
    seen_t2_b: set[tuple[str, str]] = set()
    for role1, role2, out1, out2 in t2_rules:
        for g1 in sorted(role_to_res.get(role1, set())):
            for g2 in sorted(role_to_res.get(role2, set())):
                if out1 == "T2" and g1 not in t1_res_glyphs and (g1, g2) not in seen_t2_a:
                    seen_t2_a.add((g1, g2))
                    t2_a_buckets[p2_cls_map[g1]].append(([], [], [1, p2_cls_map[g2]], [(0, lk_promote_t2)]))
                    n_p2_rules += 1
                if out2 == "T2" and g2 not in t1_res_glyphs and (g1, g2) not in seen_t2_b:
                    seen_t2_b.add((g1, g2))
                    t2_b_buckets[p2_cls_map[g2]].append(([1, p2_cls_map[g1]], [], [], [(0, lk_promote_t2)]))
                    n_p2_rules += 1
    if t2_a_buckets:
        st_t2a = build_chunked_chain_subtables(gmap, p2_cls_map, {}, p2_cls_map, t2_a_buckets, max_bytes_est=42000)
        add_ccmp(wrap_extension_lookup(st_t2a, flags=FLAG_IGNORE_BASES_LIGA_MFS, markFilterSet=1))
    if t2_b_buckets:
        st_t2b = build_chunked_chain_subtables(gmap, p2_cls_map, p2_cls_map, {}, t2_b_buckets, max_bytes_est=42000)
        add_ccmp(wrap_extension_lookup(st_t2b, flags=FLAG_IGNORE_BASES_LIGA_MFS, markFilterSet=1))

    print(f"   Pass 2  (Cross-word context): {len(MULTI_WORD_RULES)} specs -> {n_p2_rules} role-preserving overlap rules")

    # Step 2c: Collapse remaining multi-role result glyphs (and role-preserving T1 siblings) to RES_T1/RES_T2/WEND
    collapse_map: dict[str, str] = {}
    for gn in res_glyphs:
        if gn in (RES_T1, RES_T2):
            continue
        if gn in t1_res_glyphs:
            collapse_map[gn] = RES_T1
        elif gn in role_to_res.get("T2", set()):
            collapse_map[gn] = RES_T2
        else:
            collapse_map[gn] = WEND
    if collapse_map:
        add_ccmp(make_single_lookup(collapse_map, flags=0))

    # --- PASS 3: Backward Propagation & First/Middle/Last Tagging [MFS 2 = PROP_SET] ---
    # Inside any flagged word, MFS 2 sees: Q[0], Q[s1], ..., Q[sk], RES_T1/RES_T2 (with optional TAT_MARKs)
    # 3a: Tag the LAST letter (the glyph immediately before RES_T1 / RES_T2) as BAD_LAST_T1 / BAD_LAST_T2!
    #     Note: if TAT_MARK sits between the last letter and RES_T1 (trailing tatweel!), propagate first!
    #     Cleanest order:
    #       1) ReverseChain: {Q[1..N-1], L_MARK, TAT_MARK} followed by {RES_T1, BAD_MID_T1} -> BAD_MID_T1
    #       2) ReverseChain: {Q[1..N-1], L_MARK, TAT_MARK} followed by {RES_T2, BAD_MID_T2} -> BAD_MID_T2
    #       3) Forward chain: Backtrack=[Q[0]], Input=[BAD_MID_T1], LookAhead=[RES_T1] -> BAD_SINGLE_T1 (1-letter)
    #          Backtrack=[Q[0]], Input=[BAD_MID_T1] -> BAD_FIRST_T1
    #          Input=[BAD_MID_T1], LookAhead=[RES_T1] -> BAD_LAST_T1
    #          (and same for T2! Note: trailing tatweels get hidden anyway, and wait: if a word ends
    #           with a trailing tatweel like 'كلبـ', TAT_MARK becomes BAD_LAST_T1 and collapses to BLANK;
    #           normal words end on a letter so BAD_LAST_T1 lands right on the last letter!)
    prop_src = Q[1:] + L_MARK + [TAT_MARK]
    add_ccmp(
        make_rev8_lookup(
            gmap,
            {g: BAD_MID_T1 for g in prop_src},
            la_glyphs=[RES_T1, BAD_MID_T1],
            flags=FLAG_IGNORE_BASES_LIGA_MFS,
            mfs=2,
        )
    )
    add_ccmp(
        make_rev8_lookup(
            gmap,
            {g: BAD_MID_T2 for g in prop_src},
            la_glyphs=[RES_T2, BAD_MID_T2],
            flags=FLAG_IGNORE_BASES_LIGA_MFS,
            mfs=2,
        )
    )

    # 3b: Distinguish FIRST / LAST / SINGLE letter of flagged words (so rounded caps & ss03 work!)
    lk_m1_to_single = add_helper(make_single_lookup({BAD_MID_T1: BAD_SINGLE_T1}))
    lk_m1_to_first = add_helper(make_single_lookup({BAD_MID_T1: BAD_FIRST_T1}))
    lk_m1_to_last = add_helper(make_single_lookup({BAD_MID_T1: BAD_LAST_T1}))
    lk_m2_to_single = add_helper(make_single_lookup({BAD_MID_T2: BAD_SINGLE_T2}))
    lk_m2_to_first = add_helper(make_single_lookup({BAD_MID_T2: BAD_FIRST_T2}))
    lk_m2_to_last = add_helper(make_single_lookup({BAD_MID_T2: BAD_LAST_T2}))

    st_pos_tag = make_chain_fmt2_subtable(
        gmap,
        input_class_map={BAD_MID_T1: 1, BAD_MID_T2: 2},
        backtrack_class_map={Q[0]: 1},
        lookahead_class_map={RES_T1: 1, RES_T2: 2},
        rules_by_first_class={
            1: [
                ([1], [], [1], [(0, lk_m1_to_single)]),
                ([1], [], [], [(0, lk_m1_to_first)]),
                ([], [], [1], [(0, lk_m1_to_last)]),
            ],
            2: [
                ([1], [], [2], [(0, lk_m2_to_single)]),
                ([1], [], [], [(0, lk_m2_to_first)]),
                ([], [], [2], [(0, lk_m2_to_last)]),
            ],
        },
        coverage_glyphs=[BAD_MID_T1, BAD_MID_T2],
    )
    add_ccmp(wrap_extension_lookup([st_pos_tag], flags=FLAG_IGNORE_BASES_LIGA_MFS, markFilterSet=2))

    # Helper: chunked Type 4 LigatureSubst wrapped in Type 7 Extension (100% OpenType & Apple CoreText legal!)
    def make_lig_ext_lookup(lig_map: dict[str, list[tuple[list[str], str]]], flags: int = 0, mfs: int | None = None):
        keys = sorted(lig_map.keys(), key=gmap.__getitem__)
        subtables = []
        chunk_size = 1200
        for start in range(0, len(keys), chunk_size):
            st = ot.LigatureSubst()
            st.Format = 1
            st.ligatures = {}
            for k in keys[start : start + chunk_size]:
                ligs = []
                for comps, tgt in lig_map[k]:
                    lig = ot.Ligature()
                    lig.Component = list(comps)
                    lig.CompCount = len(comps) + 1
                    lig.LigGlyph = tgt
                    ligs.append(lig)
                st.ligatures[k] = ligs
            subtables.append(st)
        return wrap_extension_lookup(subtables, flags=flags, markFilterSet=mfs)

    # 3c: Pre-shaping cleanup: collapse unused internal DFA/boundary marks -> BLANK (Type 1 SingleSubst),
    #     then absorb all BLANKs via spec-compliant Type 4 LigatureSubst (`[base, BLANK+] -> base`, MFS 5).
    #     Avoids OpenType-prohibited MultipleSubst `glyphCount == 0` deletions AND leaves zero stray BLANKs
    #     before Kitab's ccmp/init/medi/fina/rlig/calt/GPOS (0/6,236 Quran GPOS diffs!).
    dead_pre = Q + L_MARK + [TAT_MARK, WEND, SEP] + res_glyphs
    add_ccmp(make_single_lookup({g: BLANK for g in dead_pre}, flags=0))
    absorb_pre_ligs = {
        g: [
            ([BLANK, BLANK, BLANK], g),
            ([BLANK, BLANK], g),
            ([BLANK], g),
        ]
        for g in p0_map
    }
    add_ccmp(make_lig_ext_lookup(absorb_pre_ligs, flags=FLAG_MFS_ONLY, mfs=5))

    # -----------------------------------------------------------------------
    # Shift Kitab's Original GSUB Lookups & Prepend Afaf Pre-Shaping Pipeline!
    # -----------------------------------------------------------------------
    gsub = font["GSUB"].table
    shift_offset = len(pre_lookups)
    shift_gsub_lookups(gsub, shift_offset)
    gsub.LookupList.Lookup = pre_lookups + list(gsub.LookupList.Lookup)

    # Prepend ccmp_main to every existing ccmp feature in Kitab
    for fr in gsub.FeatureList.FeatureRecord:
        if fr.FeatureTag == "ccmp":
            fr.Feature.LookupListIndex = ccmp_main + list(fr.Feature.LookupListIndex)
            fr.Feature.LookupCount = len(fr.Feature.LookupListIndex)

    # -----------------------------------------------------------------------
    # Post-Shaping Stage (LookupListIndex order: ss04 -> ss01 -> ss02 -> ss03 -> clig!)
    # Because ss01..ss04 and clig all run in HarfBuzz's same post-Arabic stage sorted by
    # LookupListIndex, ss04 cleanly disables redaction with 100% authentic joined Arabic,
    # ss01 promotes Tier 2 -> Tier 1, ss02 switches to stars, ss03 keeps the first letter,
    # and clig (ON by default!) performs the final visual redaction & mark suppression!
    # -----------------------------------------------------------------------
    def add_post(lk) -> int:
        idx = len(gsub.LookupList.Lookup)
        gsub.LookupList.Lookup.append(lk)
        return idx

    # 1) ss04: Reveal / Raw Kitab Mode (disables ALL redaction before clig runs!)
    lk_ss04 = add_post(make_single_lookup({g: BLANK for g in ALL_BAD_MARKS}, flags=0))

    # 2) ss01: Strict / Family Mode (promotes Tier 2 mild insults -> Tier 1!)
    lk_ss01 = add_post(
        make_single_lookup(
            {
                BAD_FIRST_T2: BAD_FIRST_T1,
                BAD_MID_T2: BAD_MID_T1,
                BAD_LAST_T2: BAD_LAST_T1,
                BAD_SINGLE_T2: BAD_SINGLE_T1,
            },
            flags=0,
        )
    )

    # 3) ss02: Stars Mode (converts active T1 bar flags -> star flags!)
    lk_ss02 = add_post(
        make_single_lookup(
            {
                BAD_FIRST_T1: BAD_FIRST_STAR,
                BAD_MID_T1: BAD_MID_STAR,
                BAD_LAST_T1: BAD_LAST_STAR,
                BAD_SINGLE_T1: BAD_SINGLE_STAR,
            },
            flags=0,
        )
    )

    # 4) ss03: First-Letter Hint Mode (composes cleanly with Default, ss01, AND ss02!)
    #    LookupListIndex order matters:
    #      a) First turn BAD_FIRST_* -> KEEP_FIRST_* (lower index!)
    #      b) Then promote the SECOND letter (preceded by KEEP_FIRST_BAR) to a rounded right-cap
    #         (BAD_MID_T1 -> BAD_FIRST_T1, BAD_LAST_T1 -> BAD_SINGLE_T1) — zero cascading!
    lk_ss03_a = add_post(make_single_lookup({BAD_FIRST_T1: KEEP_FIRST_BAR, BAD_FIRST_STAR: KEEP_FIRST_STAR}))
    lk_ss03_cap_mid = add_post(make_single_lookup({BAD_MID_T1: BAD_FIRST_T1, BAD_LAST_T1: BAD_SINGLE_T1}))
    st_ss03_promote = make_chain_fmt2_subtable(
        gmap,
        input_class_map={BAD_MID_T1: 1, BAD_LAST_T1: 2},
        backtrack_class_map={KEEP_FIRST_BAR: 1},
        lookahead_class_map={},
        rules_by_first_class={
            1: [([1], [], [], [(0, lk_ss03_cap_mid)])],
            2: [([1], [], [], [(0, lk_ss03_cap_mid)])],
        },
        coverage_glyphs=[BAD_MID_T1, BAD_LAST_T1],
    )
    lk_ss03_b = add_post(wrap_extension_lookup([st_ss03_promote], flags=FLAG_IGNORE_BASES_LIGA_MFS, markFilterSet=3))

    # 5) clig (ON by default!): Visual Redaction, Ligature Cap Fix, Mark Suppression & Cleanup!
    clig_lks: list[int] = []

    def add_clig(lk) -> int:
        idx = add_post(lk)
        clig_lks.append(idx)
        return idx

    # 5a: If a 2-letter ligature merged two bases (e.g. a font's lam-alef ligature), its mark pair
    #     [BAD_MID_T1, BAD_LAST_T1] or [BAD_FIRST_T1, BAD_LAST_T1] sits directly adjacent with no base between!
    #     Normalize the first mark so the ligature gets the proper end/single cap.
    lk_lig_to_last = add_post(make_single_lookup({BAD_MID_T1: BAD_LAST_T1, BAD_FIRST_T1: BAD_SINGLE_T1}))
    st_lig_fix = make_chain_fmt2_subtable(
        gmap,
        input_class_map={BAD_MID_T1: 1, BAD_FIRST_T1: 2},
        backtrack_class_map={},
        lookahead_class_map={BAD_LAST_T1: 1},
        rules_by_first_class={
            1: [([], [], [1], [(0, lk_lig_to_last)])],
            2: [([], [], [1], [(0, lk_lig_to_last)])],
        },
        coverage_glyphs=[BAD_MID_T1, BAD_FIRST_T1],
    )
    add_clig(wrap_extension_lookup([st_lig_fix], flags=0))

    # 5b-pre: Collapse interior AND trailing censored tatweel (e.g. `مُعَرِّصـٌ`) -> BLANK BEFORE
    #         mark suppression so trailing harakat after trailing tatweel are cleanly caught by 5b!
    ACTIVE_REDACT_MARKS = [
        BAD_FIRST_T1, BAD_MID_T1, BAD_LAST_T1, BAD_SINGLE_T1,
        BAD_FIRST_STAR, BAD_MID_STAR, BAD_LAST_STAR, BAD_SINGLE_STAR,
    ]
    TRAILING_END_MARKS = [BAD_LAST_T1, BAD_SINGLE_T1, BAD_LAST_STAR, BAD_SINGLE_STAR]
    lk_tat_blank = add_post(make_single_lookup({tatweel_g: BLANK})) if tatweel_g else None
    if tatweel_g and lk_tat_blank is not None:
        st_tat_hide = make_chain_fmt2_subtable(
            gmap,
            input_class_map={tatweel_g: 1},
            backtrack_class_map={g: 1 for g in TRAILING_END_MARKS},
            lookahead_class_map={g: 1 for g in ACTIVE_REDACT_MARKS},
            rules_by_first_class={
                1: [
                    ([], [], [1], [(0, lk_tat_blank)]),   # interior tatweel followed by active redact mark
                    ([1], [], [], [(0, lk_tat_blank)]),   # trailing tatweel(s) after censored word end!
                ]
            },
            coverage_glyphs=[tatweel_g],
        )
        add_clig(wrap_extension_lookup([st_tat_hide], flags=FLAG_MFS_ONLY, markFilterSet=3))

    # 5b: Suppress ALL harakat & decomposed hamza/madda marks on actively redacted letters
    #     (runs AFTER interior/trailing tatweel became BLANK so `مُعَرِّصـٌ` hides `ٌ` too!)
    lk_mk_to_hide = add_post(make_single_lookup({g: HIDE_MARK for g in orig_mark_glyphs}))

    # Forward hide: catches all user harakat AFTER BAD_* (including stacked shadda+fatha and post-tatweel harakat!)
    st_hide_fwd = make_chain_fmt2_subtable(
        gmap,
        input_class_map={g: 1 for g in orig_mark_glyphs},
        backtrack_class_map={g: 1 for g in (ACTIVE_REDACT_MARKS + [HIDE_MARK])},
        lookahead_class_map={},
        rules_by_first_class={1: [([1], [], [], [(0, lk_mk_to_hide)])]},
        coverage_glyphs=orig_mark_glyphs,
    )
    add_clig(wrap_extension_lookup([st_hide_fwd], flags=FLAG_MFS_ONLY, markFilterSet=4))

    # Backward hide (ReverseChainSingleSubst!): catches Kitab-decomposed hamza/madda marks (uni0654/0655/0653)
    # sitting BETWEEN the base letter (uni0627) and BAD_*!
    add_clig(
        make_rev8_lookup(
            gmap,
            {g: HIDE_MARK for g in orig_mark_glyphs},
            la_glyphs=ACTIVE_REDACT_MARKS + [HIDE_MARK],
            flags=FLAG_MFS_ONLY,
            mfs=4,
        )
    )

    # 5d: First-letter hint (ss03): convert X.init -> X (clean isolated letter before bar/stars!)
    if init_to_isol:
        lk_init_isol = add_post(make_single_lookup(init_to_isol))
        st_kf_isol = make_chain_fmt2_subtable(
            gmap,
            input_class_map={g: 1 for g in init_to_isol.keys()},
            backtrack_class_map={},
            lookahead_class_map={KEEP_FIRST_BAR: 1, KEEP_FIRST_STAR: 1},
            rules_by_first_class={1: [([], [], [1], [(0, lk_init_isol)])]},
            coverage_glyphs=list(init_to_isol.keys()),
        )
        add_clig(wrap_extension_lookup([st_kf_isol], flags=FLAG_MFS_ONLY, markFilterSet=3))

    # 5e: Replace every shaped Kitab base/ligature followed by an active redaction mark with:
    #     - Width-matched rounded/seamless COLR redaction bar (for BAD_*_T1)
    #     - Evenly spaced crisp COLR star (for BAD_*_STAR)
    #     Using FLAG_MFS_ONLY (MFS 3 = BAD_ONLY_SET) so base glyphs see BAD_* directly across any marks!
    redactable_bases = [g for g in orig_base_lig_glyphs if g != tatweel_g and g != cmap.get(0x0020)]

    # Group redactable bases into nearest BAR_WIDTHS bucket
    base_to_bucket: dict[str, int] = {}
    for gn in redactable_bases:
        adv = hmtx[gn][0]
        if adv <= 0:
            continue
        best_i = min(range(len(BAR_WIDTHS)), key=lambda i: abs(BAR_WIDTHS[i] - adv))
        base_to_bucket[gn] = best_i

    # Create helper SingleSubsts:
    #   4 cap modes x 1 SingleSubst mapping every redactable base -> its width-bucketed bar!
    #   + 1 SingleSubst mapping every redactable base -> STAR_G!
    lk_to_bar: dict[str, int] = {}
    for cap in ("start", "mid", "end", "single"):
        m = {gn: BAR_GLYPHS[(cap, BAR_WIDTHS[bi])] for gn, bi in base_to_bucket.items()}
        lk_to_bar[cap] = add_post(make_single_lookup(m))
    lk_to_star = add_post(make_single_lookup({gn: STAR_G for gn in base_to_bucket.keys()}))

    st_redact = make_chain_fmt2_subtable(
        gmap,
        input_class_map={gn: 1 for gn in base_to_bucket.keys()},
        backtrack_class_map={},
        lookahead_class_map={
            BAD_FIRST_T1: 1,
            BAD_MID_T1: 2,
            BAD_LAST_T1: 3,
            BAD_SINGLE_T1: 4,
            BAD_FIRST_STAR: 5,
            BAD_MID_STAR: 5,
            BAD_LAST_STAR: 5,
            BAD_SINGLE_STAR: 5,
        },
        rules_by_first_class={
            1: [
                ([], [], [1], [(0, lk_to_bar["start"])]),
                ([], [], [2], [(0, lk_to_bar["mid"])]),
                ([], [], [3], [(0, lk_to_bar["end"])]),
                ([], [], [4], [(0, lk_to_bar["single"])]),
                ([], [], [5], [(0, lk_to_star)]),
            ]
        },
        coverage_glyphs=list(base_to_bucket.keys()),
    )
    add_clig(wrap_extension_lookup([st_redact], flags=FLAG_MFS_ONLY, markFilterSet=3))

    # 5e-bis: Hide leading tatweel(s) (`ـمُعَرِّصٌ`, `ـُمُعَرِّصٌ`, `ـُزب`, and `ss03` `ـزب`/`ـُزب`) + any leading diacritic attached to them!
    if tatweel_g:
        # First suppress leading diacritics attached to a leading tatweel before an ss03 kept first letter (`ـُزب`)!
        if orig_mark_glyphs:
            lk_lead_mk_hide = add_post(make_single_lookup({g: HIDE_MARK for g in orig_mark_glyphs}))
            st_lead_mk_ss03 = make_chain_fmt2_subtable(
                gmap,
                input_class_map={g: 1 for g in orig_mark_glyphs},
                backtrack_class_map={tatweel_g: 1, HIDE_MARK: 1},
                lookahead_class_map={
                    **{g: 1 for g in orig_base_lig_glyphs if g != tatweel_g},
                    KEEP_FIRST_BAR: 2,
                    KEEP_FIRST_STAR: 2,
                    **{g: 3 for g in orig_mark_glyphs},
                },
                rules_by_first_class={
                    1: [
                        ([1], [], [1, 2], [(0, lk_lead_mk_hide)]),
                        ([1], [], [1, 3, 2], [(0, lk_lead_mk_hide)]),
                        ([1], [], [1, 3, 3, 2], [(0, lk_lead_mk_hide)]),
                        ([1], [], [3, 1, 2], [(0, lk_lead_mk_hide)]),
                        ([1], [], [3, 1, 3, 2], [(0, lk_lead_mk_hide)]),
                        ([1], [], [3, 3, 1, 2], [(0, lk_lead_mk_hide)]),
                    ]
                },
                coverage_glyphs=orig_mark_glyphs,
            )
            add_clig(wrap_extension_lookup([st_lead_mk_ss03], flags=FLAG_MFS_ONLY, markFilterSet=4))

        start_redacted = [BAR_GLYPHS[(c, w)] for c in ("start", "single") for w in BAR_WIDTHS] + [STAR_G]
        add_clig(
            make_rev8_lookup(
                gmap,
                {tatweel_g: BLANK},
                la_glyphs=start_redacted,
                flags=0x0008,  # IGNORE_MARKS (skips attached leading harakat & newly-created BLANKs!)
            )
        )
        # Also hide leading tatweel before an ss03 kept first letter (`[tatweel, base, keep_first_*]`)
        if lk_tat_blank is not None:
            st_lead_ss03 = make_chain_fmt2_subtable(
                gmap,
                input_class_map={tatweel_g: 1},
                backtrack_class_map={},
                lookahead_class_map={
                    **{g: 1 for g in orig_base_lig_glyphs if g != tatweel_g},
                    KEEP_FIRST_BAR: 2,
                    KEEP_FIRST_STAR: 2,
                },
                rules_by_first_class={1: [([], [], [1, 2], [(0, lk_tat_blank)])]},
                coverage_glyphs=[tatweel_g],
            )
            add_clig(wrap_extension_lookup([st_lead_ss03], flags=FLAG_MFS_ONLY, markFilterSet=3))

        # Backward sweep for leading diacritics attached to a now-hidden leading tatweel (`ـُمُعَرِّصٌ`, `ـُزب`)!
        add_clig(
            make_rev8_lookup(
                gmap,
                {g: HIDE_MARK for g in orig_mark_glyphs},
                la_glyphs=start_redacted + [HIDE_MARK],
                flags=FLAG_MFS_ONLY,
                mfs=4,
            )
        )

    # 5f: Final cleanup — collapse all surviving Afaf control marks & HIDE_MARK -> BLANK (SingleSubst),
    #     then absorb trailing BLANKs via Base+Mark Type 4 LigatureSubst (spec-compliant, zero
    #     MultipleSubst `glyphCount == 0`, and 100% bit-for-bit ss04 GPOS parity).
    add_clig(make_single_lookup({g: BLANK for g in (ALL_BAD_MARKS + [HIDE_MARK])}, flags=0))
    absorb_post_ligs: dict[str, list[tuple[list[str], str]]] = {
        g: [([BLANK, BLANK], g), ([BLANK], g)]
        for g in (list(BAR_GLYPHS.values()) + [STAR_G])
    }
    for g in orig_base_lig_glyphs:
        absorb_post_ligs.setdefault(g, [([BLANK, BLANK, BLANK], g), ([BLANK, BLANK], g), ([BLANK], g)])
    add_clig(make_lig_ext_lookup(absorb_post_ligs, flags=FLAG_MFS_ONLY, mfs=5))

    # -----------------------------------------------------------------------
    # Wire Post-Shaping Features (liga/clig + ss01..ss04) keeping FeatureList strictly sorted!
    # -----------------------------------------------------------------------
    def attach_feature_sorted(tag: str, lk_indices: list[int]):
        found = False
        for fr in gsub.FeatureList.FeatureRecord:
            if fr.FeatureTag == tag:
                fr.Feature.LookupListIndex = list(fr.Feature.LookupListIndex) + list(lk_indices)
                fr.Feature.LookupCount = len(fr.Feature.LookupListIndex)
                found = True
        if not found:
            feat = ot.Feature()
            feat.FeatureParams = None
            feat.LookupListIndex = list(lk_indices)
            feat.LookupCount = len(lk_indices)
            frec = ot.FeatureRecord()
            frec.FeatureTag = tag
            frec.Feature = feat

            # Insert at alphabetical position to satisfy strict OpenType FeatureList ordering
            records = list(gsub.FeatureList.FeatureRecord)
            pos = len(records)
            for idx_r, existing in enumerate(records):
                if existing.FeatureTag > tag:
                    pos = idx_r
                    break
            records.insert(pos, frec)
            gsub.FeatureList.FeatureRecord = records
            gsub.FeatureList.FeatureCount = len(records)

            def remap_ls(ls):
                if ls is None:
                    return
                if ls.ReqFeatureIndex != 0xFFFF and ls.ReqFeatureIndex >= pos:
                    ls.ReqFeatureIndex += 1
                ls.FeatureIndex = sorted([fi + 1 if fi >= pos else fi for fi in ls.FeatureIndex] + [pos])
                ls.FeatureCount = len(ls.FeatureIndex)

            for srec in gsub.ScriptList.ScriptRecord:
                sc = srec.Script
                remap_ls(sc.DefaultLangSys)
                for lrec in sc.LangSysRecord:
                    remap_ls(lrec.LangSys)

    attach_feature_sorted("ss01", [lk_ss01])
    attach_feature_sorted("ss02", [lk_ss02])
    attach_feature_sorted("ss03", [lk_ss03_a, lk_ss03_b])
    attach_feature_sorted("ss04", [lk_ss04])
    # Wire post-shaping redaction into BOTH `liga` AND `clig` (shared Stage 4 with ss01..ss04, deduplicated by
    # LookupListIndex!) so it works in CoreText/iOS Safari (<textarea> & div), Chrome/HarfBuzz, Firefox, and Word!
    attach_feature_sorted("liga", clig_lks)
    attach_feature_sorted("clig", clig_lks)

    # Update font metadata
    update_name_table(font, "Afaf Kitab", "Afaf Kitab Regular", "AfafKitab-Regular", FONT_VERSION)
    font["head"].fontRevision = float(FONT_VERSION)

    # Save TTF & WOFF2!
    dist_dir = ROOT / "dist"
    dist_dir.mkdir(parents=True, exist_ok=True)
    ttf_path = dist_dir / "AfafKitab.ttf"
    woff2_path = dist_dir / "AfafKitab.woff2"

    font.save(str(ttf_path))
    font_w2 = TTFont(str(ttf_path))
    font_w2.flavor = "woff2"
    font_w2.save(str(woff2_path))

    elapsed = time.time() - t0
    stats = {
        "version": FONT_VERSION,
        "ttf_bytes": ttf_path.stat().st_size,
        "woff2_bytes": woff2_path.stat().st_size,
        "bundle_bytes": bundle_path.stat().st_size,
        "total_glyphs": len(font.getGlyphOrder()),
        "raw_words": dfa.raw_words,
        "dfa_states": n_states,
        "dfa_transitions": n_trans,
        "packed_dfa_bins": len(bins),
        "multi_word_rules": n_p2_rules,
        "total_gsub_lookups": len(gsub.LookupList.Lookup),
        "build_seconds": round(elapsed, 2),
    }
    (dist_dir / "build_stats.json").write_text(json.dumps(stats, indent=2), encoding="utf-8")
    print(f"\nCompiled AfafKitab in {elapsed:.2f}s:")
    print(f"  TTF:           {ttf_path} ({stats['ttf_bytes'] / 1024:.1f} KB)")
    print(f"  WOFF2:         {woff2_path} ({stats['woff2_bytes'] / 1024:.1f} KB)")
    print(f"  Bundle IR:     {bundle_path} ({stats['bundle_bytes'] / 1024:.1f} KB)")
    print(f"  Glyphs:        {stats['total_glyphs']:,} | GSUB Lookups: {stats['total_gsub_lookups']}")
    print(f"  DFA:           {n_states:,} states, {n_trans:,} transitions ({len(bins)} packed bins)")


if __name__ == "__main__":
    compile_afaf_font()
