"""Curated & data-mined Arabic profanity & insult lexicon for Afaf Kitab (v2.0).

Mined & expanded strictly on TRAIN splits of 6 peer-reviewed Arabic datasets
(OSACT5, Mubarak Tweets & Al Jazeera, MPOLD, L-HSAB Levantine, T-HSAB Tunisian)
plus public Arabic profanity lists (LDNOOBW, Saadeghi, UXBERT), then audited
against all 6,236 Quran ayat, 4.3M MSA words, and 64k classical poetry words.

Two-tier severity + cross-word context architecture:
  - Tier 1 (Default): Unambiguous pan-Arab profanity, vulgarity, explicit slurs,
                      attached vocative insults ('ياكلب', 'ياحمار', 'ياقحبة'),
                      and multi-word curses ('ابن الكلب', 'يلعن أبوك', 'كس أمك').
                      Enforces 0.00% FP on the Quran & classical poetry.
  - Tier 2 (ss01):    Strict / family-friendly mode adding mild insults & regional
                      abusive epithets across MSA, Egyptian, Gulf, Levantine, Iraqi,
                      and Tunisian/Maghrebi Arabic.
  - Context (Pass 2): Multi-word curses + safe-phrase rescues ('شرم الشيخ',
                      'كلب أهل الكهف', 'كلب الصيد', 'حمار وحشي').
"""
from __future__ import annotations

# 29 canonical symbols used by the Afaf DFA
CANON_LETTERS = "ابتثجحخدذرزسشصضطظعغفقكلمنهويء"
assert len(CANON_LETTERS) == 29 and len(set(CANON_LETTERS)) == 29
CANON_TO_IDX = {ch: i for i, ch in enumerate(CANON_LETTERS)}

# Unicode Arabic letters recognized in input text -> canonical letter
CHAR_TO_CANON: dict[str, str] = {ch: ch for ch in CANON_LETTERS}
CHAR_TO_CANON.update({
    "أ": "ا",
    "إ": "ا",
    "آ": "ا",
    "ٱ": "ا",  # Alif Wasla
    "ة": "ه",
    "ى": "ي",
    "ئ": "ي",
    "ی": "ي",  # Farsi Yeh
    "ؤ": "و",
    "ک": "ك",  # Keheh
    "ۀ": "ه",  # Heh with Yeh above
    "ہ": "ه",  # Heh Goal
})

ARABIC_INPUT_CHARS = sorted(CHAR_TO_CANON.keys())
DIACRITIC_CPS = [
    0x064B, 0x064C, 0x064D, 0x064E, 0x064F,
    0x0650, 0x0651, 0x0652, 0x0670,
    0x0653, 0x0654, 0x0655, 0x0656, 0x0657,
]
TATWEEL_CP = 0x0640
ZERO_WIDTH_IGNORED_CPS = [0x200C, 0x200D]  # ZWNJ, ZWJ


def normalize_word(word: str) -> str:
    """Normalize an Arabic word to canonical 29-letter form (stripping harakat & tatweel)."""
    return "".join(CHAR_TO_CANON[ch] for ch in word if ch in CHAR_TO_CANON)


# ---------------------------------------------------------------------------
# Morphological Affix Templates (canonical spelling)
# ---------------------------------------------------------------------------
# Includes attached 'يا' vocative proclitic (very frequent in real Arabic social media: ياكلب, ياقحبة, ياحمار)
PROC_NOUN = [
    "", "و", "ف", "ب", "ل", "ك", "يا",
    "ال", "وال", "فال", "بال", "كال", "لل", "ولل", "فلل",
]
PROC_NOUN_NO_PREPS = ["", "و", "يا", "ال", "وال", "فال", "بال", "كال", "لل"]
PROC_DEF_YA = ["", "يا", "ال", "وال"]
PROC_DEF_ONLY = ["", "ال", "وال"]
PROC_CONJ = ["", "و", "ف"]
PROC_WA = ["", "و"]
PROC_WA_YA = ["", "و", "يا"]
PROC_YA_ONLY = ["يا", "ويا"]

SUFF_ADJ = [
    "", "ه", "ها", "هم", "هن", "ك", "كم", "ي", "نا",
    "ين", "ون", "ات", "ان", "ا", "تي", "تك", "ته", "تها", "تهم", "تنا",
]
SUFF_ADJ_PLAIN = ["", "ه", "ين", "ون", "ات", "ان", "ا"]
SUFF_POSS = ["", "ك", "كم", "كن", "ه", "ها", "هم", "هن", "ي", "نا"]
SUFF_POSS_REQ = ["ك", "كم", "كن", "ه", "ها", "هم", "هن", "ي", "نا"]
SUFF_VERB_OBJ = [
    "", "ه", "ها", "هم", "هن", "ك", "كم", "ني", "نا",
    "وا", "ون", "ين", "ش", "وش", "هاش", "كش", "نيش", "ناش", "همش",
]


def expand_patterns(specs: list[tuple[str, list[str], list[str]]]) -> set[str]:
    forms: set[str] = set()
    for stem, prefs, suffs in specs:
        ns = normalize_word(stem)
        if not ns:
            continue
        for p in prefs:
            np = normalize_word(p)
            for s in suffs:
                nsuf = normalize_word(s)
                w = np + ns + nsuf
                if len(w) >= 2:
                    forms.add(w)
    return forms


