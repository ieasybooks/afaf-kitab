r"""Hopcroft-minimized morphological DFA & portable symbolic bundle compiler for Afaf Kitab.

Compiles the Afaf Arabic lexicon into:
  1. An exact deterministic finite automaton (DFA) over the 29-letter canonical Arabic alphabet
     accepting L_elong(words) \ SAFE_ALLOWLIST, where every word supports arbitrary consecutive
     letter elongation (c1+ c2+ ... ck+) while strictly preserving minimum double-letter counts
     (so e.g. 'اللعين' matches 'الللللعين' and NEVER matches 'العين').
  2. Multi-label terminal accept classes encoding both single-word severity (T1 / T2) and
     cross-word context roles (for Pass 2 multi-word curses & safe-phrase rescues).
  3. A portable, font-agnostic JSON bundle (`build/afaf_bundle.json`) designed so the future
     universal Arabic font patcher (Rust/WASM) can load the exact same compiled state machine.
"""
from __future__ import annotations

import json
import time
from collections import defaultdict, deque
from dataclasses import dataclass
from pathlib import Path

from afaf_lexicon import (
    CANON_LETTERS,
    CANON_TO_IDX,
    CHAR_TO_CANON,
    MULTI_WORD_RULES,
    PHRASE_ROLES,
    SAFE_ALLOWLIST,
    build_lexicon,
    normalize_word,
)

ALPHABET_SIZE = len(CANON_LETTERS)


@dataclass
class AfafDFA:
    """Minimal sparse DFA over CANON_LETTERS (0..28)."""
    num_states: int
    start_state: int
    # transitions[s] = dict[char_idx -> next_state] (dead transitions omitted!)
    transitions: list[dict[int, int]]
    # accept_id[s] = 0 (non-accepting) or 1..len(accept_classes)-1
    accept_id: list[int]
    # accept_classes[id] = sorted tuple of label strings (e.g. ("T1",), ("P_IBN",), ("P_VOC_INSULT", "T2"))
    accept_classes: list[tuple[str, ...]]
    # Stats
    raw_words: int
    nfa_states: int
    dfa_before_min: int


def _build_elongation_nfa(word_labels: dict[str, set[str]]) -> tuple[list[dict[int, list[int]]], list[frozenset[str]]]:
    """Build prefix-trie NFA with exact c+ elongation self-loops.

    Every non-root node u is reached via a unique character c_in[u].
    Adding self-loop u --c_in[u]--> u yields the EXACT language c1+ c2+ ... ck+
    for every word w = c1 c2 ... ck, preserving minimum run lengths on doubled letters.
    """
    # Trie edges: trie_next[u][c] = v (deterministic tree edges)
    trie_next: list[dict[int, int]] = [{}]
    node_char: list[int] = [-1]
    node_labels: list[set[str]] = [set()]

    for word in sorted(word_labels.keys()):
        labels = word_labels[word]
        u = 0
        for ch in word:
            c = CANON_TO_IDX[ch]
            nxt = trie_next[u].get(c)
            if nxt is None:
                nxt = len(trie_next)
                trie_next[u][c] = nxt
                trie_next.append({})
                node_char.append(c)
                node_labels.append(set())
            u = nxt
        node_labels[u].update(labels)

    # Convert to NFA adjacency lists by adding self-loop on node_char[u] for every u > 0
    nfa_trans: list[dict[int, list[int]]] = []
    for u in range(len(trie_next)):
        edges: dict[int, list[int]] = {c: [v] for c, v in trie_next[u].items()}
        if u > 0:
            cin = node_char[u]
            if cin in edges:
                edges[cin] = sorted(set(edges[cin] + [u]))
            else:
                edges[cin] = [u]
        nfa_trans.append(edges)

    return nfa_trans, [frozenset(ls) for ls in node_labels]


def _build_exact_safe_trie(safe_words: set[str]) -> tuple[list[dict[int, int]], list[bool]]:
    """Build exact (non-elongated) prefix trie for SAFE_ALLOWLIST subtraction."""
    trans: list[dict[int, int]] = [{}]
    accept: list[bool] = [False]
    for w in sorted(safe_words):
        if not w:
            continue
        u = 0
        for ch in w:
            c = CANON_TO_IDX[ch]
            v = trans[u].get(c)
            if v is None:
                v = len(trans)
                trans[u][c] = v
                trans.append({})
                accept.append(False)
            u = v
        accept[u] = True
    return trans, accept


