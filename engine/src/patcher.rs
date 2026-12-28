use std::collections::{BTreeMap, BTreeSet, HashMap, HashSet};

use read_fonts::{
    tables::{
        colr::Colr as ReadColr,
        cpal::Cpal as ReadCpal,
        gdef::Gdef as ReadGdef,
        gsub::Gsub as ReadGsub,
        hvar::Hvar as ReadHvar,
        name::Name as ReadName,
        post::Post as ReadPost,
    },
    types::{GlyphId, GlyphId16, NameId, Tag},
    FontRef, TableProvider,
};
use serde::Serialize;
use write_fonts::{
    from_obj::ToOwnedTable,
    tables::{
        colr::{BaseGlyph, Colr, Layer},
        cpal::{ColorRecord, Cpal},
        gdef::{Gdef, GlyphClassDef, MarkGlyphSets},
        glyf::SimpleGlyph,
        gsub::{
            ExtensionSubtable, ExtensionSubstFormat1, Gsub, Ligature, LigatureSet,
            LigatureSubstFormat1, MultipleSubstFormat1, ReverseChainSingleSubstFormat1, Sequence,
            SingleSubst, SubstitutionChainContext, SubstitutionLookup,
        },
        head::Head,
        hhea::Hhea,
        hmtx::{Hmtx, LongMetric},
        hvar::Hvar,
        layout::{
            ChainedClassSequenceRule, ChainedClassSequenceRuleSet, ChainedSequenceContext,
            ChainedSequenceContextFormat2, ClassDef, CoverageTable, Feature, FeatureRecord,
            Lookup, LookupFlag, SequenceContext, SequenceLookupRecord,
        },
        maxp::Maxp,
        name::Name,
        post::Post,
        variations::{DeltaSetIndexMap, EntryFormat, ItemVariationData},
        vvar::Vvar,
    },
    FontBuilder,
};

use crate::bundle::AfafBundle;
use crate::geometry::{
    append_glyf_loca_lossless, compute_bar_metrics, make_bar_glyph, make_colr_reset_glyph,
    make_star_glyph, pad_gvar_lossless, CapMode,
};

const DIACRITIC_CPS: &[u32] = &[
    0x0610, 0x0611, 0x0612, 0x0613, 0x0614, 0x0615, 0x0616, 0x0617, 0x0618, 0x0619, 0x061A,
    0x064B, 0x064C, 0x064D, 0x064E, 0x064F, 0x0650, 0x0651, 0x0652, 0x0653, 0x0654, 0x0655,
    0x0656, 0x0657, 0x0658, 0x0659, 0x065A, 0x065B, 0x065C, 0x065D, 0x065E, 0x065F, 0x0670,
    0x06D6, 0x06D7, 0x06D8, 0x06D9, 0x06DA, 0x06DB, 0x06DC, 0x06DF, 0x06E0, 0x06E1, 0x06E2,
    0x06E3, 0x06E4, 0x06E7, 0x06E8, 0x06EA, 0x06EB, 0x06EC, 0x06ED,
];
const TATWEEL_CP: u32 = 0x0640;
const ZERO_WIDTH_IGNORED_CPS: &[u32] = &[0x200C, 0x200D];

#[derive(Debug, Clone, Serialize)]
pub struct PatchStats {
    pub family_name: String,
    pub subfamily_name: String,
    pub weight_class: u16,
    pub is_italic: bool,
    pub wght_min: Option<i32>,
    pub wght_max: Option<i32>,
    pub original_glyphs: usize,
    pub added_glyphs: usize,
    pub total_glyphs: usize,
    pub blank_gid: u16,
    pub bar_gid_start: u16,
    pub star_gid: u16,
    pub original_lookups: usize,
    pub total_lookups: usize,
    pub dfa_states: usize,
    pub dfa_bins: usize,
    pub multi_word_rules: usize,
    pub is_variable: bool,
    pub has_colr_palettes: bool,
    pub host_stylistic_sets: Vec<String>,
    pub output_bytes: usize,
}

#[derive(Debug, Clone)]
pub struct PatchOutput {
    pub font_bytes: Vec<u8>,
    pub stats: PatchStats,
}

fn flag_ignore_bases_liga_mfs() -> LookupFlag {
    LookupFlag::from_bits_truncate(0x0002 | 0x0004 | 0x0010)
}

fn flag_mfs_only() -> LookupFlag {
    LookupFlag::from_bits_truncate(0x0010)
}

fn make_coverage(gids: impl IntoIterator<Item = GlyphId16>) -> CoverageTable {
    let set: BTreeSet<GlyphId16> = gids.into_iter().collect();
    set.into_iter().collect()
}

fn make_class_def(map: &BTreeMap<GlyphId16, u16>) -> ClassDef {
    map.iter().map(|(&g, &c)| (g, c)).collect()
}

fn make_single_lookup(
    mapping: &BTreeMap<GlyphId16, GlyphId16>,
    flags: LookupFlag,
    mfs: Option<u16>,
) -> SubstitutionLookup {
    let cov: Vec<GlyphId16> = mapping.keys().copied().collect();
    let subs: Vec<GlyphId16> = mapping.values().copied().collect();
    let st = SingleSubst::format_2(cov.into_iter().collect(), subs);
    let mut lk = Lookup::new(flags, vec![st]);
    lk.mark_filtering_set = mfs;
    SubstitutionLookup::Single(lk)
}

fn make_mult_ext_lookup(
    mapping: &BTreeMap<GlyphId16, Vec<GlyphId16>>,
    flags: LookupFlag,
    mfs: Option<u16>,
) -> SubstitutionLookup {
    // Chunk large MultipleSubst mappings (e.g. 13k+ glyph multi-script fonts like FreeSerif)
    // into disjoint sorted coverage subtables so internal 16-bit Sequence offsets never overflow!
    const MAX_PER_SUBTABLE: usize = 3500;
    let items: Vec<(GlyphId16, Vec<GlyphId16>)> =
        mapping.iter().map(|(&g, v)| (g, v.clone())).collect();
    let mut exts = Vec::new();
    for chunk in items.chunks(MAX_PER_SUBTABLE) {
        let cov: Vec<GlyphId16> = chunk.iter().map(|(g, _)| *g).collect();
        let seqs: Vec<Sequence> = chunk.iter().map(|(_, v)| Sequence::new(v.clone())).collect();
        let st = MultipleSubstFormat1::new(cov.into_iter().collect(), seqs);
        exts.push(ExtensionSubtable::Multiple(ExtensionSubstFormat1::new(2, st)));
    }
    if exts.is_empty() {
        let st = MultipleSubstFormat1::new(CoverageTable::default(), vec![]);
        exts.push(ExtensionSubtable::Multiple(ExtensionSubstFormat1::new(2, st)));
    }
    let mut lk = Lookup::new(flags, exts);
    lk.mark_filtering_set = mfs;
    SubstitutionLookup::Extension(lk)
}

fn make_single_ext_lookup(
    mapping: &BTreeMap<GlyphId16, GlyphId16>,
    flags: LookupFlag,
    mfs: Option<u16>,
) -> SubstitutionLookup {
    const MAX_PER_SUBTABLE: usize = 12000;
    let items: Vec<(GlyphId16, GlyphId16)> = mapping.iter().map(|(&k, &v)| (k, v)).collect();
    let mut exts = Vec::new();
    for chunk in items.chunks(MAX_PER_SUBTABLE) {
        let cov: Vec<GlyphId16> = chunk.iter().map(|(k, _)| *k).collect();
        let subs: Vec<GlyphId16> = chunk.iter().map(|(_, v)| *v).collect();
        let st = SingleSubst::format_2(cov.into_iter().collect(), subs);
        exts.push(ExtensionSubtable::Single(ExtensionSubstFormat1::new(1, st)));
    }
    if exts.is_empty() {
        let st = SingleSubst::format_2(CoverageTable::default(), vec![]);
        exts.push(ExtensionSubtable::Single(ExtensionSubstFormat1::new(1, st)));
    }
    let mut lk = Lookup::new(flags, exts);
    lk.mark_filtering_set = mfs;
    SubstitutionLookup::Extension(lk)
}

fn make_lig_ext_lookup(
    mapping: &BTreeMap<GlyphId16, Vec<(Vec<GlyphId16>, GlyphId16)>>,
    flags: LookupFlag,
    mfs: Option<u16>,
) -> SubstitutionLookup {
    // Chunk Type 4 LigatureSubst subtables wrapped in Type 7 Extension so even 13k+ glyph fonts
    // (FreeSerif) stay well inside 16-bit LigatureSubst offsets — 100% OpenType & CoreText legal!
    const MAX_PER_SUBTABLE: usize = 1200;
    let items: Vec<(GlyphId16, &Vec<(Vec<GlyphId16>, GlyphId16)>)> =
        mapping.iter().map(|(&k, v)| (k, v)).collect();
    let mut exts = Vec::new();
    for chunk in items.chunks(MAX_PER_SUBTABLE) {
        let cov: Vec<GlyphId16> = chunk.iter().map(|(k, _)| *k).collect();
        let lig_sets: Vec<LigatureSet> = chunk
            .iter()
            .map(|(_, entries)| {
                let ligs = entries
                    .iter()
                    .map(|(comps, tgt)| Ligature::new(*tgt, comps.clone()))
                    .collect();
                LigatureSet::new(ligs)
            })
            .collect();
        let st = LigatureSubstFormat1::new(cov.into_iter().collect(), lig_sets);
        exts.push(ExtensionSubtable::Ligature(ExtensionSubstFormat1::new(4, st)));
    }
    if exts.is_empty() {
        let st = LigatureSubstFormat1::new(CoverageTable::default(), vec![]);
        exts.push(ExtensionSubtable::Ligature(ExtensionSubstFormat1::new(4, st)));
    }
    let mut lk = Lookup::new(flags, exts);
    lk.mark_filtering_set = mfs;
    SubstitutionLookup::Extension(lk)
}

fn make_mult_lookup(
    mapping: &BTreeMap<GlyphId16, Vec<GlyphId16>>,
    flags: LookupFlag,
    mfs: Option<u16>,
) -> SubstitutionLookup {
    let cov: Vec<GlyphId16> = mapping.keys().copied().collect();
    let seqs: Vec<Sequence> = mapping
        .values()
        .map(|v| Sequence::new(v.clone()))
        .collect();
    let st = MultipleSubstFormat1::new(cov.into_iter().collect(), seqs);
    let mut lk = Lookup::new(flags, vec![st]);
    lk.mark_filtering_set = mfs;
    SubstitutionLookup::Multiple(lk)
}

fn make_rev8_lookup(
    mapping: &BTreeMap<GlyphId16, GlyphId16>,
    la_glyphs: &[GlyphId16],
    flags: LookupFlag,
    mfs: Option<u16>,
) -> SubstitutionLookup {
    let cov: CoverageTable = mapping.keys().copied().collect();
    let subs: Vec<GlyphId16> = mapping.values().copied().collect();
    let la_cov = make_coverage(la_glyphs.iter().copied());
    let st = ReverseChainSingleSubstFormat1::new(cov, vec![], vec![la_cov], subs);
    let mut lk = Lookup::new(flags, vec![st]);
    lk.mark_filtering_set = mfs;
    SubstitutionLookup::Reverse(lk)
}

type ChainRule = (Vec<u16>, Vec<u16>, Vec<u16>, Vec<(u16, u16)>);

fn make_chain_fmt2_subtable(
    input_cls: &BTreeMap<GlyphId16, u16>,
    bt_cls: &BTreeMap<GlyphId16, u16>,
    la_cls: &BTreeMap<GlyphId16, u16>,
    rules_by_first_cls: &BTreeMap<u16, Vec<ChainRule>>,
    cov_glyphs: &[GlyphId16],
) -> SubstitutionChainContext {
    let max_cls = rules_by_first_cls.keys().copied().max().unwrap_or(0) as usize;
    let mut class_sets: Vec<Option<ChainedClassSequenceRuleSet>> = vec![None; max_cls + 1];
    for (&cid, rlist) in rules_by_first_cls {
        let mut rules = Vec::with_capacity(rlist.len());
        for (bt, inp_tail, la, acts) in rlist {
            let mut sorted_acts = acts.clone();
            sorted_acts.sort_by(|a, b| b.0.cmp(&a.0));
            let recs: Vec<SequenceLookupRecord> = sorted_acts
                .into_iter()
                .map(|(seq_idx, lk_idx)| SequenceLookupRecord::new(seq_idx, lk_idx))
                .collect();
            rules.push(ChainedClassSequenceRule::new(
                bt.clone(),
                inp_tail.clone(),
                la.clone(),
                recs,
            ));
        }
        class_sets[cid as usize] = Some(ChainedClassSequenceRuleSet::new(rules));
    }

    let st = ChainedSequenceContextFormat2::new(
        make_coverage(cov_glyphs.iter().copied()),
        make_class_def(bt_cls),
        make_class_def(input_cls),
        make_class_def(la_cls),
        class_sets,
    );
    ChainedSequenceContext::Format2(st).into()
}

fn build_chunked_chain_ext_lookup(
    input_cls: &BTreeMap<GlyphId16, u16>,
    bt_cls: &BTreeMap<GlyphId16, u16>,
    la_cls: &BTreeMap<GlyphId16, u16>,
    rules_by_first_cls: &BTreeMap<u16, Vec<ChainRule>>,
    flags: LookupFlag,
    mfs: Option<u16>,
    max_bytes_est: usize,
) -> SubstitutionLookup {
    let mut cls_to_glyphs: BTreeMap<u16, Vec<GlyphId16>> = BTreeMap::new();
    for (&g, &cid) in input_cls {
        cls_to_glyphs.entry(cid).or_default().push(g);
    }

    let base_overhead = 2600 + bt_cls.len() * 2 + input_cls.len() * 2 + la_cls.len() * 2;
    let mut subtables: Vec<ExtensionSubtable> = Vec::new();
    let mut cur_buckets: BTreeMap<u16, Vec<ChainRule>> = BTreeMap::new();
    let mut cur_cov: Vec<GlyphId16> = Vec::new();
    let mut cur_bytes = base_overhead;

    let flush = |subtables: &mut Vec<ExtensionSubtable>,
                 cur_buckets: &mut BTreeMap<u16, Vec<ChainRule>>,
                 cur_cov: &mut Vec<GlyphId16>,
                 cur_bytes: &mut usize| {
        if cur_buckets.is_empty() {
            return;
        }
        let inner = make_chain_fmt2_subtable(input_cls, bt_cls, la_cls, cur_buckets, cur_cov);
        subtables.push(ExtensionSubtable::ChainContextual(
            ExtensionSubstFormat1::new(6, inner),
        ));
        cur_buckets.clear();
        cur_cov.clear();
        *cur_bytes = base_overhead;
    };

    for (&cid, rlist) in rules_by_first_cls {
        for r in rlist {
            let rb = 12 + 2 * (r.0.len() + r.1.len() + r.2.len()) + 4 * r.3.len();
            if cur_bytes + rb > max_bytes_est && !cur_buckets.is_empty() {
                flush(&mut subtables, &mut cur_buckets, &mut cur_cov, &mut cur_bytes);
            }
            if !cur_buckets.contains_key(&cid) {
                if let Some(gs) = cls_to_glyphs.get(&cid) {
                    cur_cov.extend(gs.iter().copied());
                }
                cur_bytes += 6;
            }
            cur_buckets.entry(cid).or_default().push(r.clone());
            cur_bytes += rb;
        }
    }
    flush(&mut subtables, &mut cur_buckets, &mut cur_cov, &mut cur_bytes);

    let mut lk = Lookup::new(flags, subtables);
    lk.mark_filtering_set = mfs;
    SubstitutionLookup::Extension(lk)
}

fn shift_seq_recs(recs: &mut [SequenceLookupRecord], offset: u16) {
    for rec in recs {
        rec.lookup_list_index = rec.lookup_list_index.saturating_add(offset);
    }
}

fn shift_seq_ctx(ctx: &mut SequenceContext, offset: u16) {
    match ctx {
        SequenceContext::Format1(f1) => {
            for rs_opt in &mut f1.seq_rule_sets {
                if let Some(rs) = rs_opt.as_mut() {
                    for r in &mut rs.seq_rules {
                        shift_seq_recs(&mut r.seq_lookup_records, offset);
                    }
                }
            }
        }
        SequenceContext::Format2(f2) => {
            for rs_opt in &mut f2.class_seq_rule_sets {
                if let Some(rs) = rs_opt.as_mut() {
                    for r in &mut rs.class_seq_rules {
                        shift_seq_recs(&mut r.seq_lookup_records, offset);
                    }
                }
            }
        }
        SequenceContext::Format3(f3) => {
            shift_seq_recs(&mut f3.seq_lookup_records, offset);
        }
    }
}

fn shift_chain_ctx(ctx: &mut ChainedSequenceContext, offset: u16) {
    match ctx {
        ChainedSequenceContext::Format1(f1) => {
            for rs_opt in &mut f1.chained_seq_rule_sets {
                if let Some(rs) = rs_opt.as_mut() {
                    for r in &mut rs.chained_seq_rules {
                        shift_seq_recs(&mut r.seq_lookup_records, offset);
                    }
                }
            }
        }
        ChainedSequenceContext::Format2(f2) => {
            for rs_opt in &mut f2.chained_class_seq_rule_sets {
                if let Some(rs) = rs_opt.as_mut() {
                    for r in &mut rs.chained_class_seq_rules {
                        shift_seq_recs(&mut r.seq_lookup_records, offset);
                    }
                }
            }
        }
        ChainedSequenceContext::Format3(f3) => {
            shift_seq_recs(&mut f3.seq_lookup_records, offset);
        }
    }
}

fn shift_gsub_lookups(gsub: &mut Gsub, offset: u16) {
    for fr in &mut gsub.feature_list.feature_records {
        for idx in &mut fr.feature.lookup_list_indices {
            *idx = idx.saturating_add(offset);
        }
    }
    // Shift lookup indices inside GSUB FeatureVariations alternate features!
    if let Some(fv) = gsub.feature_variations.as_mut() {
        for rec in &mut fv.feature_variation_records {
            if let Some(fts) = rec.feature_table_substitution.as_mut() {
                for sub in &mut fts.substitutions {
                    for idx in &mut sub.alternate_feature.lookup_list_indices {
                        *idx = idx.saturating_add(offset);
                    }
                }
            }
        }
    }
    for lk_marker in &mut gsub.lookup_list.lookups {
        match lk_marker.as_mut() {
            SubstitutionLookup::Contextual(lk) => {
                for st in &mut lk.subtables {
                    shift_seq_ctx(st.as_mut(), offset);
                }
            }
            SubstitutionLookup::ChainContextual(lk) => {
                for st in &mut lk.subtables {
                    shift_chain_ctx(st.as_mut(), offset);
                }
            }
            SubstitutionLookup::Extension(lk) => {
                for ext in &mut lk.subtables {
                    match ext.as_mut() {
                        ExtensionSubtable::Contextual(e) => {
                            shift_seq_ctx(e.extension.as_mut(), offset);
                        }
                        ExtensionSubtable::ChainContextual(e) => {
                            shift_chain_ctx(e.extension.as_mut(), offset);
                        }
                        _ => {}
                    }
                }
            }
            _ => {}
        }
    }
}