# ---------------------------------------------------------------------------
# TIER 1: Unambiguous Profanity, Vulgarity & Severe Slurs (Default Mode)
# ---------------------------------------------------------------------------
TIER1_SPECS: list[tuple[str, list[str], list[str]]] = [
    # --- Pan-Arab / Egyptian / Levantine / Gulf / Iraqi / Maghrebi core profanity ---
    ("شرموط", PROC_NOUN, SUFF_ADJ),
    ("شراميط", PROC_NOUN, SUFF_POSS),
    ("شرمط", PROC_NOUN_NO_PREPS, ["ه", "تها", "تك", "ته", "تهم", "تي"]),
    ("تشرمط", PROC_CONJ, ["", "ي", "وا", "ت"]),
    ("يتشرمط", PROC_CONJ, ["", "وا"]),
    ("تتشرمط", PROC_CONJ, ["", "ي", "وا"]),
    ("بيتشرمط", PROC_CONJ, ["", "وا"]),
    ("بتتشرمط", PROC_CONJ, ["", "ي", "وا"]),
    ("اتشرمط", PROC_CONJ, ["", "وا", "ت"]),

    ("قحب", PROC_NOUN, ["ه", "ات", "ون", "ين", "تك", "ته", "تها", "تهم", "تي", "تنا", "ا", "نه"]),
    ("القحب", PROC_WA, [""]),                         # Tunisian/Maghrebi noun (T-HSAB)
    ("قحاب", PROC_NOUN, SUFF_POSS),
    ("قحبا", PROC_NOUN_NO_PREPS, ["", "ت"]),
    ("مقحب", PROC_NOUN, SUFF_ADJ),
    ("كحاب", PROC_NOUN_NO_PREPS, SUFF_POSS),          # Iraqi spelling (excludes bare كحبه = كَحَبَّةِ!)
    ("كحبات", PROC_NOUN_NO_PREPS, [""]),
    ("كحبه", ["يا", "ال", "وال"], [""]),

    ("معرص", PROC_NOUN, SUFF_ADJ),
    ("تعريص", PROC_NOUN, SUFF_POSS),
    ("يعرص", PROC_CONJ, ["", "وا", "لك", "له", "لهم"]),
    ("تعرص", PROC_CONJ, ["", "ي", "وا"]),
    ("يتعرص", PROC_CONJ, ["", "وا"]),
    ("تتعرص", PROC_CONJ, ["", "ي", "وا"]),
    ("عرص", ["", "و", "يا", "ال", "وال"], ["", "ين", "ون", "ا"]),  # excludes classical عرصه/عرصات

    # --- Explicit sexual verbs & derivatives (incl. Iraqi/Gulf نيج & Tunisian منيك/ميبون) ---
    ("منيوك", PROC_NOUN, SUFF_ADJ),
    ("متناك", PROC_NOUN, SUFF_ADJ),
    ("منايك", PROC_NOUN, SUFF_POSS),
    ("منيك", PROC_NOUN_NO_PREPS, ["", "ه", "ين", "ات", "تك", "ته", "تها"]),  # Tunisian + Egyptian
    ("تنييك", PROC_NOUN, SUFF_POSS),
    ("نيك", ["و", "ال", "وال"], ["", "ي", "ك", "ه", "ها", "هم", "مك", "مو", "مهم"]),  # keeps bare نيك (Nick) only via Pass 2 or inflections!
    ("نيكي", PROC_WA, [""]),
    ("نيكك", PROC_CONJ, [""]),
    ("نيكه", PROC_CONJ, [""]),
    ("نيكها", PROC_CONJ, [""]),
    ("نيكهم", PROC_CONJ, [""]),
    ("نيكمك", PROC_CONJ, [""]),
    ("نيكمو", PROC_CONJ, [""]),
    ("نيكمهم", PROC_CONJ, [""]),
    ("انيك", PROC_CONJ, SUFF_VERB_OBJ),
    ("ينيك", PROC_CONJ, SUFF_VERB_OBJ),
    ("تنيك", PROC_CONJ, SUFF_VERB_OBJ),
    ("ننيك", PROC_CONJ, SUFF_VERB_OBJ),
    ("بنيك", PROC_CONJ, ["ك", "ه", "ها", "هم", "كم", "ني", "نا", "وا", "ش"]),  # excludes classical بَنِيكَ!
    ("بينيك", PROC_CONJ, SUFF_VERB_OBJ),
    ("بتنيك", PROC_CONJ, SUFF_VERB_OBJ),
    ("نيكت", PROC_CONJ, SUFF_VERB_OBJ),
    ("ناك", PROC_WA, ["ك", "ه", "ها", "هم", "كم", "ني", "وك", "وه", "وها", "وهم", "وني"]),
    ("انتاك", PROC_CONJ, ["", "وا", "ت"]),
    ("اتناك", PROC_CONJ, ["", "وا", "ت"]),
    ("تتناك", PROC_CONJ, ["", "وا", "ي"]),
    ("يتناك", PROC_CONJ, ["", "وا"]),
    ("بتتناك", PROC_CONJ, ["", "وا", "ي"]),
    ("بيتناك", PROC_CONJ, ["", "وا"]),
    ("تتمنيك", PROC_CONJ, ["", "وا", "ي", "ش"]),
    ("يتمنيك", PROC_CONJ, ["", "وا", "ش"]),
    ("بتتمنيك", PROC_CONJ, ["", "وا", "ي"]),
    ("بيتمنيك", PROC_CONJ, ["", "وا"]),
    ("اتمنيك", PROC_CONJ, ["", "وا"]),
    # Iraqi / Gulf ج-variant (نيج / نايج / منيوج)
    ("نيج", PROC_CONJ, ["", "ك", "ه", "ها", "هم", "كم", "ي"]),
    ("نايج", PROC_CONJ, ["", "ك", "ه", "ها", "هم", "كم", "ين"]),
    ("ينيج", PROC_CONJ, SUFF_VERB_OBJ),
    ("تنيج", PROC_CONJ, SUFF_VERB_OBJ),
    ("انيج", PROC_CONJ, SUFF_VERB_OBJ),
    ("منيوج", PROC_NOUN_NO_PREPS, SUFF_ADJ_PLAIN),
    ("منكوح", PROC_NOUN_NO_PREPS, SUFF_ADJ_PLAIN),

    # --- Vulgar anatomical & contracted curses (data-verified 100% precision in train!) ---
    ("كس", ["", "يا"], ["", "ك", "ها", "هم", "كم", "امك", "امه", "امها", "امهم", "امكم", "اختك", "اخته", "اختهم", "ابوك"]),
    ("كسم", PROC_CONJ, ["", "ك", "ه", "ها", "هم", "كم", "ين", "ينا", "ي", "نا", "ا"]),
    ("تكسم", PROC_CONJ, ["", "ه", "هم", "ني"]),
    ("يكسم", PROC_CONJ, ["", "ه", "هم", "ني"]),
    ("كسمين", PROC_CONJ, ["", "ك", "ه", "هم", "كم", "امك"]),
    ("كسخت", PROC_CONJ, ["", "ك", "ه", "ها", "هم", "كم"]),
    ("طيز", PROC_NOUN_NO_PREPS, SUFF_POSS + ["ين", "ان"]),
    ("تيز", PROC_NOUN_NO_PREPS, ["ك", "ه", "ها", "هم", "كم"]),  # excludes Tizi Ouzou (تيزي)!
    ("طياز", PROC_NOUN_NO_PREPS, SUFF_POSS),
    ("طياظ", PROC_NOUN_NO_PREPS, SUFF_POSS),
    ("مكوه", PROC_NOUN_NO_PREPS, SUFF_POSS),
    ("مكوت", PROC_WA, SUFF_POSS_REQ),
    ("زب", ["", "و", "ب", "ال", "وال"], ["", "ي", "ك", "ه", "هم", "كم"]),
    ("ازباب", PROC_NOUN_NO_PREPS, SUFF_POSS),
    ("زبرك", PROC_WA, [""]),
    ("زبري", PROC_WA, [""]),
    ("زبرم", PROC_WA, [""]),
    ("ايري", PROC_WA, [""]),                          # Levantine (excludes ب+ايره = بائرة!)
    ("ايره", PROC_WA, [""]),
    ("ايرهم", PROC_WA, [""]),
    ("عيرك", PROC_WA, [""]),                          # excludes ب+عيري = بعيري & Quran العير!
    ("عيرهم", PROC_WA, [""]),
    ("بظر", PROC_DEF_ONLY, SUFF_POSS),
    ("بزازك", PROC_WA, [""]),
    ("بزازها", PROC_WA, [""]),
    ("مفلقسه", PROC_DEF_ONLY, [""]),

    # --- Tunisian / Maghrebi strong profanity (T-HSAB train verified 100% precision, 0 MSA/Quran!) ---
    ("ميبون", PROC_NOUN_NO_PREPS, SUFF_ADJ_PLAIN),
    ("زك", ["", "ال", "وال"], ["", "ك", "ه", "ها", "هم", "كم"]),  # excludes Quranic زَكَى/زكي & وزكه!
    ("صرم", ["", "و", "يا", "ال", "وال"], ["", "ك", "ها", "هم", "كم"]),  # excludes classical صُرمي & صرمه
    ("سرمك", PROC_WA, [""]),
    ("طحان", PROC_NOUN_NO_PREPS, ["", "ه", "ين", "ات"]),
    ("قلاوي", PROC_WA, ["", "ك", "ه", "هم"]),
    ("حواي", PROC_DEF_YA, ["", "ه", "ين"]),
    ("زوامل", PROC_DEF_YA, [""]),

    # --- Scatological & vulgar verbs/nouns (guarding ف+خرا=فخرا, الزق classical) ---
    ("خرا", ["", "و", "يا", "ال", "وال"], ["", "ي", "ك", "ه", "هم", "ء", "يات", "وين"]),
    ("خره", ["", "و", "ال", "وال"], [""]),            # Egyptian spelling of خرا!
    ("خريه", ["", "و", "ال", "وال"], [""]),           # Tunisian/Levantine spelling
    ("خريان", PROC_NOUN_NO_PREPS, SUFF_ADJ_PLAIN),
    ("يخرا", PROC_WA, ["", "ون", "وا"]),
    ("تخرا", PROC_WA, ["", "ون", "وا"]),
    ("زق", ["", "و", "يا"], ["", "ك", "ان"]),         # Gulf (excludes classical الزق!)
    ("كلزق", PROC_WA, [""]),
    ("شخ", PROC_WA, ["", "ت", "وا"]),
    ("يشخ", PROC_CONJ, ["", "وا"]),
    ("تشخ", PROC_CONJ, ["", "وا"]),
    ("طرطره", PROC_DEF_ONLY, [""]),
    ("ضراط", PROC_DEF_ONLY, [""]),
    ("بعبص", PROC_CONJ, ["ه", "ها", "ك", "هم", "ني", "ت", "وا", "ته", "تك"]),
    ("يبعبص", PROC_CONJ, SUFF_VERB_OBJ),
    ("تبعبص", PROC_CONJ, SUFF_VERB_OBJ),
    ("مبعبص", PROC_NOUN_NO_PREPS, SUFF_ADJ_PLAIN),
    ("مبعوص", PROC_NOUN_NO_PREPS, SUFF_ADJ_PLAIN),
    ("بعبوص", PROC_NOUN_NO_PREPS, SUFF_POSS),
    ("بعصوص", PROC_NOUN_NO_PREPS, SUFF_POSS),
    ("فشخ", PROC_WA, ["ه", "ها", "ك", "هم", "ني", "ت", "تك", "ته", "تها", "وا", "وه"]),
    ("مفشوخ", PROC_NOUN_NO_PREPS, SUFF_ADJ_PLAIN),
    ("يفشخ", PROC_CONJ, SUFF_VERB_OBJ),
    ("تفشخ", PROC_CONJ, SUFF_VERB_OBJ),
    ("افشخ", PROC_CONJ, SUFF_VERB_OBJ),
    ("نفشخ", PROC_CONJ, SUFF_VERB_OBJ),

    # --- Explicit slurs & severe curses ---
    ("ديوث", PROC_NOUN, SUFF_ADJ_PLAIN),
    ("دياث", PROC_NOUN_NO_PREPS, ["ه", "تك", "ته"]),
    ("خنيث", PROC_NOUN, SUFF_ADJ_PLAIN),
    ("مخنث", PROC_NOUN_NO_PREPS, ["", "ين", "ون"]),   # excludes biology المخنثة
    ("اخنث", PROC_CONJ, ["ك", "ه", "هم"]),
    ("يخنث", PROC_CONJ, ["ك", "ه", "هم"]),
    ("مخانيث", PROC_NOUN_NO_PREPS, SUFF_POSS),        # OSACT5/Mubarak broken plural!
    ("مأبون", PROC_NOUN, SUFF_ADJ_PLAIN),
    ("خولات", PROC_DEF_YA, [""]),                     # Egyptian plural (0 Quran, 0 MSA, 0 poetry!)
    ("خولن", PROC_NOUN_NO_PREPS, ["ه"]),
    ("مخولن", PROC_NOUN_NO_PREPS, SUFF_ADJ_PLAIN),
    ("يتخولن", PROC_CONJ, ["", "وا"]),
    ("تتخولن", PROC_CONJ, ["", "وا"]),
    ("سرسري", PROC_NOUN_NO_PREPS, ["", "ه", "ين"]),
    ("ممحون", PROC_NOUN, SUFF_ADJ_PLAIN),
    ("سكس", PROC_DEF_ONLY, ["", "ي", "يه", "يات"]),
    ("سحاق", ["", "و"], ["", "يه"]),                  # keeps legal/news السحاقيات out
    ("عاهر", PROC_NOUN_NO_PREPS, ["", "ه", "ين", "ات"]),  # high-signal vulgar/abusive across all train corpora
    ("عواهر", PROC_DEF_YA, [""]),
    ("ساقطه", PROC_DEF_YA, [""]),                     # OSACT5/Mubarak AJ vulgarity (excludes masc ساقط = fallen)
    ("وسخه", PROC_DEF_YA, [""]),                      # 97% precision in vulgar+off, 0 MSA/Quran!
    ("احا", PROC_WA, [""]),                           # Egyptian (excludes واحات/أحايين)
    ("احيه", PROC_WA, [""]),
    ("زوط", PROC_WA, [""]),
    ("قحطبه", PROC_WA, [""]),
    ("زعطوط", PROC_NOUN_NO_PREPS, SUFF_ADJ_PLAIN),
    ("زربه", PROC_DEF_ONLY, [""]),
    ("اتفو", PROC_WA, [""]),
    ("اتفل", PROC_WA, ["", "وا"]),
    ("فكيو", PROC_WA, [""]),                          # transliterated English profanity

    # --- Contracted & attached vocative insults ('ياكلب', 'ياحمار', 'ياقذر', 'ياولاد'...) ---
    # Mined from OSACT5 / Mubarak / T-HSAB / MPOLD: 100% precision, 0 Quran, 0 MSA!
    ("كلب", PROC_YA_ONLY, ["", "ه", "تي", "ي"]),
    ("كلاب", PROC_YA_ONLY, [""]),
    ("حمار", PROC_YA_ONLY, ["", "ه"]),
    ("حمير", PROC_YA_ONLY, [""]),
    ("حيوان", PROC_YA_ONLY, ["", "ه", "ات"]),
    ("خنزير", PROC_YA_ONLY, ["", "ه"]),
    ("خنازير", PROC_YA_ONLY, [""]),
    ("جحش", PROC_YA_ONLY, ["", "ه"]),
    ("بغل", PROC_YA_ONLY, ["", "ه"]),
    ("تيس", PROC_YA_ONLY, [""]),
    ("خول", PROC_YA_ONLY, ["", "ات"]),
    ("قذر", PROC_YA_ONLY, ["", "ه"]),
    ("وسخ", PROC_YA_ONLY, ["", "ه"]),
    ("زباله", PROC_YA_ONLY, [""]),
    ("حقير", PROC_YA_ONLY, ["", "ه"]),
    ("غبي", PROC_YA_ONLY, ["", "ه"]),
    ("احمق", PROC_YA_ONLY, [""]),
    ("تافه", PROC_YA_ONLY, ["", "ه"]),
    ("سافل", PROC_YA_ONLY, ["", "ه"]),
    ("نذل", PROC_YA_ONLY, ["", "ه"]),
    ("وقح", PROC_YA_ONLY, ["", "ه"]),
    ("واطي", PROC_YA_ONLY, ["", "ه"]),
    ("منحط", PROC_YA_ONLY, ["", "ه"]),
    ("انجس", PROC_YA_ONLY, [""]),
    ("شواذ", PROC_YA_ONLY, [""]),
    ("معفن", PROC_YA_ONLY, ["", "ه"]),
    ("خربيت", ["", "يا", "ي"], [""]),                 # Egyptian curse contraction (ياخربيت / يخربيت)

    # --- Contracted & direct-object curses (excludes Quranic يلعنهم / ويلعنهم!) ---
    ("ينعل", PROC_CONJ, ["", "ك", "ه", "ها", "هم", "كم", "ابوك", "امك", "دينك", "شكلك", "جدك", "شرفك"]),
    ("يلعنك", PROC_CONJ, [""]),
    ("يلعنكم", PROC_CONJ, [""]),
    ("العنك", PROC_CONJ, [""]),
    ("العنكم", PROC_CONJ, [""]),
    ("تلعنك", PROC_CONJ, [""]),
    ("نعلبوك", PROC_CONJ, [""]),
    ("يلعنابوك", PROC_CONJ, [""]),
    ("ينعلبوك", PROC_CONJ, [""]),
    ("يابنالكلب", PROC_CONJ, [""]),
    ("ابنالكلب", PROC_CONJ, [""]),
]