def _determinize_and_subtract(
    nfa_trans: list[dict[int, list[int]]],
    nfa_labels: list[frozenset[str]],
    safe_trans: list[dict[int, int]],
    safe_accept: list[bool],
) -> tuple[list[dict[int, int]], list[frozenset[str]]]:
    """Determinize the elongation NFA while simultaneously subtracting exact SAFE_ALLOWLIST words.

    State key is (frozenset_of_nfa_nodes_as_sorted_tuple, safe_node_or_-1).
    When safe_node is accepting, T1 and T2 labels are stripped (while neutral phrase roles
    like P_SHARM or P_KALB_LIT are preserved so multi-word rules still work!).
    """
    init_key = ((0,), 0)
    key_to_id: dict[tuple[tuple[int, ...], int], int] = {init_key: 0}
    dfa_trans: list[dict[int, int]] = [{}]
    dfa_labels: list[frozenset[str]] = [frozenset()]

    q: deque[tuple[tuple[int, ...], int]] = deque([init_key])
    while q:
        cur_key = q.popleft()
        cur_id = key_to_id[cur_key]
        nfa_nodes, safe_u = cur_key

        # Gather all outgoing characters from any node in nfa_nodes
        by_char: dict[int, set[int]] = defaultdict(set)
        for u in nfa_nodes:
            for c, dests in nfa_trans[u].items():
                by_char[c].update(dests)

        out_edges: dict[int, int] = {}
        for c in sorted(by_char.keys()):
            dest_set = by_char[c]
            nxt_nfa = tuple(sorted(dest_set))
            nxt_safe = safe_trans[safe_u].get(c, -1) if safe_u >= 0 else -1
            nxt_key = (nxt_nfa, nxt_safe)
            nxt_id = key_to_id.get(nxt_key)
            if nxt_id is None:
                nxt_id = len(dfa_trans)
                key_to_id[nxt_key] = nxt_id
                dfa_trans.append({})

                # Compute labels for this DFA state
                lbls: set[str] = set()
                for nu in nxt_nfa:
                    lbls.update(nfa_labels[nu])
                # Exact SAFE_ALLOWLIST subtraction: strip T1 & T2 on safe words
                if nxt_safe >= 0 and safe_accept[nxt_safe]:
                    lbls.discard("T1")
                    lbls.discard("T2")
                # T1 supersedes T2 if both present
                if "T1" in lbls:
                    lbls.discard("T2")
                dfa_labels.append(frozenset(lbls))
                q.append(nxt_key)
            out_edges[c] = nxt_id
        dfa_trans[cur_id] = out_edges

    return dfa_trans, dfa_labels


def _prune_dead_states(
    dfa_trans: list[dict[int, int]],
    dfa_labels: list[frozenset[str]],
) -> tuple[list[dict[int, int]], list[frozenset[str]]]:
    """Remove states that can never reach any accepting state (keeps state 0)."""
    n = len(dfa_trans)
    rev: list[list[int]] = [[] for _ in range(n)]
    for u, edges in enumerate(dfa_trans):
        for v in edges.values():
            rev[v].append(u)

    live = [bool(dfa_labels[u]) for u in range(n)]
    q = deque(u for u in range(n) if live[u])
    while q:
        v = q.popleft()
        for u in rev[v]:
            if not live[u]:
                live[u] = True
                q.append(u)
    live[0] = True

    old_to_new = {}
    new_trans: list[dict[int, int]] = []
    new_labels: list[frozenset[str]] = []
    for u in range(n):
        if live[u]:
            old_to_new[u] = len(new_trans)
            new_trans.append({})
            new_labels.append(dfa_labels[u])
    for u, nu in old_to_new.items():
        new_trans[nu] = {c: old_to_new[v] for c, v in dfa_trans[u].items() if v in old_to_new}
    return new_trans, new_labels


