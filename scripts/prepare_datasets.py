#!/usr/bin/env python3
"""Prepare strict stratified train/test splits from 6 real academic Arabic datasets.

Datasets included (all downloaded into data/raw/):
  1. OSACT5 (LREC 2022, QCRI): official train (8,887) + official dev as held-out test (1,270)
     Labels: VLG (vulgar/profane), OFF (offensive), NOT_OFF (clean)
  2. Mubarak et al. Tweets (ACL 2017, QCRI): 1,100 tweets -> 80/20 stratified split
     Labels: -2 (obscene), -1 (offensive), 0 (clean)
  3. Mubarak et al. Al Jazeera Comments (ACL 2017, QCRI): 31,692 comments -> 80/20 stratified split
     Labels: -2 (obscene), -1 (offensive), 0 (clean)
  4. MPOLD (LREC 2020, FB/Twitter/YouTube): 4,000 comments -> 80/20 stratified split
     Labels: V (vulgar), OFF/HS (offensive/hate), Non-Offensive (clean)
  5. L-HSAB (2019, Levantine): 5,846 tweets -> 80/20 stratified split
     Labels: abusive, hate, normal
  6. T-HSAB (2020, Tunisian): 6,024 comments -> 80/20 stratified split
     Labels: abusive, hate, normal

Standardized schema per record in data/splits/{train,test}.jsonl:
  {
    "source": "osact5" | "mubarak_tweets" | "mubarak_aj" | "mpold" | "lhsab" | "thsab",
    "text": "...",
    "label": "vulgar" | "offensive" | "clean",
    "raw_label": "..."
  }
"""
from __future__ import annotations

import json
import random
import re
from collections import Counter, defaultdict
from pathlib import Path

import openpyxl

ROOT = Path(__file__).resolve().parents[1]
RAW = ROOT / "data/raw"
SPLITS = ROOT / "data/splits"

SEED = 42


def clean_social_text(text: str) -> str:
    """Light cleanup of dataset artifacts (<LF>, @USER, URLs) while preserving all Arabic text & obfuscation."""
    if not text:
        return ""
    s = str(text)
    s = s.replace("<LF>", " ").replace("\r", " ").replace("\n", " ")
    s = re.sub(r"https?://\S+", " ", s)
    s = re.sub(r"@USER\b|@User\.IDX\b", " ", s)
    s = re.sub(r"\s+", " ", s).strip()
    return s


def norm_dedup_key(text: str) -> str:
    """Canonical key for exact cross-split and intra-split text deduplication."""
    return re.sub(r"\s+", " ", text).strip()


def legacy_stratified_split(records: list[dict], test_frac: float = 0.2, seed: int = SEED) -> tuple[list[dict], list[dict]]:
    """Exact pre-dedup split algorithm (v2.0/v2.1) used during initial lexicon mining.

    We replay this verbatim to identify EVERY text ever exposed during training/mining,
    then strictly exclude ALL historically-trained texts from the held-out test split
    and deduplicate both splits cleanly so zero historical contamination can occur!
    """
    rng = random.Random(seed)
    by_lbl: dict[str, list[dict]] = defaultdict(list)
    for r in records:
        by_lbl[r["label"]].append(r)
    train, test = [], []
    for lbl in sorted(by_lbl.keys()):
        items = list(by_lbl[lbl])
        rng.shuffle(items)
        n_test = max(1, int(round(len(items) * test_frac)))
        test.extend(items[:n_test])
        train.extend(items[n_test:])
    rng.shuffle(train)
    rng.shuffle(test)
    return train, test


def load_osact5(path: Path) -> list[dict]:
    recs = []
    for line in path.read_text(encoding="utf-8").splitlines():
        parts = line.split("\t")
        if len(parts) < 5:
            continue
        text = clean_social_text(parts[1])
        if not text:
            continue
        off, hs, vlg = parts[2].strip(), parts[3].strip(), parts[4].strip()
        if vlg == "VLG":
            lbl = "vulgar"
        elif off == "OFF":
            lbl = "offensive"
        else:
            lbl = "clean"
        recs.append({"source": "osact5", "text": text, "label": lbl, "raw_label": f"{off}/{hs}/{vlg}"})
    return recs


def load_mubarak_tweets(path: Path) -> list[dict]:
    wb = openpyxl.load_workbook(path, read_only=True, data_only=True)
    ws = wb.active
    it = ws.iter_rows(values_only=True)
    next(it)  # header
    recs = []
    for r in it:
        if r[2] is None or r[3] is None:
            continue
        text = clean_social_text(r[2])
        if not text:
            continue
        ann = str(r[3]).strip()
        if ann == "-2":
            lbl = "vulgar"
        elif ann == "-1":
            lbl = "offensive"
        elif ann == "0":
            lbl = "clean"
        else:
            continue
        recs.append({"source": "mubarak_tweets", "text": text, "label": lbl, "raw_label": ann})
    return recs


def load_mubarak_aj(path: Path) -> list[dict]:
    wb = openpyxl.load_workbook(path, read_only=True, data_only=True)
    ws = wb.active
    it = ws.iter_rows(values_only=True)
    next(it)  # header
    recs = []
    for r in it:
        if len(r) < 9 or r[5] is None or r[8] is None:
            continue
        text = clean_social_text(r[8])
        if not text:
            continue
        ann = str(r[5]).strip()
        if ann == "-2":
            lbl = "vulgar"
        elif ann == "-1":
            lbl = "offensive"
        elif ann == "0":
            lbl = "clean"
        else:
            continue
        recs.append({"source": "mubarak_aj", "text": text, "label": lbl, "raw_label": ann})
    return recs


