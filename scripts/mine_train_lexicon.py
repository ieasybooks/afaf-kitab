#!/usr/bin/env python3
"""Data-driven lexicon & bigram mining strictly on TRAIN splits (zero test leakage!).

Mines:
  1. Public Arabic profanity lists (LDNOOBW, Saadeghi, UXBERT) audited against Quran + 4.3M MSA train
  2. High-precision unigrams & bigrams from TRAIN (47,815 posts across OSACT5, Mubarak, MPOLD, L-HSAB, T-HSAB)
     enriched in `vulgar` and `offensive` posts and clean in Quran + MSA train + social clean posts
  3. Missed `vulgar` training posts (by our current lexicon) so we see real dialectal gaps
"""
from __future__ import annotations

import json
import re
import sys
from collections import Counter, defaultdict
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "scripts"))

from afaf_dfa import build_afaf_dfa, run_dfa
from afaf_lexicon import MULTI_WORD_RULES, normalize_word

RAW = ROOT / "data/raw"
TRAIN_PATH = ROOT / "data/splits/train.jsonl"
QURAN_PATH = ROOT.parent / "tashkeel-kitab/data/quran_imlaei_6236.tsv"
MSA_TRAIN_PATH = ROOT.parent / "tashkeel-kitab/data/msa5m_train.txt"

AR_WORD_RE = re.compile(r"[\u0621-\u064A\u0671\u06CC\u06A9\u064B-\u0657\u0670\u0640]+")


def tokenize(text: str) -> list[str]:
    out = []
    for m in AR_WORD_RE.finditer(text):
        nw = normalize_word(m.group(0))
        if len(nw) >= 2:
            out.append(nw)
    return out


