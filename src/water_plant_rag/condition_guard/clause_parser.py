"""Parse gating conditions out of Chinese SOP clause text and classify clause kind.

A clause is either:
  * ACTION     - it commands an operational intervention (add reagent, switch a pump/valve,
                 adjust a dosing rate, trigger a backwash/test). Such a clause may carry one
                 or more threshold gating conditions joined by "且"/"并" (logical AND).
  * REFERENCE  - it states a control target, a limit, a calibration/monitoring procedure, or
                 background material. It informs the operator but is never an instruction.

Threshold endpoints are strict: Chinese "低于/小于" maps to "<", "高于/大于/超过" maps to ">",
"不低于" to ">=", "不超过/不高于" to "<=", so both ends of every range are checked explicitly.
"""

from __future__ import annotations

import re

from .contracts import ClauseKind, ThresholdCondition
from .reading_normalizer import canonicalize_unit

# Verbs that make a clause an operational instruction rather than background information.
ACTION_VERBS: frozenset[str] = frozenset({
    "增投", "补投", "补氯", "投加", "上调", "下调", "调高", "调低", "调节", "调整",
    "开启", "切换", "触发", "执行", "启动", "联动",
})

# Reference-only intent markers (calibration, sampling, target ranges, monitoring cadence).
REFERENCE_MARKERS: frozenset[str] = frozenset({
    "校准", "取样", "比对", "采用", "测定", "控制目标", "维持在", "稳定", "应稳定",
    "不得超过", "不低于", "确保",
})

# Split a clause into its gating prefix and the commanded action body.
_CONDITION_SPLIT_RE = re.compile(r"[，；。]")
_AND_RE = re.compile(r"且|并且|并|同时")

# One threshold fragment, e.g. "余氯 Cl2 低于 0.40 mg/L" / "浊度超过 0.30 NTU".
_THRESHOLD_RE = re.compile(
    r"(?P<metric>[^，；。0-9]{0,12}?)"
    r"(?P<op>不低于|不高于|不超过|小于等于|大于等于|低于|小于|高于|大于|超过|接近|升至|升到|降到|降至)"
    r"\s*(?P<num>\d+(?:\.\d+)?)\s*(?P<unit>(?:(?:μ|µ|u)\s*g|mg)\s*/\s*[lL]|NTU)",
)

_RANGE_RE = re.compile(
    r"(?P<lo>\d+(?:\.\d+)?)\s*(?:至|到|~|～|-)\s*(?P<hi>\d+(?:\.\d+)?)\s*(?P<unit>NTU|mg/L)",
)

_METRIC_KEYWORDS: tuple[tuple[str, tuple[str, ...]], ...] = (
    ("余氯", ("游离余氯", "游离氯", "余氯", "总氯", "Cl2")),
    ("浊度", ("浊度", "NTU")),
    ("氨氮", ("氨氮", "NH3-N")),
    ("溴酸盐", ("溴酸盐", "BrO3")),
    ("亚氯酸盐", ("亚氯酸盐", "ClO2-")),
    ("臭氧", ("余臭氧", "臭氧", "O3")),
    ("跨膜压差", ("跨膜压差", "TMP")),
)

_OPERATOR_MAP: dict[str, str] = {
    "低于": "<",
    "小于": "<",
    "降至": "<",
    "降到": "<",
    "高于": ">",
    "大于": ">",
    "超过": ">",
    "升至": ">",
    "升到": ">",
    "不低于": ">=",
    "大于等于": ">=",
    "不高于": "<=",
    "不超过": "<=",
    "小于等于": "<=",
    "接近": "approaching",
}


def _detect_metric(text: str) -> str:
    """Identify the water-quality metric a threshold fragment refers to."""
    for metric, keywords in _METRIC_KEYWORDS:
        if any(kw.lower() in text.lower() for kw in keywords):
            return metric
    return "未知指标"


def _to_canonical_threshold(num: float, raw_unit: str) -> tuple[float, str]:
    canonical_unit, factor = canonicalize_unit(raw_unit)
    return round(num * factor, 9), canonical_unit


def parse_threshold_conditions(text: str) -> tuple[ThresholdCondition, ...]:
    """Extract every AND-joined gating threshold condition from a clause string."""
    conditions: list[ThresholdCondition] = []
    for fragment in _AND_RE.split(text):
        for match in _THRESHOLD_RE.finditer(fragment):
            # Use a wider window around the threshold so the metric name (which may sit well
            # before the number, e.g. "出厂水游离余氯 Cl2 低于 0.40") is detected reliably.
            context = fragment[max(0, match.start() - 16): match.end()]
            metric = _detect_metric(context)
            op = _OPERATOR_MAP.get(match.group("op"), ">")
            num = float(match.group("num"))
            threshold, unit = _to_canonical_threshold(num, match.group("unit").replace(" ", ""))
            conditions.append(
                ThresholdCondition(
                    metric=metric,
                    operator=op,  # type: ignore[arg-type]
                    threshold=threshold,
                    unit=unit,
                )
            )
    return tuple(conditions)


def parse_target_ranges(text: str) -> tuple[ThresholdCondition, ...]:
    """Extract declarative numeric target ranges (e.g. 0.45 至 0.80 mg/L) as reference info."""
    ranges: list[ThresholdCondition] = []
    for match in _RANGE_RE.finditer(text):
        lo = float(match.group("lo"))
        hi = float(match.group("hi"))
        unit = match.group("unit")
        metric = _detect_metric(text[max(0, match.start() - 12): match.start()])
        ranges.append(
            ThresholdCondition(
                metric=metric,
                operator="within",
                threshold=lo,
                unit=unit,
                upper_threshold=hi,
            )
        )
    return tuple(ranges)


def classify_clause_kind(text: str, conditions: tuple[ThresholdCondition, ...]) -> ClauseKind:
    """Decide whether a clause is an actionable instruction or reference-only material."""
    has_action_verb = any(verb in text for verb in ACTION_VERBS)
    # A pure target/limit/calibration statement without an intervention verb stays reference.
    if not has_action_verb:
        return "REFERENCE"
    # "维持/确保 ... 目标" style clauses describe a state to hold, not a triggered intervention.
    if any(marker in text for marker in ("控制目标", "维持在")) and not any(
        verb in text for verb in ("增投", "补投", "上调", "下调", "开启", "切换", "触发", "执行")
    ):
        return "REFERENCE"
    return "ACTION"


def split_condition_and_action(text: str) -> tuple[str, str]:
    """Split a clause into (gating-condition prefix, action body) on the first time/condition mark."""
    mark = re.search(r"时[，,]?", text)
    if mark is None:
        return "", text
    return text[: mark.start()], text[mark.end():]
