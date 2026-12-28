#!/usr/bin/env python3
"""End-to-end HarfBuzz evaluation & held-out social-media benchmark for Afaf Kitab (v2.2).

Shapes every test example directly through real HarfBuzz (`uharfbuzz`) using `dist/AfafKitab.ttf`:
  1. Unit, obfuscation, multi-dialect, multi-word, stylistic-set (ss01..ss04) & GPOS parity suite
  2. Historically training-free, deduplicated held-out test splits across 6 Arabic datasets (10,938 posts):
     - OSACT5 Official Dev (1,270 tweets: VLG / OFF / NOT_OFF)
     - Mubarak et al. Tweets held-out test (219 tweets: Obscene -2 / Offensive -1 / Clean 0)
     - Mubarak et al. Al Jazeera held-out test (6,332 comments: -2 / -1 / 0)
     - MPOLD held-out test (799 FB/Twitter/YT comments: V / OFF / Non-Offensive)
     - L-HSAB held-out test (1,137 Levantine tweets: abusive/hate / normal)
     - T-HSAB held-out test (1,181 Tunisian comments: abusive/hate / normal)
  3. Formal Arabic regression & bit-for-bit GPOS parity gates (400,100 words):
     - All 6,236 Quran ayat (Default & ss01 Strict)
     - 170 held-out classical poems (6,659 abyat)
     - 258k-word MSA held-out test set
"""
from __future__ import annotations

import io
import json
import sys
import time
from collections import defaultdict
from pathlib import Path

import uharfbuzz as hb
from fontTools.ttLib import TTFont

ROOT = Path(__file__).resolve().parents[1]
AFAF_TTF = ROOT / "dist/AfafKitab.ttf"
AFAF_WOFF2 = ROOT / "dist/AfafKitab.woff2"
KITAB_SRC = ROOT / "base/Kitab-Regular.woff2"
SOCIAL_TEST_PATH = ROOT / "data/splits/test.jsonl"
QURAN_PATH = ROOT.parent / "tashkeel-kitab/data/quran_imlaei_6236.tsv"
MSA_TEST_PATH = ROOT.parent / "tashkeel-kitab/data/msa5m_test.txt"
POETRY_TEST_PATH = ROOT.parent / "poetry-kitab/data/test_poems.json"

INTERNAL_PREFIXES = (
    "af_q_", "af_l_", "af_wend", "af_sep", "af_tat", "af_hide_mk",
    "af_res_", "af_rc_", "af_bf_", "af_bm_", "af_bl_", "af_bs_", "af_kf_", "af_colr_",
)


def load_hb_font(path: Path) -> hb.Font:
    if path.suffix == ".woff2":
        ft = TTFont(str(path))
        ft.flavor = None
        buf = io.BytesIO()
        ft.save(buf)
        data = buf.getvalue()
    else:
        data = path.read_bytes()
    return hb.Font(hb.Face(hb.Blob(data)))


def shape_text(hbf: hb.Font, text: str, features: dict[str, bool] | None = None):
    buf = hb.Buffer()
    buf.add_str(text)
    buf.guess_segment_properties()
    hb.shape(hbf, buf, features or {})
    glyphs = [hbf.glyph_to_string(info.codepoint) for info in buf.glyph_infos]
    positions = [(p.x_advance, p.x_offset, p.y_offset) for p in buf.glyph_positions]
    return glyphs, positions


def analyze_shaped(glyphs: list[str]) -> dict:
    bars = [g for g in glyphs if g.startswith("af_bar_")]
    stars = [g for g in glyphs if g == "af_star"]
    leaks = [g for g in glyphs if g.startswith(INTERNAL_PREFIXES)]
    visible = [g for g in glyphs if g != "af_blank"]
    return {
        "has_bar": len(bars) > 0,
        "has_star": len(stars) > 0,
        "redacted": len(bars) > 0 or len(stars) > 0,
        "bars": bars,
        "stars": stars,
        "leaks": leaks,
        "visible": visible,
    }