def main():
    # 1. Load Quran & MSA train frequency tables (for strict false-positive filtering!)
    print("Loading Quran + MSA train word frequencies...")
    quran_words: Counter = Counter()
    for line in QURAN_PATH.read_text(encoding="utf-8").splitlines():
        for w in tokenize(line.split("\t")[-1]):
            quran_words[w] += 1

    msa_words: Counter = Counter()
    with MSA_TRAIN_PATH.open(encoding="utf-8") as f:
        for line in f:
            for w in tokenize(line):
                msa_words[w] += 1
    print(f"  Quran unique={len(quran_words):,}, MSA train unique={len(msa_words):,}")

    # 2. Audit public wordlists
    print("\n=== PUBLIC WORDLIST AUDIT (LDNOOBW + Saadeghi + UXBERT) ===")
    pub_words: dict[str, set[str]] = defaultdict(set)
    for src, rel in [
        ("ldnoobw", "ldnoobw_ar.txt"),
        ("saadeghi", "saadeghi_ar.csv"),
        ("uxbert", "uxbert/arabic-profanity-bad-words-dictionary.txt"),
    ]:
        for line in (RAW / rel).read_text(encoding="utf-8", errors="ignore").splitlines():
            w = line.strip().strip(",").strip()
            if not w:
                continue
            nw = normalize_word(w)
            if nw:
                pub_words[nw].add(f"{src}:{w}")

    dfa = build_afaf_dfa()
    for nw, srcs in sorted(pub_words.items()):
        lbls = run_dfa(dfa, nw)
        q_cnt = quran_words[nw]
        m_cnt = msa_words[nw]
        covered = ("T1" in lbls) or ("T2" in lbls)
        if not covered:
            print(f"  MISSING pub: {nw:14s} q={q_cnt:<3d} msa={m_cnt:<5d} | {sorted(srcs)}")

    # 3. Mine TRAIN splits (47,815 posts)
    print("\nScanning 47,815 TRAIN posts...")
    vlg_w: Counter = Counter()
    off_w: Counter = Counter()
    cln_w: Counter = Counter()
    by_src_off: dict[str, Counter] = defaultdict(Counter)
    by_src_cln: dict[str, Counter] = defaultdict(Counter)

    vlg_bg: Counter = Counter()
    off_bg: Counter = Counter()
    cln_bg: Counter = Counter()

    missed_vlg_by_src: dict[str, list[str]] = defaultdict(list)
    vlg_total_by_src: Counter = Counter()
    vlg_hit_by_src: Counter = Counter()

    with TRAIN_PATH.open(encoding="utf-8") as f:
        for line in f:
            rec = json.loads(line)
            src = rec["source"]
            lbl = rec["label"]
            text = rec["text"]
            ws = tokenize(text)
            uniq_ws = set(ws)
            uniq_bgs = set(zip(ws, ws[1:]))

            if lbl == "vulgar":
                vlg_total_by_src[src] += 1
                for w in uniq_ws:
                    vlg_w[w] += 1
                    by_src_off[src][w] += 1
                for bg in uniq_bgs:
                    vlg_bg[bg] += 1
                # Check if current DFA catches it (single or multi-word)
                role_sets = [set(run_dfa(dfa, w)) for w in ws]
                hit = any("T1" in rs for rs in role_sets)
                if not hit:
                    for i in range(len(ws) - 1):
                        r1, r2 = role_sets[i], role_sets[i + 1]
                        for p1, p2, o1, o2 in MULTI_WORD_RULES:
                            if p1 in r1 and p2 in r2 and (o1 == "T1" or o2 == "T1"):
                                hit = True
                                break
                        if hit:
                            break
                if hit:
                    vlg_hit_by_src[src] += 1
                else:
                    missed_vlg_by_src[src].append(text[:140])
            elif lbl == "offensive":
                for w in uniq_ws:
                    off_w[w] += 1
                    by_src_off[src][w] += 1
                for bg in uniq_bgs:
                    off_bg[bg] += 1
            else:
                for w in uniq_ws:
                    cln_w[w] += 1
                    by_src_cln[src][w] += 1
                for bg in uniq_bgs:
                    cln_bg[bg] += 1

    print("\n=== CURRENT v1.0 BASELINE ON TRAIN VULGAR POSTS ===")
    for src in sorted(vlg_total_by_src.keys()):
        tot = vlg_total_by_src[src]
        hit = vlg_hit_by_src[src]
        print(f"  {src:16s}: {hit:3d}/{tot:3d} ({hit/max(tot,1)*100:5.1f}%)")

    # 4. Top uncovered words in VULGAR training posts (high precision, 0 Quran, rare MSA)
    print("\n=== TOP UNCOVERED CANDIDATES IN TRAIN VULGAR POSTS ===")
    cands_v = []
    for w, vc in vlg_w.items():
        if vc < 2 or quran_words[w] > 0 or msa_words[w] > 15:
            continue
        lbls = run_dfa(dfa, w)
        if "T1" in lbls:
            continue
        oc = off_w[w]
        cc = cln_w[w]
        prec = (vc + oc) / max(vc + oc + cc, 1)
        if prec >= 0.72:
            cands_v.append((vc, prec, oc, cc, msa_words[w], w, "T2" in lbls))
    cands_v.sort(key=lambda x: (-x[0], -x[1]))
    for vc, prec, oc, cc, mc, w, in_t2 in cands_v[:70]:
        tag = "[in T2]" if in_t2 else "[NEW]"
        print(f"  {w:16s} vlg={vc:<3d} off={oc:<4d} cln={cc:<3d} prec={prec:.2f} msa={mc:<3d} {tag}")

    # 5. Top uncovered dialectal offensive words per dataset (OSACT5, L-HSAB Levantine, T-HSAB Tunisian, Mubarak, MPOLD)
    for src in ["osact5", "lhsab", "thsab", "mubarak_tweets", "mpold"]:
        print(f"\n=== TOP UNCOVERED HIGH-PRECISION WORDS IN {src.upper()} TRAIN ===")
        cands = []
        for w, oc in by_src_off[src].items():
            if oc < 4 or quran_words[w] > 0 or msa_words[w] > 20:
                continue
            lbls = run_dfa(dfa, w)
            if "T1" in lbls or "T2" in lbls:
                continue
            cc_src = by_src_cln[src][w]
            cc_all = cln_w[w]
            oc_all = vlg_w[w] + off_w[w]
            p_src = oc / max(oc + cc_src, 1)
            p_all = oc_all / max(oc_all + cc_all, 1)
            if p_src >= 0.78 and p_all >= 0.72:
                cands.append((oc, p_src, p_all, cc_all, msa_words[w], w))
        cands.sort(key=lambda x: (-x[0], -x[1]))
        for oc, ps, pa, ca, mc, w in cands[:30]:
            print(f"  {w:16s} src_off={oc:<4d} p_src={ps:.2f} p_all={pa:.2f} cln_all={ca:<3d} msa={mc:<3d}")

    # 6. Top uncovered HIGH-PRECISION BIGRAMS in TRAIN vulgar + offensive!
    print("\n=== TOP UNCOVERED BIGRAMS IN TRAIN (VLG + OFF) ===")
    bg_cands = []
    for bg, vc in vlg_bg.items():
        tot_bad = vc + off_bg[bg]
        cc = cln_bg[bg]
        if vc < 2 and tot_bad < 10:
            continue
        prec = tot_bad / max(tot_bad + cc, 1)
        if prec >= 0.85:
            bg_cands.append((vc, tot_bad, prec, cc, bg))
    bg_cands.sort(key=lambda x: (-x[0], -x[1]))
    for vc, tb, prec, cc, (w1, w2) in bg_cands[:45]:
        print(f"  {w1:12s} {w2:12s} vlg={vc:<3d} bad={tb:<4d} cln={cc:<3d} prec={prec:.2f}")

    # 7. Sample missed vulgar posts from OSACT5 & Mubarak Tweets (train ONLY!)
    for src in ["osact5", "mubarak_tweets", "mpold"]:
        print(f"\n=== SAMPLE MISSED TRAIN VULGAR POSTS ({src}) ===")
        for ex in missed_vlg_by_src[src][:15]:
            print("  -", ex)


if __name__ == "__main__":
    main()