def _hopcroft_minimize(
    dfa_trans: list[dict[int, int]],
    dfa_labels: list[frozenset[str]],
) -> tuple[list[dict[int, int]], list[frozenset[str]], int]:
    """Exact Hopcroft minimization preserving multi-label accept classes.

    Handles sparse transitions via an implicit sink state (id = n).
    Returns (min_trans, min_labels, new_start_state) with sink state pruned out.
    """
    n = len(dfa_trans)
    sink = n
    total = n + 1

    # Initial partition by exact sorted label tuple (deterministic across PYTHONHASHSEED!)
    label_groups: dict[tuple[str, ...], list[int]] = defaultdict(list)
    for u in range(n):
        label_groups[tuple(sorted(dfa_labels[u]))].append(u)
    ordered_keys = sorted(label_groups.keys())
    partitions: list[set[int]] = [set(label_groups[k]) for k in ordered_keys]
    partitions.append({sink})
    state_to_part: list[int] = [0] * total
    for pid, part in enumerate(partitions):
        for u in part:
            state_to_part[u] = pid

    # Sparse reverse transitions for non-sink targets ONLY (plus we handle missing edges via complement!)
    # To keep Hopcroft simple, fast, and 100% exact on sparse graphs:
    # For each (char c, target_state v < n), rev[c][v] = list of predecessors u with trans[u][c] == v.
    # For sink transitions, we only ever need to refine using NON-SINK blocks as splitters!
    # Wait: if a block B splits on splitter Y (where Y does NOT contain sink), X = pred(Y, c) cleanly
    # separates states going to Y from states going to sink or other blocks!
    # The ONLY case where sink itself would need to be a splitter is if two states differ ONLY in
    # going to sink vs going to some non-sink block Y — which is ALREADY split when Y is processed!
    # Proof: if u --c--> sink and v --c--> y in Y, then processing splitter Y puts v in X and u outside X!
    rev_by_char: list[dict[int, list[int]]] = [defaultdict(list) for _ in range(ALPHABET_SIZE)]
    for u in range(n):
        for c, v in dfa_trans[u].items():
            rev_by_char[c][v].append(u)

    sink_pid = state_to_part[sink]
    worklist: deque[int] = deque(pid for pid in range(len(partitions)) if pid != sink_pid)
    in_worklist: set[int] = set(worklist)

    while worklist:
        splitter_pid = worklist.popleft()
        in_worklist.discard(splitter_pid)
        splitter = partitions[splitter_pid]
        if not splitter or sink in splitter:
            continue

        for c in range(ALPHABET_SIZE):
            rev_c = rev_by_char[c]
            # Find all predecessors of splitter on char c, grouped by their current partition
            affected: dict[int, list[int]] = defaultdict(list)
            for v in sorted(splitter):
                preds = rev_c.get(v)
                if preds:
                    for u in preds:
                        affected[state_to_part[u]].append(u)

            for pid in sorted(affected.keys()):
                hit_list = affected[pid]
                part = partitions[pid]
                if len(hit_list) == len(part):
                    continue  # all of part goes to splitter; no split
                hit_set = set(hit_list)
                if len(hit_set) == len(part):
                    continue
                rem_set = part - hit_set
                # Keep larger in pid, create new_pid for smaller
                if len(hit_set) <= len(rem_set):
                    small, large = hit_set, rem_set
                else:
                    small, large = rem_set, hit_set
                partitions[pid] = large
                new_pid = len(partitions)
                partitions.append(small)
                for u in small:
                    state_to_part[u] = new_pid

                if pid in in_worklist:
                    worklist.append(new_pid)
                    in_worklist.add(new_pid)
                else:
                    # Standard Hopcroft: add the smaller of the two
                    worklist.append(new_pid)
                    in_worklist.add(new_pid)

    # Reconstruct minimized DFA deterministically (start_state at index 0, remaining sorted by min member)
    start_pid = state_to_part[0]
    sink_pid = state_to_part[sink]
    valid_pids = [pid for pid in range(len(partitions)) if pid != sink_pid and partitions[pid]]
    valid_pids.remove(start_pid)
    valid_pids.sort(key=lambda pid: min(partitions[pid]))
    ordered_pids = [start_pid] + valid_pids
    pid_to_new = {pid: idx for idx, pid in enumerate(ordered_pids)}

    min_trans: list[dict[int, int]] = []
    min_labels: list[frozenset[str]] = []
    for pid in ordered_pids:
        rep = min(partitions[pid])
        min_labels.append(dfa_labels[rep])
        edges = {}
        for c in sorted(dfa_trans[rep].keys()):
            v = dfa_trans[rep][c]
            vp = state_to_part[v]
            if vp != sink_pid:
                edges[c] = pid_to_new[vp]
        min_trans.append(edges)

    return min_trans, min_labels, 0


def build_afaf_dfa() -> AfafDFA:
    """Compile the complete Afaf lexicon + phrase roles + allowlist into a minimal DFA."""
    t1, t2 = build_lexicon()

    word_labels: dict[str, set[str]] = defaultdict(set)
    for w in sorted(t1):
        word_labels[w].add("T1")
    for w in sorted(t2):
        word_labels[w].add("T2")
    for role_name in sorted(PHRASE_ROLES.keys()):
        for w in sorted(PHRASE_ROLES[role_name]):
            if w:
                word_labels[w].add(role_name)

    nfa_trans, nfa_labels = _build_elongation_nfa(word_labels)
    safe_trans, safe_accept = _build_exact_safe_trie(SAFE_ALLOWLIST)
    dfa_trans, dfa_labels = _determinize_and_subtract(nfa_trans, nfa_labels, safe_trans, safe_accept)
    dfa_trans, dfa_labels = _prune_dead_states(dfa_trans, dfa_labels)
    dfa_before_min = len(dfa_trans)

    min_trans, min_labels, start_state = _hopcroft_minimize(dfa_trans, dfa_labels)

    # Assign compact accept class IDs: 0 = (), 1..K = unique non-empty sorted tuples
    cls_to_id: dict[tuple[str, ...], int] = {(): 0}
    accept_classes: list[tuple[str, ...]] = [()]
    accept_id: list[int] = []
    for lbls in min_labels:
        tup = tuple(sorted(lbls))
        cid = cls_to_id.get(tup)
        if cid is None:
            cid = len(accept_classes)
            cls_to_id[tup] = cid
            accept_classes.append(tup)
        accept_id.append(cid)

    return AfafDFA(
        num_states=len(min_trans),
        start_state=start_state,
        transitions=min_trans,
        accept_id=accept_id,
        accept_classes=accept_classes,
        raw_words=len(word_labels),
        nfa_states=len(nfa_trans),
        dfa_before_min=dfa_before_min,
    )


