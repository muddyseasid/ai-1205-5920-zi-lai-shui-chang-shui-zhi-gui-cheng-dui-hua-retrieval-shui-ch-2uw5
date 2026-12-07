"""Hybrid BM25 + dense-sketch cosine retrieval, max-shift Softmax, and free-energy OOD detection."""

from __future__ import annotations

import hashlib
import math
import re
from collections import Counter
from typing import Sequence

from .contracts import PassageCandidate

ASCII_TOKEN_RE = re.compile(r"[A-Za-z0-9]+(?:[-./][A-Za-z0-9]+)*")
CJK_RUN_RE = re.compile(r"[\u4e00-\u9fff]+")

WATER_DOMAIN_ANCHORS: frozenset[str] = frozenset({
    "水厂", "净水", "原水", "出厂水", "滤后水", "沉后水", "清水池", "管网",
    "加氯", "余氯", "游离氯", "总氯", "次氯酸钠", "二氧化氯", "一氯胺", "氯氨",
    "浊度", "混凝", "沉淀", "聚合氯化铝", "臭氧", "预臭氧", "主臭氧", "活性炭",
    "溴酸盐", "氨氮", "亚氯酸盐", "超滤", "超滤膜", "跨膜压差", "反洗", "化验",
    "化验室", "分光光度", "隔膜泵", "计量泵", "投加", "投加率", "排泥", "规程",
    "cl2", "naclo", "nh2cl", "nh3-n", "o3", "bro3", "clo2", "pac", "ntu",
    "mg/l", "kpa", "uf", "tmp", "ceb", "bac", "dpd", "formazin",
})


def tokenize_water_text(text: str) -> list[str]:
    """Tokenize mixed Chinese-English chemical and water-treatment text into lexical terms."""
    tokens: list[str] = []
    for match in ASCII_TOKEN_RE.finditer(text):
        tok = match.group(0).lower()
        tokens.append(tok)
    for match in CJK_RUN_RE.finditer(text):
        run = match.group(0)
        if len(run) == 1:
            tokens.append(run)
            continue
        for size in (2, 3):
            if len(run) >= size:
                for idx in range(len(run) - size + 1):
                    tokens.append(run[idx: idx + size])
    return tokens


def compute_sketch_vector(text: str, dim: int = 64) -> list[float]:
    """Build a deterministic L2-normalized feature-hashing vector over tokens and char trigrams."""
    vec = [0.0] * dim
    tokens = tokenize_water_text(text)
    cleaned = re.sub(r"\s+", " ", text.lower()).strip()
    ngrams = [cleaned[i: i + 3] for i in range(max(0, len(cleaned) - 2))]
    for feat, weight in [(t, 1.4) for t in tokens] + [(g, 0.5) for g in ngrams]:
        digest = hashlib.blake2b(feat.encode("utf-8"), digest_size=8).digest()
        raw_int = int.from_bytes(digest, "little")
        bucket = raw_int % dim
        sign = 1.0 if ((raw_int >> 8) & 1) == 0 else -1.0
        vec[bucket] += sign * weight
    norm = math.sqrt(sum(v * v for v in vec))
    if norm <= 1e-12:
        return vec
    return [v / norm for v in vec]


def cosine_similarity(vec_a: Sequence[float], vec_b: Sequence[float]) -> float:
    """Compute cosine similarity between two equal-length dense sketch vectors."""
    if not vec_a or len(vec_a) != len(vec_b):
        return 0.0
    dot = sum(a * b for a, b in zip(vec_a, vec_b))
    norm_a = math.sqrt(sum(a * a for a in vec_a))
    norm_b = math.sqrt(sum(b * b for b in vec_b))
    if norm_a <= 1e-12 or norm_b <= 1e-12:
        return 0.0
    return max(-1.0, min(1.0, dot / (norm_a * norm_b)))