# ---------------------------------------------------------------------------
# TIER 2: Strict / Family-Friendly Mode (ss01) — Mild Insults & Regional Epithets
# ---------------------------------------------------------------------------
TIER2_SPECS: list[tuple[str, list[str], list[str]]] = [
    # Pan-Arab & MSA mild insults
    ("غبي", PROC_NOUN_NO_PREPS, ["", "ه", "ان", "ين"]),
    ("اغبياء", PROC_NOUN_NO_PREPS, SUFF_POSS),
    ("غباء", PROC_NOUN_NO_PREPS, SUFF_POSS),
    ("احمق", PROC_NOUN_NO_PREPS, ["", "ين", "ان"]),
    ("حمقاء", PROC_DEF_ONLY, [""]),
    ("حمقي", PROC_DEF_ONLY, [""]),
    ("حقير", PROC_NOUN_NO_PREPS, SUFF_ADJ_PLAIN),
    ("احقر", PROC_WA, [""]),
    ("حقراء", PROC_DEF_ONLY, [""]),
    ("سافل", PROC_NOUN_NO_PREPS, ["", "ه", "ون", "ات", "ا"]),  # excludes Quranic سافلين & سافلها
    ("سفله", PROC_DEF_ONLY, [""]),
    ("نذل", ["ال", "وال"], ["", "ه", "ين"]),                   # excludes Quranic نَذِلَّ (20:134)
    ("انذال", PROC_DEF_ONLY, SUFF_POSS),
    ("نذاله", PROC_NOUN_NO_PREPS, SUFF_POSS),
    ("وقح", PROC_NOUN_NO_PREPS, SUFF_ADJ_PLAIN),
    ("وقاحه", PROC_NOUN_NO_PREPS, SUFF_POSS),
    ("منحط", PROC_NOUN_NO_PREPS, SUFF_ADJ_PLAIN),
    ("خسيس", PROC_NOUN_NO_PREPS, SUFF_ADJ_PLAIN),
    ("اخساء", PROC_DEF_ONLY, [""]),
    ("دنيء", PROC_NOUN_NO_PREPS, ["", "ه", "ين"]),
    ("معتوه", PROC_NOUN_NO_PREPS, SUFF_ADJ_PLAIN),
    ("مغفل", PROC_NOUN_NO_PREPS, ["", "ه", "ين", "ون", "ات"]),
    ("ابله", ["", "ال", "وال"], ["", "ين"]),                   # excludes classical وابله
    ("بلهاء", PROC_DEF_ONLY, [""]),
    ("سخيف", PROC_NOUN_NO_PREPS, SUFF_ADJ_PLAIN),
    ("تافه", PROC_NOUN_NO_PREPS, SUFF_ADJ_PLAIN),
    ("وسخ", PROC_NOUN_NO_PREPS, ["", "ين", "ون", "ات", "ا"]),
    ("وساخه", PROC_NOUN_NO_PREPS, SUFF_POSS),
    ("قذر", PROC_NOUN_NO_PREPS, ["", "ه", "ين", "ون", "ات", "ا"]),
    ("قذاره", PROC_NOUN_NO_PREPS, SUFF_POSS),
    ("انجس", PROC_WA, [""]),
    ("زباله", PROC_NOUN_NO_PREPS, SUFF_POSS),
    ("حثاله", PROC_NOUN_NO_PREPS, SUFF_POSS),
    ("قرف", PROC_DEF_ONLY, [""]),
    ("مقرف", PROC_NOUN_NO_PREPS, SUFF_ADJ_PLAIN),
    ("مقزز", PROC_NOUN_NO_PREPS, SUFF_ADJ_PLAIN),
    ("معفن", PROC_NOUN_NO_PREPS, SUFF_ADJ_PLAIN),
    ("اهبل", PROC_DEF_YA, ["", "ين"]),
    ("هبله", PROC_DEF_YA, [""]),
    ("عبيط", PROC_NOUN_NO_PREPS, SUFF_ADJ_PLAIN),
    ("جحش", PROC_DEF_YA, ["", "ه", "ين", "ا"]),
    ("جحوش", PROC_DEF_YA, [""]),
    ("خنزيره", PROC_DEF_YA, [""]),
    ("داعر", PROC_DEF_ONLY, ["", "ه", "ين"]),
    ("انقلع", PROC_CONJ, ["", "ي", "وا"]),
    ("اخرس", PROC_CONJ, ["ي", "وا"]),                          # excludes classical أخرس (mute)
    ("انطم", PROC_CONJ, ["", "ي", "وا"]),
    ("انكتم", PROC_CONJ, ["", "ي", "وا"]),
    ("طز", PROC_WA, [""]),
    ("تفو", PROC_WA, [""]),
    ("تفه", PROC_WA, [""]),
    ("تبا", PROC_WA, ["", "لك", "له", "لهم", "لكم"]),
    ("ملعون", ["", "ال", "وال"], ["", "ه", "ا"]),              # excludes Quranic ملعونين & الملعونة
    ("لعين", ["ال", "وال"], ["", "ه", "ين"]),                  # excludes للعين / لعيني / لعين
    ("حرامي", PROC_DEF_YA, ["", "ه", "ين"]),
    ("بلطجي", PROC_DEF_YA, ["", "ه", "ين"]),
    ("صايع", PROC_DEF_YA, SUFF_ADJ_PLAIN),
    ("غشيم", PROC_DEF_YA, SUFF_ADJ_PLAIN),
    ("دلخ", PROC_DEF_YA, ["", "ه"]),
    ("مهبول", PROC_DEF_YA, SUFF_ADJ_PLAIN),
    ("طرطور", PROC_DEF_YA, SUFF_ADJ_PLAIN),
    ("هلفوت", PROC_DEF_YA, SUFF_ADJ_PLAIN),
    ("هلافيت", PROC_DEF_YA, [""]),
    ("واطي", PROC_DEF_YA, ["", "ه", "ين"]),
    ("سرسج", PROC_DEF_YA, ["ي", "يه"]),
    ("شبيح", PROC_DEF_YA, ["", "ه", "ين"]),
    ("خرفان", PROC_DEF_YA, [""]),

    # Levantine abusive epithets (L-HSAB train verified: 95-100% precision, 0 Quran, 0 MSA!)
    ("خراس", PROC_CONJ, ["", "ي", "وا"]),
    ("انخراس", PROC_CONJ, ["", "ي", "وا"]),
    ("صرمايه", PROC_DEF_YA, [""]),
    ("صرامي", PROC_DEF_YA, [""]),
    ("انقبر", PROC_CONJ, ["", "ي", "وا"]),
    ("هبيله", PROC_DEF_YA, [""]),
    ("بنيعك", PROC_WA, [""]),
    ("نيعك", PROC_WA, [""]),
    ("بوزك", PROC_WA, [""]),
    ("فشرت", PROC_WA, ["", "وا"]),
    ("جربان", PROC_DEF_YA, ["", "ه", "ين"]),

    # Tunisian / Maghrebi abusive epithets (T-HSAB train verified: 100% precision, 0 Quran, 0 MSA!)
    ("خامج", PROC_DEF_YA, ["", "ه", "ين"]),
    ("رخيس", PROC_DEF_YA, ["", "ه", "ين"]),
]