// (Host GPOS & GSUB MarkFilteringSets never shift because Afaf appends its sets after them!)

/// Shield host GSUB lookups that inspect ALL marks (LookupFlag lacks IGNORE_MARKS,
/// USE_MARK_FILTERING_SET, and MARK_ATTACHMENT_TYPE) so they still see 100% of host marks
/// while skipping Afaf's surviving `all_bad_marks` (e.g., Noto Nastaliq Urdu `rlig`!).
fn shield_host_lookups_from_afaf_marks(gsub: &mut Gsub, host_marks_mfs: Option<u16>) {
    let apply = |flag: &mut LookupFlag, mfs: &mut Option<u16>| {
        let bits = flag.to_bits();
        let ignores_or_filters = (bits & 0x0008) != 0 || (bits & 0x0010) != 0 || (bits & 0xFF00) != 0;
        if !ignores_or_filters {
            if let Some(mfs_id) = host_marks_mfs {
                *flag = LookupFlag::from_bits_truncate(bits | 0x0010);
                *mfs = Some(mfs_id);
            } else {
                *flag = LookupFlag::from_bits_truncate(bits | 0x0008);
            }
        }
    };
    for lk_marker in &mut gsub.lookup_list.lookups {
        match lk_marker.as_mut() {
            SubstitutionLookup::Single(l) => apply(&mut l.lookup_flag, &mut l.mark_filtering_set),
            SubstitutionLookup::Multiple(l) => apply(&mut l.lookup_flag, &mut l.mark_filtering_set),
            SubstitutionLookup::Alternate(l) => apply(&mut l.lookup_flag, &mut l.mark_filtering_set),
            SubstitutionLookup::Ligature(l) => apply(&mut l.lookup_flag, &mut l.mark_filtering_set),
            SubstitutionLookup::Contextual(l) => apply(&mut l.lookup_flag, &mut l.mark_filtering_set),
            SubstitutionLookup::ChainContextual(l) => apply(&mut l.lookup_flag, &mut l.mark_filtering_set),
            SubstitutionLookup::Extension(l) => apply(&mut l.lookup_flag, &mut l.mark_filtering_set),
            SubstitutionLookup::Reverse(l) => apply(&mut l.lookup_flag, &mut l.mark_filtering_set),
        }
    }
}

/// Promote any non-Extension GSUB lookup into a Type 7 Extension lookup (32-bit offsets)
/// so huge host GSUB tables (e.g. Gulzar, Noto Nastaliq) never hit 16-bit LookupList overflows!
fn promote_lookup_to_extension(lk: SubstitutionLookup) -> SubstitutionLookup {
    match lk {
        SubstitutionLookup::Extension(l) => SubstitutionLookup::Extension(l),
        SubstitutionLookup::Single(l) => {
            let subs = l
                .subtables
                .into_iter()
                .map(|st| ExtensionSubtable::Single(ExtensionSubstFormat1::new(1, st.into_inner())))
                .collect();
            let mut ext = Lookup::new(l.lookup_flag, subs);
            ext.mark_filtering_set = l.mark_filtering_set;
            SubstitutionLookup::Extension(ext)
        }
        SubstitutionLookup::Multiple(l) => {
            let subs = l
                .subtables
                .into_iter()
                .map(|st| ExtensionSubtable::Multiple(ExtensionSubstFormat1::new(2, st.into_inner())))
                .collect();
            let mut ext = Lookup::new(l.lookup_flag, subs);
            ext.mark_filtering_set = l.mark_filtering_set;
            SubstitutionLookup::Extension(ext)
        }
        SubstitutionLookup::Alternate(l) => {
            let subs = l
                .subtables
                .into_iter()
                .map(|st| ExtensionSubtable::Alternate(ExtensionSubstFormat1::new(3, st.into_inner())))
                .collect();
            let mut ext = Lookup::new(l.lookup_flag, subs);
            ext.mark_filtering_set = l.mark_filtering_set;
            SubstitutionLookup::Extension(ext)
        }
        SubstitutionLookup::Ligature(l) => {
            let subs = l
                .subtables
                .into_iter()
                .map(|st| ExtensionSubtable::Ligature(ExtensionSubstFormat1::new(4, st.into_inner())))
                .collect();
            let mut ext = Lookup::new(l.lookup_flag, subs);
            ext.mark_filtering_set = l.mark_filtering_set;
            SubstitutionLookup::Extension(ext)
        }
        SubstitutionLookup::Contextual(l) => {
            let subs = l
                .subtables
                .into_iter()
                .map(|st| ExtensionSubtable::Contextual(ExtensionSubstFormat1::new(5, st.into_inner())))
                .collect();
            let mut ext = Lookup::new(l.lookup_flag, subs);
            ext.mark_filtering_set = l.mark_filtering_set;
            SubstitutionLookup::Extension(ext)
        }
        SubstitutionLookup::ChainContextual(l) => {
            let subs = l
                .subtables
                .into_iter()
                .map(|st| ExtensionSubtable::ChainContextual(ExtensionSubstFormat1::new(6, st.into_inner())))
                .collect();
            let mut ext = Lookup::new(l.lookup_flag, subs);
            ext.mark_filtering_set = l.mark_filtering_set;
            SubstitutionLookup::Extension(ext)
        }
        SubstitutionLookup::Reverse(l) => {
            let subs = l
                .subtables
                .into_iter()
                .map(|st| ExtensionSubtable::Reverse(ExtensionSubstFormat1::new(8, st.into_inner())))
                .collect();
            let mut ext = Lookup::new(l.lookup_flag, subs);
            ext.mark_filtering_set = l.mark_filtering_set;
            SubstitutionLookup::Extension(ext)
        }
    }
}

/// Insert a new FeatureRecord into `gsub.feature_list` keeping alphabetical tag order (OTS-strict!)
/// and shifting ALL references (`LangSys.feature_indices`, `LangSys.required_feature_index`,
/// and `FeatureVariations` `FeatureTableSubstitutionRecord.feature_index`).
fn insert_feature_sorted(gsub: &mut Gsub, tag: Tag, lookup_indices: Vec<u16>) -> u16 {
    let pos = gsub
        .feature_list
        .feature_records
        .iter()
        .position(|fr| fr.feature_tag > tag)
        .unwrap_or(gsub.feature_list.feature_records.len());

    let shift_ls = |ls: &mut write_fonts::tables::layout::LangSys| {
        if ls.required_feature_index != 0xFFFF && (ls.required_feature_index as usize) >= pos {
            ls.required_feature_index += 1;
        }
        for fi in &mut ls.feature_indices {
            if (*fi as usize) >= pos {
                *fi += 1;
            }
        }
    };

    for srec in &mut gsub.script_list.script_records {
        if let Some(def_ls) = srec.script.default_lang_sys.as_mut() {
            shift_ls(def_ls);
        }
        for lrec in &mut srec.script.lang_sys_records {
            shift_ls(&mut lrec.lang_sys);
        }
    }

    if let Some(fv) = gsub.feature_variations.as_mut() {
        for rec in &mut fv.feature_variation_records {
            if let Some(fts) = rec.feature_table_substitution.as_mut() {
                for sub in &mut fts.substitutions {
                    if (sub.feature_index as usize) >= pos {
                        sub.feature_index += 1;
                    }
                }
            }
        }
    }

    let feat = Feature::new(None, lookup_indices);
    gsub.feature_list
        .feature_records
        .insert(pos, FeatureRecord::new(tag, feat));
    pos as u16
}

/// Attach lookups to a feature tag across ALL ScriptRecords/LangSyses AND FeatureVariations cleanly:
/// - Updates every existing FeatureRecord with `tag` AND any FeatureVariations alternate feature substituting it
/// - Creates one new FeatureRecord for any LangSys that didn't already reference `tag`!
fn wire_feature_everywhere(gsub: &mut Gsub, tag: Tag, lk_indices: &[u16], prepend: bool) {
    let existing_fidxs: HashSet<u16> = gsub
        .feature_list
        .feature_records
        .iter()
        .enumerate()
        .filter(|(_, fr)| fr.feature_tag == tag)
        .map(|(i, _)| i as u16)
        .collect();

    let patch_feat = |feat: &mut Feature| {
        if prepend {
            let mut next = lk_indices.to_vec();
            next.extend_from_slice(&feat.lookup_list_indices);
            feat.lookup_list_indices = next;
        } else {
            feat.lookup_list_indices.extend_from_slice(lk_indices);
        }
    };

    for &fidx in &existing_fidxs {
        patch_feat(gsub.feature_list.feature_records[fidx as usize].feature.as_mut());
    }
    if let Some(fv) = gsub.feature_variations.as_mut() {
        for rec in &mut fv.feature_variation_records {
            if let Some(fts) = rec.feature_table_substitution.as_mut() {
                for sub in &mut fts.substitutions {
                    if existing_fidxs.contains(&sub.feature_index) {
                        patch_feat(sub.alternate_feature.as_mut());
                    }
                }
            }
        }
    }

    let ls_has_any = |ls: &write_fonts::tables::layout::LangSys, fidxs: &HashSet<u16>| -> bool {
        (ls.required_feature_index != 0xFFFF && fidxs.contains(&ls.required_feature_index))
            || ls.feature_indices.iter().any(|fi| fidxs.contains(fi))
    };

    // Check if any LangSys lacks a reference to `tag`
    let mut needs_new = false;
    for srec in &gsub.script_list.script_records {
        if let Some(ls) = srec.script.default_lang_sys.as_ref() {
            if !ls_has_any(ls, &existing_fidxs) {
                needs_new = true;
            }
        }
        for lrec in &srec.script.lang_sys_records {
            if !ls_has_any(&lrec.lang_sys, &existing_fidxs) {
                needs_new = true;
            }
        }
    }

    if needs_new {
        let new_fidx = insert_feature_sorted(gsub, tag, lk_indices.to_vec());
        // Recompute existing set after shift!
        let all_tag_fidxs: HashSet<u16> = gsub
            .feature_list
            .feature_records
            .iter()
            .enumerate()
            .filter(|(_, fr)| fr.feature_tag == tag)
            .map(|(i, _)| i as u16)
            .collect();

        for srec in &mut gsub.script_list.script_records {
            if let Some(ls) = srec.script.default_lang_sys.as_mut() {
                if !ls_has_any(ls, &all_tag_fidxs) {
                    ls.feature_indices.push(new_fidx);
                    ls.feature_indices.sort_unstable();
                    ls.feature_indices.dedup();
                }
            }
            for lrec in &mut srec.script.lang_sys_records {
                if !ls_has_any(&lrec.lang_sys, &all_tag_fidxs) {
                    lrec.lang_sys.feature_indices.push(new_fidx);
                    lrec.lang_sys.feature_indices.sort_unstable();
                    lrec.lang_sys.feature_indices.dedup();
                }
            }
        }
    }
}

/// Compute transitive closure of all host mark/diacritic glyphs across GSUB (Single, Alternate,
/// Multiple, and pure mark-only LigatureSubsts like `shadda + kasra -> shaddaKasraar` even if
/// the font author gave the ligated diacritic GDEF Class 1 or 2!).
fn discover_host_mark_closure(gsub: &Gsub, seed_marks: &[GlyphId16]) -> Vec<GlyphId16> {
    let mut marks: BTreeSet<GlyphId16> = seed_marks.iter().copied().collect();
    let mut changed = true;
    while changed {
        changed = false;
        let visit_single = |st: &SingleSubst, marks: &mut BTreeSet<GlyphId16>, changed: &mut bool| match st {
            SingleSubst::Format1(f1) => {
                for src in f1.coverage.iter() {
                    if marks.contains(&src) {
                        let dst = GlyphId16::new(((src.to_u16() as i32 + f1.delta_glyph_id as i32) & 0xFFFF) as u16);
                        if marks.insert(dst) { *changed = true; }
                    }
                }
            }
            SingleSubst::Format2(f2) => {
                for (src, &dst) in f2.coverage.iter().zip(f2.substitute_glyph_ids.iter()) {
                    if marks.contains(&src) && marks.insert(dst) {
                        *changed = true;
                    }
                }
            }
        };
        let visit_mult = |st: &MultipleSubstFormat1, marks: &mut BTreeSet<GlyphId16>, changed: &mut bool| {
            for (src, seq) in st.coverage.iter().zip(st.sequences.iter()) {
                if marks.contains(&src) {
                    for &dst in &seq.substitute_glyph_ids {
                        if marks.insert(dst) { *changed = true; }
                    }
                }
            }
        };
        let visit_alt = |st: &write_fonts::tables::gsub::AlternateSubstFormat1, marks: &mut BTreeSet<GlyphId16>, changed: &mut bool| {
            for (src, alt_set) in st.coverage.iter().zip(st.alternate_sets.iter()) {
                if marks.contains(&src) {
                    for &dst in &alt_set.alternate_glyph_ids {
                        if marks.insert(dst) { *changed = true; }
                    }
                }
            }
        };
        let visit_lig = |st: &write_fonts::tables::gsub::LigatureSubstFormat1, marks: &mut BTreeSet<GlyphId16>, changed: &mut bool| {
            for (first, lset) in st.coverage.iter().zip(st.ligature_sets.iter()) {
                if !marks.contains(&first) {
                    continue;
                }
                for lig in &lset.ligatures {
                    if lig.component_glyph_ids.iter().all(|c| marks.contains(c)) {
                        if marks.insert(lig.ligature_glyph) {
                            *changed = true;
                        }
                    }
                }
            }
        };

        for lk in &gsub.lookup_list.lookups {
            match lk.as_ref() {
                SubstitutionLookup::Single(l) => {
                    for st in &l.subtables { visit_single(st.as_ref(), &mut marks, &mut changed); }
                }
                SubstitutionLookup::Multiple(l) => {
                    for st in &l.subtables { visit_mult(st.as_ref(), &mut marks, &mut changed); }
                }
                SubstitutionLookup::Alternate(l) => {
                    for st in &l.subtables { visit_alt(st.as_ref(), &mut marks, &mut changed); }
                }
                SubstitutionLookup::Ligature(l) => {
                    for st in &l.subtables { visit_lig(st.as_ref(), &mut marks, &mut changed); }
                }
                SubstitutionLookup::Extension(l) => {
                    for ext in &l.subtables {
                        match ext.as_ref() {
                            ExtensionSubtable::Single(e) => visit_single(e.extension.as_ref(), &mut marks, &mut changed),
                            ExtensionSubtable::Multiple(e) => visit_mult(e.extension.as_ref(), &mut marks, &mut changed),
                            ExtensionSubtable::Alternate(e) => visit_alt(e.extension.as_ref(), &mut marks, &mut changed),
                            ExtensionSubtable::Ligature(e) => visit_lig(e.extension.as_ref(), &mut marks, &mut changed),
                            _ => {}
                        }
                    }
                }
                _ => {}
            }
        }
    }
    marks.into_iter().collect()
}

/// Discover non-final presentation glyphs produced by host `MultipleSubst` base expansions
/// (e.g. Cascadia Code's 2-cell monospace Arabic `uni0628.fina -> [uni0628.fina.alt, uni0628.fina.ext]`),
/// excluding ordinary Unicode Arabic base glyphs so `ss03` isolated first letters are never matched.
fn discover_mult_prefix_gids(
    gsub: &Gsub,
    mark_set: &HashSet<GlyphId16>,
    arabic_cmap_gids: &BTreeMap<GlyphId16, usize>,
    space_gid: Option<GlyphId16>,
    tatweel_gid: Option<GlyphId16>,
) -> BTreeSet<GlyphId16> {
    let mut out = BTreeSet::new();
    let visit_mult = |st: &MultipleSubstFormat1, out: &mut BTreeSet<GlyphId16>| {
        for (src, seq) in st.coverage.iter().zip(st.sequences.iter()) {
            if mark_set.contains(&src) || seq.substitute_glyph_ids.len() < 2 {
                continue;
            }
            for &g in &seq.substitute_glyph_ids[..seq.substitute_glyph_ids.len() - 1] {
                if g.to_u16() != 0
                    && !mark_set.contains(&g)
                    && !arabic_cmap_gids.contains_key(&g)
                    && Some(g) != space_gid
                    && Some(g) != tatweel_gid
                {
                    out.insert(g);
                }
            }
        }
    };
    for lk in &gsub.lookup_list.lookups {
        match lk.as_ref() {
            SubstitutionLookup::Multiple(l) => {
                for st in &l.subtables { visit_mult(st.as_ref(), &mut out); }
            }
            SubstitutionLookup::Extension(l) => {
                for ext in &l.subtables {
                    if let ExtensionSubtable::Multiple(e) = ext.as_ref() {
                        visit_mult(e.extension.as_ref(), &mut out);
                    }
                }
            }
            _ => {}
        }
    }
    out
}

/// Map host base ligatures (e.g. `ش.init + ر.fina -> uniFD0D`) back to their isolated first letter
/// so `ss03` First-Letter Hint exposes ONLY letter 1 instead of a 2-letter ligature!
fn discover_lig_to_first(
    gsub: &Gsub,
    init_to_isol: &BTreeMap<GlyphId16, GlyphId16>,
    mark_set: &HashSet<GlyphId16>,
) -> BTreeMap<GlyphId16, GlyphId16> {
    let mut map = BTreeMap::new();
    let visit_lig = |st: &write_fonts::tables::gsub::LigatureSubstFormat1, map: &mut BTreeMap<GlyphId16, GlyphId16>| {
        for (first, lset) in st.coverage.iter().zip(st.ligature_sets.iter()) {
            if mark_set.contains(&first) {
                continue;
            }
            let first_isol = init_to_isol.get(&first).copied().unwrap_or(first);
            for lig in &lset.ligatures {
                if !mark_set.contains(&lig.ligature_glyph)
                    && lig.component_glyph_ids.iter().any(|c| !mark_set.contains(c))
                {
                    map.entry(lig.ligature_glyph).or_insert(first_isol);
                }
            }
        }
    };
    for lk in &gsub.lookup_list.lookups {
        match lk.as_ref() {
            SubstitutionLookup::Ligature(l) => {
                for st in &l.subtables { visit_lig(st.as_ref(), &mut map); }
            }
            SubstitutionLookup::Extension(l) => {
                for ext in &l.subtables {
                    if let ExtensionSubtable::Ligature(e) = ext.as_ref() {
                        visit_lig(e.extension.as_ref(), &mut map);
                    }
                }
            }
            _ => {}
        }
    }
    map
}