def run_unit_suite(afaf_hb: hb.Font, kitab_hb: hb.Font) -> tuple[int, int, list[str]]:
    passed = 0
    failed = 0
    failures: list[str] = []

    def check(name: str, cond: bool, detail: str = ""):
        nonlocal passed, failed
        if cond:
            passed += 1
        else:
            failed += 1
            failures.append(f"FAIL [{name}]: {detail}")

    # 1. Tier 1 profanity across dialects, obfuscation, attached 'يا', and multi-word curses
    t1_must_redact = [
        ("basic_egy", "شرموطة"),
        ("basic_gulf", "قحبة"),
        ("basic_curse", "كسمك"),
        ("basic_bare_ksm", "كسم الظلم"),
        ("basic_bare_kus", "كس الوجه"),
        ("basic_bare_zb", "زب"),
        ("basic_slur", "معرص"),
        ("basic_inflected", "والشرموطات"),
        ("basic_verb", "يتشرمطوا"),
        ("basic_maghrebi_q", "قلاوي"),
        ("basic_tunisian_m", "ميبون"),
        ("basic_tunisian_t", "طحان"),
        ("basic_tunisian_z", "الزك"),
        ("basic_tunisian_p", "القحب"),
        ("basic_iraqi_nij", "نايجكم نيج"),
        ("basic_gulf_tiz", "تيزك"),
        ("basic_gulf_zq", "زق"),
        ("basic_levantine", "ايري"),
        ("basic_egy_aha", "أحا"),
        ("basic_egy_khara_h", "الخره"),
        ("basic_egy_khwlat", "خولات"),
        ("basic_makhaneeth", "المخانيث"),
        ("basic_attached_yakalb", "ياكلب"),
        ("basic_attached_yahimar", "ياحمار"),
        ("basic_attached_yaqahba", "ياقحبة"),
        ("basic_attached_yaqadhir", "ياقذر"),
        ("basic_attached_yakharbeit", "ياخربيت"),
        ("basic_fshkh", "مفشوخين"),
        ("harakat_stuffed", "شَـرْمُـوطَـةٌ"),
        ("harakat_heavy", "مُعَرِّصٌ"),
        ("tatweel_heavy", "شــــرمــــوطــــة"),
        ("tatweel_ksmk", "كــــســــمــــك"),
        ("elong_1", "شرموووووووطة"),
        ("elong_2", "كسمممممممك"),
        ("elong_3", "معرررررررصين"),
        ("elong_4", "أحااااااا"),
        ("persian_variants", "کسمک"),
        ("zwj_zwnj_evasion", "ك\u200cس\u200dم\u200cك"),
        ("punct_wrapped", "(شرموطة!)"),
        ("quotes_wrapped", "«كسمك»"),
        ("multi_ibn_kalb", "ابن الكلب"),
        ("multi_ya_ibn_kalb", "يا ابن الكلب"),
        ("multi_wlad_kalb", "ولاد الكلب"),
        ("multi_ibn_wasikha", "ابن الوسخة"),
        ("multi_ibn_sharmouta", "ابن الشرموطة"),
        ("multi_yalan_abouk", "يلعن أبوك"),
        ("multi_maloon_abouk", "ملعون أبوك"),
        ("multi_yalan_deenak", "يلعن دينك"),
        ("multi_yinal_sharafak", "ينعل شرفك"),
        ("multi_kus_ummak", "كس أمك"),
        ("multi_nik_ummak", "نيك أمك"),
        ("multi_tunisian_asba", "يعطك عصبة"),
        ("multi_kul_khara", "كل خرا"),
        ("multi_kul_tibn", "كل تبن"),
        ("multi_kul_hawa", "كل هوا"),
        ("multi_ya_kalb", "يا كلب"),
        ("multi_ya_himar", "يا حمار"),
        ("multi_ya_hayawan", "يا حيوان"),
        ("multi_ya_haqir", "يا حقير"),
        ("multi_double_space", "ابن  الكلب"),
        ("multi_elong_curse", "يلعننننن أبوووووك"),
        ("multi_harakat_curse", "يَلْعَنُ أَبُوكَ"),
        ("overlap_anta_wasikha", "أنت وسخة"),
        ("overlap_anta_maloon_abouk", "أنت ملعون أبوك"),
        ("overlap_ya_maloon_abouk", "يا ملعون أبوك"),
        ("overlap_anta_ibn_kalb", "أنت ابن الكلب"),
        ("overlap_yalan_ukht_kalb", "يلعن أخت الكلب"),
        ("overlap_sex_nik_ummak", "سكس نيك أمك"),
    ]
    for name, text in t1_must_redact:
        glyphs, _ = shape_text(afaf_hb, text)
        info = analyze_shaped(glyphs)
        check(f"T1/{name}", info["has_bar"] and not info["leaks"], f"text={text!r} visible={info['visible']} leaks={info['leaks']}")

    # Explicit bar-count check on overlapping 3-word curses (ensure ALL participating words are redacted!)
    g_aw, _ = shape_text(afaf_hb, "أنت وسخة")
    check("Overlap/anta_wasikha_4bars", len(analyze_shaped(g_aw)["bars"]) == 4, f"bars={analyze_shaped(g_aw)['bars']}")
    g_ama, _ = shape_text(afaf_hb, "أنت ملعون أبوك")
    check("Overlap/anta_maloon_abouk_9bars", len(analyze_shaped(g_ama)["bars"]) == 9, f"bars={analyze_shaped(g_ama)['bars']}")
    g_yma, _ = shape_text(afaf_hb, "يا ملعون أبوك")
    check("Overlap/ya_maloon_abouk_9bars", len(analyze_shaped(g_yma)["bars"]) == 9, f"bars={analyze_shaped(g_yma)['bars']}")
    g_yuk, _ = shape_text(afaf_hb, "يلعن أخت الكلب")
    check("Overlap/yalan_ukht_kalb_12bars", len(analyze_shaped(g_yuk)["bars"]) == 12, f"bars={analyze_shaped(g_yuk)['bars']}")
    g_snu, _ = shape_text(afaf_hb, "سكس نيك أمك")
    check("Overlap/sex_nik_ummak_9bars", len(analyze_shaped(g_snu)["bars"]) == 9, f"bars={analyze_shaped(g_snu)['bars']}")

    # Clean single-word hiding (zero Arabic/harakat/tatweel/hamza leftovers — including leading/trailing tatweel+diacritics!)
    for w in ["أحا", "شَـرْمُـوطَـةٌ", "شــــرمــــوطــــة", "مُعَرِّصٌ", "مُعَرِّصـٌ", "ـمُعَرِّصٌ", "ـُمُعَرِّصٌ", "ـُزب", "مُعَرِّصـٌـُ", "مـُعرص", "كسممممك", "ك\u200cس\u200dم\u200cك"]:
        glyphs, positions = shape_text(afaf_hb, w)
        info = analyze_shaped(glyphs)
        non_bar_vis = [
            g for g, pos in zip(glyphs, positions)
            if g != "af_blank"
            and not g.startswith("af_bar_")
            and not (g in ("space", "uni200C", "uni200D") and pos[0] == 0)
        ]
        check(f"CleanHide/{w}", len(info["bars"]) >= 2 and len(non_bar_vis) == 0, f"leftover={non_bar_vis}")

    # Rounded start + end caps
    g_word, _ = shape_text(afaf_hb, "شرموطة")
    bars_word = analyze_shaped(g_word)["bars"]
    check(
        "Caps/شرموطة",
        sum(1 for b in bars_word if b.startswith("af_bar_start_")) == 1
        and sum(1 for b in bars_word if b.startswith("af_bar_end_")) == 1
        and len(bars_word) == 6,
        f"bars={bars_word}",
    )

    # Safe words & safe rescues (MUST NOT redact!)
    must_stay_safe_default = [
        ("sharm_al_sheikh", "سافرت إلى شرم الشيخ الجميلة"),
        ("kalb_kahf", "وكلبهم باسط ذراعيه بالوصيد"),
        ("kalb_ahl_kahf", "كلب أهل الكهف"),
        ("kalb_sayd", "هذا كلب صيد مدرب"),
        ("ya_kalb_sayd_rescue", "يا كلب صيد مدرب"),
        ("anta_kalb_sayd_rescue", "أنت كلب صيد مدرب"),
        ("ibn_sitteen_age", "هو ابن ستين عامًا"),
        ("horse_eats_hay", "كان الحصان يأكل التبن"),
        ("himar_wahshi", "رأيت حمار وحشي في الغابة"),
        ("quran_himar", "كمثل الحمار يحمل أسفارا"),
        ("quran_yalan", "أولئك يلعنهم الله ويلعنهم اللاعنون"),
        ("quran_safilin", "ثم رددناه أسفل سافلين"),
        ("quran_suhqan", "فسحقا لأصحاب السعير"),
        ("quran_zubur", "آتوني زبر الحديد وبالبينات والزبر وآتينا داود زبورا"),
        ("quran_nadhil", "من قبل أن نذل ونخزى"),
        ("quran_zaka", "ما زكى منكم من أحد وزكي ماله"),
        ("quran_asba", "ونحن عصبة إن أبانا لفي ضلال مبين"),
        ("quran_ayn", "والعين بالعين والأنف بالأنف"),
        ("msa_fakhra", "تحدثت فخرا بإنجازها وفخرية"),
        ("msa_wahat", "تنتشر واحات خضراء في الصحراء"),
        ("msa_quwwad", "قواد الجيش العربي البواسل"),
        ("msa_banik", "أوصيك خيرا ببنيك وبناتك"),
        ("msa_kahabba", "كحبة أنبتت سبع سنابل"),
        ("msa_baira", "أرض بائرة وبهيجة"),
        ("msa_kasahm", "انطلق كسهم نحو الهدف"),
        ("msa_ahayin", "في أحيان وأحايين كثيرة"),
        ("msa_lilayn", "منظر جميل للعين ولعيني"),
        ("msa_nisab", "بلغ النصاب القانوني ونصاب الزكاة"),
        ("msa_tizi_ouzou", "مناخ مدينة تيزي وزو الجزائرية"),
        ("msa_jabriya", "المعادلات الجبرية ووحدة الجرائم"),
        ("msa_kul_turab", "كل تراب المدينة نظيف"),
        ("msa_names", "قال نيك وماكس بورن والدكتور عكروت وعصام الزامل وعلي البزاز"),
        ("msa_bin_murra", "همام بن مرة ومالك بن مرة"),
        ("msa_zabeeb", "أكلت زبيب وتحدثت مع زبون"),
        ("tier2_off_by_default", "هذا كلام غبي وتافه وحقير وسخيف"),
    ]
    for name, text in must_stay_safe_default:
        glyphs, _ = shape_text(afaf_hb, text)
        info = analyze_shaped(glyphs)
        check(f"SafeDef/{name}", not info["redacted"] and not info["leaks"], f"text={text!r} bars={info['bars']}")

    # Tier 2 (ss01 Strict) across dialects
    for name, text in [
        ("t2_ghabi", "أنت غبي جدا"),
        ("t2_tafeh", "هذا كلام تافه وتافهة"),
        ("t2_haqir", "تصرف حقير ووقح"),
        ("t2_lev_khras", "خراس وانقبر يا جربان"),
        ("t2_tun_khamja", "حالة خامجة ورخيسة"),
        ("t2_elong_laeen", "اللللللعين"),
        ("t2_anta_kalb", "أنت كلب"),
    ]:
        g_def, _ = shape_text(afaf_hb, text)
        g_s1, _ = shape_text(afaf_hb, text, {"ss01": True})
        check(
            f"Strict/{name}",
            not analyze_shaped(g_def)["redacted"] and analyze_shaped(g_s1)["has_bar"],
            f"def={analyze_shaped(g_def)['bars']} ss01={analyze_shaped(g_s1)['bars']}",
        )

    # Stylistic sets ss02, ss03, ss02+ss03, ss04 & Clean GPOS parity
    g_st, _ = shape_text(afaf_hb, "كلام شرموطة هنا", {"ss02": True})
    check("Mode/ss02_stars", len(analyze_shaped(g_st)["stars"]) == 6 and not analyze_shaped(g_st)["has_bar"])

    g_h1, _ = shape_text(afaf_hb, "شرموطة", {"ss03": True})
    vis_h1, bars_h1 = analyze_shaped(g_h1)["visible"], analyze_shaped(g_h1)["bars"]
    check("Mode/ss03_bar_hint", "uni0634" in vis_h1 and len(bars_h1) == 5 and any(b.startswith("af_bar_start_") for b in bars_h1), f"vis={vis_h1}")

    g_h2, _ = shape_text(afaf_hb, "أحا", {"ss03": True})
    vis_h2 = analyze_shaped(g_h2)["visible"]
    check("Mode/ss03_keeps_hamza", "uni0627" in vis_h2 and "uni0654" in vis_h2 and len(analyze_shaped(g_h2)["bars"]) == 2, f"vis={vis_h2}")

    g_h3, _ = shape_text(afaf_hb, "شرموطة", {"ss02": True, "ss03": True})
    check("Mode/ss02+ss03", "uni0634" in analyze_shaped(g_h3)["visible"] and len(analyze_shaped(g_h3)["stars"]) == 5)

    for label, txt in [("Mode/ss03_lead_tat_zb", "ـزب"), ("Mode/ss03_lead_tat_damma_zb", "ـُزب")]:
        g_lt, _ = shape_text(afaf_hb, txt, {"ss03": True})
        info_lt = analyze_shaped(g_lt)
        non_bar_lt = [g for g in info_lt["visible"] if not g.startswith("af_bar_")]
        check(
            label,
            non_bar_lt == ["uni0632"] and len(info_lt["bars"]) == 1 and not info_lt["leaks"],
            f"non_bar={non_bar_lt} bars={info_lt['bars']} leaks={info_lt['leaks']}",
        )

    g_h4, _ = shape_text(afaf_hb, "ـزب", {"ss03": True})
    vis_h4 = analyze_shaped(g_h4)["visible"]
    check("Mode/ss03_lead_tatweel", "uni0640" not in vis_h4 and "uni0632" in vis_h4 and len(analyze_shaped(g_h4)["bars"]) == 1, f"vis={vis_h4}")

    for idx, sample in enumerate(["شَـرْمُـوطَـةٌ مُعَرِّصٌ أَحَا يَلْعَنُ أَبُوكَ", "بِسْمِ اللَّهِ الرَّحْمَٰنِ الرَّحِيمِ — كِتَابٌ مُحَمَّدٌ"]):
        feats = {"ss04": True} if idx == 0 else {}
        g_af, p_af = shape_text(afaf_hb, sample, feats)
        g_kb, p_kb = shape_text(kitab_hb, sample)
        af_c = [(g, p) for g, p in zip(g_af, p_af) if g != "af_blank"]
        check(f"Parity/{idx}", af_c == list(zip(g_kb, p_kb)))

    # Verify OpenType GSUB & COLR spec compliance (zero empty MultipleSubst + trailing 0xFFFF COLR reset layer)
    for fmt_label, fmt_path in (("ttf", AFAF_TTF), ("woff2", AFAF_WOFF2)):
        afaf_tt = TTFont(str(fmt_path))
        empty_ms = sum(
            1
            for lk in afaf_tt["GSUB"].table.LookupList.Lookup
            for st in lk.SubTable
            for inner in [st.ExtSubTable if lk.LookupType == 7 else st]
            if (st.ExtensionLookupType if lk.LookupType == 7 else lk.LookupType) == 2
            for v in inner.mapping.values()
            if len(v) == 0
        )
        check(f"OpenType/{fmt_label}_no_empty_MultipleSubst", empty_ms == 0, f"empty_MultipleSubst={empty_ms}")

        colr_layers = afaf_tt["COLR"].ColorLayers
        glyf_t = afaf_tt["glyf"]
        hmtx_t = afaf_tt["hmtx"]
        colr_ok = len(colr_layers) == 37
        for g, ls in colr_layers.items():
            if len(ls) != 2 or ls[0].name != g or ls[0].colorID != (1 if g == "af_star" else 0) or ls[1].colorID != 0xFFFF:
                colr_ok = False
                break
            rg_name = ls[1].name
            rg = glyf_t[rg_name]
            bg = glyf_t[g]
            rg.recalcBounds(glyf_t)
            bg.recalcBounds(glyf_t)
            if (
                not rg_name.startswith("af_colr_reset_")
                or rg.numberOfContours != 2
                or hmtx_t[rg_name][0] != hmtx_t[g][0]
                or not (bg.xMin <= rg.xMin < rg.xMax <= bg.xMax and bg.yMin <= rg.yMin < rg.yMax <= bg.yMax)
            ):
                colr_ok = False
                break
        afaf_tt.close()
        check(f"OpenType/{fmt_label}_colr_reset_layer", colr_ok, f"n_colr={len(colr_layers)}")

    return passed, failed, failures