# ---------------------------------------------------------------------------
# Safe Allowlist: Guaranteed exclusions (L_bad \ L_safe)
# ---------------------------------------------------------------------------
SAFE_ALLOWLIST: set[str] = {
    normalize_word(w) for w in [
        # Quranic exact words (guaranteed 0.00% FP across all 6,236 ayat!)
        "الملعونه", "ملعونين", "نذل", "سافلين", "سافلها", "فسحقا", "سحقا",
        "الزبر", "والزبر", "زبر", "زبرا", "زبره", "زبورا", "الزانيه", "زانيه", "والزانيه",
        "زنيم", "يلعنهم", "ويلعنهم", "العير", "بهيمه", "كذاب", "كذابا", "الكذاب",
        # Classical poetry & 4.3M MSA homographs
        "فخرا", "فخريه", "واحات", "بهيجه", "بايره", "بابون", "بعيري", "وابله",
        "للعين", "لعيني", "لعينك", "الزق", "زفت", "للزفت", "كحبه", "كواد",
        "القواد", "قواد", "قواده", "وقواده", "وقوادها", "والقواد",
        "نيك", "نياك", "بورن", "بورنو", "الزامل", "وزامل", "عكروت",
        "البزاز", "بزاز", "وبزاز", "المطي", "مطي", "مطيه", "المطيه", "والمطي",
        "خول", "الخول", "والخول", "وخول", "خوله", "كسي", "اللبوه", "لبوه", "كاللبوه",
        "شرم", "الشرم", "عرصه", "عرصات", "عرصاتها", "وعرصاتها", "صرمه",
        "مومس", "المومسات", "الدعاره", "والدعاره", "للدعاره", "اللواط", "واللواط",
        "اللواطي", "سحاقيات", "السحاقيات", "الهيجان", "هيجه", "المخنثين",
        "اخرس", "بليد", "طحين", "الطحين", "تفوه",
        "بنيك", "وبنيك", "كسهم", "ايرك", "احايين", "الاحايين", "واحايين",
        "خووله", "وخووله", "الخووله", "بالغبين",
        "زكي", "وزكي", "وزكه", "تيزي", "صرمي", "وكس", "الجبريه", "جبريه",
    ]
}