def run_dfa(dfa: AfafDFA, word: str) -> tuple[str, ...]:
    """Reference Python evaluator for a single raw Arabic word."""
    nw = normalize_word(word)
    if not nw:
        return ()
    s = dfa.start_state
    for ch in nw:
        c = CANON_TO_IDX.get(ch)
        if c is None:
            return ()
        nxt = dfa.transitions[s].get(c)
        if nxt is None:
            return ()
        s = nxt
    return dfa.accept_classes[dfa.accept_id[s]]


def export_symbolic_bundle(dfa: AfafDFA, out_path: Path) -> dict:
    """Export font-agnostic symbolic plugin bundle ready for both Python and future Rust/WASM patchers."""
    # Pack transitions compactly: list of [from_state, char_idx, to_state]
    flat_transitions = []
    for s, edges in enumerate(dfa.transitions):
        for c, nxt in sorted(edges.items()):
            flat_transitions.append([s, c, nxt])

    bundle = {
        "schema": "afaf-otplugin/v1",
        "plugin_id": "afaf",
        "name": "Afaf Arabic Profanity Redaction",
        "version": "1.0.0",
        "alphabet": CANON_LETTERS,
        "char_to_canon": CHAR_TO_CANON,
        "dfa": {
            "num_states": dfa.num_states,
            "start_state": dfa.start_state,
            "accept_classes": [list(c) for c in dfa.accept_classes],
            "accept_states": {
                str(s): dfa.accept_id[s]
                for s in range(dfa.num_states)
                if dfa.accept_id[s] != 0
            },
            "transitions": flat_transitions,
        },
        "multi_word_rules": [list(r) for r in MULTI_WORD_RULES],
        "stats": {
            "raw_words": dfa.raw_words,
            "nfa_states": dfa.nfa_states,
            "dfa_before_min": dfa.dfa_before_min,
            "min_states": dfa.num_states,
            "num_transitions": len(flat_transitions),
            "num_accept_classes": len(dfa.accept_classes) - 1,
        },
    }
    out_path.parent.mkdir(parents=True, exist_ok=True)
    out_path.write_text(json.dumps(bundle, ensure_ascii=False, separators=(",", ":")), encoding="utf-8")
    return bundle


if __name__ == "__main__":
    t0 = time.time()
    dfa = build_afaf_dfa()
    dt = time.time() - t0
    bundle_path = Path(__file__).resolve().parents[1] / "dist" / "afaf_bundle.json"
    bundle = export_symbolic_bundle(dfa, bundle_path)
    st = bundle["stats"]
    print(f"Compiled Afaf DFA in {dt:.2f}s:")
    print(f"  Raw unique words:   {st['raw_words']:,}")
    print(f"  NFA trie states:    {st['nfa_states']:,}")
    print(f"  DFA before min:     {st['dfa_before_min']:,}")
    print(f"  Hopcroft min states:{st['min_states']:,}")
    print(f"  Sparse transitions: {st['num_transitions']:,}")
    print(f"  Accept classes:     {st['num_accept_classes']}")
    for cid, cls in enumerate(dfa.accept_classes):
        if cid > 0:
            print(f"    [{cid:2d}] {cls}")
    print(f"  Bundle saved:       {bundle_path} ({bundle_path.stat().st_size / 1024:.1f} KB)")

    # Quick sanity checks on elongation & allowlist subtraction!
    checks = [
        ("شرموط", True), ("شرموووووطة", True), ("شـرمـوطـة", True),
        ("كسمك", True), ("كسمممممك", True), ("معرص", True), ("معررررصين", True),
        ("اللعين", True), ("اللللللعين", True), ("العين", False),
        ("أحايين", False), ("فخرا", False), ("واحات", False), ("الزبر", False),
        ("القواد", False), ("بنيك", False), ("كسهم", False), ("شرم", False),
    ]
    for w, expect_bad in checks:
        lbls = run_dfa(dfa, w)
        is_bad = ("T1" in lbls) or ("T2" in lbls)
        status = "OK" if is_bad == expect_bad else "FAIL"
        print(f"  [{status}] {w:14s} -> {lbls}")
