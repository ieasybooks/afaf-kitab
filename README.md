# Afaf Kitab (عَفَاف كِتَاب) — v2.2

**English** | [العربية](README.ar.md) | [Data Sources & Methodology](DATA_SOURCES.md) | [OFL 1.1](OFL-1.1.txt)

**Live Arabic profanity hiding inside an OpenType font file — zero JavaScript, zero server, zero text mutation — plus a universal in-browser Rust/WebAssembly patcher that adds Afaf to TrueType/WOFF/WOFF2 Arabic fonts (`172 / 172` verified in HarfBuzz & Chrome OTS).**

- **Ready-to-use desktop font:** `dist/AfafKitab.ttf` (`422 KB`)
- **Ready-to-use web font:** `dist/AfafKitab.woff2` (`139.5 KB` — `+40.5 KB` over base `Kitab-Regular`)
- **Universal Rust/WASM font patcher:** `engine/` → `afaf_engine.wasm` (`~750 KB` gzipped — runs in a FIFO-queued Web Worker, decodes `.ttf`/`.woff`/`.woff2` up to `32 MB` input / `64 MB` decoded, patches static & variable Arabic fonts locally in-browser, and exports `.ttf` or pure-Rust `.woff2`)
- **Portable symbolic bundle:** `dist/afaf_bundle.json` (`62.5 KB` — deterministic, font-agnostic IR embedded into the patcher)

Type or render Arabic text anywhere you can load a font (`<textarea>`, web pages, comment feeds, OBS overlays, or desktop editors). Inside `OpenType GSUB + GDEF + COLR/CPAL`, **Afaf Kitab** normalizes Arabic orthography, ignores harakat/tatweel/`ZWJ`/`ZWNJ` evasion, runs a **1,389-state Hopcroft-minimized morphological DFA** covering **8,640 inflected profanity forms (`6,500` Tier 1 + `2,140` Tier 2)** plus `227` neutral context-role words (`8,867` DFA terms total) with unbounded letter elongation (`c+`), applies **404 role-preserving cross-word overlap rules** (from 17 rule specs) for overlapping multi-word curses and safe-phrase rescues, and masks flagged words with width-bucketed seamless rounded redaction bars or crisp 6-point stars. Copying text leaves the original unmutated Arabic on the clipboard.

> [!NOTE]
> Afaf Kitab is a **visual veil**, not a server-side moderation or security filter — copy-paste, DOM inspection, search, and screen readers still see the underlying Unicode text.

## Verified HarfBuzz Benchmarks (Historically Unseen, Zero-Overlap Held-Out Splits)

Lexicon expansion was mined strictly on historical training splits across 6 peer-reviewed Arabic datasets plus 3 public Arabic profanity lists (see [DATA_SOURCES.md](DATA_SOURCES.md)). Both `train.jsonl` (`47,681` unique posts) and `test.jsonl` (`10,938` unique historically training-free posts) are deduplicated across sources with zero overlap (`train_keys ∩ test_keys == ∅`). All metrics below were measured end-to-end by shaping unseen held-out test posts directly through real HarfBuzz (`uharfbuzz`) using `dist/AfafKitab.ttf`:

### 1. Held-Out Social Media Datasets (`10,938` Unique Historically Unseen Posts)

| Dataset (Held-Out Split) | Vulgar Recall *(Default / `ss01`)* | Offensive+Vulgar Recall *(Default / `ss01`)* | Post-Level Precision *(Default / `ss01`)* | Clean Specificity *(Default / `ss01`)* |
|---|---:|---:|---:|---:|
| **OSACT5 Official Dev** *(LREC 2022 · `1,270` tweets)* | **81.25%** / **81.25%** | `9.16%` / `24.26%` | **97.37%** / `93.33%` | **99.88%** / `99.19%` |
| **Mubarak Tweets** *(ACL 2017 · `219` tweets)* | **73.17%** / **80.49%** | `27.91%` / `39.53%` | **100.00%** / `98.08%` | **100.00%** / `98.89%` |
| **MPOLD** *(LREC 2020 · `799` FB/TW/YT comments)* | **71.43%** / **71.43%** | `11.85%` / `34.81%` | **94.12%** / `83.93%` | **99.85%** / `98.64%` |
| **Mubarak Al Jazeera** *(ACL 2017 · `6,332` comments)* | `54.72%` / `60.38%` | `2.77%` / `7.77%` | **98.63%** / `98.78%` | **99.82%** / `99.56%` |
| **L-HSAB Levantine** *(ACL 2019 · `1,137` tweets)* | — | `24.42%` / **45.58%** | **99.06%** / `94.23%` | **99.86%** / `98.30%` |
| **T-HSAB Tunisian** *(LREC 2020 · `1,181` comments)* | — | `30.34%` / **38.16%** | **94.29%** / `81.37%` | **98.93%** / `94.91%` |
| **Overall (`10,938` unique posts)** | **62.35%** / **67.65%** | `6.98%` / `14.28%` | **97.31%** / **93.04%** | **99.69%** / **98.29%** |

