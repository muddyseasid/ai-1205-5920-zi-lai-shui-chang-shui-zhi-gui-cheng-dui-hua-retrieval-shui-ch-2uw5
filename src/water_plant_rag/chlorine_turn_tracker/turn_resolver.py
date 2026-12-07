"""Chemical normalization with exact UTF-8 byte-offset alignment and multi-turn coreference."""

from __future__ import annotations

import re
from typing import Sequence

from .contracts import (
    DialogSessionState,
    ExtractedEntitySpan,
    NormalizedUtterance,
)

SUBSCRIPT_MAP: dict[str, str] = {
    "₀": "0", "₁": "1", "₂": "2", "₃": "3", "₄": "4",
    "₅": "5", "₆": "6", "₇": "7", "₈": "8", "₉": "9",
    "₊": "+", "₋": "-",
}

SUPERSCRIPT_MAP: dict[str, str] = {
    "⁰": "0", "¹": "1", "²": "2", "³": "3", "⁴": "4",
    "⁵": "5", "⁶": "6", "⁷": "7", "⁸": "8", "⁹": "9",
    "⁺": "+", "⁻": "-",
}

FULLWIDTH_PUNCT_MAP: dict[str, str] = {
    "\u3000": " ",
    "．": ".",
    "，": ",",
    "：": ":",
    "；": ";",
    "／": "/",
    "－": "-",
    "＋": "+",
    "％": "%",
    "（": "(",
    "）": ")",
    "＞": ">",
    "＜": "<",
    "＝": "=",
}

CHEMICAL_PATTERNS: tuple[tuple[str, re.Pattern[str]], ...] = (
    ("NaClO", re.compile(r"\bNaClO\b|次氯酸钠", re.IGNORECASE)),
    ("NH2Cl", re.compile(r"\bNH2Cl\b|一氯胺", re.IGNORECASE)),
    ("NH3-N", re.compile(r"\bNH3-N\b|氨氮", re.IGNORECASE)),
    ("BrO3-", re.compile(r"BrO3(?:-|\s|$)|溴酸盐", re.IGNORECASE)),
    ("ClO2-", re.compile(r"ClO2-|亚氯酸盐", re.IGNORECASE)),
    ("ClO2", re.compile(r"\bClO2\b(?!-)|二氧化氯", re.IGNORECASE)),
    ("Cl2", re.compile(r"\bCl2\b|游离余氯|游离氯|余氯", re.IGNORECASE)),
    ("O3", re.compile(r"\bO3\b|预臭氧|主臭氧|臭氧", re.IGNORECASE)),
    ("PAC", re.compile(r"\bPAC\b|聚合氯化铝", re.IGNORECASE)),
)

MEASUREMENT_PATTERN = re.compile(
    r"(?P<num>\d+(?:\.\d+)?)\s*"
    r"(?P<unit>(?:(?:μ|µ|u|ｕ)\s*g|[ｍm]g)\s*/\s*[ｌl]|NTU|kPa|%|分钟)",
    re.IGNORECASE,
)

ZONE_HINTS: tuple[tuple[str, tuple[str, ...]], ...] = (
    ("Z-O3BAC", ("臭氧", "活性炭", "BAC", "O3", "溴酸盐", "碳滤池")),
    ("Z-MEM", ("超滤膜", "UF", "跨膜压差", "TMP", "CEB", "化学加强反洗", "膜丝")),
    ("Z-FLOC", ("混凝", "沉淀", "PAC", "聚合氯化铝", "斜管", "澄清池")),
    ("Z-CHL", ("加氯", "次氯酸钠", "NaClO", "余氯", "Cl2", "一氯胺", "NH2Cl", "二氧化氯", "ClO2", "清水池")),
    ("Z-LAB", ("化验室", "DPD", "散射浊度计", "Formazin", "校准")),
)

METRIC_HINTS: tuple[tuple[str, tuple[str, ...]], ...] = (
    ("余氯", ("余氯", "Cl2", "游离氯", "总氯")),
    ("浊度", ("浊度", "NTU")),
    ("氨氮", ("氨氮", "NH3-N")),
    ("溴酸盐", ("溴酸盐", "BrO3")),
    ("跨膜压差", ("跨膜压差", "TMP", "kPa")),
    ("亚氯酸盐", ("亚氯酸盐", "ClO2-")),
)