def eval_social_heldout(hbf: hb.Font, test_path: Path, features: dict[str, bool] | None = None) -> dict:
    """Evaluate real HarfBuzz shaping on all 11,004 strictly held-out social media posts."""
    t0 = time.time()
    by_src = defaultdict(lambda: {"vlg_tot": 0, "vlg_hit": 0, "off_tot": 0, "off_hit": 0, "cln_tot": 0, "cln_hit": 0, "leaks": 0})
    total_posts = 0
    total_words = 0

    with test_path.open(encoding="utf-8") as f:
        for line in f:
            rec = json.loads(line)
            src = rec["source"]
            lbl = rec["label"]
            text = rec["text"]
            total_posts += 1
            total_words += len(text.split())
            glyphs, _ = shape_text(hbf, text, features)
            info = analyze_shaped(glyphs)
            d = by_src[src]
            d["leaks"] += len(info["leaks"])
            hit = 1 if info["redacted"] else 0
            if lbl == "vulgar":
                d["vlg_tot"] += 1
                d["vlg_hit"] += hit
            elif lbl == "offensive":
                d["off_tot"] += 1
                d["off_hit"] += hit
            else:
                d["cln_tot"] += 1
                d["cln_hit"] += hit

    dt = time.time() - t0
    summary = {}
    agg = {"vlg_tot": 0, "vlg_hit": 0, "off_tot": 0, "off_hit": 0, "cln_tot": 0, "cln_hit": 0, "leaks": 0}
    for src, d in sorted(by_src.items()):
        for k in agg:
            agg[k] += d[k]
        tp_bad = d["vlg_hit"] + d["off_hit"]
        fp_cln = d["cln_hit"]
        summary[src] = {
            **d,
            "vlg_recall_pct": round(d["vlg_hit"] / d["vlg_tot"] * 100, 2) if d["vlg_tot"] else None,
            "bad_recall_pct": round(tp_bad / max(d["vlg_tot"] + d["off_tot"], 1) * 100, 2),
            "precision_pct": round(tp_bad / max(tp_bad + fp_cln, 1) * 100, 2) if (tp_bad + fp_cln) else 100.0,
            "clean_specificity_pct": round((1 - fp_cln / max(d["cln_tot"], 1)) * 100, 2),
            "clean_fpr_pct": round(fp_cln / max(d["cln_tot"], 1) * 100, 2),
        }

    tp_all = agg["vlg_hit"] + agg["off_hit"]
    fp_all = agg["cln_hit"]
    summary["_overall"] = {
        **agg,
        "total_posts": total_posts,
        "total_words": total_words,
        "vlg_recall_pct": round(agg["vlg_hit"] / max(agg["vlg_tot"], 1) * 100, 2),
        "bad_recall_pct": round(tp_all / max(agg["vlg_tot"] + agg["off_tot"], 1) * 100, 2),
        "precision_pct": round(tp_all / max(tp_all + fp_all, 1) * 100, 2),
        "clean_specificity_pct": round((1 - fp_all / max(agg["cln_tot"], 1)) * 100, 2),
        "clean_fpr_pct": round(fp_all / max(agg["cln_tot"], 1) * 100, 2),
        "elapsed_s": round(dt, 2),
        "ms_per_post": round(dt / max(total_posts, 1) * 1000, 3),
        "words_per_sec": round(total_words / max(dt, 1e-6)),
    }
    return summary