*(Note: Precision is measured at the **post level**—fraction of flagged posts carrying an offensive/vulgar dataset label—since these benchmarks lack span-level annotations. Offensive labels also include implicit political attacks & sarcasm with zero bad words, so Afaf optimizes for high post-level precision (`97.31%`) and `0.31%` FPR, achieving `62.35%` default / `67.65%` strict overall vulgar recall across all 170 vulgar posts and `71.4%–81.3%` on OSACT5, Mubarak Tweets, and MPOLD.)*

### 2. Formal Arabic Regression & Bit-for-Bit GPOS Parity Gates (`400,100` Words)

| Benchmark | Size | Result | GPOS Parity Diffs vs Base Kitab | Leaks |
|---|---:|---:|---:|---:|
| **All 6,236 Quran Ayat** *(regression gate)* | `77,800` words | **`0 / 6,236` (`0.0000%`)** *(Default & `ss01`)* | **`0 / 6,236`** *(Default & `ss01`)* | `0` |
| **MSA Held-Out Test** (`7,890` segs) | `258,261` words | **`3 / 7,890`** *(3 dramatic dialogue insults)* | **`0 / 7,890`** *(`ss04`)* | `0` |
| **Classical Poetry** (`170` poems) | `64,039` words | **`1 / 6,659` (`0.0150%`)** *(`كَسُمِّ`)* | **`0 / 6,659`** *(`ss04`)* | `0` |
| **Obfuscation, Overlap, Dialect & Mode Suite** | `141` tests | **`141 / 141` (`100.0%`)** | Bit-for-bit verified | `0` |

- **Font stats:** `139.5 KB` WOFF2 · `421.8 KB` TTF · `3,006` glyphs · `348` GSUB lookups · `1,389` Hopcroft DFA states (`4,493` sparse transitions packed into `139` `SingleSubst` bins) · `404` role-preserving cross-word overlap rules · `0.72 ms/post` (`22,031 w/s`).

### 3. Universal Patcher 172-Font Compatibility Matrix (`engine/` → `afaf_engine.wasm`)

Tested end-to-end across **172 real Arabic fonts** (`64` Variable Fonts + `108` Static Fonts spanning `60+` families, plus multi-script `FreeSerif.ttf` with `13,477` glyphs) in `scripts/test_100_fonts.py`:

| Verification Stage | Passed | Notes |
|---|---:|---|
| **Rust OpenType Patching (`afaf-patch`)** | **`172 / 172` (`100%`)** | Static & Variable (`gvar`/`HVAR`/`vmtx`/`VVAR`/`FeatureVariations`), raw `GPOS`, weight-preserving `name` |
| **Strict HarfBuzz Shaping (`uharfbuzz`)** | **`172 / 172` (`100%`)** | Complete single-word redaction (`0` leftover glyphs/ligated marks), `ss01`–`ss04` (1-letter `ss03` ligature splitting), `64/64` VFs, GID-range `0`-leak check |
| **Pure-Rust WOFF2 Decode & Shaping Parity** | **`172 / 172` (`100%`)** | Decoded & shaped identically to patched TTF |
| **Real Google Chrome OTS (`FontFace.load()`)** | **`172 / 172` (`100%`)** | Every patched WOFF2 accepted by Chromium's strict OpenType Sanitizer |
| **VF `FeatureVariations` + `ReqFeatureIndex` & Direct WASM ABI** | **PASS** | `rvrn` at `wght=900` + required `rlig` + Node.js WASM TTF/WOFF1/WOFF2 round-trips |