/// Extract init_gid -> isol_gid mapping from the host font's `init` GSUB lookups,
/// plus transitive SingleSubst contextual initial forms (e.g. Amiri's `calt` `ش.init -> ش.init.before_reh`)
/// so `ss03` First-Letter Hint consistently restores clean isolated first letters!
fn discover_init_to_isol(
    gsub: &Gsub,
    arabic_cmap_gids: &BTreeMap<GlyphId16, usize>,
) -> BTreeMap<GlyphId16, GlyphId16> {
    let mut map = BTreeMap::new();
    let join_tags = [Tag::new(b"init"), Tag::new(b"medi"), Tag::new(b"fina")];
    let mut init_lk_idxs = HashSet::new();
    for fr in &gsub.feature_list.feature_records {
        if join_tags.contains(&fr.feature_tag) {
            for &idx in &fr.feature.lookup_list_indices {
                init_lk_idxs.insert(idx as usize);
            }
        }
    }

    let collect_single = |st: &SingleSubst, map: &mut BTreeMap<GlyphId16, GlyphId16>| match st {
        SingleSubst::Format1(f1) => {
            for src in f1.coverage.iter() {
                let dst_u32 = (src.to_u16() as i32 + f1.delta_glyph_id as i32) & 0xFFFF;
                let dst = GlyphId16::new(dst_u32 as u16);
                map.entry(dst).or_insert(src);
            }
        }
        SingleSubst::Format2(f2) => {
            for (src, &dst) in f2.coverage.iter().zip(f2.substitute_glyph_ids.iter()) {
                map.entry(dst).or_insert(src);
            }
        }
    };
    // Also handle 1-glyph MultipleSubst lookups used by `init` (e.g. Amiri uses Type 2 MultipleSubst for `init`!)
    let collect_mult1 = |st: &MultipleSubstFormat1, map: &mut BTreeMap<GlyphId16, GlyphId16>| {
        for (src, seq) in st.coverage.iter().zip(st.sequences.iter()) {
            if seq.substitute_glyph_ids.len() == 1 {
                map.entry(seq.substitute_glyph_ids[0]).or_insert(src);
            }
        }
    };

    for lk_idx in init_lk_idxs {
        let Some(lk) = gsub.lookup_list.lookups.get(lk_idx) else {
            continue;
        };
        match lk.as_ref() {
            SubstitutionLookup::Single(l) => {
                for st in &l.subtables {
                    collect_single(st.as_ref(), &mut map);
                }
            }
            SubstitutionLookup::Multiple(l) => {
                for st in &l.subtables {
                    collect_mult1(st.as_ref(), &mut map);
                }
            }
            SubstitutionLookup::Extension(l) => {
                for ext in &l.subtables {
                    match ext.as_ref() {
                        ExtensionSubtable::Single(e) => collect_single(e.extension.as_ref(), &mut map),
                        ExtensionSubtable::Multiple(e) => collect_mult1(e.extension.as_ref(), &mut map),
                        _ => {}
                    }
                }
            }
            _ => {}
        }
    }

    // Transitively follow contextual SingleSubst & singleton MultipleSubst lookups on discovered initial forms
    // (skipping any destination that is itself a normal Unicode Arabic cmap glyph!).
    let mut changed = true;
    while changed {
        changed = false;
        let propagate_single = |st: &SingleSubst, map: &mut BTreeMap<GlyphId16, GlyphId16>, changed: &mut bool| match st {
            SingleSubst::Format1(f1) => {
                for src in f1.coverage.iter() {
                    if let Some(&isol) = map.get(&src) {
                        let dst = GlyphId16::new(((src.to_u16() as i32 + f1.delta_glyph_id as i32) & 0xFFFF) as u16);
                        if !arabic_cmap_gids.contains_key(&dst) && !map.contains_key(&dst) {
                            map.insert(dst, isol);
                            *changed = true;
                        }
                    }
                }
            }
            SingleSubst::Format2(f2) => {
                for (src, &dst) in f2.coverage.iter().zip(f2.substitute_glyph_ids.iter()) {
                    if let Some(&isol) = map.get(&src) {
                        if !arabic_cmap_gids.contains_key(&dst) && !map.contains_key(&dst) {
                            map.insert(dst, isol);
                            *changed = true;
                        }
                    }
                }
            }
        };
        let propagate_mult1 = |st: &MultipleSubstFormat1, map: &mut BTreeMap<GlyphId16, GlyphId16>, changed: &mut bool| {
            for (src, seq) in st.coverage.iter().zip(st.sequences.iter()) {
                if seq.substitute_glyph_ids.len() == 1 {
                    let dst = seq.substitute_glyph_ids[0];
                    if let Some(&isol) = map.get(&src) {
                        if !arabic_cmap_gids.contains_key(&dst) && !map.contains_key(&dst) {
                            map.insert(dst, isol);
                            *changed = true;
                        }
                    }
                }
            }
        };
        for lk in &gsub.lookup_list.lookups {
            match lk.as_ref() {
                SubstitutionLookup::Single(l) => {
                    for st in &l.subtables { propagate_single(st.as_ref(), &mut map, &mut changed); }
                }
                SubstitutionLookup::Multiple(l) => {
                    for st in &l.subtables { propagate_mult1(st.as_ref(), &mut map, &mut changed); }
                }
                SubstitutionLookup::Extension(l) => {
                    for ext in &l.subtables {
                        match ext.as_ref() {
                            ExtensionSubtable::Single(e) => propagate_single(e.extension.as_ref(), &mut map, &mut changed),
                            ExtensionSubtable::Multiple(e) => propagate_mult1(e.extension.as_ref(), &mut map, &mut changed),
                            _ => {}
                        }
                    }
                }
                _ => {}
            }
        }
    }
    map
}

/// Greedy bin-packing of DFA destination states into SingleSubst bins with disjoint incoming chars.
fn pack_dfa_target_bins(bundle: &AfafBundle) -> (Vec<BTreeMap<usize, usize>>, HashMap<usize, usize>) {
    let mut in_chars: HashMap<usize, BTreeSet<usize>> = HashMap::new();
    for &[_, c, nxt] in &bundle.dfa.transitions {
        in_chars.entry(nxt).or_default().insert(c);
    }
    let mut targets: Vec<usize> = in_chars.keys().copied().collect();
    targets.sort_by(|a, b| in_chars[b].len().cmp(&in_chars[a].len()).then_with(|| a.cmp(b)));

    let mut bins: Vec<BTreeMap<usize, usize>> = Vec::new();
    let mut state_to_bin: HashMap<usize, usize> = HashMap::new();

    for t in targets {
        let chars = &in_chars[&t];
        let mut placed = false;
        for (bi, b) in bins.iter_mut().enumerate() {
            if !chars.iter().any(|c| b.contains_key(c)) {
                for &c in chars {
                    b.insert(c, t);
                }
                state_to_bin.insert(t, bi);
                placed = true;
                break;
            }
        }
        if !placed {
            let mut nb = BTreeMap::new();
            for &c in chars {
                nb.insert(c, t);
            }
            state_to_bin.insert(t, bins.len());
            bins.push(nb);
        }
    }
    (bins, state_to_bin)
}

/// Compute 9 adaptive width buckets from the target font's positive base/ligature glyph advances.
fn compute_width_buckets(advances: &[u16], upm: u16) -> Vec<u16> {
    let mut pos: Vec<u16> = advances.iter().copied().filter(|&a| a > 0).collect();
    let min_w = ((upm as f64 * 0.14).round() as u16).max(80);
    let max_w = ((upm as f64 * 1.15).round() as u16).max(min_w + 200);
    if pos.is_empty() {
        let scale = upm as f64 / 2048.0;
        return [320, 480, 660, 860, 1080, 1320, 1580, 1860, 2200]
            .iter()
            .map(|&w| ((w as f64 * scale).round() as u16).max(60))
            .collect();
    }
    pos.sort_unstable();
    let qs = [0.06, 0.16, 0.28, 0.42, 0.56, 0.70, 0.82, 0.91, 0.97];
    let mut buckets: Vec<u16> = Vec::new();
    for q in qs {
        let idx = ((pos.len() - 1) as f64 * q).round() as usize;
        let w = pos[idx].clamp(min_w, max_w);
        // Round to nearest 10 for clean metrics & deduplicate close buckets
        let w = ((w + 5) / 10) * 10;
        if buckets.last().map(|&prev| w > prev + (min_w / 6)).unwrap_or(true) {
            buckets.push(w);
        }
    }
    if buckets.is_empty() {
        buckets.push(min_w * 2);
    }
    buckets
}

/// Build an explicit DeltaSetIndexMap encoding (outer, inner) pairs for HVAR padding.
fn build_delta_set_index_map(pairs: &[(u16, u16)]) -> DeltaSetIndexMap {
    let max_inner = pairs.iter().map(|p| p.1).max().unwrap_or(0);
    let inner_bits: u8 = if max_inner == 0 {
        1
    } else {
        (16 - max_inner.leading_zeros()) as u8
    }
    .clamp(1, 16);
    let max_outer = pairs.iter().map(|p| p.0).max().unwrap_or(0);
    let max_packed: u32 = ((max_outer as u32) << inner_bits) | (max_inner as u32);
    let entry_size: u8 = if max_packed <= 0xFF {
        1
    } else if max_packed <= 0xFFFF {
        2
    } else if max_packed <= 0xFF_FFFF {
        3
    } else {
        4
    };

    let fmt_bits = ((entry_size - 1) << 4) | (inner_bits - 1);
    let entry_format = EntryFormat::from_bits_truncate(fmt_bits);

    let mut data = Vec::with_capacity(pairs.len() * entry_size as usize);
    for &(outer, inner) in pairs {
        let packed: u32 = ((outer as u32) << inner_bits) | (inner as u32);
        let be = packed.to_be_bytes();
        data.extend_from_slice(&be[(4 - entry_size as usize)..]);
    }

    if pairs.len() <= u16::MAX as usize {
        DeltaSetIndexMap::format_0(entry_format, pairs.len() as u16, data)
    } else {
        DeltaSetIndexMap::format_1(entry_format, pairs.len() as u32, data)
    }
}

/// Pad HVAR (if present on a variable font) so all appended GIDs cleanly receive delta = 0.
fn pad_hvar(font: &FontRef<'_>, old_num_glyphs: usize) -> Result<Option<Hvar>, String> {
    let Ok(read_hvar) = font.hvar() else {
        return Ok(None);
    };
    let mut hvar: Hvar = read_hvar.to_owned_table();

    // Append a guaranteed zero-delta ItemVariationData (0 regions, 1 item -> delta always 0!)
    let zero_outer = hvar.item_variation_store.item_variation_data.len() as u16;
    let zero_ivd = ItemVariationData::new(1, 0, vec![], vec![]);
    hvar.item_variation_store
        .item_variation_data
        .push(Some(zero_ivd).into());

    // Helper to extend a DeltaSetIndexMap (or materialize an implicit identity map) up to old_num_glyphs + 1
    // Because OpenType reuses the LAST map entry for any GID >= map_count, setting entry[old_num_glyphs]
    // to (zero_outer, 0) maps ALL newly appended glyphs to delta = 0!
    let pad_map = |read_map_opt: Option<Result<read_fonts::tables::variations::DeltaSetIndexMap<'_>, _>>,
                   implicit_identity: bool|
     -> Option<DeltaSetIndexMap> {
        let mut pairs: Vec<(u16, u16)> = Vec::with_capacity(old_num_glyphs + 1);
        if let Some(Ok(rm)) = read_map_opt {
            for gid in 0..old_num_glyphs {
                let dsi = rm.get(gid as u32).ok();
                if let Some(idx) = dsi {
                    pairs.push((idx.outer, idx.inner));
                } else {
                    pairs.push((zero_outer, 0));
                }
            }
            pairs.push((zero_outer, 0));
            Some(build_delta_set_index_map(&pairs))
        } else if implicit_identity {
            for gid in 0..old_num_glyphs {
                pairs.push((0, gid as u16));
            }
            pairs.push((zero_outer, 0));
            Some(build_delta_set_index_map(&pairs))
        } else {
            None
        }
    };

    // Advance width mapping: None means implicit identity (outer=0, inner=gid), so we MUST materialize it!
    if let Some(new_adv_map) = pad_map(read_hvar.advance_width_mapping(), true) {
        hvar.advance_width_mapping = Some(new_adv_map).into();
    }
    if let Some(new_lsb_map) = pad_map(read_hvar.lsb_mapping(), false) {
        hvar.lsb_mapping = Some(new_lsb_map).into();
    }
    if let Some(new_rsb_map) = pad_map(read_hvar.rsb_mapping(), false) {
        hvar.rsb_mapping = Some(new_rsb_map).into();
    }

    Ok(Some(hvar))
}

/// Losslessly pad `vmtx` (if present) by appending per-glyph 2-byte `topSideBearing` entries
/// so `vmtx` length matches `maxp.numGlyphs` and COLR v0 layers match their base vertical origins.
fn pad_vmtx_lossless(font: &FontRef<'_>, new_tsbs: &[i16]) -> Option<Vec<u8>> {
    let raw = font.table_data(Tag::new(b"vmtx"))?.as_bytes();
    let mut out = Vec::with_capacity(raw.len() + new_tsbs.len() * 2);
    out.extend_from_slice(raw);
    for &tsb in new_tsbs {
        out.extend_from_slice(&tsb.to_be_bytes());
    }
    Some(out)
}

/// Pad `VVAR` (if present on a variable font with vertical metrics) so all appended GIDs get delta = 0.
fn pad_vvar(font: &FontRef<'_>, old_num_glyphs: usize) -> Result<Option<Vvar>, String> {
    let Ok(read_vvar) = font.vvar() else {
        return Ok(None);
    };
    let mut vvar: Vvar = read_vvar.to_owned_table();

    let zero_outer = vvar.item_variation_store.item_variation_data.len() as u16;
    let zero_ivd = ItemVariationData::new(1, 0, vec![], vec![]);
    vvar.item_variation_store
        .item_variation_data
        .push(Some(zero_ivd).into());

    let pad_map = |read_map_opt: Option<Result<read_fonts::tables::variations::DeltaSetIndexMap<'_>, _>>,
                   implicit_identity: bool|
     -> Option<DeltaSetIndexMap> {
        let mut pairs: Vec<(u16, u16)> = Vec::with_capacity(old_num_glyphs + 1);
        if let Some(Ok(rm)) = read_map_opt {
            for gid in 0..old_num_glyphs {
                let dsi = rm.get(gid as u32).ok();
                if let Some(idx) = dsi {
                    pairs.push((idx.outer, idx.inner));
                } else {
                    pairs.push((zero_outer, 0));
                }
            }
            pairs.push((zero_outer, 0));
            Some(build_delta_set_index_map(&pairs))
        } else if implicit_identity {
            for gid in 0..old_num_glyphs {
                pairs.push((0, gid as u16));
            }
            pairs.push((zero_outer, 0));
            Some(build_delta_set_index_map(&pairs))
        } else {
            None
        }
    };

    if let Some(m) = pad_map(read_vvar.advance_height_mapping(), true) {
        vvar.advance_height_mapping = Some(m).into();
    }
    if let Some(m) = pad_map(read_vvar.tsb_mapping(), false) {
        vvar.tsb_mapping = Some(m).into();
    }
    if let Some(m) = pad_map(read_vvar.bsb_mapping(), false) {
        vvar.bsb_mapping = Some(m).into();
    }
    if let Some(m) = pad_map(read_vvar.v_org_mapping(), false) {
        vvar.v_org_mapping = Some(m).into();
    }

    Ok(Some(vvar))
}

fn read_family_name(font: &FontRef<'_>) -> String {
    if let Ok(name_tbl) = font.name() {
        for nid in [NameId::TYPOGRAPHIC_FAMILY_NAME, NameId::FAMILY_NAME] {
            for rec in name_tbl.name_record() {
                if rec.name_id() == nid {
                    if let Ok(s) = rec.string(name_tbl.string_data()) {
                        let text: String = s.chars().collect();
                        let trimmed = text.trim();
                        if !trimmed.is_empty() {
                            return trimmed.to_string();
                        }
                    }
                }
            }
        }
    }
    "Arabic".to_string()
}

fn read_subfamily_name(font: &FontRef<'_>) -> String {
    if let Ok(name_tbl) = font.name() {
        for nid in [NameId::TYPOGRAPHIC_SUBFAMILY_NAME, NameId::SUBFAMILY_NAME] {
            for rec in name_tbl.name_record() {
                if rec.name_id() == nid {
                    if let Ok(s) = rec.string(name_tbl.string_data()) {
                        let text: String = s.chars().collect();
                        let trimmed = text.trim();
                        if !trimmed.is_empty() {
                            return trimmed.to_string();
                        }
                    }
                }
            }
        }
    }
    "Regular".to_string()
}

fn update_name_table(
    font: &FontRef<'_>,
    custom_family: Option<&str>,
    is_variable: bool,
) -> Result<(Name, String, String), String> {
    let base_family = read_family_name(font);
    let subfamily = read_subfamily_name(font);
    let new_family = if let Some(cf) = custom_family {
        cf.to_string()
    } else if base_family.starts_with("Afaf ") {
        base_family.clone()
    } else {
        format!("Afaf {base_family}")
    };
    let ps_fam: String = new_family
        .chars()
        .filter(|c| c.is_ascii_alphanumeric() || *c == '-')
        .collect();
    let ps_sub: String = subfamily
        .chars()
        .filter(|c| c.is_ascii_alphanumeric())
        .collect();
    let ps_fam = if ps_fam.is_empty() { "AfafFont".to_string() } else { ps_fam };
    let ps_sub = if ps_sub.is_empty() { "Regular".to_string() } else { ps_sub };
    let ps_name = if is_variable {
        format!("{ps_fam}VF-{ps_sub}")
    } else {
        format!("{ps_fam}-{ps_sub}")
    };
    let full_name = if subfamily.eq_ignore_ascii_case("Regular") {
        new_family.clone()
    } else {
        format!("{new_family} {subfamily}")
    };

    let mut name_tbl: Name = font
        .name()
        .map_err(|e| format!("Missing name table: {e}"))?
        .to_owned_table();

    for rec in &mut name_tbl.name_record {
        let replacement = match rec.name_id {
            NameId::FAMILY_NAME | NameId::TYPOGRAPHIC_FAMILY_NAME => Some(new_family.clone()),
            NameId::FULL_NAME => Some(full_name.clone()),
            NameId::POSTSCRIPT_NAME => Some(ps_name.clone()),
            NameId::UNIQUE_ID => Some(format!("Afaf;{ps_name}")),
            _ => None,
        };
        if let Some(val) = replacement {
            rec.string = val.into();
        }
    }
    Ok((name_tbl, new_family, subfamily))
}