def stable_softmax(logits: Sequence[float], temperature: float = 1.0) -> list[float]:
    """Compute max-shift numerically stable Softmax probabilities without overflow or NaN."""
    if not logits:
        return []
    temp = max(1e-6, float(temperature))
    scaled = [float(x) / temp for x in logits]
    max_logit = max(scaled)
    exps = [math.exp(x - max_logit) for x in scaled]
    denom = sum(exps)
    if denom <= 0.0 or not math.isfinite(denom):
        uniform = 1.0 / len(logits)
        return [uniform] * len(logits)
    return [val / denom for val in exps]


def compute_helmholtz_free_energy(logits: Sequence[float], temperature: float = 1.0) -> tuple[float, float]:
    """Compute raw and pool-size-calibrated Helmholtz free energy using max-shift log-sum-exp."""
    if not logits:
        return 0.0, 0.0
    temp = max(1e-6, float(temperature))
    scaled = [float(x) / temp for x in logits]
    max_val = max(scaled)
    sum_exp = sum(math.exp(x - max_val) for x in scaled)
    log_sum_exp = max_val + math.log(max(sum_exp, 1e-300))
    raw_energy = -temp * log_sum_exp
    calibrated_energy = raw_energy + temp * math.log(len(logits))
    return raw_energy, calibrated_energy


def has_water_domain_anchor(query: str, tokens: Sequence[str]) -> bool:
    """Verify whether query touches any water-plant domain vocabulary."""
    lowered = query.lower()
    if any(anchor in lowered for anchor in WATER_DOMAIN_ANCHORS):
        return True
    token_set = set(tokens)
    return bool(token_set & WATER_DOMAIN_ANCHORS)


def score_bm25_corpus(
    query_tokens: Sequence[str],
    docs_tokens: Sequence[Sequence[str]],
    k1: float = 1.4,
    b: float = 0.72,
) -> tuple[list[float], list[tuple[str, ...]]]:
    """Compute Okapi BM25 scores and matched lexical terms for candidate passages."""
    num_docs = len(docs_tokens)
    if num_docs == 0 or not query_tokens:
        return [0.0] * num_docs, [() for _ in range(num_docs)]

    avg_dl = sum(len(doc) for doc in docs_tokens) / max(1, num_docs)
    avg_dl = max(avg_dl, 1.0)
    doc_freqs: Counter[str] = Counter()
    for doc in docs_tokens:
        for tok in set(doc):
            doc_freqs[tok] += 1

    unique_q = list(dict.fromkeys(query_tokens))
    scores: list[float] = []
    matches: list[tuple[str, ...]] = []
    for doc in docs_tokens:
        tf_map = Counter(doc)
        doc_len = len(doc)
        score = 0.0
        doc_hits: list[str] = []
        for q_tok in unique_q:
            tf = tf_map.get(q_tok, 0)
            if tf <= 0:
                continue
            df = doc_freqs.get(q_tok, 0)
            idf = math.log(1.0 + (num_docs - df + 0.5) / (df + 0.5))
            denom = tf + k1 * (1.0 - b + b * (doc_len / avg_dl))
            score += idf * ((tf * (k1 + 1.0)) / max(denom, 1e-9))
            doc_hits.append(q_tok)
        scores.append(score)
        matches.append(tuple(doc_hits))
    return scores, matches


def flatten_sop_passages(sops: Sequence[dict[str, object]]) -> list[PassageCandidate]:
    """Expand SOP documents into indexable PassageCandidate items."""
    candidates: list[PassageCandidate] = []
    for sop in sops:
        passages = sop.get("passages", ())
        if not isinstance(passages, (list, tuple)):
            continue
        for item in passages:
            if not isinstance(item, dict):
                continue
            candidates.append(
                PassageCandidate(
                    sop_id=str(sop.get("sop_id", "")),
                    plant_id=str(sop.get("plant_id", "")),
                    zone_id=str(sop.get("zone_id", "")),
                    process_code=str(sop.get("process_code", "")),
                    revision=int(sop.get("revision", 1)),
                    valid_from=str(sop.get("valid_from", "")),
                    valid_to=str(sop.get("valid_to", "")),
                    passage_id=str(item.get("passage_id", "")),
                    clause_no=str(item.get("clause_no", "")),
                    text=str(item.get("text", "")),
                )
            )
    return candidates