> [!IMPORTANT]
> **Known OpenType & Renderer Limitations**
> - **Approximated bar widths:** Bars snap to 9 width buckets per font, so toggling `:hover` (`ss04`) can cause minor horizontal reflow (up to ~17% width delta on some words).
> - **Required features (`liga` / `clig`) & `letter-spacing`:** Redaction and final mark cleanup live in `liga` + `clig` (enabled by default in browsers, HarfBuzz, and CoreText); explicitly disabling both (`font-variant-ligatures: none`) or setting any non-zero `letter-spacing` disables masking across engines.
> - **Safari / WebKit RTL `<textarea>` & `pre-wrap`:** WebKit (`InlineLine.cpp:406-431`) splits RTL text into independent shaping runs at every preserved space under `white-space: pre`, `pre-wrap`, or `break-spaces`, which breaks cross-word context rules (like `يا كلب` or `كل تبن`). On `<textarea>` elements, add `white-space: pre-line;` (preserves newlines and clean RTL alignment; or `direction: ltr; unicode-bidi: plaintext; text-align: right;` if double-space preservation in WebKit is required). Soft line-wrapping that splits a two-word phrase across separate lines also breaks cross-word context in all engines.
> - **Font loading (`font-display: block`):** Prefer `font-display: block` over `swap` to avoid briefly flashing unmasked fallback text before the webfont loads.
> - **Existing color fonts & stylistic sets:** Fonts with pre-existing `COLR`/`CPAL` tables retain their original color tables (Afaf bars render monochrome in text color), and fonts that already define `ss01`–`ss04` (e.g. IBM Plex alternate zero) activate both their host alternates and Afaf's toggles when enabled.
> - **Tested renderers:** Verified programmatically in HarfBuzz (`uharfbuzz`) and Chromium/Chrome OTS; CoreText (Safari), DirectWrite (Edge/Windows), and Firefox have not yet been exhaustively matrix-tested.

## Usage in CSS

```css
@font-face {
  font-family: "Afaf Kitab";
  src: url("https://afaf-kitab.ieasybooks.com/AfafKitab.woff2") format("woff2");
  font-display: block;
}

@font-palette-values --afaf-ink {
  font-family: "Afaf Kitab";
  base-palette: 0; /* 0: Warm Ink, 1: Dark Slate, 2: Soft Mist, 3: Crimson Alert */
}

.arabic-text {
  font-family: "Afaf Kitab", serif;
  font-palette: --afaf-ink;
  /* Optional OpenType stylistic sets (composable!): */
  /* font-feature-settings: "ss01" 1;           Strict / family mode (adds mild & regional insults) */
  /* font-feature-settings: "ss02" 1;           Crisp 6-point stars instead of bars */
  /* font-feature-settings: "ss03" 1;           First-letter hint (e.g. ك ███ / أ **) */
  /* font-feature-settings: "ss02" 1, "ss03" 1; First-letter hint + stars */
}

/* Pure-CSS hover-to-reveal spoiler (zero JS, 100% lossless joined Arabic!) */
.arabic-text:hover {
  font-feature-settings: "ss04" 1;
}

/* Safari / WebKit: prevent RTL pre-wrap space splitting in native textareas */
textarea.arabic-text {
  white-space: pre-line;
}
```

### OpenType Features
- **Default (`ccmp` + `liga`/`clig`):** Unambiguous pan-Arab profanity (MSA, Egyptian, Gulf, Iraqi, Levantine, Tunisian/Maghrebi), attached `يا` vocative insults (`ياكلب`, `ياحمار`), and multi-word curses hidden behind seamless width-bucketed rounded `COLR` bars (zero floating harakat, collapsed tatweels).
- **`ss01` (Strict / Family Mode):** Also hides Tier 2 mild & regional insults while preserving safe-context rescues.
- **`ss02` (Stars Mode):** Replaces redacted letters with evenly spaced 6-point typographic stars.
- **`ss03` (First-Letter Hint):** Keeps the word's initial letter visible in clean isolated form (preserving hamzas on `أ`/`إ`) while redacting the rest; composes with Default, `ss01`, and `ss02`.
- **`ss04` (Reveal / Raw Kitab):** Disables redaction cleanly in the post-Arabic stage, producing bit-for-bit identical joining and `GPOS` mark positioning to untouched `Kitab-Regular`.

