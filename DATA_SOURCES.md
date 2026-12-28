# Data Sources & Evaluation Methodology

Afaf Kitab's lexicon (`scripts/afaf_lexicon.py`) and evaluation benchmarks (`scripts/eval_afaf_font.py`) are built and validated using strict train/test separation across peer-reviewed Arabic NLP datasets and clean reference corpora.

## 1. Labeled Arabic Offensive & Vulgarity Benchmarks

All labeled datasets preserve their original pre-deduplication split assignments so no text historically present in training ever enters test (`scripts/prepare_datasets.py`), and both splits are deduplicated across sources (`train_keys ∩ test_keys == ∅`, unique normalized texts on both sides): **TRAIN** (`47,681` unique posts) and **HELD-OUT TEST** (`10,938` unique historically training-free posts):

| Dataset | Venue / Authors | Dialect / Platform | Train | Held-Out Test | Labels Used |
|---|---|---|---:|---:|---|
| **OSACT5** | LREC 2022 — Mubarak et al. (QCRI) | Pan-Arab Twitter | `8,887` (official train) | `1,270` (official dev) | `VLG` (vulgar), `OFF`, `NOT_OFF` |
| **Mubarak Tweets** | ACL ALW 2017 — Mubarak, Darwish & Magdy (QCRI) | Pan-Arab Twitter | `876` (80%, deduped) | `219` (20%, deduped) | `-2` (obscene), `-1` (offensive), `0` (clean) |
| **Mubarak Al Jazeera** | ACL ALW 2017 — Mubarak, Darwish & Magdy (QCRI) | MSA / Pan-Arab News Comments | `25,336` (80%, deduped) | `6,332` (20%, deduped) | `-2` (obscene), `-1` (offensive), `0` (clean) |
| **MPOLD** | LREC 2020 — Chowdhury et al. | Multi-platform (FB, Twitter, YouTube) | `3,200` (80%, deduped) | `799` (20%, deduped) | `V` (vulgar), `Offensive`/`HS`, `Non-Offensive` |
| **L-HSAB** | ACL ALW 2019 — Mulki et al. | Levantine (Syrian / Lebanese) Twitter | `4,604` (80%, deduped) | `1,137` (20%, deduped) | `abusive`, `hate`, `normal` |
| **T-HSAB** | LREC 2020 — Haddad et al. | Tunisian Facebook & YouTube | `4,778` (80%, deduped) | `1,181` (20%, deduped) | `abusive`, `hate`, `normal` |

> [!NOTE]
> Because these academic datasets provide **post-level** labels (not word/span annotations), precision reported by `scripts/eval_afaf_font.py` is **post-level precision** (fraction of flagged posts carrying an offensive/vulgar post label), not span-level redaction precision.

## 2. Public Arabic Profanity Wordlists Audited

- **LDNOOBW (`ar`):** `LDNOOBW/List-of-Dirty-Naughty-Obscene-and-Otherwise-Bad-Words`
- **Saadeghi (`arabic.csv`):** `saadeghi/curse`
- **UXBERT (`arabic-profanity-bad-words-dictionary.txt`):** `uxbertlabs/arabic_bad_dirty_word_filter_list`

Every candidate from both public wordlists and `TRAIN` statistical mining was manually vetted to **exclude** political entities, nationalities, religious/legal terms, and MSA homographs.

## 3. Clean Arabic Regression & Bit-for-Bit GPOS Parity Gates

To guard against the Arabic "Scunthorpe problem" and ensure zero shaping regressions, `scripts/eval_afaf_font.py` gates every compiled font on **400,100 words** shaped directly through `uharfbuzz`:

- **All 6,236 Quran Ayat** (`77,800` words, standard keyboard Imla'i spelling): **`0 / 6,236` masks** AND **`0 / 6,236` GPOS positioning diffs** vs base `Kitab-Regular` in both Default and `ss01` Strict modes. *(Because Quran vocabulary is consulted during candidate allowlisting in `scripts/mine_train_lexicon.py`, this is a strict **regression gate**, not an independent unseen generalization test.)*
- **170 Held-Out Classical Arabic Poems** (`6,659` abyat / `64,039` words, from `poetry-kitab` / Shawared): `1 / 6,659` (`كَسُمِّ`) and **`0 / 6,659` `ss04` parity diffs**.
- **Modern Standard Arabic Held-Out Test** (`258,261` words / `7,890` segments, from `tashkeel-kitab`; full `4.31M`-word MSA training split used solely for homograph discovery): **`0 / 7,890` `ss04` parity diffs**.

## Reproducing Splits Locally

Raw third-party datasets are gitignored under `data/raw/`. After placing them in `data/raw/`, regenerate the exact deterministic `seed=42` splits and evaluate:

```sh
.venv/bin/python scripts/prepare_datasets.py
.venv/bin/python scripts/build_afaf_font.py
.venv/bin/python scripts/eval_afaf_font.py
```