/// Patch ANY TrueType Arabic SFNT font (static or variable!) with the Afaf symbolic bundle.
pub fn patch_ttf_with_bundle(
    font_bytes: &[u8],
    bundle: &AfafBundle,
    custom_family: Option<&str>,
) -> Result<PatchOutput, String> {
    bundle.validate()?;
    let font = FontRef::new(font_bytes).map_err(|e| format!("Invalid font file: {e}"))?;

    // Currently supports TrueType (glyf/loca) static & variable fonts
    if font.table_data(Tag::new(b"glyf")).is_none() {
        if font.table_data(Tag::new(b"CFF ")).is_some() || font.table_data(Tag::new(b"CFF2")).is_some() {
            return Err("OpenType CFF (.otf) outlines are not yet supported in v0.1 — please use a TrueType (.ttf or .woff2) font.".into());
        }
        return Err("Font is missing a `glyf` table.".into());
    }

    let cmap = font
        .cmap()
        .map_err(|e| format!("Font is missing a valid `cmap` table: {e}"))?;
    let maxp_read = font
        .maxp()
        .map_err(|e| format!("Font is missing `maxp`: {e}"))?;
    let old_num_glyphs = maxp_read.num_glyphs() as usize;

    // 1. Validate Arabic coverage via cmap
    let alphabet_chars = bundle.alphabet_chars();
    let canon_to_idx: HashMap<char, usize> = alphabet_chars
        .iter()
        .enumerate()
        .map(|(i, &c)| (c, i))
        .collect();

    let mut arabic_gid_to_cidx: BTreeMap<GlyphId16, usize> = BTreeMap::new();
    for (ch_str, canon_str) in &bundle.char_to_canon {
        let Some(ch) = ch_str.chars().next() else { continue };
        let Some(canon_ch) = canon_str.chars().next() else { continue };
        let Some(&cidx) = canon_to_idx.get(&canon_ch) else { continue };
        if let Some(gid) = cmap.map_codepoint(ch as u32) {
            let g16 = GlyphId16::try_from(gid).map_err(|_| "GID > 65535")?;
            arabic_gid_to_cidx.entry(g16).or_insert(cidx);
        }
    }
    if arabic_gid_to_cidx.len() < 24 {
        return Err(format!(
            "Font does not appear to support Arabic (only {} Arabic letters found in cmap).",
            arabic_gid_to_cidx.len()
        ));
    }

    let tatweel_gid = cmap
        .map_codepoint(TATWEEL_CP)
        .and_then(|g| GlyphId16::try_from(g).ok());
    let space_gid = cmap
        .map_codepoint(0x0020u32)
        .and_then(|g| GlyphId16::try_from(g).ok());
    let zw_gids: HashSet<GlyphId16> = ZERO_WIDTH_IGNORED_CPS
        .iter()
        .filter_map(|&cp| cmap.map_codepoint(cp).and_then(|g| GlyphId16::try_from(g).ok()))
        .collect();
    let diac_cmap_gids: HashSet<GlyphId16> = DIACRITIC_CPS
        .iter()
        .filter_map(|&cp| cmap.map_codepoint(cp).and_then(|g| GlyphId16::try_from(g).ok()))
        .collect();

    // 2. Read host GSUB (required for Arabic shaping).
    // NOTE: Afaf APPENDS its 5 MarkGlyphSets AFTER any existing host MarkGlyphSets, so the host's
    // GPOS table NEVER needs MarkFilteringSet shifting or re-serialization — GPOS is copied 100% raw!
    let read_gsub: ReadGsub = font
        .gsub()
        .map_err(|e| format!("Arabic font is missing a `GSUB` table: {e}"))?;
    let mut host_gsub: Gsub = read_gsub.to_owned_table();
    let original_lookups = host_gsub.lookup_list.lookups.len();
    let init_to_isol = discover_init_to_isol(&host_gsub, &arabic_gid_to_cidx);

    // 3. Read / initialize host GDEF & classify original glyphs cleanly
    let mut gdef: Gdef = match font.gdef() {
        Ok(rg) => rg.to_owned_table(),
        Err(_) => Gdef::new(None, None, None, None),
    };

    let mut orig_gdef_classes: BTreeMap<GlyphId16, u16> = BTreeMap::new();
    if let Some(gcd) = gdef.glyph_class_def.as_ref() {
        for (g, c) in gcd.iter() {
            if (g.to_u16() as usize) < old_num_glyphs {
                orig_gdef_classes.insert(g, c);
            }
        }
    }
    // Ensure every original glyph has a GDEF class (default 1 = Base, diacritic cmap glyphs -> 3 = Mark if unclassified)
    for g in 0..old_num_glyphs {
        let g16 = GlyphId16::new(g as u16);
        let cur = orig_gdef_classes.get(&g16).copied().unwrap_or(0);
        if cur == 0 {
            let cls = if diac_cmap_gids.contains(&g16) { 3 } else { 1 };
            orig_gdef_classes.insert(g16, cls);
        }
    }

    let orig_base_lig_gids: Vec<GlyphId16> = (0..old_num_glyphs)
        .map(|g| GlyphId16::new(g as u16))
        .filter(|g| matches!(orig_gdef_classes.get(g).copied().unwrap_or(1), 1 | 2))
        .collect();
    let mut orig_mark_gids: Vec<GlyphId16> = (0..old_num_glyphs)
        .map(|g| GlyphId16::new(g as u16))
        .filter(|g| orig_gdef_classes.get(g).copied().unwrap_or(0) == 3)
        .collect();
    for &dg in &diac_cmap_gids {
        if !orig_mark_gids.contains(&dg) {
            orig_mark_gids.push(dg);
        }
    }
    orig_mark_gids.sort_unstable();
    orig_mark_gids.dedup();

    // Detect host stylistic sets colliding with ss01..ss04 (reported in PatchStats for UI transparency)
    let afaf_ss_tags = [Tag::new(b"ss01"), Tag::new(b"ss02"), Tag::new(b"ss03"), Tag::new(b"ss04")];
    let mut host_ss_set: BTreeSet<String> = BTreeSet::new();
    for fr in &host_gsub.feature_list.feature_records {
        if afaf_ss_tags.contains(&fr.feature_tag) {
            host_ss_set.insert(fr.feature_tag.to_string());
        }
    }
    let host_stylistic_sets: Vec<String> = host_ss_set.into_iter().collect();

    // Compute transitive closure of host mark/diacritic glyphs (including ligated diacritics like
    // `shaddaKasraar` that font authors sometimes classify as GDEF Class 1/2!) AND substituted tatweel forms
    // + tatweel-diacritic ligatures (e.g. Vazirmatn `uniFE79` = tatweel + damma, Noto `uni0640.init`,
    // Google Sans `kashidaar.init`, Jomhuria `uni0640.1`, Amiri contextual kashida)!
    let suppressible_mark_gids = discover_host_mark_closure(&host_gsub, &orig_mark_gids);
    let suppressible_mark_set: HashSet<GlyphId16> = suppressible_mark_gids.iter().copied().collect();
    let all_tatweel_gids: Vec<GlyphId16> = if let Some(tg) = tatweel_gid {
        // Compute direct tatweel closure WITHOUT subtracting suppressible_mark_set (fonts like Amiri
        // map `uni0650 -> [uni0650, glyph04883]` which puts Amiri's substituted tatweel in suppressible_mark_set!),
        // then union with combined tatweel+diacritic ligatures (e.g. Vazirmatn `uniFE79`) minus pure marks!
        let mut tat_set: BTreeSet<GlyphId16> = discover_host_mark_closure(&host_gsub, &[tg])
            .into_iter()
            .collect();
        let mut seed = suppressible_mark_gids.clone();
        seed.push(tg);
        for g in discover_host_mark_closure(&host_gsub, &seed) {
            if !suppressible_mark_set.contains(&g) {
                tat_set.insert(g);
            }
        }
        tat_set.into_iter().collect()
    } else {
        vec![]
    };
    let all_tatweel_set: HashSet<GlyphId16> = all_tatweel_gids.iter().copied().collect();
    let mult_prefix_gids = discover_mult_prefix_gids(
        &host_gsub,
        &suppressible_mark_set,
        &arabic_gid_to_cidx,
        space_gid,
        tatweel_gid,
    );
    let lig_to_first = discover_lig_to_first(&host_gsub, &init_to_isol, &suppressible_mark_set);

    // 4. Read hmtx advances for all original glyphs to build adaptive width buckets
    let read_hmtx = font
        .hmtx()
        .map_err(|e| format!("Font is missing `hmtx`: {e}"))?;
    let mut orig_metrics: Vec<LongMetric> = Vec::with_capacity(old_num_glyphs);
    for g in 0..old_num_glyphs {
        let gid = GlyphId::from(g as u16);
        let adv = read_hmtx.advance(gid).unwrap_or(0);
        let lsb = read_hmtx.side_bearing(gid).unwrap_or(0);
        orig_metrics.push(LongMetric::new(adv, lsb));
    }

    let bar_metrics = compute_bar_metrics(&font);
    let base_advs: Vec<u16> = orig_base_lig_gids
        .iter()
        .map(|g| orig_metrics[g.to_u16() as usize].advance)
        .collect();
    let bar_widths = compute_width_buckets(&base_advs, bar_metrics.upm);

    // 5. Allocate new Glyph IDs (Marks first, then Visible Redaction Bars & Star)
    let mut next_gid = old_num_glyphs;
    let mut new_glyf_entries: Vec<Option<SimpleGlyph>> = Vec::new();
    let mut new_hmtx_entries: Vec<LongMetric> = Vec::new();
    let mut new_vmtx_tsbs: Vec<i16> = Vec::new();
    let mut new_glyph_names: Vec<String> = Vec::new();
    let mut gdef_class_map = orig_gdef_classes;

    let mut alloc_mark = |name: String| -> Result<GlyphId16, String> {
        if next_gid >= u16::MAX as usize {
            return Err("Font has too many glyphs (> 65,535 after Afaf injection)".into());
        }
        let g = GlyphId16::new(next_gid as u16);
        next_gid += 1;
        new_glyf_entries.push(None);
        new_hmtx_entries.push(LongMetric::new(0, 0));
        new_vmtx_tsbs.push(0);
        new_glyph_names.push(name);
        gdef_class_map.insert(g, 3);
        Ok(g)
    };

    // Invisible DFA & control marks
    let mut l_marks = Vec::with_capacity(alphabet_chars.len());
    for i in 0..alphabet_chars.len() {
        l_marks.push(alloc_mark(format!("af_l_{i}"))?);
    }
    let n_states = bundle.dfa.num_states;
    let mut q_marks = Vec::with_capacity(n_states);
    for s in 0..n_states {
        q_marks.push(alloc_mark(format!("af_q_{s}"))?);
    }

    let wend = alloc_mark("af_wend".into())?;
    let sep = alloc_mark("af_sep".into())?;
    let tat_mark = alloc_mark("af_tat".into())?;
    let blank = alloc_mark("af_blank".into())?;
    let hide_mark = alloc_mark("af_hide_mk".into())?;

    // Accept class result marks + role-preserving T1 siblings for arbitrary overlapping T1 bigrams!
    let res_t1 = alloc_mark("af_res_t1".into())?;
    let res_t2 = alloc_mark("af_res_t2".into())?;
    let mut res_glyphs: Vec<GlyphId16> = vec![res_t1, res_t2];
    let mut cid_to_res: HashMap<usize, GlyphId16> = HashMap::new();
    let mut role_to_res: HashMap<String, BTreeSet<GlyphId16>> = HashMap::new();
    let mut t1_upgrade: BTreeMap<GlyphId16, GlyphId16> = BTreeMap::new();
    let mut t1_res_glyphs: HashSet<GlyphId16> = HashSet::new();
    role_to_res.entry("T1".into()).or_default().insert(res_t1);
    role_to_res.entry("T2".into()).or_default().insert(res_t2);
    t1_upgrade.insert(res_t1, res_t1);
    t1_upgrade.insert(res_t2, res_t1);
    t1_res_glyphs.insert(res_t1);

    for (cid, cls) in bundle.dfa.accept_classes.iter().enumerate() {
        if cid == 0 {
            continue;
        }
        let g = if cls.len() == 1 && cls[0] == "T1" {
            res_t1
        } else if cls.len() == 1 && cls[0] == "T2" {
            res_t2
        } else {
            let ng = alloc_mark(format!("af_rc_{cid}"))?;
            res_glyphs.push(ng);
            ng
        };
        cid_to_res.insert(cid, g);
        for role in cls {
            role_to_res.entry(role.clone()).or_default().insert(g);
        }
        if cls.iter().any(|s| s == "T1") {
            t1_upgrade.insert(g, g);
            t1_res_glyphs.insert(g);
        } else if g == res_t2 {
            t1_upgrade.insert(g, res_t1);
        } else {
            let g_t1 = alloc_mark(format!("af_rc_{cid}_t1"))?;
            res_glyphs.push(g_t1);
            t1_upgrade.insert(g, g_t1);
            t1_upgrade.insert(g_t1, g_t1);
            t1_res_glyphs.insert(g_t1);
            role_to_res.entry("T1".into()).or_default().insert(g_t1);
            for role in cls {
                if role != "T2" {
                    role_to_res.entry(role.clone()).or_default().insert(g_t1);
                }
            }
        }
    }

    // Positional bad flags surviving into post-shaping clig/ssXX
    let bad_first_t1 = alloc_mark("af_bf_t1".into())?;
    let bad_mid_t1 = alloc_mark("af_bm_t1".into())?;
    let bad_last_t1 = alloc_mark("af_bl_t1".into())?;
    let bad_single_t1 = alloc_mark("af_bs_t1".into())?;

    let bad_first_t2 = alloc_mark("af_bf_t2".into())?;
    let bad_mid_t2 = alloc_mark("af_bm_t2".into())?;
    let bad_last_t2 = alloc_mark("af_bl_t2".into())?;
    let bad_single_t2 = alloc_mark("af_bs_t2".into())?;

    let bad_first_star = alloc_mark("af_bf_st".into())?;
    let bad_mid_star = alloc_mark("af_bm_st".into())?;
    let bad_last_star = alloc_mark("af_bl_st".into())?;
    let bad_single_star = alloc_mark("af_bs_st".into())?;

    let keep_first_bar = alloc_mark("af_kf_bar".into())?;
    let keep_first_star = alloc_mark("af_kf_st".into())?;

    let all_bad_marks = vec![
        bad_first_t1,
        bad_mid_t1,
        bad_last_t1,
        bad_single_t1,
        bad_first_t2,
        bad_mid_t2,
        bad_last_t2,
        bad_single_t2,
        bad_first_star,
        bad_mid_star,
        bad_last_star,
        bad_single_star,
        keep_first_bar,
        keep_first_star,
    ];

    drop(alloc_mark);

    let bar_gid_start = next_gid as u16;
    // Visible redaction bars (4 caps x len(bar_widths)) + 6-point star + matching-metric COLR reset layers
    let mut alloc_visible =
        |name: String, sg: SimpleGlyph, adv: u16, tsb: i16| -> Result<GlyphId16, String> {
            if next_gid >= u16::MAX as usize {
                return Err("Font has too many glyphs (> 65,535 after Afaf injection)".into());
            }
            let g = GlyphId16::new(next_gid as u16);
            let lsb = sg.bbox.x_min;
            next_gid += 1;
            new_glyf_entries.push(Some(sg));
            new_hmtx_entries.push(LongMetric::new(adv, lsb));
            new_vmtx_tsbs.push(tsb);
            new_glyph_names.push(name);
            gdef_class_map.insert(g, 1);
            Ok(g)
        };

    let caps = [
        ("start", CapMode::Start),
        ("mid", CapMode::Mid),
        ("end", CapMode::End),
        ("single", CapMode::Single),
    ];
    let mut bar_gids: HashMap<(CapMode, usize), GlyphId16> = HashMap::new();
    let mut colr_bar_entries: Vec<(GlyphId16, usize)> = Vec::new();
    let mut bar_y_max_by_bucket: Vec<i16> = vec![bar_metrics.y1; bar_widths.len()];
    for (cap_name, cap_mode) in caps {
        for (bi, &w) in bar_widths.iter().enumerate() {
            let sg = make_bar_glyph(w, cap_mode, bar_metrics);
            bar_y_max_by_bucket[bi] = sg.bbox.y_max;
            let g = alloc_visible(format!("af_bar_{cap_name}_{w}"), sg, w, 0)?;
            bar_gids.insert((cap_mode, bi), g);
            colr_bar_entries.push((g, bi));
        }
    }
    let star_sg = make_star_glyph(bar_metrics);
    let star_y_max = star_sg.bbox.y_max;
    let star_gid = alloc_visible("af_star".into(), star_sg, bar_metrics.star_adv, 0)?;

    // OpenType COLR v0 requires every layer glyph to share its base glyph's exact horizontal
    // advance (hmtx) and vertical origin/advance (vmtx). Allocate one centered 0xFFFF reset glyph
    // per bar width bucket plus one for the star, matching both hmtx.advance and yMax + vmtx.tsb.
    let has_existing_colr = font.table_data(Tag::new(b"COLR")).is_some()
        || font.table_data(Tag::new(b"CPAL")).is_some();
    let colr_reset_gids: Option<(Vec<GlyphId16>, GlyphId16)> = if !has_existing_colr {
        let bar_cy = ((bar_metrics.y0 as i32 + bar_metrics.y1 as i32) / 2) as i16;
        let mut bar_resets = Vec::with_capacity(bar_widths.len());
        for (bi, &w) in bar_widths.iter().enumerate() {
            let rsg = make_colr_reset_glyph((w / 2) as i16, bar_cy);
            let tsb = (bar_y_max_by_bucket[bi] as i32 - rsg.bbox.y_max as i32)
                .clamp(i16::MIN as i32, i16::MAX as i32) as i16;
            bar_resets.push(alloc_visible(format!("af_colr_reset_bar_{w}"), rsg, w, tsb)?);
        }
        let star_rsg = make_colr_reset_glyph((bar_metrics.star_adv / 2) as i16, bar_metrics.star_cy);
        let star_tsb = (star_y_max as i32 - star_rsg.bbox.y_max as i32)
            .clamp(i16::MIN as i32, i16::MAX as i32) as i16;
        let star_reset = alloc_visible(
            "af_colr_reset_star".into(),
            star_rsg,
            bar_metrics.star_adv,
            star_tsb,
        )?;
        Some((bar_resets, star_reset))
    } else {
        None
    };

    let added_glyphs = new_glyf_entries.len();
    let total_glyphs = old_num_glyphs + added_glyphs;

    // 6. Build GDEF MarkGlyphSetsDef (APPEND Afaf's 5 sets AFTER host's existing sets so host GSUB & GPOS
    //    MarkFilteringSet indices NEVER change and host GPOS stays 100% raw untouched!)
    let mut mfs_dfa = Vec::new();
    mfs_dfa.extend_from_slice(&l_marks);
    mfs_dfa.extend_from_slice(&q_marks);
    mfs_dfa.push(wend);
    mfs_dfa.push(sep);
    mfs_dfa.extend_from_slice(&res_glyphs);

    let mut mfs_ctx = vec![wend, sep];
    mfs_ctx.extend_from_slice(&res_glyphs);

    let mut mfs_prop = Vec::new();
    mfs_prop.extend_from_slice(&q_marks);
    mfs_prop.extend_from_slice(&l_marks);
    mfs_prop.push(tat_mark);
    mfs_prop.push(wend);
    mfs_prop.push(sep);
    mfs_prop.extend_from_slice(&res_glyphs);
    mfs_prop.extend_from_slice(&all_bad_marks);

    let mfs_bad_only = all_bad_marks.clone();

    let mut mfs_mark_hide = all_bad_marks.clone();
    mfs_mark_hide.push(hide_mark);
    mfs_mark_hide.extend_from_slice(&suppressible_mark_gids);

    let mut all_mfs_covs: Vec<CoverageTable> = Vec::new();
    if let Some(existing_mgs) = gdef.mark_glyph_sets_def.as_ref() {
        for cov in &existing_mgs.coverages {
            all_mfs_covs.push(cov.as_ref().clone());
        }
    }
    let mfs_base = all_mfs_covs.len() as u16;
    let mfs_id_dfa = mfs_base;
    let mfs_id_ctx = mfs_base + 1;
    let mfs_id_prop = mfs_base + 2;
    let mfs_id_bad_only = mfs_base + 3;
    let mfs_id_mark_hide = mfs_base + 4;
    let mfs_id_blank_only = mfs_base + 5;

    let mut mfs_blank_only = vec![blank];
    // Include any glyph emitted in Pass 0a that a host font misclassified as GDEF Mark (e.g. Qahiri `space`!)
    // so `absorb_pre_ligs` sees it directly as component 0 instead of skipping it and merging clusters!
    for &cp in &[
        0x0020u32, 0x00A0, 0x060C, 0x061B, 0x061F, 0x002E, 0x002C, 0x0021, 0x003F, 0x003A,
        0x003B, 0x002D, 0x0028, 0x0029, 0x00AB, 0x00BB, 0x0022, 0x0027, 0x002F, 0x2013, 0x2014,
    ] {
        if let Some(g) = cmap.map_codepoint(cp).and_then(|gid| GlyphId16::try_from(gid).ok()) {
            if gdef_class_map.get(&g) == Some(&3) {
                mfs_blank_only.push(g);
            }
        }
    }
    for &g in arabic_gid_to_cidx.keys() {
        if gdef_class_map.get(&g) == Some(&3) {
            mfs_blank_only.push(g);
        }
    }
    if let Some(tg) = tatweel_gid {
        if gdef_class_map.get(&tg) == Some(&3) {
            mfs_blank_only.push(tg);
        }
    }

    all_mfs_covs.push(make_coverage(mfs_dfa));
    all_mfs_covs.push(make_coverage(mfs_ctx));
    all_mfs_covs.push(make_coverage(mfs_prop));
    all_mfs_covs.push(make_coverage(mfs_bad_only));
    all_mfs_covs.push(make_coverage(mfs_mark_hide));
    all_mfs_covs.push(make_coverage(mfs_blank_only));
    let mfs_id_host_marks_only: Option<u16> = if !orig_mark_gids.is_empty() {
        let id = mfs_base + 6;
        all_mfs_covs.push(make_coverage(orig_mark_gids.iter().copied()));
        Some(id)
    } else {
        None
    };

    gdef.glyph_class_def = Some(make_class_def(&gdef_class_map)).into();
    gdef.mark_glyph_sets_def = Some(MarkGlyphSets::new(all_mfs_covs)).into();

    // Shield host lookups that inspect all marks (LookupFlag=0) from Afaf's surviving redaction marks
    shield_host_lookups_from_afaf_marks(&mut host_gsub, mfs_id_host_marks_only);

    // 7. Build Pre-Shaping GSUB Lookups (Pass 0..Pass 3)
    let mut pre_lookups: Vec<SubstitutionLookup> = Vec::new();
    let mut ccmp_main: Vec<u16> = Vec::new();

    let add_helper = |pre: &mut Vec<SubstitutionLookup>, lk: SubstitutionLookup| -> u16 {
        let idx = pre.len() as u16;
        pre.push(lk);
        idx
    };
    let add_ccmp = |pre: &mut Vec<SubstitutionLookup>,
                    ccmp: &mut Vec<u16>,
                    lk: SubstitutionLookup|
     -> u16 {
        let idx = pre.len() as u16;
        pre.push(lk);
        ccmp.push(idx);
        idx
    };

    // PASS 0a: Emit canonical shadow marks on Arabic letters, TAT_MARK on tatweel, SEP on non-Arabic bases & spaces!
    let mut p0_map: BTreeMap<GlyphId16, Vec<GlyphId16>> = BTreeMap::new();
    for (&g, &cidx) in &arabic_gid_to_cidx {
        p0_map.insert(g, vec![g, l_marks[cidx]]);
    }
    if let Some(tg) = tatweel_gid {
        p0_map.insert(tg, vec![tg, tat_mark]);
    }
    // Explicitly force space & common delimiters to emit SEP even if a font misclassified them as GDEF Mark (e.g. Qahiri!)
    // Keep their original GDEF class untouched so host GPOS kerning remains 100% bit-for-bit identical!
    let explicit_delims: &[u32] = &[
        0x0020, 0x00A0, 0x0009, 0x060C, 0x061B, 0x061F, 0x0021, 0x002C, 0x002E, 0x003A,
        0x003B, 0x003F, 0x0028, 0x0029, 0x0022, 0x0027, 0x002D, 0x002F, 0x00AB, 0x00BB,
        0x2013, 0x2014,
    ];
    for &cp in explicit_delims {
        if let Some(g) = cmap.map_codepoint(cp).and_then(|gid| GlyphId16::try_from(gid).ok()) {
            if !p0_map.contains_key(&g) && g.to_u16() != 0 {
                p0_map.insert(g, vec![g, sep]);
            }
        }
    }

    for &g in &orig_base_lig_gids {
        if g.to_u16() == 0 {
            continue;
        }
        if p0_map.contains_key(&g) || zw_gids.contains(&g) || diac_cmap_gids.contains(&g) {
            continue;
        }
        p0_map.insert(g, vec![g, sep]);
    }
    add_ccmp(
        &mut pre_lookups,
        &mut ccmp_main,
        make_mult_ext_lookup(&p0_map, LookupFlag::empty(), None),
    );

    // PASS 0b: Insert Q[start_state] before first letter of every word [MFS 0]
    let start_q = q_marks[bundle.dfa.start_state];
    let prepend_q0_map: BTreeMap<GlyphId16, Vec<GlyphId16>> = l_marks
        .iter()
        .map(|&lm| (lm, vec![start_q, lm]))
        .collect();
    let lk_prepend_q0 = add_helper(
        &mut pre_lookups,
        make_mult_lookup(&prepend_q0_map, LookupFlag::empty(), None),
    );
    let l_cls_1: BTreeMap<GlyphId16, u16> = l_marks.iter().map(|&g| (g, 1)).collect();
    let mut wstart_rules: BTreeMap<u16, Vec<ChainRule>> = BTreeMap::new();
    wstart_rules.insert(
        1,
        vec![
            (vec![1], vec![], vec![], vec![]),
            (vec![], vec![], vec![], vec![(0, lk_prepend_q0)]),
        ],
    );
    add_ccmp(
        &mut pre_lookups,
        &mut ccmp_main,
        build_chunked_chain_ext_lookup(
            &l_cls_1,
            &l_cls_1,
            &BTreeMap::new(),
            &wstart_rules,
            flag_ignore_bases_liga_mfs(),
            Some(mfs_id_dfa),
            42000,
        ),
    );

    // PASS 0c: Append WEND after last letter of every word [MFS DFA]
    let append_wend_map: BTreeMap<GlyphId16, Vec<GlyphId16>> =
        l_marks.iter().map(|&lm| (lm, vec![lm, wend])).collect();
    let lk_append_wend = add_helper(
        &mut pre_lookups,
        make_mult_lookup(&append_wend_map, LookupFlag::empty(), None),
    );
    let mut wend_rules: BTreeMap<u16, Vec<ChainRule>> = BTreeMap::new();
    wend_rules.insert(
        1,
        vec![
            (vec![], vec![], vec![1], vec![]),
            (vec![], vec![], vec![], vec![(0, lk_append_wend)]),
        ],
    );
    add_ccmp(
        &mut pre_lookups,
        &mut ccmp_main,
        build_chunked_chain_ext_lookup(
            &l_cls_1,
            &BTreeMap::new(),
            &l_cls_1,
            &wend_rules,
            flag_ignore_bases_liga_mfs(),
            Some(mfs_id_dfa),
            42000,
        ),
    );

    // PASS 1: Hopcroft-minimized sparse DFA in ONE forward pass [MFS 0]
    let (bins, state_to_bin) = pack_dfa_target_bins(bundle);
    let mut bin_lks: Vec<u16> = Vec::with_capacity(bins.len());
    for b in &bins {
        let m: BTreeMap<GlyphId16, GlyphId16> = b
            .iter()
            .map(|(&c, &t)| (l_marks[c], q_marks[t]))
            .collect();
        bin_lks.push(add_helper(
            &mut pre_lookups,
            make_single_lookup(&m, LookupFlag::empty(), None),
        ));
    }

    let dfa_inp: BTreeMap<GlyphId16, u16> = l_marks
        .iter()
        .enumerate()
        .map(|(c, &g)| (g, (c + 1) as u16))
        .collect();
    let dfa_bt: BTreeMap<GlyphId16, u16> = q_marks
        .iter()
        .enumerate()
        .map(|(s, &g)| (g, (s + 1) as u16))
        .collect();
    let mut dfa_buckets: BTreeMap<u16, Vec<ChainRule>> = BTreeMap::new();
    for &[s, c, nxt] in &bundle.dfa.transitions {
        let lk = bin_lks[state_to_bin[&nxt]];
        dfa_buckets
            .entry((c + 1) as u16)
            .or_default()
            .push((vec![(s + 1) as u16], vec![], vec![], vec![(0, lk)]));
    }
    add_ccmp(
        &mut pre_lookups,
        &mut ccmp_main,
        build_chunked_chain_ext_lookup(
            &dfa_inp,
            &dfa_bt,
            &BTreeMap::new(),
            &dfa_buckets,
            flag_ignore_bases_liga_mfs(),
            Some(mfs_id_dfa),
            40000,
        ),
    );

    // PASS 1b: Terminal Evaluation at WEND [MFS DFA]
    let mut res_lks: HashMap<GlyphId16, u16> = HashMap::new();
    for &rg in &res_glyphs {
        let mut m = BTreeMap::new();
        m.insert(wend, rg);
        res_lks.insert(
            rg,
            add_helper(&mut pre_lookups, make_single_lookup(&m, LookupFlag::empty(), None)),
        );
    }
    let mut term_buckets: BTreeMap<u16, Vec<ChainRule>> = BTreeMap::new();
    let mut accept_pairs: Vec<(usize, usize)> = bundle
        .dfa
        .accept_states
        .iter()
        .filter_map(|(k, &cid)| k.parse::<usize>().ok().map(|s| (s, cid)))
        .collect();
    accept_pairs.sort_unstable();
    for (s, cid) in accept_pairs {
        if let Some(&rg) = cid_to_res.get(&cid) {
            term_buckets.entry(1).or_default().push((
                vec![(s + 1) as u16],
                vec![],
                vec![],
                vec![(0, res_lks[&rg])],
            ));
        }
    }
    let wend_cls: BTreeMap<GlyphId16, u16> = [(wend, 1)].into_iter().collect();
    add_ccmp(
        &mut pre_lookups,
        &mut ccmp_main,
        build_chunked_chain_ext_lookup(
            &wend_cls,
            &dfa_bt,
            &BTreeMap::new(),
            &term_buckets,
            flag_ignore_bases_liga_mfs(),
            Some(mfs_id_dfa),
            40000,
        ),
    );

    // PASS 2: Cross-word context pass [MFS CTX]
    // 2a: Collapse consecutive SEPs -> BLANK
    let lk_sep_blank = add_helper(
        &mut pre_lookups,
        make_single_lookup(&[(sep, blank)].into_iter().collect(), LookupFlag::empty(), None),
    );
    let sep_cls: BTreeMap<GlyphId16, u16> = [(sep, 1)].into_iter().collect();
    let mut sep_rules: BTreeMap<u16, Vec<ChainRule>> = BTreeMap::new();
    sep_rules.insert(1, vec![(vec![1], vec![], vec![], vec![(0, lk_sep_blank)])]);
    add_ccmp(
        &mut pre_lookups,
        &mut ccmp_main,
        build_chunked_chain_ext_lookup(
            &sep_cls,
            &sep_cls,
            &BTreeMap::new(),
            &sep_rules,
            flag_ignore_bases_liga_mfs(),
            Some(mfs_id_ctx),
            40000,
        ),
    );

    // 2b: Multi-word bigram rules with role-preserving T1 promotion + 1-glyph LookAhead/Backtrack!
    //     Handles arbitrary overlapping 3+ word chains (`يلعن أخت الكلب`, `سكس نيك أمك`, `يا ملعون أبوك`)
    //     without consuming shared context roles or downgrading existing T1 words (`أنت وسخة`)!
    let lk_promote_t1 = add_helper(
        &mut pre_lookups,
        make_single_lookup(&t1_upgrade, LookupFlag::empty(), None),
    );
    let lk_promote_t2 = add_helper(
        &mut pre_lookups,
        make_single_lookup(
            &res_glyphs
                .iter()
                .filter(|g| !t1_res_glyphs.contains(g))
                .map(|&g| (g, res_t2))
                .collect(),
            LookupFlag::empty(),
            None,
        ),
    );
    let lk_any_safe = add_helper(
        &mut pre_lookups,
        make_single_lookup(
            &res_glyphs.iter().map(|&g| (g, wend)).collect(),
            LookupFlag::empty(),
            None,
        ),
    );

    let mut p2_cls: BTreeMap<GlyphId16, u16> = BTreeMap::new();
    p2_cls.insert(sep, 1);
    for (i, &rg) in res_glyphs.iter().enumerate() {
        p2_cls.insert(rg, (i + 2) as u16);
    }

    let safe_rules: Vec<&[String; 4]> = bundle
        .multi_word_rules
        .iter()
        .filter(|r| r[2] == "SAFE" || r[3] == "SAFE")
        .collect();
    let t1_rules: Vec<&[String; 4]> = bundle
        .multi_word_rules
        .iter()
        .filter(|r| (r[2] == "T1" || r[3] == "T1") && !(r[2] == "SAFE" || r[3] == "SAFE"))
        .collect();
    let t2_rules: Vec<&[String; 4]> = bundle
        .multi_word_rules
        .iter()
        .filter(|r| !(r[2] == "SAFE" || r[3] == "SAFE" || r[2] == "T1" || r[3] == "T1"))
        .collect();

    let mut n_p2_rules = 0usize;

    // Stage 1: SAFE rescues ([g1, SEP, g2] -> WEND)
    let mut safe_buckets: BTreeMap<u16, Vec<ChainRule>> = BTreeMap::new();
    let mut seen_safe: HashSet<(GlyphId16, GlyphId16)> = HashSet::new();
    for [r1, r2, o1, o2] in safe_rules {
        let Some(gset1) = role_to_res.get(r1) else { continue };
        let Some(gset2) = role_to_res.get(r2) else { continue };
        for &g1 in gset1 {
            for &g2 in gset2 {
                if !seen_safe.insert((g1, g2)) {
                    continue;
                }
                let mut acts = Vec::new();
                if o1 == "SAFE" {
                    acts.push((0u16, lk_any_safe));
                }
                if o2 == "SAFE" {
                    acts.push((2u16, lk_any_safe));
                }
                if !acts.is_empty() {
                    safe_buckets.entry(p2_cls[&g1]).or_default().push((
                        vec![],
                        vec![1, p2_cls[&g2]],
                        vec![],
                        acts,
                    ));
                    n_p2_rules += 1;
                }
            }
        }
    }
    if !safe_buckets.is_empty() {
        add_ccmp(
            &mut pre_lookups,
            &mut ccmp_main,
            build_chunked_chain_ext_lookup(
                &p2_cls,
                &BTreeMap::new(),
                &BTreeMap::new(),
                &safe_buckets,
                flag_ignore_bases_liga_mfs(),
                Some(mfs_id_ctx),
                40000,
            ),
        );
    }

    // Stage 2A: T1 word-1 promotion via LookAhead (`Input=[g1], LookAhead=[SEP, g2] -> t1_upgrade[g1]`)
    let mut t1a_buckets: BTreeMap<u16, Vec<ChainRule>> = BTreeMap::new();
    let mut seen_t1a: HashSet<(GlyphId16, GlyphId16)> = HashSet::new();
    for [r1, r2, o1, _] in &t1_rules {
        if o1 != "T1" {
            continue;
        }
        let Some(gset1) = role_to_res.get(r1) else { continue };
        let Some(gset2) = role_to_res.get(r2) else { continue };
        for &g1 in gset1 {
            if t1_res_glyphs.contains(&g1) {
                continue;
            }
            for &g2 in gset2 {
                if !seen_t1a.insert((g1, g2)) {
                    continue;
                }
                t1a_buckets.entry(p2_cls[&g1]).or_default().push((
                    vec![],
                    vec![],
                    vec![1, p2_cls[&g2]],
                    vec![(0u16, lk_promote_t1)],
                ));
                n_p2_rules += 1;
            }
        }
    }
    if !t1a_buckets.is_empty() {
        add_ccmp(
            &mut pre_lookups,
            &mut ccmp_main,
            build_chunked_chain_ext_lookup(
                &p2_cls,
                &BTreeMap::new(),
                &p2_cls,
                &t1a_buckets,
                flag_ignore_bases_liga_mfs(),
                Some(mfs_id_ctx),
                40000,
            ),
        );
    }

    // Stage 2B: T1 word-2 promotion via Backtrack (`Backtrack=[SEP, g1], Input=[g2] -> t1_upgrade[g2]`)
    let mut t1b_buckets: BTreeMap<u16, Vec<ChainRule>> = BTreeMap::new();
    let mut seen_t1b: HashSet<(GlyphId16, GlyphId16)> = HashSet::new();
    for [r1, r2, _, o2] in &t1_rules {
        if o2 != "T1" {
            continue;
        }
        let Some(gset1) = role_to_res.get(r1) else { continue };
        let Some(gset2) = role_to_res.get(r2) else { continue };
        for &g1 in gset1 {
            for &g2 in gset2 {
                if t1_res_glyphs.contains(&g2) || !seen_t1b.insert((g1, g2)) {
                    continue;
                }
                t1b_buckets.entry(p2_cls[&g2]).or_default().push((
                    vec![1, p2_cls[&g1]],
                    vec![],
                    vec![],
                    vec![(0u16, lk_promote_t1)],
                ));
                n_p2_rules += 1;
            }
        }
    }
    if !t1b_buckets.is_empty() {
        add_ccmp(
            &mut pre_lookups,
            &mut ccmp_main,
            build_chunked_chain_ext_lookup(
                &p2_cls,
                &p2_cls,
                &BTreeMap::new(),
                &t1b_buckets,
                flag_ignore_bases_liga_mfs(),
                Some(mfs_id_ctx),
                40000,
            ),
        );
    }

    // Stage 3: T2 rules (only promote non-T1 glyphs; never downgrade T1!)
    let mut t2a_buckets: BTreeMap<u16, Vec<ChainRule>> = BTreeMap::new();
    let mut t2b_buckets: BTreeMap<u16, Vec<ChainRule>> = BTreeMap::new();
    let mut seen_t2a: HashSet<(GlyphId16, GlyphId16)> = HashSet::new();
    let mut seen_t2b: HashSet<(GlyphId16, GlyphId16)> = HashSet::new();
    for [r1, r2, o1, o2] in t2_rules {
        let Some(gset1) = role_to_res.get(r1) else { continue };
        let Some(gset2) = role_to_res.get(r2) else { continue };
        for &g1 in gset1 {
            for &g2 in gset2 {
                if o1 == "T2" && !t1_res_glyphs.contains(&g1) && seen_t2a.insert((g1, g2)) {
                    t2a_buckets.entry(p2_cls[&g1]).or_default().push((
                        vec![],
                        vec![],
                        vec![1, p2_cls[&g2]],
                        vec![(0u16, lk_promote_t2)],
                    ));
                    n_p2_rules += 1;
                }
                if o2 == "T2" && !t1_res_glyphs.contains(&g2) && seen_t2b.insert((g1, g2)) {
                    t2b_buckets.entry(p2_cls[&g2]).or_default().push((
                        vec![1, p2_cls[&g1]],
                        vec![],
                        vec![],
                        vec![(0u16, lk_promote_t2)],
                    ));
                    n_p2_rules += 1;
                }
            }
        }
    }
    if !t2a_buckets.is_empty() {
        add_ccmp(
            &mut pre_lookups,
            &mut ccmp_main,
            build_chunked_chain_ext_lookup(
                &p2_cls,
                &BTreeMap::new(),
                &p2_cls,
                &t2a_buckets,
                flag_ignore_bases_liga_mfs(),
                Some(mfs_id_ctx),
                40000,
            ),
        );
    }
    if !t2b_buckets.is_empty() {
        add_ccmp(
            &mut pre_lookups,
            &mut ccmp_main,
            build_chunked_chain_ext_lookup(
                &p2_cls,
                &p2_cls,
                &BTreeMap::new(),
                &t2b_buckets,
                flag_ignore_bases_liga_mfs(),
                Some(mfs_id_ctx),
                40000,
            ),
        );
    }

    // 2c: Collapse multi-role result glyphs (and role-preserving T1 siblings) to RES_T1/RES_T2/WEND
    let t2_role_set = role_to_res.get("T2");
    let mut collapse_map: BTreeMap<GlyphId16, GlyphId16> = BTreeMap::new();
    for &g in &res_glyphs {
        if g == res_t1 || g == res_t2 {
            continue;
        }
        let tgt = if t1_res_glyphs.contains(&g) {
            res_t1
        } else if t2_role_set.map(|s| s.contains(&g)).unwrap_or(false) {
            res_t2
        } else {
            wend
        };
        collapse_map.insert(g, tgt);
    }
    if !collapse_map.is_empty() {
        add_ccmp(
            &mut pre_lookups,
            &mut ccmp_main,
            make_single_lookup(&collapse_map, LookupFlag::empty(), None),
        );
    }

    // PASS 3: ReverseChainSingleSubst backward propagation + FIRST/MID/LAST/SINGLE tagging [MFS 2]
    let mut prop_t1: BTreeMap<GlyphId16, GlyphId16> = BTreeMap::new();
    let mut prop_t2: BTreeMap<GlyphId16, GlyphId16> = BTreeMap::new();
    for (s, &g) in q_marks.iter().enumerate() {
        if s != bundle.dfa.start_state {
            prop_t1.insert(g, bad_mid_t1);
            prop_t2.insert(g, bad_mid_t2);
        }
    }
    for &g in l_marks.iter().chain(std::iter::once(&tat_mark)) {
        prop_t1.insert(g, bad_mid_t1);
        prop_t2.insert(g, bad_mid_t2);
    }
    add_ccmp(
        &mut pre_lookups,
        &mut ccmp_main,
        make_rev8_lookup(
            &prop_t1,
            &[res_t1, bad_mid_t1],
            flag_ignore_bases_liga_mfs(),
            Some(mfs_id_prop),
        ),
    );
    add_ccmp(
        &mut pre_lookups,
        &mut ccmp_main,
        make_rev8_lookup(
            &prop_t2,
            &[res_t2, bad_mid_t2],
            flag_ignore_bases_liga_mfs(),
            Some(mfs_id_prop),
        ),
    );

    // 3b: Positional cap tagging
    let lk_m1_single = add_helper(
        &mut pre_lookups,
        make_single_lookup(&[(bad_mid_t1, bad_single_t1)].into_iter().collect(), LookupFlag::empty(), None),
    );
    let lk_m1_first = add_helper(
        &mut pre_lookups,
        make_single_lookup(&[(bad_mid_t1, bad_first_t1)].into_iter().collect(), LookupFlag::empty(), None),
    );
    let lk_m1_last = add_helper(
        &mut pre_lookups,
        make_single_lookup(&[(bad_mid_t1, bad_last_t1)].into_iter().collect(), LookupFlag::empty(), None),
    );
    let lk_m2_single = add_helper(
        &mut pre_lookups,
        make_single_lookup(&[(bad_mid_t2, bad_single_t2)].into_iter().collect(), LookupFlag::empty(), None),
    );
    let lk_m2_first = add_helper(
        &mut pre_lookups,
        make_single_lookup(&[(bad_mid_t2, bad_first_t2)].into_iter().collect(), LookupFlag::empty(), None),
    );
    let lk_m2_last = add_helper(
        &mut pre_lookups,
        make_single_lookup(&[(bad_mid_t2, bad_last_t2)].into_iter().collect(), LookupFlag::empty(), None),
    );

    let pos_inp: BTreeMap<GlyphId16, u16> = [(bad_mid_t1, 1), (bad_mid_t2, 2)].into_iter().collect();
    let pos_bt: BTreeMap<GlyphId16, u16> = [(start_q, 1)].into_iter().collect();
    let pos_la: BTreeMap<GlyphId16, u16> = [(res_t1, 1), (res_t2, 2)].into_iter().collect();
    let mut pos_rules: BTreeMap<u16, Vec<ChainRule>> = BTreeMap::new();
    pos_rules.insert(
        1,
        vec![
            (vec![1], vec![], vec![1], vec![(0, lk_m1_single)]),
            (vec![1], vec![], vec![], vec![(0, lk_m1_first)]),
            (vec![], vec![], vec![1], vec![(0, lk_m1_last)]),
        ],
    );
    pos_rules.insert(
        2,
        vec![
            (vec![1], vec![], vec![2], vec![(0, lk_m2_single)]),
            (vec![1], vec![], vec![], vec![(0, lk_m2_first)]),
            (vec![], vec![], vec![2], vec![(0, lk_m2_last)]),
        ],
    );
    add_ccmp(
        &mut pre_lookups,
        &mut ccmp_main,
        build_chunked_chain_ext_lookup(
            &pos_inp,
            &pos_bt,
            &pos_la,
            &pos_rules,
            flag_ignore_bases_liga_mfs(),
            Some(mfs_id_prop),
            40000,
        ),
    );

    // 3c: Pre-shaping cleanup: collapse unused internal DFA/boundary marks -> `blank` (SingleSubst),
    //     then absorb all `blank`s via spec-compliant Type 4 LigatureSubst (`[g, blank+] -> g`, MFS blank_only).
    //     Avoids OpenType-prohibited MultipleSubst `glyphCount == 0` deletions AND keeps clean words
    //     free of extra marks before host ccmp/init/medi/fina/rlig/calt/GPOS.
    let mut dead_pre_map: BTreeMap<GlyphId16, GlyphId16> = BTreeMap::new();
    for &g in q_marks
        .iter()
        .chain(l_marks.iter())
        .chain([tat_mark, wend, sep].iter())
        .chain(res_glyphs.iter())
    {
        dead_pre_map.insert(g, blank);
    }
    add_ccmp(
        &mut pre_lookups,
        &mut ccmp_main,
        make_single_ext_lookup(&dead_pre_map, LookupFlag::empty(), None),
    );
    let mut absorb_pre_ligs: BTreeMap<GlyphId16, Vec<(Vec<GlyphId16>, GlyphId16)>> = BTreeMap::new();
    for &g in p0_map.keys() {
        absorb_pre_ligs.insert(
            g,
            vec![
                (vec![blank, blank, blank], g),
                (vec![blank, blank], g),
                (vec![blank], g),
            ],
        );
    }
    add_ccmp(
        &mut pre_lookups,
        &mut ccmp_main,
        make_lig_ext_lookup(&absorb_pre_ligs, flag_mfs_only(), Some(mfs_id_blank_only)),
    );

    // 8. Shift host GSUB lookups & prepend pre_lookups!
    let pre_count = pre_lookups.len() as u16;
    shift_gsub_lookups(&mut host_gsub, pre_count);
    let mut merged_lookups: Vec<_> = pre_lookups.into_iter().map(Into::into).collect();
    merged_lookups.extend(std::mem::take(&mut host_gsub.lookup_list.lookups));
    host_gsub.lookup_list.lookups = merged_lookups;

    wire_feature_everywhere(&mut host_gsub, Tag::new(b"ccmp"), &ccmp_main, true);

    // 9. Post-Shaping Stage (LookupListIndex order: ss04 -> ss01 -> ss02 -> ss03 -> clig!)
    let add_post = |gsub: &mut Gsub, lk: SubstitutionLookup| -> u16 {
        let idx = gsub.lookup_list.lookups.len() as u16;
        gsub.lookup_list.lookups.push(lk.into());
        idx
    };

    // ss04: Reveal / Raw Host Font
    let lk_ss04 = add_post(
        &mut host_gsub,
        make_single_lookup(
            &all_bad_marks.iter().map(|&g| (g, blank)).collect(),
            LookupFlag::empty(),
            None,
        ),
    );

    // ss01: Strict / Family Mode
    let lk_ss01 = add_post(
        &mut host_gsub,
        make_single_lookup(
            &[
                (bad_first_t2, bad_first_t1),
                (bad_mid_t2, bad_mid_t1),
                (bad_last_t2, bad_last_t1),
                (bad_single_t2, bad_single_t1),
            ]
            .into_iter()
            .collect(),
            LookupFlag::empty(),
            None,
        ),
    );

    // ss02: Stars Mode
    let lk_ss02 = add_post(
        &mut host_gsub,
        make_single_lookup(
            &[
                (bad_first_t1, bad_first_star),
                (bad_mid_t1, bad_mid_star),
                (bad_last_t1, bad_last_star),
                (bad_single_t1, bad_single_star),
            ]
            .into_iter()
            .collect(),
            LookupFlag::empty(),
            None,
        ),
    );

    // ss03: First-Letter Hint Mode (ordered: keep first -> promote 2nd letter right cap!)
    let lk_ss03_a = add_post(
        &mut host_gsub,
        make_single_lookup(
            &[
                (bad_first_t1, keep_first_bar),
                (bad_first_star, keep_first_star),
            ]
            .into_iter()
            .collect(),
            LookupFlag::empty(),
            None,
        ),
    );
    let lk_ss03_cap_mid = add_post(
        &mut host_gsub,
        make_single_lookup(
            &[(bad_mid_t1, bad_first_t1), (bad_last_t1, bad_single_t1)]
                .into_iter()
                .collect(),
            LookupFlag::empty(),
            None,
        ),
    );
    let ss03_inp: BTreeMap<GlyphId16, u16> = [(bad_mid_t1, 1), (bad_last_t1, 2)].into_iter().collect();
    let ss03_bt: BTreeMap<GlyphId16, u16> = [(keep_first_bar, 1)].into_iter().collect();
    let mut ss03_rules: BTreeMap<u16, Vec<ChainRule>> = BTreeMap::new();
    ss03_rules.insert(1, vec![(vec![1], vec![], vec![], vec![(0, lk_ss03_cap_mid)])]);
    ss03_rules.insert(2, vec![(vec![1], vec![], vec![], vec![(0, lk_ss03_cap_mid)])]);
    let lk_ss03_b = add_post(
        &mut host_gsub,
        build_chunked_chain_ext_lookup(
            &ss03_inp,
            &ss03_bt,
            &BTreeMap::new(),
            &ss03_rules,
            flag_ignore_bases_liga_mfs(),
            Some(mfs_id_bad_only),
            40000,
        ),
    );

    // clig (ON by default!): Ligature cap fix, mark suppression, tatweel hide, first-letter isol, bars/stars, cleanup
    let mut clig_lks: Vec<u16> = Vec::new();

    // 5a: Ligature end-cap normalization (when a font's rlig merges 2 letters into 1 ligature!)
    let lk_lig_to_last = add_post(
        &mut host_gsub,
        make_single_lookup(
            &[(bad_mid_t1, bad_last_t1), (bad_first_t1, bad_single_t1)]
                .into_iter()
                .collect(),
            LookupFlag::empty(),
            None,
        ),
    );
    let lig_inp: BTreeMap<GlyphId16, u16> = [(bad_mid_t1, 1), (bad_first_t1, 2)].into_iter().collect();
    let lig_la: BTreeMap<GlyphId16, u16> = [(bad_last_t1, 1)].into_iter().collect();
    let mut lig_rules: BTreeMap<u16, Vec<ChainRule>> = BTreeMap::new();
    lig_rules.insert(1, vec![(vec![], vec![], vec![1], vec![(0, lk_lig_to_last)])]);
    lig_rules.insert(2, vec![(vec![], vec![], vec![1], vec![(0, lk_lig_to_last)])]);
    clig_lks.push(add_post(
        &mut host_gsub,
        build_chunked_chain_ext_lookup(
            &lig_inp,
            &BTreeMap::new(),
            &lig_la,
            &lig_rules,
            LookupFlag::empty(),
            None,
            40000,
        ),
    ));

    // 5b-pre: Collapse interior AND trailing censored tatweels (all host substituted forms like
    //         `uni0640.init`, `kashidaar.init`, `uni0640.1`!) -> BLANK BEFORE diacritic suppression!
    let active_redact_marks = vec![
        bad_first_t1,
        bad_mid_t1,
        bad_last_t1,
        bad_single_t1,
        bad_first_star,
        bad_mid_star,
        bad_last_star,
        bad_single_star,
    ];
    let trailing_end_marks = [bad_last_t1, bad_single_t1, bad_last_star, bad_single_star];
    if !all_tatweel_gids.is_empty() {
        let lk_tat_blank = add_post(
            &mut host_gsub,
            make_single_ext_lookup(
                &all_tatweel_gids.iter().map(|&g| (g, blank)).collect(),
                LookupFlag::empty(),
                None,
            ),
        );
        let tat_inp: BTreeMap<GlyphId16, u16> = all_tatweel_gids.iter().map(|&g| (g, 1)).collect();
        let tat_bt: BTreeMap<GlyphId16, u16> = trailing_end_marks.iter().map(|&g| (g, 1)).collect();
        let tat_la: BTreeMap<GlyphId16, u16> = active_redact_marks.iter().map(|&g| (g, 1)).collect();
        let mut tat_rules: BTreeMap<u16, Vec<ChainRule>> = BTreeMap::new();
        tat_rules.insert(
            1,
            vec![
                (vec![], vec![], vec![1], vec![(0, lk_tat_blank)]),
                (vec![1], vec![], vec![], vec![(0, lk_tat_blank)]),
            ],
        );
        clig_lks.push(add_post(
            &mut host_gsub,
            build_chunked_chain_ext_lookup(
                &tat_inp,
                &tat_bt,
                &tat_la,
                &tat_rules,
                flag_mfs_only(),
                Some(mfs_id_bad_only),
                40000,
            ),
        ));
    }

    // 5b: Forward + Backward harakat, decomposed-hamza, AND ligated-diacritic suppression (e.g. Changa shaddaKasraar!)
    let mut lk_mk_hide_helper: Option<u16> = None;
    if !suppressible_mark_gids.is_empty() {
        let hide_map: BTreeMap<GlyphId16, GlyphId16> =
            suppressible_mark_gids.iter().map(|&g| (g, hide_mark)).collect();
        let lk_mk_hide = add_post(
            &mut host_gsub,
            make_single_ext_lookup(&hide_map, LookupFlag::empty(), None),
        );
        lk_mk_hide_helper = Some(lk_mk_hide);
        let mk_inp: BTreeMap<GlyphId16, u16> = suppressible_mark_gids.iter().map(|&g| (g, 1)).collect();
        let mut mk_bt: BTreeMap<GlyphId16, u16> =
            active_redact_marks.iter().map(|&g| (g, 1)).collect();
        mk_bt.insert(hide_mark, 1);
        let mut mk_rules: BTreeMap<u16, Vec<ChainRule>> = BTreeMap::new();
        mk_rules.insert(1, vec![(vec![1], vec![], vec![], vec![(0, lk_mk_hide)])]);
        clig_lks.push(add_post(
            &mut host_gsub,
            build_chunked_chain_ext_lookup(
                &mk_inp,
                &mk_bt,
                &BTreeMap::new(),
                &mk_rules,
                flag_mfs_only(),
                Some(mfs_id_mark_hide),
                40000,
            ),
        ));

        let mut rev_la = active_redact_marks.clone();
        rev_la.push(hide_mark);
        clig_lks.push(add_post(
            &mut host_gsub,
            make_rev8_lookup(&hide_map, &rev_la, flag_mfs_only(), Some(mfs_id_mark_hide)),
        ));
    }

    // 5d: First-letter hint (ss03):
    //     (i) If a host ligature merged letter 1 + letter 2 (e.g. IBM Plex/Alexandria `شر` -> `uniFD0D`),
    //         decompose it back to `[isolated_letter_1, bar_start/bar_single/star]` so ONLY 1 letter is exposed!
    //     (ii) Otherwise convert `X.init -> X` (isolated).
    if !lig_to_first.is_empty() {
        let mut lig_bar_start_map: BTreeMap<GlyphId16, Vec<GlyphId16>> = BTreeMap::new();
        let mut lig_bar_single_map: BTreeMap<GlyphId16, Vec<GlyphId16>> = BTreeMap::new();
        let mut lig_star_map: BTreeMap<GlyphId16, Vec<GlyphId16>> = BTreeMap::new();
        for (&lig_g, &first_isol) in &lig_to_first {
            let lig_adv = orig_metrics[lig_g.to_u16() as usize].advance;
            let f_adv = orig_metrics[first_isol.to_u16() as usize].advance;
            let rem_adv = lig_adv.saturating_sub(f_adv).max(bar_widths[0]);
            let bi = bar_widths
                .iter()
                .enumerate()
                .min_by_key(|(_, &bw)| (bw as i32 - rem_adv as i32).abs())
                .map(|(i, _)| i)
                .unwrap_or(0);
            lig_bar_start_map.insert(lig_g, vec![first_isol, bar_gids[&(CapMode::Start, bi)]]);
            lig_bar_single_map.insert(lig_g, vec![first_isol, bar_gids[&(CapMode::Single, bi)]]);
            lig_star_map.insert(lig_g, vec![first_isol, star_gid]);
        }
        let lk_lig_bar_start = add_post(
            &mut host_gsub,
            make_mult_ext_lookup(&lig_bar_start_map, LookupFlag::empty(), None),
        );
        let lk_lig_bar_single = add_post(
            &mut host_gsub,
            make_mult_ext_lookup(&lig_bar_single_map, LookupFlag::empty(), None),
        );
        let lk_lig_star = add_post(
            &mut host_gsub,
            make_mult_ext_lookup(&lig_star_map, LookupFlag::empty(), None),
        );
        let kfl_inp: BTreeMap<GlyphId16, u16> = lig_to_first.keys().map(|&g| (g, 1)).collect();
        let kfl_la: BTreeMap<GlyphId16, u16> = [
            (keep_first_bar, 1),
            (bad_first_t1, 2),
            (bad_mid_t1, 2),
            (bad_single_t1, 3),
            (bad_last_t1, 3),
            (keep_first_star, 4),
            (bad_first_star, 5),
            (bad_mid_star, 5),
            (bad_last_star, 5),
            (bad_single_star, 5),
        ]
        .into_iter()
        .collect();
        let mut kfl_rules: BTreeMap<u16, Vec<ChainRule>> = BTreeMap::new();
        kfl_rules.insert(
            1,
            vec![
                (vec![], vec![], vec![1, 2], vec![(0, lk_lig_bar_start)]),
                (vec![], vec![], vec![1, 3], vec![(0, lk_lig_bar_single)]),
                (vec![], vec![], vec![4, 5], vec![(0, lk_lig_star)]),
            ],
        );
        clig_lks.push(add_post(
            &mut host_gsub,
            build_chunked_chain_ext_lookup(
                &kfl_inp,
                &BTreeMap::new(),
                &kfl_la,
                &kfl_rules,
                flag_mfs_only(),
                Some(mfs_id_bad_only),
                40000,
            ),
        ));
    }

    if !init_to_isol.is_empty() {
        let lk_init_isol = add_post(
            &mut host_gsub,
            make_single_lookup(&init_to_isol, LookupFlag::empty(), None),
        );
        let kf_inp: BTreeMap<GlyphId16, u16> = init_to_isol.keys().map(|&g| (g, 1)).collect();
        let kf_la: BTreeMap<GlyphId16, u16> =
            [(keep_first_bar, 1), (keep_first_star, 1)].into_iter().collect();
        let mut kf_rules: BTreeMap<u16, Vec<ChainRule>> = BTreeMap::new();
        kf_rules.insert(1, vec![(vec![], vec![], vec![1], vec![(0, lk_init_isol)])]);
        clig_lks.push(add_post(
            &mut host_gsub,
            build_chunked_chain_ext_lookup(
                &kf_inp,
                &BTreeMap::new(),
                &kf_la,
                &kf_rules,
                flag_mfs_only(),
                Some(mfs_id_bad_only),
                40000,
            ),
        ));
    }

    // 5e: Replace shaped base/ligatures followed by active redaction marks with width-matched bars or stars!
    //     Also hide zero-advance visible bases (e.g. Reem Kufi `alef-ar.fina.Lam`, Jomhuria `uni0627.fina_LamAlfFina`)!
    let mut base_to_bucket: BTreeMap<GlyphId16, usize> = BTreeMap::new();
    let mut zero_adv_bases: Vec<GlyphId16> = Vec::new();
    for &g in &orig_base_lig_gids {
        if g.to_u16() == 0
            || all_tatweel_set.contains(&g)
            || Some(g) == space_gid
            || zw_gids.contains(&g)
            || suppressible_mark_set.contains(&g)
        {
            continue;
        }
        let adv = orig_metrics[g.to_u16() as usize].advance;
        if adv == 0 {
            zero_adv_bases.push(g);
            continue;
        }
        let best_i = bar_widths
            .iter()
            .enumerate()
            .min_by_key(|(_, &bw)| (bw as i32 - adv as i32).abs())
            .map(|(i, _)| i)
            .unwrap_or(0);
        base_to_bucket.insert(g, best_i);
    }

    let mut lk_bar_by_cap: HashMap<CapMode, u16> = HashMap::new();
    for (_, cap_mode) in caps {
        let m: BTreeMap<GlyphId16, GlyphId16> = base_to_bucket
            .iter()
            .map(|(&g, &bi)| (g, bar_gids[&(cap_mode, bi)]))
            .collect();
        lk_bar_by_cap.insert(
            cap_mode,
            add_post(&mut host_gsub, make_single_ext_lookup(&m, LookupFlag::empty(), None)),
        );
    }
    let lk_to_star = add_post(
        &mut host_gsub,
        make_single_ext_lookup(
            &base_to_bucket.keys().map(|&g| (g, star_gid)).collect(),
            LookupFlag::empty(),
            None,
        ),
    );
    let lk_zero_to_blank = if !zero_adv_bases.is_empty() {
        Some(add_post(
            &mut host_gsub,
            make_single_ext_lookup(
                &zero_adv_bases.iter().map(|&g| (g, blank)).collect(),
                LookupFlag::empty(),
                None,
            ),
        ))
    } else {
        None
    };

    let mut red_inp: BTreeMap<GlyphId16, u16> = base_to_bucket.keys().map(|&g| (g, 1)).collect();
    for &g in &zero_adv_bases {
        red_inp.insert(g, 2);
    }
    let red_la: BTreeMap<GlyphId16, u16> = [
        (bad_first_t1, 1),
        (bad_mid_t1, 2),
        (bad_last_t1, 3),
        (bad_single_t1, 4),
        (bad_first_star, 5),
        (bad_mid_star, 5),
        (bad_last_star, 5),
        (bad_single_star, 5),
    ]
    .into_iter()
    .collect();
    let mut red_rules: BTreeMap<u16, Vec<ChainRule>> = BTreeMap::new();
    red_rules.insert(
        1,
        vec![
            (vec![], vec![], vec![1], vec![(0, lk_bar_by_cap[&CapMode::Start])]),
            (vec![], vec![], vec![2], vec![(0, lk_bar_by_cap[&CapMode::Mid])]),
            (vec![], vec![], vec![3], vec![(0, lk_bar_by_cap[&CapMode::End])]),
            (vec![], vec![], vec![4], vec![(0, lk_bar_by_cap[&CapMode::Single])]),
            (vec![], vec![], vec![5], vec![(0, lk_to_star)]),
        ],
    );
    if let Some(lk_zb) = lk_zero_to_blank {
        red_rules.insert(
            2,
            vec![
                (vec![], vec![], vec![1], vec![(0, lk_zb)]),
                (vec![], vec![], vec![2], vec![(0, lk_zb)]),
                (vec![], vec![], vec![3], vec![(0, lk_zb)]),
                (vec![], vec![], vec![4], vec![(0, lk_zb)]),
                (vec![], vec![], vec![5], vec![(0, lk_zb)]),
            ],
        );
    }
    clig_lks.push(add_post(
        &mut host_gsub,
        build_chunked_chain_ext_lookup(
            &red_inp,
            &BTreeMap::new(),
            &red_la,
            &red_rules,
            flag_mfs_only(),
            Some(mfs_id_bad_only),
            40000,
        ),
    ));

    // 5e-bis: Catch host MultipleSubst prefix bases (e.g. Cascadia Code `uni0628.fina.alt` / `uni0633.fina.alt` / `uni0635.alt`)
    //         that precede their paired final piece (now a bar or star)!
    let flag_ignore_marks = LookupFlag::from_bits_truncate(0x0008);
    if !mult_prefix_gids.is_empty() {
        let mut mp_bar_mid: BTreeMap<GlyphId16, GlyphId16> = BTreeMap::new();
        let mut mp_bar_start: BTreeMap<GlyphId16, GlyphId16> = BTreeMap::new();
        let mut mp_star: BTreeMap<GlyphId16, GlyphId16> = BTreeMap::new();
        for &g in &mult_prefix_gids {
            let adv = orig_metrics[g.to_u16() as usize].advance;
            if adv == 0 {
                mp_bar_mid.insert(g, blank);
                mp_bar_start.insert(g, blank);
                mp_star.insert(g, blank);
            } else {
                let bi = bar_widths
                    .iter()
                    .enumerate()
                    .min_by_key(|(_, &bw)| (bw as i32 - adv as i32).abs())
                    .map(|(i, _)| i)
                    .unwrap_or(0);
                mp_bar_mid.insert(g, bar_gids[&(CapMode::Mid, bi)]);
                mp_bar_start.insert(g, bar_gids[&(CapMode::Start, bi)]);
                mp_star.insert(g, star_gid);
            }
        }
        let lk_mp_mid = add_post(&mut host_gsub, make_single_ext_lookup(&mp_bar_mid, LookupFlag::empty(), None));
        let lk_mp_start = add_post(&mut host_gsub, make_single_ext_lookup(&mp_bar_start, LookupFlag::empty(), None));
        let lk_mp_star = add_post(&mut host_gsub, make_single_ext_lookup(&mp_star, LookupFlag::empty(), None));
        let lk_start_to_mid = add_post(
            &mut host_gsub,
            make_single_lookup(
                &(0..bar_widths.len())
                    .map(|bi| (bar_gids[&(CapMode::Start, bi)], bar_gids[&(CapMode::Mid, bi)]))
                    .collect(),
                LookupFlag::empty(),
                None,
            ),
        );
        let lk_single_to_end = add_post(
            &mut host_gsub,
            make_single_lookup(
                &(0..bar_widths.len())
                    .map(|bi| (bar_gids[&(CapMode::Single, bi)], bar_gids[&(CapMode::End, bi)]))
                    .collect(),
                LookupFlag::empty(),
                None,
            ),
        );

        let mut mp_inp: BTreeMap<GlyphId16, u16> = mult_prefix_gids.iter().map(|&g| (g, 1)).collect();
        for bi in 0..bar_widths.len() {
            mp_inp.insert(bar_gids[&(CapMode::Start, bi)], 2);
            mp_inp.insert(bar_gids[&(CapMode::Single, bi)], 3);
        }
        let mut mp_la: BTreeMap<GlyphId16, u16> = BTreeMap::new();
        for bi in 0..bar_widths.len() {
            mp_la.insert(bar_gids[&(CapMode::Mid, bi)], 1);
            mp_la.insert(bar_gids[&(CapMode::End, bi)], 1);
        }
        mp_la.insert(star_gid, 2);

        let mut mp_rules: BTreeMap<u16, Vec<ChainRule>> = BTreeMap::new();
        mp_rules.insert(
            1,
            vec![
                // [prefix, bar_start] -> [bar_start, bar_mid]
                (vec![], vec![2], vec![], vec![(0, lk_mp_start), (1, lk_start_to_mid)]),
                // [prefix, bar_single] -> [bar_start, bar_end] (e.g. Cascadia Code `زب` in ss03!)
                (vec![], vec![3], vec![], vec![(0, lk_mp_start), (1, lk_single_to_end)]),
                // [prefix] followed by [bar_mid | bar_end] -> [bar_mid]
                (vec![], vec![], vec![1], vec![(0, lk_mp_mid)]),
                // [prefix] followed by [star] -> [star]
                (vec![], vec![], vec![2], vec![(0, lk_mp_star)]),
            ],
        );
        clig_lks.push(add_post(
            &mut host_gsub,
            build_chunked_chain_ext_lookup(
                &mp_inp,
                &BTreeMap::new(),
                &mp_la,
                &mp_rules,
                flag_mfs_only(),
                Some(mfs_id_bad_only),
                40000,
            ),
        ));
    }

    // 5e-ter: Hide `.notdef` (GID 0) attached directly to censored words when a font lacks U+0640 tatweel
    //         (e.g. Blaka, Gulzar on `شــــرمــــوطــــة`, `مُعَرِّصـٌ`, `ـمُعَرِّصٌ`, `مـُعرص`) — never touches `.notdef` in clean text!
    {
        let notdef = GlyphId16::new(0);
        let lk_notdef_blank = add_post(
            &mut host_gsub,
            make_single_lookup(&[(notdef, blank)].into_iter().collect(), LookupFlag::empty(), None),
        );
        let nd_inp: BTreeMap<GlyphId16, u16> = [(notdef, 1)].into_iter().collect();
        let mut nd_bt: BTreeMap<GlyphId16, u16> = BTreeMap::new();
        for bi in 0..bar_widths.len() {
            nd_bt.insert(bar_gids[&(CapMode::Start, bi)], 1);
            nd_bt.insert(bar_gids[&(CapMode::Mid, bi)], 1);
            if tatweel_gid.is_none() {
                nd_bt.insert(bar_gids[&(CapMode::End, bi)], 1);
                nd_bt.insert(bar_gids[&(CapMode::Single, bi)], 1);
            }
        }
        let mut nd_rules: BTreeMap<u16, Vec<ChainRule>> = BTreeMap::new();
        nd_rules.insert(1, vec![(vec![1], vec![], vec![], vec![(0, lk_notdef_blank)])]);
        clig_lks.push(add_post(
            &mut host_gsub,
            build_chunked_chain_ext_lookup(
                &nd_inp,
                &nd_bt,
                &BTreeMap::new(),
                &nd_rules,
                flag_ignore_marks,
                None,
                40000,
            ),
        ));

        // Also handle interior/trailing `.notdef` in ss02 star mode
        let mut nd_star_bt: BTreeMap<GlyphId16, u16> =
            [(bad_first_star, 1), (bad_mid_star, 1)].into_iter().collect();
        if tatweel_gid.is_none() {
            nd_star_bt.insert(bad_last_star, 1);
            nd_star_bt.insert(bad_single_star, 1);
        }
        clig_lks.push(add_post(
            &mut host_gsub,
            build_chunked_chain_ext_lookup(
                &nd_inp,
                &nd_star_bt,
                &BTreeMap::new(),
                &nd_rules,
                flag_mfs_only(),
                Some(mfs_id_bad_only),
                40000,
            ),
        ));

        let mut start_redacted: Vec<GlyphId16> = (0..bar_widths.len())
            .flat_map(|bi| [bar_gids[&(CapMode::Start, bi)], bar_gids[&(CapMode::Single, bi)]])
            .collect();
        start_redacted.push(star_gid);

        // Before hiding leading tatweel/notdef in ss03, suppress any leading diacritic(s) attached to it
        // (`ـُزب`, `ـَّزب` in ss03) so no orphaned mark floats before the kept first letter!
        if let Some(lk_mk_hide) = lk_mk_hide_helper {
            let pure_marks: Vec<GlyphId16> = suppressible_mark_gids
                .iter()
                .copied()
                .filter(|g| !all_tatweel_set.contains(g))
                .collect();
            if !pure_marks.is_empty() {
                let lm_inp: BTreeMap<GlyphId16, u16> = pure_marks.iter().map(|&g| (g, 1)).collect();
                let mut lm_bt: BTreeMap<GlyphId16, u16> = BTreeMap::new();
                if !all_tatweel_gids.is_empty() {
                    for &g in &all_tatweel_gids {
                        lm_bt.insert(g, 1);
                    }
                } else {
                    lm_bt.insert(notdef, 1);
                }
                lm_bt.insert(hide_mark, 1);
                let mut lm_la: BTreeMap<GlyphId16, u16> = orig_base_lig_gids
                    .iter()
                    .filter(|g| {
                        g.to_u16() != 0
                            && !all_tatweel_set.contains(g)
                            && !suppressible_mark_set.contains(g)
                    })
                    .map(|&g| (g, 1))
                    .collect();
                lm_la.insert(keep_first_bar, 2);
                lm_la.insert(keep_first_star, 2);
                for &g in &pure_marks {
                    lm_la.insert(g, 3);
                }
                let mut lm_rules: BTreeMap<u16, Vec<ChainRule>> = BTreeMap::new();
                lm_rules.insert(
                    1,
                    vec![
                        // 1, 2, or 3 marks on leading tatweel before precomposed OR decomposed (base + 1-2 dots/hamza) kept first letter
                        (vec![1], vec![], vec![1, 2], vec![(0, lk_mk_hide)]),
                        (vec![1], vec![], vec![1, 3, 2], vec![(0, lk_mk_hide)]),
                        (vec![1], vec![], vec![1, 3, 3, 2], vec![(0, lk_mk_hide)]),
                        (vec![1], vec![], vec![3, 1, 2], vec![(0, lk_mk_hide)]),
                        (vec![1], vec![], vec![3, 1, 3, 2], vec![(0, lk_mk_hide)]),
                        (vec![1], vec![], vec![3, 1, 3, 3, 2], vec![(0, lk_mk_hide)]),
                        (vec![1], vec![], vec![3, 3, 1, 2], vec![(0, lk_mk_hide)]),
                        (vec![1], vec![], vec![3, 3, 1, 3, 2], vec![(0, lk_mk_hide)]),
                    ],
                );
                clig_lks.push(add_post(
                    &mut host_gsub,
                    build_chunked_chain_ext_lookup(
                        &lm_inp,
                        &lm_bt,
                        &lm_la,
                        &lm_rules,
                        flag_mfs_only(),
                        Some(mfs_id_mark_hide),
                        40000,
                    ),
                ));
            }
        }

        // Hide leading tatweel(s) (all host substituted forms + tatweel-diacritic ligatures!) immediately before
        // a redacted word start (`ـمُعَرِّصٌ`, `ـُمُعَرِّصٌ`, `ـُزب`) OR before an `ss03` kept first letter (`ـزب`, `ـُزب`)!
        if !all_tatweel_gids.is_empty() {
            let lead_map: BTreeMap<GlyphId16, GlyphId16> =
                all_tatweel_gids.iter().map(|&g| (g, blank)).collect();
            clig_lks.push(add_post(
                &mut host_gsub,
                make_rev8_lookup(&lead_map, &start_redacted, flag_ignore_marks, None),
            ));
            let lk_lead_ss03 = add_post(
                &mut host_gsub,
                make_single_ext_lookup(&lead_map, LookupFlag::empty(), None),
            );
            let lt_inp: BTreeMap<GlyphId16, u16> = all_tatweel_gids.iter().map(|&g| (g, 1)).collect();
            let mut lt_la: BTreeMap<GlyphId16, u16> = orig_base_lig_gids
                .iter()
                .filter(|g| !all_tatweel_set.contains(g) && !suppressible_mark_set.contains(g))
                .map(|&g| (g, 1))
                .collect();
            lt_la.insert(keep_first_bar, 2);
            lt_la.insert(keep_first_star, 2);
            let mut lt_rules: BTreeMap<u16, Vec<ChainRule>> = BTreeMap::new();
            lt_rules.insert(1, vec![(vec![], vec![], vec![1, 2], vec![(0, lk_lead_ss03)])]);
            clig_lks.push(add_post(
                &mut host_gsub,
                build_chunked_chain_ext_lookup(
                    &lt_inp,
                    &BTreeMap::new(),
                    &lt_la,
                    &lt_rules,
                    flag_mfs_only(),
                    Some(mfs_id_bad_only),
                    40000,
                ),
            ));
        } else {
            // Font lacks U+0640: hide leading `.notdef` glued directly to redacted word start OR `ss03` kept letter!
            clig_lks.push(add_post(
                &mut host_gsub,
                make_rev8_lookup(
                    &[(notdef, blank)].into_iter().collect(),
                    &start_redacted,
                    flag_ignore_marks,
                    None,
                ),
            ));
            let lt_inp: BTreeMap<GlyphId16, u16> = [(notdef, 1)].into_iter().collect();
            let mut lt_la: BTreeMap<GlyphId16, u16> = orig_base_lig_gids
                .iter()
                .filter(|g| g.to_u16() != 0 && !suppressible_mark_set.contains(g))
                .map(|&g| (g, 1))
                .collect();
            lt_la.insert(keep_first_bar, 2);
            lt_la.insert(keep_first_star, 2);
            let mut lt_rules: BTreeMap<u16, Vec<ChainRule>> = BTreeMap::new();
            lt_rules.insert(1, vec![(vec![], vec![], vec![1, 2], vec![(0, lk_notdef_blank)])]);
            clig_lks.push(add_post(
                &mut host_gsub,
                build_chunked_chain_ext_lookup(
                    &lt_inp,
                    &BTreeMap::new(),
                    &lt_la,
                    &lt_rules,
                    flag_mfs_only(),
                    Some(mfs_id_bad_only),
                    40000,
                ),
            ));
        }

        // Backward sweep for leading diacritics attached to a now-hidden leading tatweel (`ـُمُعَرِّصٌ`, `ـُزب`)!
        // Because `5e-ter` turned leading tatweel -> `blank` (ignored by `mfs_id_mark_hide`), any leading mark
        // now sits directly before `bar_start | bar_single | star` and is cleanly suppressed!
        if !suppressible_mark_gids.is_empty() {
            let hide_map: BTreeMap<GlyphId16, GlyphId16> =
                suppressible_mark_gids.iter().map(|&g| (g, hide_mark)).collect();
            let mut lead_mk_la = start_redacted.clone();
            lead_mk_la.push(hide_mark);
            clig_lks.push(add_post(
                &mut host_gsub,
                make_rev8_lookup(&hide_map, &lead_mk_la, flag_mfs_only(), Some(mfs_id_mark_hide)),
            ));
        }

        // Post-`.notdef` diacritic sweep (MUST be a newly allocated lookup with higher LookupListIndex so HarfBuzz runs it AFTER 5e-ter!):
        // For fonts lacking U+0640 (Blaka, Gulzar), hides `ُ` in `مـُعرص` and `ٌ` in `مُعَرِّصـٌ` now that `.notdef` became `blank`!
        if tatweel_gid.is_none() {
            if let Some(lk_mk_hide) = lk_mk_hide_helper {
                let mk_inp: BTreeMap<GlyphId16, u16> = suppressible_mark_gids.iter().map(|&g| (g, 1)).collect();
                let mut mk_bt: BTreeMap<GlyphId16, u16> =
                    active_redact_marks.iter().map(|&g| (g, 1)).collect();
                mk_bt.insert(hide_mark, 1);
                let mut mk_rules: BTreeMap<u16, Vec<ChainRule>> = BTreeMap::new();
                mk_rules.insert(1, vec![(vec![1], vec![], vec![], vec![(0, lk_mk_hide)])]);
                clig_lks.push(add_post(
                    &mut host_gsub,
                    build_chunked_chain_ext_lookup(
                        &mk_inp,
                        &mk_bt,
                        &BTreeMap::new(),
                        &mk_rules,
                        flag_mfs_only(),
                        Some(mfs_id_mark_hide),
                        40000,
                    ),
                ));
            }
        }
    }

    // 5f: Final cleanup — collapse all surviving Afaf control marks & HIDE_MARK -> `blank` (SingleSubst),
    //     then absorb trailing `blank`s via Base+Mark Type 4 LigatureSubst (spec-compliant, zero
    //     MultipleSubst `glyphCount == 0`, and 100% bit-for-bit ss04 GPOS parity).
    let mut final_blank_map: BTreeMap<GlyphId16, GlyphId16> =
        all_bad_marks.iter().map(|&g| (g, blank)).collect();
    final_blank_map.insert(hide_mark, blank);
    clig_lks.push(add_post(
        &mut host_gsub,
        make_single_ext_lookup(&final_blank_map, LookupFlag::empty(), None),
    ));

    let mut absorb_post_ligs: BTreeMap<GlyphId16, Vec<(Vec<GlyphId16>, GlyphId16)>> =
        BTreeMap::new();
    for &g in bar_gids.values().chain(std::iter::once(&star_gid)) {
        absorb_post_ligs.insert(g, vec![(vec![blank, blank], g), (vec![blank], g)]);
    }
    for &g in &orig_base_lig_gids {
        // 2- or 3-letter host ligatures (e.g. IBM Plex/Cairo `شر` -> `uniFD0D`, `للا`) carry 2-3 `blank`s in ss04!
        absorb_post_ligs.entry(g).or_insert_with(|| {
            vec![
                (vec![blank, blank, blank], g),
                (vec![blank, blank], g),
                (vec![blank], g),
            ]
        });
    }
    clig_lks.push(add_post(
        &mut host_gsub,
        make_lig_ext_lookup(&absorb_post_ligs, flag_mfs_only(), Some(mfs_id_blank_only)),
    ));

    // Wire post-shaping features cleanly across ALL ScriptRecords/LangSyses!
    // Wire redaction into BOTH `liga` and `clig` (shared Stage 4 with ss01..ss04, deduplicated by
    // LookupListIndex!) so Apple CoreText / iOS Safari (<textarea> & div), HarfBuzz, and Word all apply it!
    wire_feature_everywhere(&mut host_gsub, Tag::new(b"ss01"), &[lk_ss01], false);
    wire_feature_everywhere(&mut host_gsub, Tag::new(b"ss02"), &[lk_ss02], false);
    wire_feature_everywhere(&mut host_gsub, Tag::new(b"ss03"), &[lk_ss03_a, lk_ss03_b], false);
    wire_feature_everywhere(&mut host_gsub, Tag::new(b"ss04"), &[lk_ss04], false);
    wire_feature_everywhere(&mut host_gsub, Tag::new(b"liga"), &clig_lks, false);
    wire_feature_everywhere(&mut host_gsub, Tag::new(b"clig"), &clig_lks, false);

    // Promote ALL lookups in large GSUB tables (e.g. Gulzar, Noto Nastaliq, FreeSerif) to Type 7 Extension
    // so 16-bit LookupList offsets never overflow inside `write-fonts`!
    if original_lookups >= 60 || total_glyphs >= 6000 {
        let orig_lks = std::mem::take(&mut host_gsub.lookup_list.lookups);
        host_gsub.lookup_list.lookups = orig_lks
            .into_iter()
            .map(|m| promote_lookup_to_extension(m.into_inner()).into())
            .collect();
    }

    // 10. Build glyf/loca, hmtx, hhea, maxp, head, post, gvar, HVAR, COLR/CPAL, name!
    let (glyf_bytes, loca_bytes, loca_fmt, max_new_pts, max_new_contours) =
        append_glyf_loca_lossless(&font, old_num_glyphs, &new_glyf_entries)?;

    let mut all_metrics = orig_metrics;
    all_metrics.extend(new_hmtx_entries);
    let hmtx = Hmtx::new(all_metrics, vec![]);

    let mut hhea: Hhea = font
        .hhea()
        .map_err(|e| format!("Missing hhea: {e}"))?
        .to_owned_table();
    hhea.number_of_h_metrics = total_glyphs as u16;

    let mut maxp: Maxp = maxp_read.to_owned_table();
    maxp.num_glyphs = total_glyphs as u16;
    if let Some(mp) = maxp.max_points.as_mut() {
        *mp = (*mp).max(max_new_pts);
    }
    if let Some(mc) = maxp.max_contours.as_mut() {
        *mc = (*mc).max(max_new_contours);
    }

    let mut head: Head = font
        .head()
        .map_err(|e| format!("Missing head: {e}"))?
        .to_owned_table();
    head.index_to_loc_format = match loca_fmt {
        write_fonts::tables::loca::LocaFormat::Short => 0,
        write_fonts::tables::loca::LocaFormat::Long => 1,
    };

    // Update post table cleanly (keep v2.0 glyph names if input is v2.0, else keep v3.0!)
    let post_opt: Option<Post> = match font.post() {
        Ok(rp) => {
            let mut p: Post = rp.to_owned_table();
            if p.version == read_fonts::types::Version16Dot16::VERSION_2_0 {
                // Collect existing names + append ours so post v2.0 numGlyphs matches maxp.numGlyphs!
                let mut names: Vec<String> = Vec::with_capacity(total_glyphs);
                for g in 0..old_num_glyphs {
                    let gn = rp
                        .glyph_name(GlyphId16::new(g as u16))
                        .map(|s| s.to_string())
                        .unwrap_or_else(|| format!("g{g}"));
                    names.push(gn);
                }
                names.extend(new_glyph_names.iter().cloned());
                let refs: Vec<&str> = names.iter().map(|s| s.as_str()).collect();
                let mut new_p = Post::new_v2(refs);
                new_p.italic_angle = p.italic_angle;
                new_p.underline_position = p.underline_position;
                new_p.underline_thickness = p.underline_thickness;
                new_p.is_fixed_pitch = p.is_fixed_pitch;
                p = new_p;
            }
            Some(p)
        }
        Err(_) => None,
    };

    // Variable font & vertical metrics tables (gvar + HVAR + vmtx + VVAR)
    let is_variable = font.table_data(Tag::new(b"fvar")).is_some();
    let gvar_bytes_opt = pad_gvar_lossless(&font, added_glyphs)?;
    let hvar_opt = pad_hvar(&font, old_num_glyphs)?;
    let vmtx_bytes_opt = pad_vmtx_lossless(&font, &new_vmtx_tsbs);
    let vvar_opt = pad_vvar(&font, old_num_glyphs)?;

    // COLR v0 + CPAL (4 curated palettes — added when host has no existing COLR/CPAL)
    let (colr_opt, cpal_opt) = if let Some((bar_resets, star_reset)) = colr_reset_gids {
        // 4 palettes x 2 entries [bar_fill, star_fill] in BGRA ColorRecord::new(b, g, r, a)
        let color_records = vec![
            // 0: Warm Ink (#24221F)
            ColorRecord::new(0x1F, 0x22, 0x24, 0xFF),
            ColorRecord::new(0x1F, 0x22, 0x24, 0xFF),
            // 1: Dark Mode Slate (#D8D4CC)
            ColorRecord::new(0xCC, 0xD4, 0xD8, 0xFF),
            ColorRecord::new(0xCC, 0xD4, 0xD8, 0xFF),
            // 2: Soft Mist (#C4BEB4 / #8A847A)
            ColorRecord::new(0xB4, 0xBE, 0xC4, 0xFF),
            ColorRecord::new(0x7A, 0x84, 0x8A, 0xFF),
            // 3: Crimson Alert (#B91C1C)
            ColorRecord::new(0x1C, 0x1C, 0xB9, 0xFF),
            ColorRecord::new(0x1C, 0x1C, 0xB9, 0xFF),
        ];
        let cpal = Cpal::new(2, 4, color_records.len() as u16, Some(color_records), vec![0, 2, 4, 6]);

        let mut base_records: Vec<BaseGlyph> = Vec::with_capacity(colr_bar_entries.len() + 1);
        let mut layer_records: Vec<Layer> = Vec::with_capacity((colr_bar_entries.len() + 1) * 2);

        let mut all_colored: Vec<(GlyphId16, u16, GlyphId16)> = colr_bar_entries
            .iter()
            .map(|&(g, bi)| (g, 0u16, bar_resets[bi]))
            .collect();
        all_colored.push((star_gid, 1u16, star_reset));
        all_colored.sort_by_key(|(g, _, _)| *g);

        // Append metric-matched trailing 0xFFFF foreground-color reset layer to every COLR glyph to
        // prevent WebKit GlyphDisplayList fill-color leakage (Safari 18, 26.2-26.3.1, and P3/oklch
        // text colors in Safari 27.0.1; WebKit Bug #304249).
        for (i, (g, pal_idx, reset_gid)) in all_colored.into_iter().enumerate() {
            base_records.push(BaseGlyph::new(g, (i * 2) as u16, 2));
            layer_records.push(Layer::new(g, pal_idx));
            layer_records.push(Layer::new(reset_gid, 0xFFFF));
        }
        let n_bases = base_records.len() as u16;
        let n_layers = layer_records.len() as u16;
        let colr = Colr::new(n_bases, Some(base_records), Some(layer_records), n_layers);
        (Some(colr), Some(cpal))
    } else {
        // Keep existing COLR/CPAL untouched; bars & stars still render cleanly via monochrome glyf outlines!
        (None, None)
    };

    let (name_tbl, family_name, subfamily_name) = update_name_table(&font, custom_family, is_variable)?;
    let weight_class = font.os2().map(|o| o.us_weight_class()).unwrap_or(400);
    let is_italic = font
        .os2()
        .map(|o| (o.fs_selection().bits() & 0x0001) != 0)
        .unwrap_or(false)
        || subfamily_name.to_ascii_lowercase().contains("italic");
    let (wght_min, wght_max) = font
        .fvar()
        .ok()
        .and_then(|fv| {
            fv.axes().ok().and_then(|axes| {
                axes.iter()
                    .find(|a| a.axis_tag() == Tag::new(b"wght"))
                    .map(|a| {
                        (
                            Some(a.min_value().to_f64().round() as i32),
                            Some(a.max_value().to_f64().round() as i32),
                        )
                    })
            })
        })
        .unwrap_or((None, None));
    let total_lookups = host_gsub.lookup_list.lookups.len();

    // 11. Assemble final SFNT binary cleanly via FontBuilder (dropping invalidated DSIG!)
    let mut builder = FontBuilder::new();
    builder.add_raw(Tag::new(b"glyf"), glyf_bytes);
    builder.add_raw(Tag::new(b"loca"), loca_bytes);
    builder
        .add_table(&hmtx)
        .map_err(|e| format!("Failed writing hmtx: {e}"))?;
    builder
        .add_table(&hhea)
        .map_err(|e| format!("Failed writing hhea: {e}"))?;
    builder
        .add_table(&maxp)
        .map_err(|e| format!("Failed writing maxp: {e}"))?;
    builder
        .add_table(&head)
        .map_err(|e| format!("Failed writing head: {e}"))?;
    builder
        .add_table(&gdef)
        .map_err(|e| format!("Failed writing GDEF: {e}"))?;
    builder
        .add_table(&host_gsub)
        .map_err(|e| format!("Failed writing GSUB: {e}"))?;
    if let Some(post) = post_opt.as_ref() {
        builder
            .add_table(post)
            .map_err(|e| format!("Failed writing post: {e}"))?;
    }
    if let Some(gvar_bytes) = gvar_bytes_opt {
        builder.add_raw(Tag::new(b"gvar"), gvar_bytes);
    }
    if let Some(hvar) = hvar_opt.as_ref() {
        builder
            .add_table(hvar)
            .map_err(|e| format!("Failed writing HVAR: {e}"))?;
    }
    if let Some(vmtx_bytes) = vmtx_bytes_opt {
        builder.add_raw(Tag::new(b"vmtx"), vmtx_bytes);
    }
    if let Some(vvar) = vvar_opt.as_ref() {
        builder
            .add_table(vvar)
            .map_err(|e| format!("Failed writing VVAR: {e}"))?;
    }
    if let (Some(colr), Some(cpal)) = (colr_opt.as_ref(), cpal_opt.as_ref()) {
        builder
            .add_table(colr)
            .map_err(|e| format!("Failed writing COLR: {e}"))?;
        builder
            .add_table(cpal)
            .map_err(|e| format!("Failed writing CPAL: {e}"))?;
    }
    builder
        .add_table(&name_tbl)
        .map_err(|e| format!("Failed writing name: {e}"))?;

    // Copy all remaining untouched tables from host font (cmap, OS/2, fvar, avar, STAT, MVAR, kern, etc.),
    // explicitly skipping DSIG (invalidated by modification), LTSH/hdmx (glyph-count rasterizer caches),
    // and already-added tables!
    let skip_tags = [Tag::new(b"DSIG"), Tag::new(b"LTSH"), Tag::new(b"hdmx")];
    for rec in font.table_directory.table_records() {
        let tag = rec.tag();
        if skip_tags.contains(&tag) || builder.contains(tag) {
            continue;
        }
        if let Some(data) = font.table_data(tag) {
            builder.add_raw(tag, data.as_bytes().to_vec());
        }
    }

    let out_bytes = builder.build();
    let stats = PatchStats {
        family_name,
        subfamily_name,
        weight_class,
        is_italic,
        wght_min,
        wght_max,
        original_glyphs: old_num_glyphs,
        added_glyphs,
        total_glyphs,
        blank_gid: blank.to_u16(),
        bar_gid_start,
        star_gid: star_gid.to_u16(),
        original_lookups,
        total_lookups,
        dfa_states: n_states,
        dfa_bins: bins.len(),
        multi_word_rules: n_p2_rules,
        is_variable,
        has_colr_palettes: colr_opt.is_some(),
        host_stylistic_sets,
        output_bytes: out_bytes.len(),
    };

    // Suppress unused import warnings from trait checks
    let _ = (
        std::any::type_name::<ReadColr>(),
        std::any::type_name::<ReadCpal>(),
        std::any::type_name::<ReadGdef>(),
        std::any::type_name::<ReadHvar>(),
        std::any::type_name::<ReadName>(),
        std::any::type_name::<ReadPost>(),
        GlyphClassDef::Base,
    );

    Ok(PatchOutput {
        font_bytes: out_bytes,
        stats,
    })
}