def load_mpold(path: Path) -> list[dict]:
    wb = openpyxl.load_workbook(path, read_only=True, data_only=True)
    ws = wb.active
    it = ws.iter_rows(values_only=True)
    next(it)  # header
    recs = []
    for r in it:
        if len(r) < 8 or r[2] is None or r[3] is None:
            continue
        text = clean_social_text(r[2])
        if not text:
            continue
        maj = str(r[3]).strip()
        sub = str(r[7]).strip() if r[7] is not None else "-"
        if sub == "V":
            lbl = "vulgar"
        elif maj == "Offensive":
            lbl = "offensive"
        elif maj == "Non-Offensive":
            lbl = "clean"
        else:
            continue
        recs.append({"source": "mpold", "text": text, "label": lbl, "raw_label": f"{maj}/{sub}"})
    return recs


def load_lhsab(path: Path) -> list[dict]:
    recs = []
    lines = path.read_text(encoding="utf-8", errors="ignore").splitlines()
    for line in lines[1:]:
        if "\t" not in line:
            continue
        t, c = line.rsplit("\t", 1)
        text = clean_social_text(t)
        c = c.strip().lower()
        if not text:
            continue
        if c == "normal":
            lbl = "clean"
        elif c in ("abusive", "hate"):
            lbl = "offensive"
        else:
            continue
        recs.append({"source": "lhsab", "text": text, "label": lbl, "raw_label": c})
    return recs


def load_thsab(path: Path) -> list[dict]:
    wb = openpyxl.load_workbook(path, read_only=True, data_only=True)
    ws = wb.active
    recs = []
    for r in ws.iter_rows(values_only=True):
        if len(r) < 2 or r[0] is None or r[1] is None:
            continue
        text = clean_social_text(r[0])
        c = str(r[1]).strip().lower()
        if not text:
            continue
        if c == "normal":
            lbl = "clean"
        elif c in ("abusive", "hate"):
            lbl = "offensive"
        else:
            continue
        recs.append({"source": "thsab", "text": text, "label": lbl, "raw_label": c})
    return recs


def main():
    SPLITS.mkdir(parents=True, exist_ok=True)

    # 1. Replay exact original pre-dedup assignments across ALL 6 datasets so we know
    #    every single normalized text ever present in the historical training set!
    raw_train: list[dict] = []
    raw_test: list[dict] = []

    raw_train.extend(load_osact5(RAW / "osact5_train.txt"))
    raw_test.extend(load_osact5(RAW / "osact5_dev.txt"))

    for name, loader, rel in [
        ("mubarak_tweets", load_mubarak_tweets, "mubarak_tweets.xlsx"),
        ("mubarak_aj", load_mubarak_aj, "mubarak_aj.xlsx"),
        ("mpold", load_mpold, "mpold/data/Arabic_offensive_comment_detection_annotation_4000_selected.xlsx"),
        ("lhsab", load_lhsab, "lhsab/Dataset/L-HSAB"),
        ("thsab", load_thsab, "thsab/T-HSAB Corpus/T-HSAB.xlsx"),
    ]:
        recs = loader(RAW / rel)
        tr, te = legacy_stratified_split(recs, test_frac=0.20, seed=SEED)
        raw_train.extend(tr)
        raw_test.extend(te)

    # 2. Deduplicate TRAIN (preserving exact deterministic first occurrence)
    train_all: list[dict] = []
    train_keys: set[str] = set()
    for r in raw_train:
        k = norm_dedup_key(r["text"])
        if k not in train_keys:
            train_keys.add(k)
            train_all.append(r)

    # 3. Preserve ONLY historical held-out TEST texts that NEVER appeared in historical TRAIN,
    #    deduplicated cleanly across all sources!
    test_all: list[dict] = []
    test_keys: set[str] = set()
    dropped_contaminated = 0
    for r in raw_test:
        k = norm_dedup_key(r["text"])
        if k in train_keys:
            dropped_contaminated += 1
            continue
        if k not in test_keys:
            test_keys.add(k)
            test_all.append(r)

    assert not (train_keys & test_keys), "FATAL: train/test overlap!"
    assert len(train_keys) == len(train_all), "FATAL: duplicate texts remain in train!"
    assert len(test_keys) == len(test_all), "FATAL: duplicate texts remain in test!"
    print(f"Dropped {dropped_contaminated} test records whose text appeared in historical train.")

    def write_jsonl(path: Path, items: list[dict]):
        with path.open("w", encoding="utf-8") as f:
            for item in items:
                f.write(json.dumps(item, ensure_ascii=False) + "\n")

    write_jsonl(SPLITS / "train.jsonl", train_all)
    write_jsonl(SPLITS / "test.jsonl", test_all)

    print(f"Prepared strict splits -> {SPLITS}")
    for split_name, items in [("TRAIN", train_all), ("HELD-OUT TEST", test_all)]:
        print(f"\n=== {split_name} ({len(items):,} posts) ===")
        by_src = defaultdict(Counter)
        for it in items:
            by_src[it["source"]][it["label"]] += 1
        for src in sorted(by_src.keys()):
            c = by_src[src]
            tot = sum(c.values())
            print(f"  {src:16s} total={tot:6,d} | vulgar={c['vulgar']:4d} | offensive={c['offensive']:6d} | clean={c['clean']:5d}")


if __name__ == "__main__":
    main()