COREFERENCE_PRONOUNS: tuple[str, ...] = (
    "它", "该池", "那个池", "这个指标", "该指标", "刚才那个", "那台泵", "那泵", "上述", "上调后", "下调后", "该药剂",
)


def _normalize_single_char(ch: str) -> str:
    code = ord(ch)
    if 0xFF01 <= code <= 0xFF5E:
        mapped = chr(code - 0xFEE0)
        return mapped
    if ch in FULLWIDTH_PUNCT_MAP:
        return FULLWIDTH_PUNCT_MAP[ch]
    if ch in SUBSCRIPT_MAP:
        return SUBSCRIPT_MAP[ch]
    if ch in SUPERSCRIPT_MAP:
        return SUPERSCRIPT_MAP[ch]
    return ch


def normalize_with_byte_offsets(raw_text: str) -> tuple[str, list[tuple[int, int, int, int]]]:
    """Normalize full-width, subscript, and superscript chars while tracking exact raw byte spans."""
    norm_chars: list[str] = []
    alignment: list[tuple[int, int, int, int]] = []
    byte_cursor = 0
    for char_idx, ch in enumerate(raw_text):
        char_byte_len = len(ch.encode("utf-8"))
        b_start = byte_cursor
        b_end = byte_cursor + char_byte_len
        byte_cursor = b_end

        mapped = _normalize_single_char(ch)
        for out_ch in mapped:
            norm_chars.append(out_ch)
            alignment.append((char_idx, char_idx + 1, b_start, b_end))
    return "".join(norm_chars), alignment


def _span_to_raw(
    raw_text: str,
    alignment: Sequence[tuple[int, int, int, int]],
    norm_start: int,
    norm_end: int,
) -> tuple[str, int, int, int, int]:
    """Map a slice [norm_start, norm_end) on normalized text back to raw char & byte spans."""
    if norm_start >= norm_end or norm_end > len(alignment):
        return "", 0, 0, 0, 0
    first = alignment[norm_start]
    last = alignment[norm_end - 1]
    c_start, c_end = first[0], last[1]
    b_start, b_end = first[2], last[3]
    return raw_text[c_start:c_end], c_start, c_end, b_start, b_end


_MICRO_PREFIX_RE = re.compile(r"^(?:μ|µ|u)\s*g\s*/\s*l$", re.IGNORECASE)


def _canonical_measurement(num_text: str, unit_text: str) -> str:
    """Normalize a concentration measurement to mg/L; leave other units untouched."""
    unit = unit_text.replace(" ", "")
    if _MICRO_PREFIX_RE.match(unit):
        value = float(num_text) / 1000.0
        rendered = f"{value:.6f}".rstrip("0").rstrip(".")
        return f"{rendered} mg/L"
    return f"{num_text} {unit_text}"


