use serde::Deserialize;
use std::collections::HashMap;

pub const DEFAULT_BUNDLE_JSON: &str = include_str!("../../dist/afaf_bundle.json");

#[derive(Debug, Clone, Deserialize)]
pub struct AfafBundle {
    pub schema: String,
    pub plugin_id: String,
    pub version: String,
    pub alphabet: String,
    pub char_to_canon: HashMap<String, String>,
    pub dfa: DfaSpec,
    pub multi_word_rules: Vec<[String; 4]>,
}

#[derive(Debug, Clone, Deserialize)]
pub struct DfaSpec {
    pub num_states: usize,
    pub start_state: usize,
    pub accept_classes: Vec<Vec<String>>,
    pub accept_states: HashMap<String, usize>,
    /// Each entry is [from_state, char_idx, to_state]
    pub transitions: Vec<[usize; 3]>,
}

impl AfafBundle {
    pub fn load_default() -> Result<Self, String> {
        Self::from_json(DEFAULT_BUNDLE_JSON)
    }

    pub fn from_json(json_str: &str) -> Result<Self, String> {
        let bundle: AfafBundle =
            serde_json::from_str(json_str).map_err(|e| format!("Invalid Afaf bundle JSON: {e}"))?;
        bundle.validate()?;
        Ok(bundle)
    }

    /// Fully validate every DFA state index, alphabet index, accept class, and mapping
    /// so custom bundles can never panic/trap via out-of-bounds indexing in release WASM.
    pub fn validate(&self) -> Result<(), String> {
        let alpha_chars = self.alphabet_chars();
        if alpha_chars.is_empty() {
            return Err("Afaf bundle alphabet is empty".into());
        }
        if self.dfa.num_states == 0 {
            return Err("Afaf bundle DFA has 0 states".into());
        }
        if self.dfa.num_states > 60_000 {
            return Err(format!(
                "Afaf bundle DFA state count ({}) exceeds OpenType glyph budget",
                self.dfa.num_states
            ));
        }
        if self.dfa.start_state >= self.dfa.num_states {
            return Err(format!(
                "Afaf bundle start_state ({}) >= num_states ({})",
                self.dfa.start_state, self.dfa.num_states
            ));
        }
        if self.dfa.accept_classes.is_empty() {
            return Err("Afaf bundle accept_classes is empty".into());
        }
        let alpha_set: std::collections::HashSet<char> = alpha_chars.iter().copied().collect();
        for (src, dst) in &self.char_to_canon {
            if src.chars().count() != 1 || dst.chars().count() != 1 {
                return Err(format!("Invalid char_to_canon entry: {src:?} -> {dst:?}"));
            }
            let d = dst.chars().next().unwrap();
            if !alpha_set.contains(&d) {
                return Err(format!("char_to_canon target {d:?} is not in alphabet"));
            }
        }
        for &[s, c, nxt] in &self.dfa.transitions {
            if s >= self.dfa.num_states || nxt >= self.dfa.num_states {
                return Err(format!(
                    "DFA transition state out of bounds: [{s}, {c}, {nxt}] (num_states={})",
                    self.dfa.num_states
                ));
            }
            if c >= alpha_chars.len() {
                return Err(format!(
                    "DFA transition char index out of bounds: {c} >= {}",
                    alpha_chars.len()
                ));
            }
        }
        for (k, &cid) in &self.dfa.accept_states {
            let s: usize = k
                .parse()
                .map_err(|_| format!("Invalid accept_states state key: {k:?}"))?;
            if s >= self.dfa.num_states {
                return Err(format!(
                    "accept_states state {s} >= num_states ({})",
                    self.dfa.num_states
                ));
            }
            if cid >= self.dfa.accept_classes.len() {
                return Err(format!(
                    "accept_states class {cid} >= accept_classes.len() ({})",
                    self.dfa.accept_classes.len()
                ));
            }
        }
        Ok(())
    }

    pub fn alphabet_chars(&self) -> Vec<char> {
        self.alphabet.chars().collect()
    }
}