## Architecture

1. **Pass 0 (`ccmp`, `MFS 0`):** Emits a hidden 29-class canonical Arabic shadow mark per letter (`أ/إ/آ/ا/ٱ → ا`, `ة/ه → ه`, `ى/ي/ئ/ی → ي`, `و/ؤ → و`, `ك/ک → ك`), tags tatweel (`ـ`) separately so the DFA ignores it, inserts word-start `Q[0]` and word-end `WEND`, and ignores harakat and `ZWJ`/`ZWNJ`.
2. **Pass 1 (`MFS 0`, 1,389-State Hopcroft DFA):** Runs the minimized sparse DFA (`L_elong(words) \ SAFE_ALLOWLIST`) in a single `O(N)` pass using 139 bin-packed `SingleSubst` helpers — catching arbitrary consecutive letter elongation (`حماااااار`) while strictly preserving doubled-letter minimums (`اللعين` never matches `العين`).
3. **Pass 2 (`MFS 1`, Cross-Word Context):** Evaluates adjacent word tags across spaces using role-preserving T1 clones and 1-glyph LookAhead/Backtrack passes (`404` compiled rules from 17 specs) so overlapping multi-word insults (`أنت ابن الكلب`, `يا ملعون أبوك`, `أنت وسخة`) never consume shared context roles or downgrade T1 words, while rescuing benign collocations (`شرم الشيخ`, `يا كلب صيد`, `حمار وحشي`).
4. **Pass 3 (`MFS 2`, `ReverseChainSingleSubst` Type 8):** Propagates `BAD_T1` / `BAD_T2` backwards to the word start, tags `FIRST` / `MID` / `LAST` / `SINGLE` caps, collapses unused internal marks to `BLANK`, and absorbs them via spec-compliant `LigatureSubst` (`[base, BLANK+] -> base`, `MFS 5`) before host `ccmp`/`init`/`medi`/`fina`/`rlig`/`calt` so clean words remain 100% bit-for-bit identical in `GPOS`.
5. **Post-Arabic Stage (`ss04` → `ss01` → `ss02` → `ss03` → `liga`/`clig`):** Ordered strictly by `LookupListIndex` inside the shared post-Arabic discretionary stage — allowing lossless `ss04` reveal, `ss01` strictness promotion, `ss02` star switching, `ss03` first-letter isolation (including decomposing 2-letter ligatures), forward+backward harakat/hamza/ligated-diacritic suppression, seamless width-bucketed `COLR/CPAL` bar substitution, and spec-compliant `SingleSubst` + `LigatureSubst` cleanup before `GPOS` (zero `glyphCount == 0` `MultipleSubst` deletions; heavily tatweeled redacted words may retain invisible zero-advance `af_blank` glyphs).

## Rebuild & Evaluate

```sh
# 1. Build Afaf Kitab + portable bundle & run HarfBuzz + full GPOS parity gates
uv venv --python 3.12 .venv
uv pip install --python .venv/bin/python "fonttools[woff]" uharfbuzz brotli openpyxl
.venv/bin/python scripts/build_afaf_font.py
.venv/bin/python scripts/eval_afaf_font.py

# 2. Fetch Arabic test fonts, build Rust CLI + browser WASM engine & run 172-font Chrome OTS matrix
.venv/bin/python scripts/fetch_100_arabic_fonts.py
cd engine
cargo build --release --bin afaf-patch
cargo build --release --target wasm32-unknown-unknown --lib
cd ..
.venv/bin/python scripts/test_100_fonts.py

# 3. Assemble strict-CSP static site into build/
node scripts/build-site.mjs
```

## License

Code, Rust/WASM engine, and site: MIT ([LICENSE](LICENSE)). Font outlines (`AfafKitab.ttf` / `.woff2`, `Kitab-Regular.woff2`, IBM Plex UI fonts): SIL Open Font License 1.1 ([OFL-1.1.txt](OFL-1.1.txt)). A project of [iEasyBooks](https://ieasybooks.com) — sister font to [Tashkeel Kitab](https://tashkeel-kitab.ieasybooks.com/) and [Poetry Kitab](https://poetry-kitab.ieasybooks.com/).