def shape_full(hbf: hb.Font, text: str, features: dict[str, bool] | None = None):
    buf = hb.Buffer()
    buf.add_str(text)
    buf.guess_segment_properties()
    hb.shape(hbf, buf, features or {})
    return [
        (hbf.glyph_to_string(i.codepoint), i.cluster, p.x_advance, p.x_offset, p.y_offset)
        for i, p in zip(buf.glyph_infos, buf.glyph_positions)
    ]


def eval_clean_corpus(
    hbf: hb.Font,
    name: str,
    lines: list[str],
    features: dict[str, bool] | None = None,
    ref_hb: hb.Font | None = None,
    check_parity_feats: dict[str, bool] | None = None,
) -> dict:
    t0 = time.time()
    total_lines = len(lines)
    total_words = 0
    hit_lines = 0
    leaks = 0
    parity_diffs = 0
    sample_hits = []
    sample_parity_diffs = []
    for line in lines:
        s = line.strip()
        if not s:
            continue
        total_words += len(s.split())
        glyphs, _ = shape_text(hbf, s, features)
        info = analyze_shaped(glyphs)
        leaks += len(info["leaks"])
        if info["redacted"]:
            hit_lines += 1
            if len(sample_hits) < 6:
                sample_hits.append(s[:100])
        if ref_hb is not None:
            p_feats = check_parity_feats if check_parity_feats is not None else (features or {})
            if shape_full(hbf, s, p_feats) != shape_full(ref_hb, s):
                parity_diffs += 1
                if len(sample_parity_diffs) < 5:
                    sample_parity_diffs.append(s[:80])
    dt = time.time() - t0
    return {
        "name": name,
        "lines": total_lines,
        "words": total_words,
        "hit_lines": hit_lines,
        "hit_line_pct": round(hit_lines / max(total_lines, 1) * 100, 4),
        "leaks": leaks,
        "parity_diffs": parity_diffs,
        "elapsed_s": round(dt, 2),
        "ms_per_line": round(dt / max(total_lines, 1) * 1000, 3),
        "words_per_sec": round(total_words / max(dt, 1e-6)),
        "sample_hits": sample_hits,
        "sample_parity_diffs": sample_parity_diffs,
    }