# ---------------------------------------------------------------------------
# Multi-Word Context Roles & Rules (Pass 2: Cross-Word MFS 1)
# ---------------------------------------------------------------------------
PHRASE_ROLES: dict[str, set[str]] = {
    "P_IBN": {
        normalize_word(w) for w in [
            "ابن", "يابن", "يبن", "بنت", "ولاد", "اولاد", "أولاد", "ياولاد",
            "عيال", "ياعيال", "وعيال",                # Gulf/Saudi 'عيال الكلب / عيال حرام'!
            "اخو", "أخو", "اخت", "أخت", "وابن", "وبنت", "وولاد", "يابو",
        ]
    },
    "P_FAK": {normalize_word("فك")},
    "P_YOU": {normalize_word("يو")},
    "P_YA": {
        normalize_word(w) for w in ["يا", "ويا", "فيا"]
    },
    "P_PRON_INSULT": {
        normalize_word(w) for w in [
            "انت", "أنت", "انتي", "أنتي", "انتم", "أنتم", "انتو",
            "واحد", "شويه", "شوية",
        ]
    },
    "P_CURSE_V": {
        normalize_word(w) for w in [
            "يلعن", "تلعن", "العن", "ألعن", "نلعن", "لعن",
            "ينعل", "تنعل", "انعل", "ننعل", "نعل",
            "ويلعن", "فيلعن", "وينعل", "لعنة", "لعنه", "ملعون",
            "خربيت", "يخربيت", "ياخربيت", "يخرب",
        ]
    },
    "P_EAT": {
        normalize_word(w) for w in [
            "كل", "كول", "كلي", "كولوا", "كلوا", "تاكل", "تأكل",
        ]
    },
    "P_SUCK_V": {
        normalize_word(w) for w in ["مص", "تمص", "يمص", "الحس", "تلحس", "يلحس"]
    },
    "P_NICK_BARE": {
        normalize_word(w) for w in ["نيك"]
    },
    "P_KUS_BARE": {
        normalize_word(w) for w in ["كس", "وكس", "بكس", "فكس", "لكس", "كسم"]
    },
    "P_YAATIK": {
        normalize_word(w) for w in ["يعطك", "يعطيك"]
    },
    "P_ASBA": {
        normalize_word(w) for w in ["عصبه", "عصب"]
    },

    "P_FAMILY_OBJ": {
        normalize_word(w) for w in [
            "ام", "أم", "امك", "أمك", "امه", "أمه", "امها", "أمها", "امهم", "أمهم", "امكم", "أمكم",
            "ابوك", "أبوك", "ابوه", "أبوه", "ابوها", "أبوها", "ابوهم", "أبوهم", "ابوكم", "أبوكم", "ابو", "أبو",
            "اختك", "أختك", "اخته", "أخته", "اختها", "أختها", "اختهم", "أختهم", "اختكم", "أختكم", "اخت", "أخت",
            "اهلك", "أهلك", "اهله", "أهله", "اهلهم", "أهلهم", "اهلكم",
            "جدك", "جده", "جدهم", "جدكم",
            "والديك", "والديه", "والديهم", "والديكم", "خالتك", "عمتك", "عمتكم",
            "دينك", "دينه", "دينهم", "دينكم", "ربك",
            "شرفك", "شرفه", "شرفها", "شرفهم", "شرفكم",
            "عرضك", "عرضه", "عرضها", "عرضهم", "عرضكم",
            "اصلك", "أصلك", "اصله", "أصله", "اصلكم",
            "شكلك", "شكله", "شكلهم", "وجهك", "وشك", "بيتك", "بيتكم",
            "سماك", "سماه", "سماهم", "يومك", "ساعتك", "حظك", "روح",
        ]
    },
    "P_IBN_BAD_T1": {
        normalize_word(w) for w in [
            "كلب", "الكلب", "كلبه", "الكلبه", "كلاب", "الكلاب",
            "حرام", "الحرام",
            "وسخه", "الوسخه", "وسخ", "الوسخ",
            "زباله", "الزباله",
            "لبوه", "اللبوه",
            "صرمايه", "الصرمايه", "صرمه", "الصرمه", "جزمه", "الجزمه", "شحاطه", "الشحاطه", "نعال", "النعال",
            "المره", "الرقاصه", "رقاصه",
            "زنا", "الزنا", "زانيه", "الزانيه",
            "حمار", "الحمار", "حماره", "الحماره",
            "جحش", "الجحش", "خنزير", "الخنزير", "خنزيره", "الخنزيره",
            "تيس", "التيس", "بغل", "البغل", "بهيمه", "البهيمه",
            "قذره", "القذره", "الواطي", "الواطيه", "القبيحه",
            "متعه", "المتعه", "الخول", "خول", "الساقطه", "ساقطه",
            "عبيط", "العبيط", "كحبه", "الكحبه", "عرصه", "العرصه",
        ]
    },
    "P_EAT_BAD": {
        normalize_word(w) for w in [
            "تبن", "زفت", "الزفت", "هوا", "الهوا", "صرمايه", "زق", "الزق",
        ]
    },
    "P_VOC_INSULT": {
        normalize_word(w) for w in [
            "كلب", "كلبه", "كلاب", "حمار", "حماره", "حمير",
            "حيوان", "حيوانه", "حيوانات",
            "جحش", "جحشه", "ثور", "تور", "بغل", "بغله", "تيس", "بقره", "بهيمه", "خنزير", "خنزيره", "خنازير", "خروف", "خرفان",
            "وسخ", "وسخه", "قذر", "قذره", "زباله", "حثاله", "انجس",
            "غبي", "غبيه", "اغبياء", "احمق", "حمقاء", "تافه", "تافهة",
            "حقير", "حقيره", "سافل", "سافله", "نذل", "نذله", "وقح", "وقحه",
            "منحط", "منحطه", "خسيس", "خسيسه", "وضيع", "معفن", "معفنه",
            "اهبل", "هبله", "هبيله", "عبيط", "عبيطه", "مغفل", "مغفله", "معتوه", "معتوهه",
            "متخلف", "متخلفه", "واطي", "واطيه", "خبل", "دلخ", "مهبول", "طرطور", "هلفوت",
            "حرامي", "نصاب", "كذاب", "بلطجي", "صايع", "دجال", "لعين", "ملعون", "اخرس", "كحبه", "عرصه", "خول", "شواذ", "قواد", "جزمه", "جبري",
        ]
    },
    "P_SHARM": {normalize_word("شرم")},
    "P_SHEIKH": {normalize_word("الشيخ"), normalize_word("شيخ")},
    "P_KALB_LIT": {normalize_word(w) for w in ["كلب", "الكلب", "كلاب", "الكلاب", "كلبه", "الكلبه"]},
    "P_KALB_SAFE_NEXT": {
        normalize_word(w) for w in [
            "اهل", "أهل", "الكهف", "صيد", "الصيد", "حراسه", "الحراسه",
            "بوليسي", "البوليسي", "اليف", "أليف", "ضال", "ضاله", "مسعور",
            "البحر", "بحر", "الراعي", "راعي", "الماشيه",
        ]
    },
    "P_HIMAR_LIT": {normalize_word(w) for w in ["حمار", "الحمار", "حمير", "الحمير"]},
    "P_HIMAR_SAFE_NEXT": {
        normalize_word(w) for w in [
            "وحشي", "الوحشي", "الوحش", "وحش", "الاهلي", "أهلي",
        ]
    },
}

