"""Measurement unit normalization and measured-reading extraction.

Residual chlorine (and any other concentration) may be reported by the chemist in either
micrograms per litre (μg/L, ug/L, µg/L, including full-width forms) or milligrams per litre
(mg/L). The whole downstream pipeline reasons in canonical units, so every reading is
converted to mg/L before retrieval/condition evaluation. Because 1 mg/L == 1000 μg/L,
equivalent readings (e.g. 400 μg/L and 0.40 mg/L) normalize to the identical value and must
therefore produce identical clauses and conclusions.
"""

from __future__ import annotations

import re

from .contracts import (
    CANONICAL_CONCENTRATION_UNIT,
    CANONICAL_TURBIDITY_UNIT,
    MetricReading,
)

# Accepted concentration spellings. Greek μ, micro-sign µ, ASCII u, and full-width ｕ are all
# treated as the same micro prefix.
CONCENTRATION_UNIT_RE = re.compile(
    r"(?:(?P<micro>μ|µ|u|ｕ)\s*g|[ｍm]g)\s*/\s*[ｌl]",
    re.IGNORECASE,
)
TURBIDITY_UNIT_RE = re.compile(r"NTU", re.IGNORECASE)
PRESSURE_UNIT_RE = re.compile(r"kPa", re.IGNORECASE)

# A numeric token plus its unit, allowing optional spaces and full-width digits (already
# normalized upstream, but keep the pattern tolerant).
MEASURED_VALUE_RE = re.compile(
    r"(?<![<>≤≥])(?P<num>\d+(?:\.\d+)?)\s*"
    r"(?P<unit>(?:(?:μ|µ|u|ｕ)\s*g|[ｍm]g)\s*/\s*[ｌl]|NTU|kPa|%)",
    re.IGNORECASE,
)

# Metric families keyed by the Chinese/English surface terms that identify what was measured.
METRIC_SURFACE_TERMS: tuple[tuple[str, tuple[str, ...]], ...] = (
    ("余氯", ("游离余氯", "游离氯", "余氯", "总氯", "Cl2", "cl2")),
    ("浊度", ("浊度", "NTU", "ntu")),
    ("氨氮", ("氨氮", "NH3-N", "nh3-n")),
    ("溴酸盐", ("溴酸盐", "BrO3", "bro3")),
    ("亚氯酸盐", ("亚氯酸盐", "ClO2-", "clo2-")),
    ("臭氧", ("余臭氧", "臭氧", "O3", "o3")),
    ("跨膜压差", ("跨膜压差", "TMP", "tmp")),
)

# Units that describe a mass concentration (all normalized to mg/L).
_CONCENTRATION_UNITS = frozenset({"mg/L", "μg/L", "ug/L", "µg/L"})


def canonicalize_unit(raw_unit: str) -> tuple[str, float]:
    """Return (canonical_unit, factor_to_canonical) for a reported unit."""
    unit = raw_unit.strip()
    if TURBIDITY_UNIT_RE.fullmatch(unit):
        return CANONICAL_TURBIDITY_UNIT, 1.0
    if PRESSURE_UNIT_RE.fullmatch(unit) or unit == "%":
        return unit, 1.0
    match = CONCENTRATION_UNIT_RE.fullmatch(unit)
    if match is None:
        # Unknown unit: leave untouched so callers can still keep the raw value.
        return unit, 1.0
    if match.group("micro") is not None:
        return CANONICAL_CONCENTRATION_UNIT, 1.0 / 1000.0
    return CANONICAL_CONCENTRATION_UNIT, 1.0


def normalize_reading(metric: str, raw_value: float, raw_unit: str, source: str = "QUERY") -> MetricReading:
    """Convert a single measured value to its canonical-unit representation."""
    canonical_unit, factor = canonicalize_unit(raw_unit)
    canonical_value = round(float(raw_value) * factor, 9)
    return MetricReading(
        metric=metric,
        value=canonical_value,
        unit=canonical_unit,
        raw_value=float(raw_value),
        raw_unit=raw_unit.strip(),
        source=source,
    )


def _metric_for_segment(prefix: str, unit: str) -> str | None:
    """Pick the governing metric within a single clause segment.

    Candidates rank by term specificity (longer, non-generic surface terms win over short
    generic tokens like "O3" that also appear inside other formulas), breaking ties by the
    nearest keyword position to the measured value.
    """
    candidates: list[tuple[int, int, str]] = []
    for metric, terms in METRIC_SURFACE_TERMS:
        for term in terms:
            pos = prefix.rfind(term)
            if pos != -1:
                candidates.append((len(term), pos, metric))
    if candidates:
        candidates.sort(key=lambda item: (item[0], item[1]))
        return candidates[-1][2]
    # Fallback: a bare NTU value with no explicit metric name is a turbidity measurement.
    if "NTU" in unit.upper():
        return "浊度"
    return None


def _segment_spans(text: str) -> list[tuple[int, int]]:
    """Split text into clause segments on punctuation, returning absolute (start, end) spans."""
    spans: list[tuple[int, int]] = []
    start = 0
    for idx, ch in enumerate(text):
        if ch in "，,；;。、":
            if idx > start:
                spans.append((start, idx))
            start = idx + 1
    if start < len(text):
        spans.append((start, len(text)))
    return spans or [(0, len(text))]


def extract_measured_readings(normalized_text: str, source: str = "QUERY") -> list[MetricReading]:
    """Extract actual measured values (not threshold mentions) from a normalized utterance.

    Values preceded by a comparison marker (</>/≤/≥) are threshold references inside the
    question text and are intentionally excluded; only reported measurements are returned.
    Each value is bound to a metric within its own clause segment so an earlier clause's
    metric cannot bleed across a punctuation boundary. When the same metric appears more than
    once, the last occurrence wins, mirroring how a lab correction overwrites an earlier value.
    """
    readings: list[MetricReading] = []
    segments = _segment_spans(normalized_text)
    for match in MEASURED_VALUE_RE.finditer(normalized_text):
        seg_start = next((s for s, e in segments if s <= match.start() < e), 0)
        prefix = normalized_text[seg_start: match.start()]
        metric = _metric_for_segment(prefix, match.group("unit"))
        if metric is None:
            continue
        raw_value = float(match.group("num"))
        raw_unit = match.group("unit").replace(" ", "")
        readings.append(normalize_reading(metric, raw_value, raw_unit, source=source))

    deduped: dict[str, MetricReading] = {}
    for reading in readings:
        deduped[reading.metric] = reading
    return list(deduped.values())


def canonicalize_query_measurements(normalized_text: str) -> str:
    """Rewrite concentration measurements in a query into canonical mg/L values.

    This keeps retrieval text representation independent of the reporting unit, so an
    equivalent μg/L and mg/L query yield the same lexical/vector retrieval signals. Turbidity
    and already-canonical values are left unchanged.
    """
    def _replace(match: re.Match[str]) -> str:
        raw_unit = match.group("unit").replace(" ", "")
        canonical_unit, factor = canonicalize_unit(raw_unit)
        if factor == 1.0:
            return match.group(0)
        value = float(match.group("num")) * factor
        rendered = f"{value:.6f}".rstrip("0").rstrip(".")
        return f"{rendered} {canonical_unit}"

    return MEASURED_VALUE_RE.sub(_replace, normalized_text)