def main():
    print("Loading fonts into uharfbuzz...")
    afaf_hb = load_hb_font(AFAF_TTF)
    kitab_hb = load_hb_font(KITAB_SRC)

    build_stats_path = ROOT / "dist/build_stats.json"
    font_ver = json.loads(build_stats_path.read_text(encoding="utf-8")).get("version", "2.200") if build_stats_path.exists() else "2.200"

    # Verify GSUB FeatureList is strictly alphabetically sorted!
    ft_check = TTFont(str(AFAF_TTF))
    feat_tags = [fr.FeatureTag for fr in ft_check["GSUB"].table.FeatureList.FeatureRecord]
    ft_check.close()
    assert feat_tags == sorted(feat_tags), f"GSUB FeatureList is not sorted: {feat_tags}"

    print("\n1. Unit, Obfuscation, Multi-Dialect, Modes & GPOS Parity Suite...")
    passed, failed, failures = run_unit_suite(afaf_hb, kitab_hb)
    print(f"   Unit suite: {passed}/{passed + failed} PASSED")
    for f in failures:
        print("  ", f)

    results = {"version": font_ver, "unit_passed": passed, "unit_failed": failed, "social_heldout": {}, "clean_corpora": {}}
    gate_failures: list[str] = []
    if failed > 0:
        gate_failures.append(f"{failed} unit tests failed")

    # 2. Strictly held-out deduplicated social-media benchmark (require dataset!)
    if not SOCIAL_TEST_PATH.exists():
        gate_failures.append(f"Missing required social test split: {SOCIAL_TEST_PATH}")
    else:
        for mode_lbl, feats in [("default", {}), ("ss01_strict", {"ss01": True})]:
            print(f"\n2. Held-Out Social Media Benchmark — {mode_lbl.upper()} (post-level metrics via HarfBuzz)...")
            res = eval_social_heldout(afaf_hb, SOCIAL_TEST_PATH, feats)
            results["social_heldout"][mode_lbl] = res
            ov = res["_overall"]
            if ov["total_posts"] < 10900:
                gate_failures.append(f"Social {mode_lbl} had unexpectedly few posts: {ov['total_posts']}")
            if ov["leaks"] > 0:
                gate_failures.append(f"Social {mode_lbl} had {ov['leaks']} leaked internal marks")
            print(
                f"   OVERALL ({ov['total_posts']:,} unique posts): Vulgar Recall={ov['vlg_hit']}/{ov['vlg_tot']} ({ov['vlg_recall_pct']}%) | "
                f"Post-Level Precision={ov['precision_pct']}% | Clean Specificity={ov['clean_specificity_pct']}% "
                f"(FPR={ov['clean_fpr_pct']}%) | Leaks={ov['leaks']} | {ov['ms_per_post']} ms/post ({ov['words_per_sec']:,} w/s)"
            )
            for src, d in res.items():
                if src == "_overall":
                    continue
                vr = f"{d['vlg_hit']}/{d['vlg_tot']} ({d['vlg_recall_pct']}%)" if d["vlg_tot"] else "—"
                print(
                    f"     {src:16s} | VLG={vr:16s} | OFF+VLG={d['vlg_hit']+d['off_hit']:4d}/{d['vlg_tot']+d['off_tot']:<4d} ({d['bad_recall_pct']:5.1f}%) | "
                    f"PostPrec={d['precision_pct']:5.1f}% | CleanSpec={d['clean_specificity_pct']:6.2f}% ({d['cln_hit']}/{d['cln_tot']} FP)"
                )

    # 3. Formal Arabic Regression & Full-Corpus GPOS Parity Gates
    print("\n3. Clean Formal Arabic Regression & Bit-for-Bit GPOS Parity Gates...")
    if not QURAN_PATH.exists():
        gate_failures.append(f"Missing required Quran corpus: {QURAN_PATH}")
    else:
        q_lines = [l.strip().split("\t")[-1] for l in QURAN_PATH.read_text(encoding="utf-8").splitlines() if l.strip()]
        if len(q_lines) != 6236:
            gate_failures.append(f"Quran corpus expected 6236 ayat, got {len(q_lines)}")
        rq0 = eval_clean_corpus(afaf_hb, "Quran 6,236 Ayat (Default)", q_lines, {}, ref_hb=kitab_hb)
        rq1 = eval_clean_corpus(afaf_hb, "Quran 6,236 Ayat (ss01 Strict)", q_lines, {"ss01": True}, ref_hb=kitab_hb)
        results["clean_corpora"]["quran_default"] = rq0
        results["clean_corpora"]["quran_strict"] = rq1
        print(f"   Quran Default:     hits={rq0['hit_lines']}/{rq0['lines']} ({rq0['hit_line_pct']:.4f}%) | GPOS parity diffs={rq0['parity_diffs']}/{rq0['lines']} | leaks={rq0['leaks']} | {rq0['ms_per_line']} ms/ayah")
        print(f"   Quran ss01 Strict: hits={rq1['hit_lines']}/{rq1['lines']} ({rq1['hit_line_pct']:.4f}%) | GPOS parity diffs={rq1['parity_diffs']}/{rq1['lines']} | leaks={rq1['leaks']}")
        if rq0["words"] < 75000:
            gate_failures.append(f"Quran corpus unexpectedly few words: {rq0['words']}")
        if rq0["hit_lines"] > 0 or rq1["hit_lines"] > 0:
            gate_failures.append(f"Quran unexpected redactions: def={rq0['hit_lines']} ss01={rq1['hit_lines']}")
        if rq0["parity_diffs"] > 0 or rq1["parity_diffs"] > 0:
            gate_failures.append(f"Quran GPOS parity diffs: def={rq0['parity_diffs']} ss01={rq1['parity_diffs']}")

    if not POETRY_TEST_PATH.exists():
        gate_failures.append(f"Missing required Poetry corpus: {POETRY_TEST_PATH}")
    else:
        poems = json.loads(POETRY_TEST_PATH.read_text(encoding="utf-8"))
        p_lines = [
            s for s in (
                "   ".join(b) if isinstance(b, list) else (f"{b.get('sadr', '')}   {b.get('ajuz', '')}" if isinstance(b, dict) else b)
                for p in poems for b in p.get("abyat", p.get("verses", []))
            )
            if s and s.strip()
        ]
        if len(p_lines) < 6600:
            gate_failures.append(f"Poetry corpus unexpectedly small: {len(p_lines)}")
        rp0 = eval_clean_corpus(afaf_hb, "Classical Poetry (Default)", p_lines, {}, ref_hb=kitab_hb, check_parity_feats={"ss04": True})
        results["clean_corpora"]["poetry_default"] = rp0
        print(f"   Classical Poetry:  hits={rp0['hit_lines']}/{rp0['lines']} ({rp0['hit_line_pct']:.4f}%) | ss04 parity diffs={rp0['parity_diffs']} | leaks={rp0['leaks']}")
        if rp0["words"] < 60000 or rp0["hit_lines"] > 1 or rp0["parity_diffs"] > 0 or rp0["leaks"] > 0:
            gate_failures.append(f"Poetry gate failure: words={rp0['words']} hits={rp0['hit_lines']} diffs={rp0['parity_diffs']} leaks={rp0['leaks']}")

    if not MSA_TEST_PATH.exists():
        gate_failures.append(f"Missing required MSA corpus: {MSA_TEST_PATH}")
    else:
        msa_lines = [l.strip() for l in MSA_TEST_PATH.read_text(encoding="utf-8").splitlines() if l.strip()]
        if len(msa_lines) < 7800:
            gate_failures.append(f"MSA corpus unexpectedly small: {len(msa_lines)}")
        rm0 = eval_clean_corpus(afaf_hb, "MSA Held-Out Test (Default)", msa_lines, {}, ref_hb=kitab_hb, check_parity_feats={"ss04": True})
        results["clean_corpora"]["msa_default"] = rm0
        print(f"   MSA Held-Out Test: hits={rm0['hit_lines']}/{rm0['lines']} ({rm0['hit_line_pct']:.4f}%) | ss04 parity diffs={rm0['parity_diffs']}/{rm0['lines']} | leaks={rm0['leaks']}")
        if rm0["words"] < 250000 or rm0["hit_lines"] > 3 or rm0["parity_diffs"] > 0 or rm0["leaks"] > 0:
            gate_failures.append(f"MSA gate failure: words={rm0['words']} hits={rm0['hit_lines']} diffs={rm0['parity_diffs']} leaks={rm0['leaks']}")

    out_path = ROOT / "dist/benchmark_results.json"
    out_path.write_text(json.dumps(results, indent=2, ensure_ascii=False), encoding="utf-8")
    print(f"\nSaved full benchmark -> {out_path}")
    if gate_failures:
        print("GATE FAILURES:", gate_failures)
        sys.exit(1)


if __name__ == "__main__":
    main()