def analyze_utterance(raw_text: str) -> NormalizedUtterance:
    """Normalize raw utterance and extract chemical/measurement spans with exact byte offsets."""
    normalized, alignment = normalize_with_byte_offsets(raw_text)
    entities: list[ExtractedEntitySpan] = []
    seen_spans: set[tuple[str, int, int]] = set()

    for canonical_chem, pattern in CHEMICAL_PATTERNS:
        for match in pattern.finditer(normalized):
            n_start, n_end = match.span()
            if canonical_chem in ("BrO3-",) and normalized[n_start:n_end].endswith((" ", "\t")):
                n_end -= 1
            raw_frag, c_start, c_end, b_start, b_end = _span_to_raw(raw_text, alignment, n_start, n_end)
            key = ("CHEMICAL", b_start, b_end)
            if raw_frag and key not in seen_spans:
                seen_spans.add(key)
                entities.append(
                    ExtractedEntitySpan(
                        entity_type="CHEMICAL",
                        canonical_value=canonical_chem,
                        raw_fragment=raw_frag,
                        char_start=c_start,
                        char_end=c_end,
                        byte_start=b_start,
                        byte_end=b_end,
                    )
                )

    for match in MEASUREMENT_PATTERN.finditer(normalized):
        n_start, n_end = match.span()
        raw_frag, c_start, c_end, b_start, b_end = _span_to_raw(raw_text, alignment, n_start, n_end)
        canonical_meas = f"{match.group('num')} {match.group('unit')}"
        normalized_meas = _canonical_measurement(match.group("num"), match.group("unit"))
        key = ("MEASUREMENT", b_start, b_end)
        if raw_frag and key not in seen_spans:
            seen_spans.add(key)
            entities.append(
                ExtractedEntitySpan(
                    entity_type="MEASUREMENT",
                    canonical_value=canonical_meas,
                    raw_fragment=raw_frag,
                    char_start=c_start,
                    char_end=c_end,
                    byte_start=b_start,
                    byte_end=b_end,
                    normalized_value=normalized_meas,
                )
            )

    entities.sort(key=lambda item: (item.byte_start, item.byte_end))
    raw_byte_len = len(raw_text.encode("utf-8"))
    return NormalizedUtterance(
        raw_text=raw_text,
        normalized_text=normalized,
        raw_byte_length=raw_byte_len,
        entities=tuple(entities),
    )


def infer_zone_from_text(normalized_text: str) -> str | None:
    """Infer target water-plant workshop/zone from normalized query terms."""
    lowered = normalized_text.lower()
    best_zone: str | None = None
    best_hits = 0
    for zone_id, keywords in ZONE_HINTS:
        hits = sum(1 for kw in keywords if kw.lower() in lowered)
        if hits > best_hits:
            best_hits = hits
            best_zone = zone_id
    return best_zone


def infer_metrics_from_text(normalized_text: str) -> list[str]:
    """Detect water-quality metrics referenced in normalized text."""
    lowered = normalized_text.lower()
    found: list[str] = []
    for metric, keywords in METRIC_HINTS:
        if any(kw.lower() in lowered for kw in keywords):
            found.append(metric)
    return found


def merge_turn_context(
    state: DialogSessionState,
    utterance: NormalizedUtterance,
) -> tuple[str, list[str], list[str], str | None, list[str]]:
    """Update multi-turn session state and expand elliptical or anaphoric chemist queries."""
    norm_text = utterance.normalized_text
    detected_chems = list(
        dict.fromkeys(e.canonical_value for e in utterance.entities if e.entity_type == "CHEMICAL")
    )
    detected_metrics = infer_metrics_from_text(norm_text)
    detected_zone = infer_zone_from_text(norm_text)

    resolved_pronouns = [p for p in COREFERENCE_PRONOUNS if p in norm_text]
    has_anaphora = bool(resolved_pronouns) or (
        len(state.turn_history) > 0
        and (not detected_zone or detected_zone == state.active_zone_id)
    )

    effective_zone = detected_zone or state.active_zone_id
    effective_chems = list(dict.fromkeys(detected_chems + (state.active_chemicals if has_anaphora else [])))
    effective_metrics = list(dict.fromkeys(detected_metrics + (state.active_metrics if has_anaphora else [])))

    carry_tokens: list[str] = []
    if has_anaphora:
        if effective_zone and not detected_zone:
            carry_tokens.append(effective_zone)
        for chem in state.active_chemicals:
            if chem not in detected_chems:
                carry_tokens.append(chem)
        for metric in state.active_metrics:
            if metric not in detected_metrics:
                carry_tokens.append(metric)

    expanded = norm_text if not carry_tokens else f"{norm_text} [上下文补充: {' '.join(carry_tokens)}]"

    if detected_zone:
        state.active_zone_id = detected_zone
    if detected_chems:
        state.active_chemicals = list(dict.fromkeys(detected_chems + state.active_chemicals))[:6]
    if detected_metrics:
        state.active_metrics = list(dict.fromkeys(detected_metrics + state.active_metrics))[:6]
    if effective_zone:
        state.last_process_topic = effective_zone
    state.turn_history.append(norm_text)

    return expanded, effective_chems, effective_metrics, effective_zone, resolved_pronouns