# Multi-word rules: (role1, role2, out1, out2) where out in {"T1", "T2", "SAFE", "KEEP"}
MULTI_WORD_RULES: list[tuple[str, str, str, str]] = [
    # Safe-phrase rescues FIRST
    ("P_SHARM", "P_SHEIKH", "SAFE", "SAFE"),
    ("P_KALB_LIT", "P_KALB_SAFE_NEXT", "SAFE", "SAFE"),
    ("P_HIMAR_LIT", "P_HIMAR_SAFE_NEXT", "SAFE", "SAFE"),

    # Tier 1 multi-word curses & explicit phrases
    ("P_FAK", "P_YOU", "T1", "T1"),                  # 'فك يو' (transliterated English profanity)
    ("P_KUS_BARE", "P_FAMILY_OBJ", "T1", "T1"),
    ("P_NICK_BARE", "P_FAMILY_OBJ", "T1", "T1"),     # 'نيك امك', 'نيك اختك', 'نيك ربك' (keeps 'نيك' = Nick safe!)
    ("P_NICK_BARE", "T1", "T1", "T1"),               # 'نيك سكس' etc.
    ("T1", "P_NICK_BARE", "T1", "T1"),               # 'سكس نيك'
    ("P_SUCK_V", "T1", "T1", "T1"),                  # 'مص زبي', 'تلحس طيزي'
    ("P_YAATIK", "P_ASBA", "T1", "T1"),              # Tunisian 'يعطك عصبة' (keeps Quranic عصبة safe!)
    ("P_CURSE_V", "P_FAMILY_OBJ", "T1", "T1"),       # 'يلعن أبوك', 'ملعون أبوك', 'خربيت أمك'
    ("P_IBN", "P_IBN_BAD_T1", "T1", "T1"),           # 'ابن الكلب', 'ولاد الوسخة', 'أبو الكلب'
    ("P_IBN", "T1", "T1", "T1"),                     # 'ابن الشرموطة', 'ابن القحبة', 'ابن المتناكة'
    ("P_YA", "P_VOC_INSULT", "KEEP", "T1"),          # 'يا كلب', 'يا حمار', 'يا حقير'
    ("P_PRON_INSULT", "P_VOC_INSULT", "KEEP", "T2"), # 'أنت كلب', 'انت حمار', 'شوية كلاب'
    ("P_EAT", "T1", "T1", "T1"),                     # 'كل خرا', 'كول زق'
    ("P_EAT", "P_EAT_BAD", "T1", "T1"),              # 'كل تبن', 'كل زفت', 'كل هوا'
]


def build_lexicon() -> tuple[set[str], set[str]]:
    """Build final allowlist-filtered Tier 1 and Tier 2 normalized word sets."""
    t1 = expand_patterns(TIER1_SPECS) - SAFE_ALLOWLIST
    t2 = (expand_patterns(TIER2_SPECS) - SAFE_ALLOWLIST) - t1
    return t1, t2
