"""
Iceberg Translation Layer — Theoria↔Renderer 수면 레이어

Theoria(Flash/Left Brain)의 분석 데이터를 Renderer(Main/Right Brain)가 소비할
관찰 가능한 행동 힌트로 번역한다. 분석 용어, 수치, 프레임워크 이름은 제거되고
descriptor와 행동 방향만 전달된다.

설계 원칙:
- DAI를 읽기만 한다 (절대 in-place 수정 금지 — bus.dai 보존)
- 모든 함수는 str을 반환한다
- 번역 실패 시 graceful fallback ("" 또는 원본 통과)

수면 기준: "Does this exist without cognitive processing?"
→ YES = 수면 위 (Renderer에 전달)
→ NO = 수면 아래 (코드가 번역 또는 제거)
"""

import logging
import re
from typing import Any, Dict, List, Optional, Tuple

import config  # [2026-07-22 카드1] 플래그·선별 상수 참조 (config는 leaf 모듈 — 순환 없음)

logger = logging.getLogger("Iceberg")

# =========================================================
# 동적 수면 (Water Level) 시스템
# =========================================================

_WATER_LEVEL = {
    "summary":  0.9,
    "combat":   0.8,
    "normal":   0.5,
    "social":   0.3,
    "intimate": 0.1,
}

_ENERGY_MOD = {
    "idle":       -0.1,
    "stagnant":   -0.05,
    "rising":      0.0,
    "detonation": +0.2,
    "aftershock": -0.15,
}


def _calc_depth(scene_type: str = "normal", energy: str = "idle") -> float:
    """수면 높이 계산. 높을수록 정보가 적게 노출됨."""
    base = _WATER_LEVEL.get(scene_type, 0.5)
    mod = _ENERGY_MOD.get(energy, 0.0)
    return max(0.0, min(1.0, base + mod))


# =========================================================
# NPC별 동적 수면 (Per-NPC Depth Knobs)
# =========================================================

# --- 세션 단계 보정 ---
_TURN_THRESHOLDS = [(3, 0.10), (8, 0.00)]
_TURN_LATE_MOD = -0.05


def _turn_mod(turn_count: int) -> float:
    """세션 단계별 전역 depth 보정."""
    for threshold, mod in _TURN_THRESHOLDS:
        if turn_count <= threshold:
            return mod
    return _TURN_LATE_MOD


# --- 트리거 보정 ---
def _trigger_depth_mod(priority: int) -> float:
    """autonomous trigger priority → depth 보정. pri 1~7 → -0.04 ~ -0.25."""
    if priority <= 0:
        return 0.0
    return -(0.04 + (min(priority, 7) - 1) * 0.035)


# --- 커넥션 보정 ---
def _connection_depth_mod(depth_value: int) -> float:
    """connection depth 0-100 → depth 보정. 0.0 ~ -0.15."""
    if depth_value <= 0:
        return 0.0
    return -(min(depth_value, 100) / 100) * 0.15


# --- 태도 변화 보정 ---
_TRAJECTORY_DEPTH_MOD = {
    "warming": -0.05, "cooling": -0.03, "volatile": -0.08,
    "stable": 0.00, "improving": -0.05, "declining": -0.03,
}

# --- Lack 층 보호 바닥 ---
_DEFAULT_FLOOR = 0.20   # 기본: Lack(▸절대 직접 말하지 마) 비노출
_EXTREME_FLOOR = 0.15   # intimate + 유대(80+) + 트리거 동시 충족 시에만


def translate_input_brief(
    input_analysis: Optional[Dict[str, Any]] = None,
    observation: str = "",
    user_intent: str = "",
    position_effect: str = "",
) -> str:
    """[2026-07-22 Phase 3-b] 입력 분석 → **문장 브리핑**.

    종전 S13은 분석 원문 직행 1위였다: `Original:/Enhanced:/Plausibility:/Momentum:/LogicTrace: A → B → C`.
    필드명·화살표 추론 체인이 그대로 렌더러에 도착 → 지성화(#3)의 최상류 공급원.

    처분(전 필드 엔진 소비 0 실측):
      - LogicTrace  → **드롭**. 좌뇌 내부 추론 흔적이지 장면 재료가 아니다.
      - Original    → **드롭**. 유저 입력 원문은 S32에 이미 있다(중복).
      - Plausibility→ 비정상(Low/Impossible)일 때만 한 줄. High는 침묵(정상은 말하지 않는다).
      - Momentum    → Closed일 때만 한 줄. Open은 기본값이라 침묵.
      - Enhanced/Observation/UserIntent → 문장 그대로.
    """
    ia = input_analysis if isinstance(input_analysis, dict) else {}
    lines: List[str] = []

    def _s(v) -> str:
        return v.strip() if isinstance(v, str) and v.strip() and v.strip().lower() != "null" else ""

    _obs = _s(observation)
    _enh = _s(ia.get("Enhanced"))
    if _obs:
        lines.append(_obs.rstrip("."))
    if _enh and _enh != _obs:
        lines.append(_enh.rstrip("."))

    _intent = _s(user_intent)
    if _intent:
        lines.append(f"What the player is reaching for: {_intent.rstrip('.')}")

    _plaus = _s(ia.get("Plausibility")).lower()
    if _plaus.startswith("imposs"):
        lines.append("The attempt overreaches what this world allows; it fails, or a price follows")
    elif _plaus.startswith("low"):
        lines.append("The attempt strains plausibility; it can land, but not cleanly")

    if _s(ia.get("Momentum")).lower().startswith("clos"):
        lines.append("This move closes a thread rather than opening one")

    body = ". ".join(lines).strip()
    if body and not body.endswith("."):
        body += "."
    _pe = _s(position_effect)
    if _pe:
        body = (body + "\n" + _pe) if body else _pe
    return body


def translate_scene_holds(
    aspects: Optional[list] = None,
    sensory: Optional[list] = None,
    habitus: Optional[Dict[str, Any]] = None,
) -> str:
    """[2026-07-22 Phase 3-b] 장면이 쥐고 있는 것들 → 문장.

    종전: `### Scene Aspects` + `- 항목` / `- anchor → memory_link` / `- key: value` 원문 리스트.
    헤더·불릿·화살표가 그대로 렌더러에 도착(원문 직행 2위) → 목록을 훑어 소진하는 산문 유발.
    지금: 한 문단의 문장. 항목은 재료지 체크리스트가 아니다.
    """
    out: List[str] = []

    def _clean(v) -> str:
        return str(v).strip().rstrip(".") if v is not None and str(v).strip() else ""

    # [2026-09-24 감사] Theoria Aspects 원소는 {"text","for_or_against","reason"} dict — 전엔 str(dict)가
    #   그대로 "The scene holds: {'text': ...}" 파이썬 repr 로 렌더러에 도착했다. text 만 쓴다(문자열 원소도 허용).
    def _asp_text(a):
        return _clean(a.get("text") or a.get("name")) if isinstance(a, dict) else _clean(a)
    _asp = [_asp_text(a) for a in (aspects or []) if _asp_text(a)]
    if _asp:
        out.append("In the scene: " + ", ".join(_asp[:5]) + ".")   # [2026-10-10 끝 긍정문] "The scene holds:" → "In the scene:"

    _anchors = []
    for s in (sensory or []):
        if isinstance(s, dict):
            _a = _clean(s.get("anchor"))
            _m = _clean(s.get("memory_link"))
            if _a:
                _anchors.append(f"{_a} carries {_m}" if _m else _a)
        elif _clean(s):
            _anchors.append(_clean(s))
    if _anchors:
        out.append("Within reach of the senses: " + "; ".join(_anchors[:4]) + ".")

    if isinstance(habitus, dict):
        _hab = [_clean(v) for v in habitus.values() if _clean(v)]
        if _hab:
            out.append("Shaping how people move here: " + "; ".join(_hab[:4]) + ".")

    return " ".join(out)


def select_foreground(
    psyche_data: Optional[Dict[str, Any]] = None,
    emotion_states: Optional[Dict[str, Any]] = None,
    autonomous_triggers: Optional[list] = None,
    npc_attitudes: Optional[Dict[str, Any]] = None,
    user_named: Optional[list] = None,
    prev_foreground: Optional[list] = None,
) -> Tuple[List[str], List[str]]:
    """[2026-07-22 카드1] 이번 턴 포어그라운드 선별. Returns: (fg, bg).

    지시문("Foreground is 1-2 per turn")과 공급을 일치시키는 기관. 종전 공급은 매 턴 전원
    풀 리드라 형태가 "전원 동등"이라고 말하고 있었다(=균일 밀도의 공급측 원인).

    결정론: 점수 정렬 + 이름 타이브레이크. dict 반복 순서에 의존하지 않는다(Pass D-2 교훈).
    강제: user_named(유저가 직접 지목·대화)는 상한을 넘어서라도 fg.
    히스테리시스: 2위와의 점수 차가 임계 미만이면 직전 턴 fg를 유지(인물 깜빡임 방지).
    """
    names = sorted([n for n in (psyche_data or {}) if n and isinstance(n, str)])
    if not names:
        return [], []
    _cap = getattr(config, "FOREGROUND_CAP", 2)
    _hys = getattr(config, "FOREGROUND_HYSTERESIS", 0.15)
    _rot = getattr(config, "FOREGROUND_ROTATION_PENALTY", 0.08)
    prev = set(prev_foreground or [])
    forced = {n for n in (user_named or []) if n in names}

    # 트리거 우선도 맵 (priority 높을수록 가점)
    trig: Dict[str, int] = {}
    for t in (autonomous_triggers or []):
        if isinstance(t, dict):
            _n = t.get("npc_name", "")
            if _n in names:
                trig[_n] = max(trig.get(_n, 0), int(t.get("priority", 0) or 0))

    scored: List[Tuple[float, str]] = []
    for n in names:
        s = 0.0
        st = (emotion_states or {}).get(n)
        if st is not None:
            try:
                s += float(getattr(st, "intensity", 0.0) or 0.0)
                if getattr(st, "spike_detected", False):
                    s += 0.5
            except Exception:
                pass
        if n in trig:
            s += min(trig[n], 7) * 0.05
        att = (npc_attitudes or {}).get(n)
        if isinstance(att, dict):
            # [2026-09-24 감사] 실제 값은 improving/declining/stable(domain_manager.trajectory_from_delta) —
            #   rising/falling 만 봐서 태도 변화 가점이 한 번도 안 붙었다. 옛 표기도 같이 받는다.
            s += {"rising": 0.15, "falling": 0.15, "improving": 0.15, "declining": 0.15}.get(
                str(att.get("trajectory", "")).lower(), 0.0)
        if n in prev:
            s -= _rot
        scored.append((s, n))

    scored.sort(key=lambda x: (-x[0], x[1]))

    fg: List[str] = []
    for _s, _n in scored:
        if len(fg) >= _cap:
            break
        fg.append(_n)

    # 히스테리시스: 경계선(마지막 fg vs 첫 bg) 점수 차가 미미하면 직전 fg를 우선
    if len(scored) > _cap and prev:
        _last_in = scored[_cap - 1]
        _first_out = scored[_cap]
        if abs(_last_in[0] - _first_out[0]) < _hys and _first_out[1] in prev and _last_in[1] not in prev:
            fg[_cap - 1] = _first_out[1]

    for n in sorted(forced):
        if n not in fg:
            fg.append(n)   # 유저 지목은 상한 초과 허용

    bg = [n for n in names if n not in fg]
    return fg, bg


def compute_npc_depths(
    npc_names: list,
    scene_type: str,
    energy: str,
    turn_count: int = 0,
    autonomous_triggers: Optional[list] = None,
    connection_depths: Optional[Dict[str, int]] = None,
    npc_attitudes: Optional[Dict[str, Any]] = None,
) -> Dict[str, float]:
    """NPC별 수면 깊이 계산. {npc_name: depth}."""
    # [Sprint J 2026-04-28] npc_names None/non-list 안전 가드
    if not npc_names or not isinstance(npc_names, list):
        return {}
    base = _calc_depth(scene_type, energy)
    t_mod = _turn_mod(turn_count)
    global_depth = max(0.0, min(1.0, base + t_mod))

    result = {name: global_depth for name in npc_names if name and isinstance(name, str)}

    # 트리거 매핑 (NPC → 최고 priority)
    trigger_map: Dict[str, int] = {}
    if autonomous_triggers:
        for t in autonomous_triggers:
            if not isinstance(t, dict):   # [07-28] 자매 함수 select_foreground와 가드 일관성
                continue
            n = t.get("npc_name", "")
            p = t.get("priority", 0)
            if n in result:
                trigger_map[n] = max(trigger_map.get(n, 0), p)
                result[n] += _trigger_depth_mod(p)

    # 커넥션 깊이 보정
    conn_map = connection_depths or {}
    for name, dv in conn_map.items():
        if name in result and dv > 0:
            result[name] += _connection_depth_mod(dv)

    # 태도 변화 보정
    if npc_attitudes:
        for name, att in npc_attitudes.items():
            if name in result and isinstance(att, dict):
                traj = att.get("trajectory", "stable")
                result[name] += _TRAJECTORY_DEPTH_MOD.get(traj, 0.0)

    # Floor 적용: 기본 0.2, 극한 조건(intimate+유대+트리거) 시 0.15
    for name in result:
        has_trigger = name in trigger_map
        conn_val = conn_map.get(name, 0)
        is_extreme = (scene_type == "intimate" and conn_val >= 80 and has_trigger)
        floor = _EXTREME_FLOOR if is_extreme else _DEFAULT_FLOOR
        result[name] = max(floor, min(1.0, result[name]))

    return result


# =========================================================
# Utility
# =========================================================

def _to_tier(value: float, tiers: List[Tuple[float, str]]) -> str:
    """수치를 서수 tier로 변환."""
    for threshold, label in tiers:
        if value <= threshold:
            return label
    return tiers[-1][1] if tiers else "unknown"



# =========================================================
# 1. psyche_states (Slot 14)
# =========================================================

_POLYVAGAL_NOTATION = {
    "ventral":     "soma | ♪ mp, andante, legato | ▶ two-shot, parallel [diffused, warm, solid] | ◎ midground",
    "sympathetic": "soma | ♪ f, allegro, staccato | ▶ close-up, back-to-back, cut [side_light, cool, vivid] | ◎ foreground",
    "dorsal":      "soma | ♪ pp, largo, legato | ▶ long-take, pillow [single_source, grey, washed] | ◎ spotlight",
}

_CULTURAL_AFFECT_NOTATION = {
    "han":       "affect | ♪ p, adagio, legato, diminuendo | ▶ long-take, back-to-back [backlight, grey, washed] | ◎ background",
    "jeong":     "affect | ♪ mp, andante, legato | ▶ two-shot, pillow [diffused, amber, solid] | ◎ midground",
    "hwabyung":  "affect | ♪ ff, presto, sforzando | ▶ close-up, facing [side_light, crimson, vivid] | ◎ foreground",
    "nunchi":    "affect | ♪ p, andante, staccato | ▶ over-the-shoulder, height-gap [side_light, grey] | ◎ foreground",
    "chaemyeon": "affect | ♪ mf, andante, legato | ▶ two-shot, facing [high_key, solid] | ◎ midground",
    "simma":     "affect | ♪ mf, allegro, staccato, crescendo | ▶ close-up [side_light, amber, vivid] | ◎ foreground",
    "gi":        "affect | ♪ f, allegro, marcato | ▶ wide, height-gap [single_source, vivid] | ◎ midground",
}

_DISSOCIATION_NOTATION = {
    "mild":     "consciousness | ♪ pp, adagio, legato | ▶ eye-level, pillow [diffused, grey, pastel] | ◎ background",
    "moderate": "consciousness | ♪ pp, largo, staccato | ▶ high-angle, height-gap [single_source, grey, washed] | ◎ glimpses",
    "severe":   "consciousness | ♪ pp, largo, legato | ▶ long-take, back-to-back [low_key, grey, washed] | ◎ spotlight",
}

_LAYER_RENAMES = {
    "Surface": "▸usual(80%)",
    "Adaptation": "▸repeat-pattern",
    "Core": "▸only-at-the-edge",
    "Lack": "▸beneath the surface",
}


def _rename_layer_labels(deep_read: str) -> str:
    """4층 분석 레이블 → 렌더링 가중치 교체."""
    result = deep_read
    for eng, kor in _LAYER_RENAMES.items():
        result = result.replace(f"{eng}:", f"{kor}:")
        result = result.replace(f"{eng}：", f"{kor}:")
    return result


def _filter_deep_read_by_depth(deep_read: str, depth: float) -> str:
    """depth에 따라 deep_read 노출 범위를 제한."""
    if depth >= 0.8:
        return ""
    renamed = _rename_layer_labels(deep_read)
    if depth >= 0.6:
        # ▸usual only
        lines = renamed.split("▸")
        kept = [lines[0]]  # prefix before first ▸
        for part in lines[1:]:
            if part.startswith("usual"):
                kept.append("▸" + part)
        return "".join(kept).strip()
    if depth >= 0.4:
        # ▸usual + ▸repeat-pattern
        lines = renamed.split("▸")
        kept = [lines[0]]
        for part in lines[1:]:
            if part.startswith("usual") or part.startswith("repeat-pattern"):
                kept.append("▸" + part)
        return "".join(kept).strip()
    if depth >= 0.2:
        # ▸only-at-the-edge included
        lines = renamed.split("▸")
        kept = [lines[0]]
        for part in lines[1:]:
            if not part.startswith("beneath the surface"):
                kept.append("▸" + part)
        return "".join(kept).strip()
    # depth < 0.2: 전부 노출
    return renamed


# 색 변조 vocab (Phase 1: per-NPC 빛 진폭 — warm-cluster 깸, Phase 2 compositor 입력 먹이)
# 트리플 = NPC에게 내리쬐는 빛: [lighting 세팅, hue 색온도, saturation 강도]
_HUE_GENERIC = {"warm", "amber", "cool", "grey"}   # crimson 등 distinctive hue는 보존(변조 제외)
_SAT_TOKENS = {"solid", "vivid", "washed", "pastel"}
_LIGHT_SOFT = {"diffused", "high_key"}             # backlight/single_source/golden_hour=distinctive, 보존
_LIGHT_HARD = {"side_light", "low_key"}


def _modulate_color_triplet(triplet: str, valence) -> str:
    """[lighting, hue, saturation] 트리플을 valence로 변조 (= NPC에게 내리쬐는 빛).
    hue: valence 부호 → 색온도(neg→cool/grey, pos→amber). generic hue만, crimson 등 distinctive 보존.
    saturation: |valence| → 강도(강한 정동→vivid, 밋밋→washed).
    lighting: |valence| → 경도(강한 정동→side_light 강한 빛, 밋밋→diffused 부드러운 빛). distinctive 보존.
    위치 아닌 vocab으로 토큰 식별(2~3토큰 가변)."""
    if not isinstance(valence, (int, float)):
        return triplet
    toks = [t.strip() for t in triplet.split(",")]
    av = abs(valence)
    for i, t in enumerate(toks):
        if t in _HUE_GENERIC:
            if valence <= -40:
                toks[i] = "cool"
            elif valence <= -15:
                toks[i] = "grey"
            elif valence >= 50:
                toks[i] = "amber"
        elif t in _SAT_TOKENS:
            if av >= 60:
                toks[i] = "vivid"
            elif av <= 15:
                toks[i] = "washed"
        elif t in _LIGHT_SOFT:
            if av >= 60:
                toks[i] = "side_light"
        elif t in _LIGHT_HARD:
            if av <= 15:
                toks[i] = "diffused"
    return ", ".join(toks)


def _value_modulate_notation(notation: str, psyche_val, relation_val) -> str:
    """valence value(-100~+100)로 enum-base ♪▶◎에 intra-state 변주 삽입 (trajectory 삽입 패턴 일반화).
    psyche.value → ♪ 수식어, relation.value → ▶ 거리. 같은 polyvagal state라도 NPC별로 갈라짐.
    (2026-06-25: enum 고정 노테이션의 narrowness 보완 — 재료 더 먹여 변주.)"""
    if not notation:
        return notation
    if isinstance(psyche_val, (int, float)):
        m = ""
        if psyche_val <= -50:
            m = "marcato"
        elif psyche_val <= -20:
            m = "staccato"
        elif psyche_val >= 50:
            m = "dolce"
        if m and " | ▶" in notation:
            notation = notation.replace(" | ▶", f", {m} | ▶", 1)
    if isinstance(relation_val, (int, float)):
        c = ""
        if relation_val >= 50:
            c = "push-in"
        elif relation_val <= -50:
            c = "pull-back"
        if c and " | ◎" in notation:
            notation = notation.replace(" | ◎", f", {c} | ◎", 1)
    # [color] 트리플 변조: valence 부호→hue 온도, |valence|→saturation 강도 (warm-cluster 깸)
    if isinstance(psyche_val, (int, float)):
        _cm = re.search(r"\[([^\]]+)\]", notation)
        if _cm:
            notation = notation[:_cm.start(1)] + _modulate_color_triplet(_cm.group(1), psyche_val) + notation[_cm.end(1):]
    return notation


def translate_psyche_states(
    psyche_data: dict,
    scene_type: str = "normal",
    energy: str = "idle",
    npc_depths: Optional[Dict[str, float]] = None,
    foreground: Optional[List[str]] = None,
    vc_values: Optional[Dict[str, Tuple[Optional[int], Optional[int]]]] = None,
) -> str:
    """6축 심리 데이터 → 관찰 가능한 행동 힌트로 변환.

    [2026-10-12 C23] vc_values = {Theoria 이름: (활력|None, 평형|None)} — slot_manager가
    custom_vars.npc_vc_values로 모아 넘긴다(이 모듈은 저장소를 읽지 않는다). 값이 strained·collapsing
    구간이면 soma 표기 아래 한 줄씩. fg 인물만(bg는 지금처럼 첫 표기 하나). 숫자는 급식 줄 몫.

    [2026-07-22 카드1] foreground가 주어지면 **fg=압력 풀 / bg=한 줄**로 강약을 만든다.
    - fg: 노테이션 + descriptor 전축 + 압력(drives/can — 10-09 cannot→can) + resurfacing
    - bg: 노테이션 최소 + soma descriptor + 압력 drives 1줄  ("한 줄로 산다", 소멸 아님)
    deep_read 방출은 DEEPREAD_EMIT=False면 중지(상류 전용 — emotion_engine이 소비 (npc_autonomous는 컨텍스트에 담기만 하고 어느 트리거도 안 읽음, 07-28 실측)).
    npc_depths는 롤백 경로(구 동작) 전용.
    """
    if not psyche_data or not isinstance(psyche_data, dict):
        return ""

    global_depth = _calc_depth(scene_type, energy)
    lines = []
    _npc_notations = []  # Phase 2: cross-NPC 대비용 per-NPC 대표 노테이션(색 변조된 soma) 수집

    for name, state in psyche_data.items():
        if isinstance(state, str):
            lines.append(f"- {name}: {state}")
            continue
        if not isinstance(state, dict):
            continue

        # per-NPC depth (있으면) 또는 전역 depth
        depth = npc_depths.get(name, global_depth) if npc_depths else global_depth

        psyche = state.get("psyche", state.get("mental", {}))
        if not isinstance(psyche, dict):
            psyche = {}
        soma = state.get("soma", {})
        if not isinstance(soma, dict):
            soma = {}
        relation = state.get("relation", {})
        if not isinstance(relation, dict):
            relation = {}
        deep = state.get("deep_read", "")

        # ♪▶◎ notation 줄 (soma는 항상 수면 위)
        notations = []
        pvg = soma.get("polyvagal", "")
        if pvg and isinstance(pvg, str):
            pvg_n = _POLYVAGAL_NOTATION.get(pvg.lower().strip())
            if pvg_n:
                pvg_n = _value_modulate_notation(pvg_n, psyche.get("value"), relation.get("bond", relation.get("value")))
                notations.append(pvg_n)
                _npc_notations.append((name, pvg_n))
        ca = soma.get("cultural_affect", "")
        if ca and isinstance(ca, str) and ca != "null":
            ca_n = _CULTURAL_AFFECT_NOTATION.get(ca.lower().strip())
            if ca_n:
                notations.append(ca_n)
        diss = soma.get("dissociation", "")
        if diss and isinstance(diss, str) and diss not in ("null", "none"):
            diss_n = _DISSOCIATION_NOTATION.get(diss.lower().strip())
            if diss_n:
                notations.append(diss_n)

        # [카드1] fg/bg 분기 — foreground 미전달 시 구 동작(전원 fg 취급 + depth 게이팅)
        _fg_mode = foreground is not None
        _is_fg = (name in (foreground or [])) if _fg_mode else True

        # prose descriptor 줄
        #  fg: soma + env + psyche + relation 전축 / bg: soma(신체 사실)만
        #  구 경로: depth 게이팅
        prose = []
        if soma.get("descriptor"):
            prose.append(soma["descriptor"])
        env = soma.get("env_influence")
        if env and isinstance(env, str) and env != "null":
            prose.append(env)
        if _fg_mode:
            if _is_fg:
                if psyche.get("descriptor"):
                    prose.append(psyche["descriptor"])
                if relation.get("descriptor"):
                    prose.append(relation["descriptor"])
        else:
            if depth < 0.8 and psyche.get("descriptor"):
                prose.append(psyche["descriptor"])
            if depth < 0.6 and relation.get("descriptor"):
                prose.append(relation["descriptor"])

        lines.append(f"- {name}:" if _is_fg or not _fg_mode else f"- {name} (receded):")
        for n in (notations if (_is_fg or not _fg_mode) else notations[:1]):
            lines.append(f"  {n}")
        # [2026-10-12 C23] 활력·평형 단계 표기 — 저장된 몸(게이지)이 매 턴 판단(soma) 밑에 까는 바닥.
        #   fg만: bg 인물은 첫 표기 하나라는 규율을 그대로 둔다(그래서 notations 목록에 섞지 않는다 —
        #   soma가 없는 인물이면 이 줄이 '첫 표기'가 되어 bg로 새기 때문). cross-NPC 대비에도 안 넣는다.
        if vc_values and (_is_fg or not _fg_mode):
            _vc = vc_values.get(name)
            if isinstance(_vc, (tuple, list)) and len(_vc) == 2:
                for n in npc_vc_notation_lines(_vc[0], _vc[1]):
                    lines.append(f"  {n}")
        if prose:
            lines.append(f"  {'. '.join(prose)}")

        # [카드1] 압력. fg=drives+can / bg=drives 1줄.
        # [2026-10-09 압력 want·can] drives = 바라는 것('wants to …'), can = 지금 할 수 있는 것. 옛 `↛ {cannot}`은 뺐다.
        _pr = state.get("pressure")
        if isinstance(_pr, dict):
            _d = _pr.get("drives")
            _c = _pr.get("can")
            if isinstance(_d, str) and _d.strip():
                lines.append(f"  → {_d.strip()}")
            if _is_fg and isinstance(_c, str) and _c.strip():
                lines.append(f"  can: {_c.strip()}")
        # [2026-10-09 반응주인] 이번 턴 답(서사 콜 response) — fg만. 무엇은 Mira, 어떻게는 렌더(RB_TABLE 읽기 줄). 대사 방향 블록엔 안 싣는다(이중 주입).
        _rsp = state.get("response")
        if _is_fg and isinstance(_rsp, str) and _rsp.strip():
            lines.append(f"  answers: {_rsp.strip()}")

        # deep_read: 상류 전용(DEEPREAD_EMIT=False). True면 구 경로(depth 필터+B3 제약) 유지.
        if getattr(config, "DEEPREAD_EMIT", False) and deep and isinstance(deep, str):
            filtered = _filter_deep_read_by_depth(deep, depth)
            if filtered:
                lines.append(f"  └ {filtered}")
                if depth < 0.2:
                    lines.append("    [irreducible: a reaction only this character, this moment makes; irreducible, not performed.]")
                elif depth < 0.4:
                    lines.append("    [through action, reflex, bodily response; the naming and the psych vocabulary stay with the narrator, out of the prose.]")

        # resurfacing: fg 한정(구 경로는 depth<0.6). 상류 소비자가 없어 방출을 끊으면 죽은 배선이 된다.
        resurface = state.get("resurfacing")
        _resurf_ok = _is_fg if _fg_mode else (depth < 0.6)
        if resurface and isinstance(resurface, str) and resurface != "null" and _resurf_ok:
            lines.append(f"  └ resurfacing: {resurface}")

    # [Phase 2] cross-NPC 대비 (연출가-독자): 2+ NPC면 색/♪▶◎ 진폭을 contrast-lead로 합성 → Slot14 envelope가 감쌈
    if len(_npc_notations) >= 2:
        try:
            from notation_compositor import compose_notations
            _contrast = compose_notations(_npc_notations, scene_type)
            if _contrast:
                lines.append("")
                lines.append(_contrast)
        except Exception:
            pass

    return "\n".join(lines)


# =========================================================
# 2. position/effect (Slot 13) + friction 통합
# =========================================================

_POS_TIERS = [
    (0.2, "dire"),
    (0.4, "adverse"),
    (0.6, "even"),
    (0.8, "favorable"),
    (1.0, "dominant"),
]

def position_word(value: float) -> str:
    """dai.position.value → 위치 낱말(5단). [2026-10-06 어휘 V1 · P-a] 렌더의 위치 낱말은 이 사다리 하나 —
    Turn_Brief(아래 translate_position_effect)·판정 줄·[Outcome] 시드·Mira 굴림 줄(une_facade.position_label)."""
    try:
        v = float(value)
    except (TypeError, ValueError):
        v = 0.5
    return _to_tier(v, _POS_TIERS)


_POS_FRICTION = {
    "dire": "the barrier is real; world-logic governs, not narrative convenience.",
    "adverse": "this situation carries a cost; the cost stays honest.",
}


def translate_position_effect(
    position: Optional[dict],
    effect: Optional[dict],
) -> str:
    """Position/Effect 수치 → 서수 tier + reason + friction."""
    parts = []
    if position and isinstance(position, dict):
        tier = position_word(position.get("value", 0.5))
        reason = position.get("reason", "")
        line = f"position: {tier} ({reason})" if reason else f"position: {tier}"
        friction = _POS_FRICTION.get(tier, "")
        if friction:
            line += f"\n  └ {friction}"
        parts.append(line)
    if effect and isinstance(effect, dict):
        tier = _to_tier(effect.get("value", 0.5), _POS_TIERS)
        reason = effect.get("reason", "")
        parts.append(f"leverage: {tier} ({reason})" if reason else f"leverage: {tier}")
    return "\n".join(parts)


# =========================================================
# 3. energy_direction (Slot 16)
# =========================================================

_ENERGY_VISUAL = {
    "idle":       "[diffused, amber, pastel]",
    "rising":     "[side_light, cool, solid]",
    "stagnant":   "[single_source, grey, washed]",
    "detonation": "[single_source, crimson, vivid]",
    "aftershock": "[backlight, sepia, washed]",
}

# --- PACING tables (was PACING_CONTROL_PROTOCOL static constant) ---

_ENERGY_TONE = {
    "rising":        "tension builds → sensory weight",
    "detonation":    "peak → max rendering",
    "stagnant":      "world at rest → sensory density (density of what the moment holds now, not of material already spent)",
    "aftershock":    "debris settling → residue only, no verdict",
    "exploration":   "threads open → ground in body, evidence",
    "establishment": "personality drives → comfort earned, no echo",
    "rupture":       "contradictions coexist → no immunity",
}


# [2026-10-11 청소 C3] idle "End" 값 걷음 — 턴 끝 모양은 RB_PC·RB_WORLD 끝 문안(10-10 끝 긍정문)이 쥔다.
#   idle 값의 "quiet"가 정지 꼬리 쪽을 거들었다. 값이 없으면 End 줄이 나가지 않는다.
_ENERGY_END = {
    "rising":     "render tension weight",
    "aftershock": "residue, no verdict",
}


def translate_energy_direction(energy: str, scene_light: Optional[dict] = None) -> str:
    """energy_direction → light + tone + beat + end (conditional injection).
    Replaces static PACING_CONTROL_PROTOCOL constant.
    scene_light: theoria spatial_read.light(조건-도출 씬-색) 있으면 Light 라인에 우선 사용, 없으면 energy 5버킷 fallback."""
    if not energy:
        return ""
    key = energy.lower().strip()

    parts = []
    # scene Light: theoria 조건-도출 색 우선, 없으면 energy→visual fallback (역할분리: theoria=풍부, energy=폴백)
    if isinstance(scene_light, dict) and (scene_light.get("lighting") or scene_light.get("hue")):
        _trip = ", ".join(x for x in (scene_light.get("lighting"), scene_light.get("hue"), scene_light.get("saturation")) if x)
        if _trip:
            parts.append(f"Light: [{_trip}]")
    else:
        visual = _ENERGY_VISUAL.get(key, "")
        if visual:
            parts.append(f"Light: {visual}")

    tone = _ENERGY_TONE.get(key, "")
    if tone:
        parts.append(tone)

    # [2026-09-29 배치2 2c] "Beat: N beats" 줄 삭제 — 꼬리 분량(블록 수)과 다른 단위라 추론이 산술을
    #   맞추느라 숙고했다(C2). 비트 수는 This turn lands와 재료가 말한다. 표(_ENERGY_BEAT)도 소비 0이라 뺐다.

    end = _ENERGY_END.get(key, "")
    if end:
        parts.append(f"End: {end}")

    # [2026-10-02 시간 단일 주인 T3] "Time lock: this turn = one moment" 삭제 — [TIME] 복제 + "one moment"가 분량 계획으로 옮겨 적혔다.

    if not parts:
        return ""
    return "### Energy Pacing\n" + "\n".join(parts)


# =========================================================
# 2-1. story_direction (Slot 16) — StoryDirector pacing/tension/transition/focus
# =========================================================

_PACING_KR = {
    "push":    "pacing: ♪ accelerando · ▶ push-in",
    "hold":    "pacing: ♪ a tempo · ▶ long take, still breathing",  # [2026-10-10 끝 긍정문] held frame → long take
    "breathe": "pacing: ♪ ritardando · ▶ slow-pull",
    "pivot":   "pacing: ▶ cut-to · ♪ key-change",
}

_TENSION_KR = {
    "critical":  "tension: ♪ ff · ▶ tight close-up",
    "rising":    "tension: ♪ crescendo · ▶ slow push-in",
    "plateau":   "tension: ♪ sostenuto · ▶ long take, breathing",  # [2026-07-16 tone_gravity] uneasy 제거 — 일상 최빈 축(plateau)에 상시 불안 주입이던 무드 바닥
    "falling":   "tension: ♪ diminuendo · ▶ pull-back",
}

_CUT_KR = {
    "hard_cut":        "cut: ▶ hard-cut",
    "fade":            "cut: ▶ fade",
    "contrast_cut":    "cut: ▶ match-cut",
    "natural":         "cut: ▶ continuous",
    "dramatic_entrance": "cut: ▶ smash-cut",
}

_IDLE_SOURCE_KR = {
    "active_condition":  "an ongoing situation widens.",
    "narrative_chain":   "the narrative chain carries forward.",
    "emotion":           "the NPC whose feeling runs hottest takes the lead.",
    "doom":              "environmental pressure surfaces through the narrative.",
    # [2026-08-11 리더 소비자] C4 — 새 source가 이 지도에 없으면 그 해석 줄이 조용히 증발한다
    #   (2026-08-28: 소비자가 Slot 16 → **Slot 30 translate_idle_direction** 하나로 이전됨)
    #   (필드는 있는데 트리거가 없는 병). 구체 방향은 idle_direction.hint가 따로 나른다.
    "reader_momentum":   "the motion already read at the table carries forward.",
    "ambient":           "the world moves on its own; a small, quiet advance.",
}


def translate_register(register) -> str:
    """scene_register → Korean rendering hint for Pro."""
    if not register or not isinstance(register, str):
        return ""
    # [2026-10-11 청소 C16-1] Mira가 enum 대신 문장("law: the clinic's …")을 쓴 판이 있다(녹화 430판 중 10판).
    #   맨 앞 enum 낱말만 집는다. 미러 게이트보다 먼저 해야 "mirror: …"도 게이트를 탄다.
    _m_reg = re.match(r"\s*(mirror|law|remainder)\b", register.strip().lower())
    if _m_reg:
        register = _m_reg.group(1)
    _REGISTER_KR = {
        "mirror": "[Mirror] the character sees themselves in the other without recognizing it; the trait and the misreading surface in concrete detail.",
        "law": "[Law] hierarchy / expectation / protocol bends under the input; the order, the crack, and the one feigning ignorance all surface.",
        "remainder": "[Remainder] what the scene can't digest into dialogue or action; sensation, repetition, a detail serving no plot stays behind.",
    }
    if register == "mirror":
        try:
            import config as _cfg_ib
            if not getattr(_cfg_ib, "ICEBERG_MIRROR_ENABLED", True):
                return ""
        except Exception:
            pass
    return _REGISTER_KR.get(register, "")


def infer_scene_register(
    psyche_states: Optional[dict],
    narrative_chain: Optional[dict],
) -> str:
    """B1: Flash scene_register가 null일 때 기존 DAI에서 register 추론.
    Returns register string or empty string."""
    if not psyche_states or not isinstance(psyche_states, dict):
        return ""
    for _name, state in psyche_states.items():
        if not isinstance(state, dict):
            continue
        psyche = state.get("psyche", state.get("mental", {}))
        if not isinstance(psyche, dict):
            psyche = {}
        relation = state.get("relation", {})
        if not isinstance(relation, dict):
            relation = {}
        # mirror: self_opacity(자기기만, str) + apprehension_gap 존재
        _so = psyche.get("self_opacity")
        if (isinstance(_so, str) and _so.strip() and _so.strip().lower() != "null"
                and psyche.get("apprehension_gap")):
            logger.info("[Iceberg] register=mirror (inferred)")
            return "mirror"
        # law: value_conflict + 적대적 협상자세(competitive/exploitative)
        if relation.get("value_conflict") and relation.get("negotiation_stance") in (
            "competitive", "exploitative",
        ):
            logger.info("[Iceberg] register=law (inferred)")
            return "law"
    # remainder: still-silence only (間). U1 게이팅(2026-07-04): 전진-charged 침묵(tense='한 마디에
    # 다 바뀜' / hesitant='삼킨 말')은 push라 잔여(residue) 아님 → remainder 자동선택에서 제외.
    # reflective(내면·시간지연)·heavy(둘 다 알고 침묵)만 remainder. 대사멈춤마다 카버 register
    # 자동공급하던 것 축소(헤비노벨). Flash가 scene_register를 명시 선택한 경우는 이 폴백을 안 탐.
    if narrative_chain and isinstance(narrative_chain, dict):
        _sil = narrative_chain.get("silence_type")
        if isinstance(_sil, str) and _sil.strip().lower() in ("reflective", "heavy"):
            logger.info("[Iceberg] register=remainder (inferred, still-silence)")
            return "remainder"
    return ""


# ----- B5: Propagation Shape (장면 전파 형태) -----

_PROPAGATION_KR = {
    "compression": "[Compression] impact hits the target hardest, damping outward; the direct weight lands first, the reverberation slower.",
    "radiation": "[Radiation] impact spreads in all directions; each figure's own reaction tracks separately.",
    "oscillation": "[Oscillation] stimulus and response alternate; rendered rhythmically, each pass carrying a gradual shift.",
    "convergence": "[Convergence] several forces toward one point; the pressure accumulates, the result more than the sum of its parts.",
    "divergence": "[Divergence] one decision splits into branches; each path tracks on its own.",
    "torsion": "[Torsion] surface and interior pull opposite ways; the spoken surface and the under-force render at once.",
}


def infer_propagation_shape(
    psyche_states: Optional[dict],
    narrative_chain: Optional[dict],
    scene_type: str = "normal",
    energy: str = "idle",
    npc_count: int = 1,
) -> str:
    """B5: 기존 DAI에서 장면의 전파 형태 추론. Returns shape key or empty."""
    if not psyche_states or not isinstance(psyche_states, dict):
        return ""

    # torsion: 자기기만(self_opacity, str)이 활성 — 최우선 (다른 전파와 겹쳐도 비틀림이 지배)
    for _name, state in psyche_states.items():
        if not isinstance(state, dict):
            continue
        psyche = state.get("psyche", state.get("mental", {})) or {}
        _so = psyche.get("self_opacity")
        if isinstance(_so, str) and _so.strip() and _so.strip().lower() != "null":
            logger.info("[Iceberg] propagation=torsion (inferred)")
            return "torsion"

    # convergence: open_threads 복수 수렴 + 높은 에너지
    chain = narrative_chain or {}
    threads = chain.get("open_threads", [])
    if isinstance(threads, list) and len(threads) >= 3 and energy in ("detonation", "aftershock"):
        return "convergence"

    # divergence: 복수 open_threads가 비-클라이맥스에서 벌어짐 (스키마에 native branching 없음 → open_threads proxy)
    if isinstance(threads, list) and len(threads) >= 2 and energy in ("idle", "rising", "stagnant"):
        logger.info("[Iceberg] propagation=divergence (inferred)")
        return "divergence"

    # radiation: 3명+ NPC + 공개적 장면
    if npc_count >= 3 and scene_type in ("social", "normal", "combat"):
        return "radiation"

    # oscillation: 대화 중심 + negotiation 활성
    for _name, state in psyche_states.items():
        if not isinstance(state, dict):
            continue
        relation = state.get("relation", {}) or {}
        if relation.get("negotiation_stance") in ("cooperative", "competitive", "exploitative"):
            logger.info("[Iceberg] propagation=oscillation (inferred)")
            return "oscillation"

    # compression: 1:1 + 강한 에너지
    if npc_count <= 2 and energy in ("detonation", "aftershock"):
        return "compression"

    return ""


def translate_propagation_shape(shape: str) -> str:
    """propagation shape key → Korean rendering directive."""
    if not shape or not isinstance(shape, str):
        return ""
    return _PROPAGATION_KR.get(shape, "")


def translate_story_direction(story_dir: Optional[dict], scene_type: str = "normal") -> str:
    """story_direction → pacing + tension + transition + focus 지시 (Korean)."""
    if not story_dir or not isinstance(story_dir, dict) or not story_dir.get("active"):
        return ""

    parts = []

    # Pacing / Tension
    # [2026-09-29 배치2 R2] 카메라 둘 금지 — pacing과 tension이 각자 ▶를 줘서 "held frame" 대 "slow push-in"
    #   (push+falling = push-in 대 pull-back 등)이 한 블록에 섰다. tension이 있으면 ▶는 tension 하나, pacing은 ♪만.
    #   값 앞 이름표("pacing: …")가 이미 있어 래퍼의 "Pacing: " 이중 이름표도 뺐다.
    pacing = story_dir.get("pacing", "")
    pacing_hint = _PACING_KR.get(pacing, "")
    tension = story_dir.get("tension_axis", "")
    tension_hint = _TENSION_KR.get(tension, "")
    if pacing_hint and tension_hint and "▶" in tension_hint:
        _body = pacing_hint.split(":", 1)[1] if ":" in pacing_hint else pacing_hint
        _segs = [x.strip() for x in _body.split("·") if x.strip() and "▶" not in x]
        pacing_hint = ("pacing: " + " · ".join(_segs)) if _segs else ""
    if pacing_hint:
        parts.append(pacing_hint)
    if tension_hint:
        parts.append(tension_hint)

    # Transition
    transition = story_dir.get("transition", {})
    if isinstance(transition, dict):
        # [2026-09-29 배치2 R3] cut은 장면 전환이 있을 때만 — suggest_shift 없이 매 턴 "cut: ▶ continuous /
        #   smash-cut"이 실렸다(자를 장면이 없는 cut). 이변 턴 smash-cut은 같은 블록의 held frame과 부딪쳤다.
        suggest = transition.get("suggest_shift", "")
        if suggest:
            cut = transition.get("cut", "")
            cut_hint = _CUT_KR.get(cut, "")
            if cut_hint:
                parts.append(cut_hint)
            parts.append(f"scene-shift cue: → {suggest}")

    # Focus spotlight
    focus = story_dir.get("focus", {})
    if isinstance(focus, dict):
        spotlight = focus.get("spotlight", "none")
        if spotlight and spotlight != "none":
            reason = focus.get("reason", "")
            parts.append(f"focus: {spotlight}" + (f" ({reason})" if reason else ""))

    # [2026-08-28 코드↔코드 중복 제거] idle_direction 블록을 걷었다.
    #   구 구조: 같은 사실(무입력 턴·주도 source·주도 NPC)이 여기 Slot 16과
    #   `translate_idle_direction`의 Slot 30으로 **동시에** 갔다(idle 턴이면 둘 다 발화).
    #   소유자 = Slot 30 — 완전판이고(hint 동반) World_Response라는 자리도 맞다.
    #   여기가 갖고 있던 `_IDLE_SOURCE_KR` 해석은 그쪽으로 흡수됐다(손실 0).

    # Seven Dice (W9) — 가시 3면은 Slot 19 경로(translate_dice_constraint).
    # [2026-09-29 배치2 2a-3] 은닉 4면(silence·broken·ghost·yours)은 프롬프트에 싣지 않는다.
    #   설계상 은닉면 = "수동/부재의 힘", 곧 이번 턴 주사위가 아무것도 시키지 않는 면이다. 그런데 한국어
    #   명령문("말해야 할 NPC가 침묵…")으로 매 턴(20/22) 실려 말하기 요와 정면 충돌했다(C1). broken은
    #   장면에서 뜻이 없고 yours는 RB_PC 턴 넘김과 중복. 굴림·저장(3연속 차단·가중치)은 dice_engine에 그대로.

    # latent relations (conflict/alliance 그래프) → "생길 수 있는 사건" 잠재 힌트 (anti-railroad, 단정 아님)
    latent = story_dir.get("latent_relations")
    if latent and isinstance(latent, list):
        for _lr in latent[:3]:
            parts.append(f"[latent: could surface, not mandated] {_lr}")

    if not parts:
        return ""
    return "### Story Direction\n" + "\n".join(parts)


# =========================================================
# 3-1. memory_type (Slot 16) — was MEMORY_HIERARCHY static constant
# =========================================================

_MEMORY_PROSE_STYLE = {
    "traumatic": "fragmented, non-linear, sensory shards, flash-cuts",
    "nostalgic": "soft-focus, idealized, gentle rhythm",
    "shameful": "intrusive, body recoils before mind",
    "loving": "hyper-clear, specific details preserved",
    "mundane": "blurred, fog-like, uncertain",
}


def translate_memory_type(memory_triggers: list) -> str:
    """memory_triggers type → prose style hint. Empty string when no triggers."""
    if not memory_triggers or not isinstance(memory_triggers, list):
        return ""
    styles = []
    seen = set()
    for m in memory_triggers:
        if not isinstance(m, dict):
            continue
        mtype = m.get("type", "")
        if not mtype or mtype in seen:
            continue
        seen.add(mtype)
        style = _MEMORY_PROSE_STYLE.get(mtype.lower().strip(), "")
        if style:
            styles.append(f"- {mtype}: {style}")
    if not styles:
        return ""
    return "### Memory Rendering\n" + "\n".join(styles)


# =========================================================
# 3-2. time_atmosphere (Slot 16) — was TEMPORAL_FLOW TIME-OF-DAY/DURATION tables
# =========================================================

_TIME_ATMOSPHERE = {
    "새벽": "silence, mist, blue",
    "오전": "vitality, sunlight",
    "오후": "peak heat",
    "황혼": "long shadows, gold",
    "저녁": "streetlights, danger rises",
    "심야": "darkness, danger max",
}

_DURATION_HINTS = {
    "combat": "seconds-minutes. Momentum > environmental bookkeeping",
}


def translate_time_atmosphere(time_context: str, scene_type: str = "normal") -> str:
    """TimeContext keyword → sensory hint. Combat adds duration hint."""
    if not time_context or not isinstance(time_context, str):
        return ""
    parts = []
    for key, hint in _TIME_ATMOSPHERE.items():
        if key in time_context:
            parts.append(f"Time: {key}({hint})")
            break
    if scene_type == "combat":
        parts.append(f"Duration: {_DURATION_HINTS['combat']}")
    if not parts:
        return ""
    return "\n".join(parts)


# --- 환경 노화 (D1, 2026-07-15) -----------------------------------------
# 딥스키 0712 §5-6 "환경의 에이전시" — 대화가 길어지면 인물만 움직이는 게 아니라
# 사물도 시간을 진다. 우리 기존 라인 2개와 인접하지만 겹치지 않는다:
#   TEMPORAL_FLOW_DOCTRINE(S10) "time proven by environmental shifts" = 장면 **간**
#   PROSE_CRAFT(S25) "object weight before its mood"                  = 사물의 **개시**
#   D1                                                                = 장면 **내** 지속
# 딥스키는 모델에게 "매번 알아서 늙혀라"라고 요청 → 트리거 부재(원칙#5) → 상시 발화 →
# 카탈로그화. 우리는 세계시계 경과가 임계를 넘을 때만 발화한다. 프롬 순증 ≈ 0.
_AGING_TIERS = [
    (240, "hours have gone by here: the light has moved off what it was on, and something "
          "left out has changed state"),
    (90,  "a long while here: what was hot is cool, what was cold has beaded and slipped, "
          "shadows sit differently"),
    (30,  "time has passed in this room: one object has moved with the clock"),
]


def translate_environment_aging(elapsed_min: int) -> str:
    """장면 내 세계시계 경과(분) → 환경 노화 힌트. 임계 미만이면 "".

    결정적. LLM 콜 0. 한 티어만 발화(원칙 #6 — 겹쳐 쌓으면 카탈로그가 된다).
    수치는 노출하지 않는다: 렌더-facing 수치가 산문에 리터럴로 전사된 실증이 있다
    (2026-07-14 spike 델타 비노출과 같은 이유).
    """
    try:
        m = int(elapsed_min or 0)
    except (TypeError, ValueError):
        return ""
    if m < 30:
        return ""
    for threshold, hint in _AGING_TIERS:
        if m >= threshold:
            return f"[Environment] {hint}. One detail carries it; it stays background."
    return ""


# =========================================================
# 4. quality_flags (Slot 16)
# =========================================================

_FLAG_DIRECTIVES = {
    "convergence_warning": "relationship shifting fast; the pace needs a cause behind it.",
    # [2026-10-11 청소 C12] echo_warning·redemption_warning 걷음 — 422판 켜짐 0·0. 응답은 10-10부터 Mira 몫이고
    #   Mira 응답 칸이 까닭 없는 누그러짐을 막는다("compliance comes with a cost … unless history has already paid").
    #   (위 인용은 그때 문안 — 2026-11-18 C124 뒤 그 절 = "one that cuts against their want meets resistance, a condition, or a
    #   counter-move of their own, unless the page or their sheet already gives them a reason to give way".)
    # [G2 2026-08-02] 구 문안 "scene energy flat 3 turns; an external stimulus enters naturally."
    #   결함 둘. ①**이중 투입** — anomaly_module L118이 이미 이 플래그로 defer→act 승격,
    #   즉 코드가 외부 이벤트를 넣는 중인데 산문에도 하나 더 지어내라고 시킨다.
    #   ②**나가는 방향이 밖** — 정체의 처방을 외부 자극으로 주면 인과 부모 없는 사건이 붙는다
    #   (NARRATIVE_PRIORITY "resolution needs a causal parent"와 충돌).
    #   교체: 반복 채널 6종을 이름 붙여 무엇이 replay인지 알려 주고, 처방은 삭제도 외부 투입도
    #   아닌 **최소 결과 보존**(긍정형) — 이미 벌어진 것 중 지금을 제약하는 것만 남기고 거기서 간다.
    "stagnation_warning": "the turn repeats something already spent (a scene purpose, a "
                          "place-function pair, an investigation step, a waiting state, a "
                          "dialogue aim, an emotional beat); of what already happened, keep "
                          "only the least that still constrains now, and let the turn move "
                          "from that constraint.",
    "dissonance_flag": "NPC's words and actions diverge; the gap stays unresolved, surfacing as small mismatch in gesture, expression, breath.",
    # [2026-08-28 묘사반복 수리] 구 문안 "the micro-shift, or a fresh sense channel, carries it now."
    #   ★처방이 병을 이사시켰다 — 감각 반복을 막으려고 **캐리어를 미세 변화로 지정**하니 감각 반복 대신
    #   **동작 반복**이 났다(실측: 한 턴 53문장에 `[부위]가 조금 [방향]했다` 9회). 발화 조건
    #   `check_sensory_habituation`=최근 3프레임 같은 location+palette+lighting → 한 방에서 대화하면
    #   **매 턴 켜진다**(상례). 즉 매 턴 미세 동작을 순회시키고 있었다.
    #   교체: 캐리어 지정을 없애고 지면을 대사·행동으로 넘긴다(긍정형) + 감각 복귀에 조건을 단다.
    #   문형은 옆 블록 stagnation_warning(08-02 G2 교체분)을 베낌 — 새 규칙 아님.
    # [2026-08-28 2차 — 충돌 감사 E1/E2] 1차 교체문("it drops to a line or to none")이 같은 Slot 16의
    #   `_ENERGY_TONE["stagnant"]="world at rest → sensory density"`·`_DENSITY_KR["dense"]="physical and
    #   sensory specifics render in full"`과 **정면 대립**을 만들었다(한 방 교착 대화 = 동시 점등 상례).
    #   ★구 문안은 감각을 *줄이라*고 하지 않아 대립이 없었다 — 내가 "줄여라"로 바꾸며 충돌을 지었다.
    #   수리 = 대상을 **방의 상시 디테일**로 좁힌다. 인물의 몸이 지금 겪는 감각은 살아 있어
    #   dense("physical and sensory specifics")·stagnant("sensory density")가 그쪽으로 만족된다.
    "sensory_habituated": "this room has stopped being news; its standing detail drops to a line or to "
                          "none, and the sense that still lands is the one a body in it is having right "
                          "now. A room detail returns when something in it actually changed, not to keep "
                          "the channel fed.",
    "sheet_deducible": "vending-machine read: the reaction is a literal translation of sheet tags; the specific one belongs to this character, this moment.",
}

_SYMPTOM_TEMPLATE = "NPC shows {cluster} symptoms; they hold as one consistent set."

# =========================================================
# 시간 방향 번역
# =========================================================

_TEMPORAL_KR = {
    # [2026-10-02 T4] 인물 마음의 초점(장면 시간 아님) — "stays in this exact moment"가 장면 시간 잠금처럼 읽혔다.
    "past": "the character's mind keeps turning to the past",
    "future": "the character's mind keeps reaching toward what's ahead",
    "present": "the character's mind stays on what is in front of them",
}


def translate_temporal_orientation(temporal_data: Optional[dict]) -> str:
    """TemporalOrientation → 한국어 시간 방향 힌트."""
    if not temporal_data or not isinstance(temporal_data, dict):
        return ""
    focus = temporal_data.get("focus", "")
    intensity = temporal_data.get("intensity", 0)
    if not focus or not isinstance(intensity, (int, float)) or intensity <= 0.3:
        return ""
    hint = _TEMPORAL_KR.get(focus, "")
    if not hint:
        return ""
    if intensity > 0.7:
        hint += ", strongly"
    return f"### mind's focus\n{hint}"


def translate_quality_flags(flags: Optional[dict]) -> str:
    """QualityFlags → 행동 지시 텍스트."""
    if not flags or not isinstance(flags, dict):
        return ""
    directives = []
    for key, template in _FLAG_DIRECTIVES.items():
        if flags.get(key):
            directives.append(template)
    # symptom_cluster: string, not boolean
    cluster = flags.get("symptom_cluster")
    if cluster and isinstance(cluster, str) and cluster.lower() != "null":
        directives.append(_SYMPTOM_TEMPLATE.format(cluster=cluster))
    return "\n".join(directives)


# =========================================================
# 4-1. Scene Continuity Check → 보정 지시
# =========================================================

_CONTINUITY_TYPE_KR = {
    "spatial_break": "spatial discontinuity",
    "sensory_break": "sensory discontinuity",
    "object_break": "object discontinuity",
    "tone_break": "tonal discontinuity",
    "npc_break": "character discontinuity",
    "rhythm_break": "rhythm discontinuity",
}

_SHIFT_HINTS = {
    "gradual": "light and color are shifting slowly",
    "sudden": "light and color jumped; a bodily shock comes with it",
}
_THRESHOLD_HINTS = {
    "mild": "the space has changed; one sentence of sensory transition",
    "sharp": "the sensory drop is steep; a bodily reaction of glare, chill, wind",
}


# [2026-09-29 배치2 2a-2] 공간 재공급 차단(C11) — 분석이 지난 산문의 감각을 다시 뽑아 매 턴 같은 trace를
#   공급했다(실측: "antiseptic over old blood" 3턴 연속, "copper blood over disinfectant" 3턴 연속).
#   "Rendered once: re-render only on change"와 부딪친다. 바뀐 것만 고르는 건 분석 모델이 못 하니 코드가 비교한다.
#   비교 = 내용어 겹침 계수(교집합 / 작은 쪽 크기) ≥ 0.5 → 같은 감각. 영어 trace끼리만 비교한다.
_TRACE_STOP = frozenset((
    "the", "and", "over", "from", "with", "into", "under", "through", "its", "one", "off", "but", "not",
    "both", "than", "toward", "between", "above", "below", "beginning", "faint", "thin", "distant", "small",
    "short", "slow", "fresh", "old", "sharp", "cold", "warm", "hot", "wet", "steady", "still", "just",
))
_TRACE_SEEN_RATIO = 0.5


def _trace_tokens(text: str) -> set:
    out = set()
    for w in re.findall(r"[a-z]+", str(text or "").lower()):
        if len(w) < 3 or w in _TRACE_STOP:
            continue
        for suf in ("ing", "ed", "es", "s"):
            if w.endswith(suf) and not w.endswith("ss") and len(w) - len(suf) >= 4:
                w = w[: -len(suf)]
                break
        out.add(w)
    return out


def trace_seen(detail: str, prior: Optional[list]) -> bool:
    """이 trace가 지난 턴들에 공급된 trace와 같은 감각인가."""
    a = _trace_tokens(detail)
    if not a or not prior:
        return False
    for p in prior:
        b = _trace_tokens(p)
        if b and len(a & b) / min(len(a), len(b)) >= _TRACE_SEEN_RATIO:
            return True
    return False


def space_traces(spatial_read: Optional[dict]) -> list:
    """이번 턴 active_traces의 detail 문자열(비교 기록용)."""
    if not isinstance(spatial_read, dict):
        return []
    traces = spatial_read.get("active_traces")
    if not isinstance(traces, list):
        return []
    return [str(t["detail"]) for t in traces[:4] if isinstance(t, dict) and t.get("detail")]


def space_changed(spatial_read: Optional[dict]) -> bool:
    """이번 턴 공간이 바뀌었나(shift/threshold 힌트가 켜지는가). 익숙함 교정과의 중재에 쓴다."""
    if not isinstance(spatial_read, dict):
        return False
    shift = spatial_read.get("shift")
    threshold = spatial_read.get("threshold")
    return bool((shift and shift != "null" and _SHIFT_HINTS.get(shift))
                or (threshold and threshold != "null" and _THRESHOLD_HINTS.get(threshold)))


def translate_spatial_inscription(spatial_read: Optional[dict], seen_traces: Optional[list] = None) -> str:
    """spatial_read → 공간 각인/전환 렌더링 힌트.
    ambient이면 배경 질감. render이면 전부.
    seen_traces: 지난 턴들에 공급된 trace — 같은 감각은 다시 싣지 않는다(배치2 2a-2)."""
    if not spatial_read or not isinstance(spatial_read, dict):
        return ""
    weight = spatial_read.get("weight", "ambient")

    lines = []

    for detail in space_traces(spatial_read):
        if seen_traces and trace_seen(detail, seen_traces):
            continue
        lines.append(f"  {detail}")

    flt = spatial_read.get("filter")
    if flt and isinstance(flt, str):
        lines.append(f"  [perceptual bias] {flt}, not a physical change")

    tension = spatial_read.get("tension")
    if tension and isinstance(tension, str) and tension != "null":
        lines.append(f"  [spatial gap] {tension}")

    shift = spatial_read.get("shift")
    if shift and shift != "null":
        hint = _SHIFT_HINTS.get(shift, "")
        if hint:
            lines.append(f"  {hint}")
    threshold = spatial_read.get("threshold")
    if threshold and threshold != "null":
        hint = _THRESHOLD_HINTS.get(threshold, "")
        if hint:
            lines.append(f"  {hint}")

    if not lines:
        return ""
    header = ("### space imprint\n(background texture; it stays in the backdrop.)\n"
              if weight == "ambient" else
              "### space imprint\n")   # [2026-09-29 반죽] 분석어 금지 머리 → RB_TABLE(브리핑 읽는 법). ambient 무게 표시는 값이라 남김
    return header + "\n".join(lines)


def translate_continuity_check(check_data) -> str:
    """continuity_check → 보정 지시 (Korean behavioral directives)."""
    if not check_data or not isinstance(check_data, dict):
        return ""
    flags = check_data.get("flags", [])
    if not flags or not isinstance(flags, list):
        return ""
    directives = []
    for f in flags[:3]:
        if not isinstance(f, dict):
            continue
        ftype = f.get("type", "")
        # [2026-10-02 잔여수리1 F3] 분석의 리듬 처방은 싣지 않는다 — correction이 산문 리듬·문장 길이를 직접 처방했다
        #   ("let the release land as a single physical beat", "keep sentences short …"; gv 인용 69/30).
        #   리듬·호흡은 렌더 권한(RB_TABLE "the how: rhythm, sentences, … pacing") — W8 역할 경계.
        if ftype == "rhythm_break":
            continue
        correction = f.get("correction", "") or f.get("risk", "")
        type_kr = _CONTINUITY_TYPE_KR.get(ftype, ftype)
        if correction:
            directives.append(f"- {type_kr}: {correction}")
    # Retroactive rewriting cue
    rewrite = check_data.get("rewrite")
    if rewrite and isinstance(rewrite, str):
        directives.append(f"- retroactive: {rewrite}")
    # anchor_consumed: 이전 감각 앵커 소비 여부
    if check_data.get("anchor_consumed"):
        directives.append("- the previous scene's sensory anchor is spent; a new sensory point of origin sets in.")
    if not directives:
        return ""
    return ("### scene continuity\n"
            "a discontinuity from the previous scene is present; a natural connection forms.\n"
            + "\n".join(directives))


_SCHEME_KR = {
    "deflection": "deflection",
    "displacement": "displacement",
    "circling": "circling",
    "substitution": "substitution",
}

def translate_prev_scheme(prev_scheme: str) -> str:
    """render_fingerprint.withholding_scheme → 직전 수법 피드백 (Slot 16 주입)."""
    if not prev_scheme or prev_scheme == "none":
        return ""
    scheme_kr = _SCHEME_KR.get(prev_scheme, prev_scheme)
    return f"prev scheme: {scheme_kr}"


# =========================================================
# 5. NPC attitudes (Slot 17)
# =========================================================

_TRAJECTORY_NOTATION = {
    "warming":   "crescendo",
    "cooling":   "diminuendo",
    "stable":    "",
    "volatile":  "sforzando",
    "declining": "diminuendo",
    "improving": "crescendo",
}

_ATTITUDE_NOTATION = {
    "hostile":    "attitude | ♪ f, allegro, staccato | ▶ facing, height-gap [side_light, cool, vivid] | ◎ foreground",
    "unfriendly": "attitude | ♪ mf, andante, staccato | ▶ back-to-back [side_light, cool] | ◎ midground",
    "neutral":    "",
    "friendly":   "attitude | ♪ mp, andante, legato | ▶ two-shot, parallel [diffused, amber, solid] | ◎ midground",
    "devoted":    "attitude | ♪ mp, adagio, legato | ▶ close-up, pillow [golden_hour, amber, solid] | ◎ midground",
}


def translate_npc_attitudes(attitudes: Optional[dict], shown: str = "") -> str:
    """NPCAttitudes → ♪▶◎ notation + trajectory 방향 합성 + reason prose.

    [2026-10-06 이중주입 H1] `shown` = 같은 턴 렌더에 이미 실린 글(Psyche_States).
      09-15 관계 통합 뒤 reason = relation.descriptor 라, 전경 NPC는 Psyche 산문 줄과 같은 문장이
      두 통로로 갔다. reason이 shown 안에 그대로 있으면 reason 줄을 싣지 않는다(노테이션·trust 힌트는 유지,
      노테이션 없는 NPC는 줄째 빠진다). 스펙 composition/어휘엇갈림·이중주입_수리스펙_2026-10-06.md §3 H1.
    """
    if not attitudes or not isinstance(attitudes, dict):
        return ""
    _shown_norm = " ".join(str(shown or "").split())
    lines = []
    for name, att in attitudes.items():
        if not isinstance(att, dict):
            continue
        attitude = att.get("attitude", "neutral")
        trajectory = att.get("trajectory", "stable")
        reason = att.get("reason", "")
        if reason and _shown_norm and " ".join(str(reason).split()) in _shown_norm:
            reason = ""
        notation = _ATTITUDE_NOTATION.get(attitude, "") if attitude else ""
        if not notation:
            if reason:
                lines.append(f"- {name}: {reason}")
            continue
        # trajectory → ♪ 방향 수식어 합성
        traj_dir = _TRAJECTORY_NOTATION.get(trajectory, "")
        if traj_dir:
            notation = notation.replace(" | ▶", f", {traj_dir} | ▶")
        lines.append(f"- {name}:")
        lines.append(f"  {notation}")
        if reason:
            lines.append(f"  {reason}")
        # B7: Trust Dynamics 비대칭 힌트
        if trajectory == "declining" and attitude in ("friendly", "devoted"):
            lines.append("  [trust fracture: it happens in one moment; the longer the calm held, the bigger the shock. Rebuilding needs more evidence than the first time.]")
        elif trajectory == "improving" and attitude in ("hostile", "unfriendly"):
            lines.append("  [trust rebuilding: skepticism is the default; only an accumulation of consistent action counts as evidence.]")
    return "\n".join(lines)


# =========================================================
# 6. connection_depth (Slot 17)
# =========================================================

_STAGE_NOTATION = {
    "Initial":     "distance | ♪ p, andante, staccato | ▶ wide, height-gap | ◎ midground",
    "Warming":     "distance | ♪ mp, andante, legato, crescendo | ▶ two-shot | ◎ midground",
    "Established": "distance | ♪ mf, andante, legato | ▶ two-shot, match-cut | ◎ midground",
    "Intimate":    "distance | ♪ mp, adagio, legato | ▶ close-up, pillow | ◎ midground",
    "Ruptured":    "distance | ♪ f, allegro, staccato | ▶ back-to-back, cut | ◎ spotlight",
}


def translate_connection_depth(
    npc_name: str,
    stage_name: str,
    depth: int,
    tension: int,
    hint_en: str = "",
) -> str:
    """Connection depth → ♪▶◎ notation. tension > 50 → marcato 합성."""
    notation = _STAGE_NOTATION.get(stage_name, "")
    if not notation:
        return ""
    if tension > 50:
        notation = notation.replace(" | ▶", ", marcato | ▶")
    return f"- {npc_name}:\n  {notation}"


def translate_drive_pressure(npc_name: str, stage: str, axis: str = "") -> str:
    """[2026-08-02 C축] 누적 충동 압력 단계 → 문장.

    ★단계 이름도 축 이름도 산문에 나가지 않는다. `translate_connection_depth`가 depth를
      인자로 받되 출력에 안 쓰는 것과 같은 형태 — 상태는 코드에, 산문에는 결과만.
      그래서 "driven"이라는 라벨 대신 *그 단계에서 인물이 무엇을 하는가*를 준다.

    none/faint는 빈 문자열 — 압력이 장면을 안 건드리면 침묵한다(미도달=침묵).
    """
    _s = str(stage or "").lower().strip()
    if _s in ("", "none", "faint"):
        return ""
    _line = {
        "disrupted": "attention keeps returning to something unfinished; it costs them a beat "
                     "each time and they cover the cost",
        "driven":    "an unfinished pull now bends what they choose; goals reroute around it "
                     "and the reroute is visible in what they do, not in what they say",
        "impulse":   "the pull moves first and deliberation catches up after; the reach, the step, "
                     "the word arrives ahead of the decision. Aim, defense, and who they are stay "
                     "intact and are still legible in how it lands",
    }.get(_s)
    if not _line:
        return ""
    return f"- {npc_name}: {_line}."


# =========================================================
# 7. IntimacyAnalysis (Slot 17)
# =========================================================

_WINDOW_NOTATION = {
    "within": "♪ mf, andante, legato | ◎ midground",
    "above":  "♪ ff, presto, staccato | ◎ foreground",
    "below":  "♪ pp, largo, legato | ◎ spotlight",
}

_DESIRE_HINTS = {
    "attachment": "wants to be reassured; distance makes them anxious",
    "power": "wants the upper hand; reaching to hold the situation",
    "escape": "wants out of here; pulling away from this very spot",
    "connection": "wants to connect; real contact",
    "validation": "wants recognition; asking to be seen",
    "sensation": "wants to feel; the sensation itself is the want",
}


def translate_intimacy(intimacy_data: Optional[dict]) -> str:
    """IntimacyAnalysis → 프레임워크 라벨 제거, 행동 힌트로 변환."""
    if not intimacy_data or not isinstance(intimacy_data, dict):
        return ""
    lines = []

    # window_check → ♪◎ notation
    window = intimacy_data.get("window_check", intimacy_data.get("vulnerability", {}))
    if window and isinstance(window, dict):
        for char_name, state in window.items():
            state_lower = str(state).lower().strip()
            notation = _WINDOW_NOTATION.get(state_lower)
            if notation:
                lines.append(f"- {char_name}: {notation}")
            else:
                lines.append(f"- {char_name}: {state}")

    # dual_control (SES/SIS 라벨 제거)
    dual = intimacy_data.get("dual_control", {})
    if dual and isinstance(dual, dict):
        for char_name, controls in dual.items():
            if not isinstance(controls, dict):
                continue
            ses = controls.get("SES", "")
            sis = controls.get("SIS", "")
            if ses:
                lines.append(f"- {char_name}, what draws them in: {ses}")
            if sis:
                lines.append(f"- {char_name}, what makes them stop: {sis}")

    # desire_type
    desire = intimacy_data.get("desire_type", {})
    if desire and isinstance(desire, dict):
        for char_name, dtype in desire.items():
            dtype_lower = str(dtype).lower().strip()
            hint = _DESIRE_HINTS.get(dtype_lower, dtype)
            lines.append(f"- {char_name} motive: {hint}")

    # power_dynamic (한국어 통과)
    power = intimacy_data.get("power_dynamic", "")
    if power:
        lines.append(f"- relational dynamic: {power}")

    # body_memory (한국어 통과)
    body_mem = intimacy_data.get("body_memory", "")
    if body_mem:
        lines.append(f"- body memory: {body_mem}")

    # post_encounter_prediction: 친밀씬 후 가능한 행동 패턴 (확정 아님)
    post_pred = intimacy_data.get("post_encounter_prediction", {})
    if post_pred and isinstance(post_pred, dict):
        for char_name, prediction in post_pred.items():
            if prediction and isinstance(prediction, str) and prediction.lower() != "null":
                lines.append(f"- {char_name} possible reaction afterward (varies with character and relational pattern): {prediction}")

    if not lines:
        return ""
    # [2026-07-22 단일 관문화] 헤더·소비 지시도 여기 소유 — 종전엔 slot_manager가 인라인으로 씌웠다.
    return ("### intimate scene: physical state\n"
            "(rendered only through bodily sensation and action; the field names and analytic terms "
            "stay out of the prose.)\n" + "\n".join(lines))


# =========================================================
# 8. emotion_intensity (Slot 29)
# =========================================================

_STAGE_PACING = {
    "escalating":         "accelerating, not yet at peak; tension builds, the decisive moment held back.",
    "rising":             "rising, a gradual accumulation; the next stimulus lands amplified.",
    "declining_from_peak": "just past peak, residual; easing over 2-3 turns, snapping back to acceleration if the same stimulus returns.",
    "sustained":          "sustained; the chance of a crack accumulating.",
    "fading":             "easing; full resolution within one scene is rare.",
}


def translate_emotion_intensity(
    psyche_states: Optional[dict],
    prev_psyche_values: Optional[Dict[str, int]] = None,
) -> str:
    """psyche value 턴간 *추세*(델타) → B4 stage pacing notation.

    [2026-06-22 A3] 강도 절대값(intensity tier)은 Slot 16 build_emotion_context(emotion_engine 정규화본)가
    소유 → 여기선 중복 제거하고 *추세만* 낸다. 변화(delta) 있는 NPC만 출력 → 블록 축소.
    """
    if not psyche_states or not isinstance(psyche_states, dict):
        return ""
    prev = prev_psyche_values or {}
    lines = []
    for name, pdata in psyche_states.items():
        if not isinstance(pdata, dict):
            continue
        psyche = pdata.get("psyche", pdata.get("mental", {}))
        if not isinstance(psyche, dict):
            continue
        # 추세는 이전 턴 값이 있어야 산출. 없으면 생략(강도는 Slot 16이 이미 보여줌).
        prev_val = prev.get(name)
        if prev_val is None:
            continue
        val = abs(psyche.get("value", 0))
        try:
            delta = val - abs(int(prev_val))
        except (ValueError, TypeError):
            continue
        if delta > 15:
            trend = "escalating"
        elif delta > 5:
            trend = "rising"
        elif delta < -5 and val > 40:
            trend = "declining_from_peak"
        elif abs(delta) <= 5:
            continue  # sustained = 변화 없음 → 생략(과소비 방지)
        else:
            trend = "fading"
        pacing = _STAGE_PACING.get(trend, "")
        if pacing:
            lines.append(f"  {name}: {pacing}")
    if not lines:
        return ""
    return (
        "[emotion trend]\n"
        "emotion lives in the body; how it moves this turn (the rise or the ebb) shows through what the body does, not a stated number.\n"
        + "\n".join(lines)
    )


# =========================================================
# 8b. 활력·평형 단계 표기 (PC Slot 30 · NPC Slot 14)
# =========================================================
# [2026-10-12 C23] 표의 주인은 여기 하나다(옛 자리 une_facade 132~146행). PC 표기
#   (une_facade._build_atmosphere_layer → Slot 30)와 NPC 인물 블록(translate_psyche_states → Slot 14)이
#   같은 표를 읽는다. une_facade는 이 이름 그대로 다시 내보낸다.
#   strained·collapsing 머리 낱말 = RW 2.0 Body 예비량 모델에서 가져온 꼴 하나 — 버티느라 관리하는
#   수고가 보이다가(compensating/holding) 무너진다(giving). 평형은 compensating 대신 holding:
#   마음 쪽 compensation은 방어기제(보상 심리)로 읽힐 수 있다. 문장이 아니라 낱말인 이유 = 산문에
#   옮겨 적히지 않게(표기로 짠 이유와 같다). high·조합 줄은 그대로.
_VIGOR_NOTATION = {
    "high":       "body | ♪ f, allegro, legato | ▶ wide, parallel | ◎ midground",
    "strained":   "body:compensating | ♪ p, adagio, marcato | ▶ close-up:muscle, height-gap | ◎ foreground",
    "collapsing": "body:giving | ♪ pp, largo, staccato | ▶ close-up:breath, back-to-back | ◎ spotlight",
}
_COMPOSURE_NOTATION = {
    "high":       "psyche | ♪ mf, andante, legato | ▶ two-shot, parallel, match-cut | ◎ midground",
    "strained":   "psyche:holding | ♪ p, adagio, staccato | ▶ close-up:gaze, height-gap | ◎ foreground",
    "collapsing": "psyche:giving | ♪ pp, largo, sforzando | ▶ high-angle, back-to-back | ◎ spotlight",
}
_MIXED_NOTATION = {
    "desperate": "body+psyche | ♪ pp, largo, staccato | ▶ high-angle, back-to-back | ◎ spotlight",
    "reckless":  "action | ♪ f, presto, sforzando | ▶ wide, jump-cut | ◎ foreground",
    "fragile":   "consciousness | ♪ p, adagio, legato | ▶ close-up:eyes, pillow | ◎ background",
}


def vc_stage_key(value: Any) -> str:
    """값 → 단계 표 키. 문턱은 vigor_composure_module._get_stage와 같다(70·40·15).
    40~69는 ""(침묵 구간). 숫자가 아니면 ""."""
    try:
        v = int(value)
    except (TypeError, ValueError):
        return ""
    if v >= 70:
        return "high"
    if v >= 40:
        return ""
    if v >= 15:
        return "strained"
    return "collapsing"


def npc_vc_notation_lines(vigor: Any = None, composure: Any = None) -> List[str]:
    """[2026-10-12 C23] NPC 인물 블록용 활력·평형 표기 — strained·collapsing만, 활력→평형 순.

    NPC에 싣지 않는 것: high(키 있는 인물마다 매 턴 한 줄 = 소음, 무탈은 soma가 말한다),
    조합 줄(fragile 머리가 해리 표기와 같은 `consciousness` 층, 두 축이 이미 따로 실린다),
    주변 반응 줄(PC 상태를 세계가 보는 줄 — NPC는 원래 바깥에서 보이는 쪽).
    """
    out: List[str] = []
    for val, table in ((vigor, _VIGOR_NOTATION), (composure, _COMPOSURE_NOTATION)):
        if val is None:
            continue
        k = vc_stage_key(val)
        if k in ("strained", "collapsing"):
            out.append(table[k])
    return out


# =========================================================
# 9. vigor/composure contrast (Slot 29)
# =========================================================

def translate_vigor_composure(vigor: int, composure: int) -> str:
    """컨디션 두 축의 괴리가 클 때 방향만 전달. 스탯명·수치·예시 없이, 몸으로만."""
    gap = abs(vigor - composure)
    if gap < 30:
        return ""
    if vigor < composure:
        return "body at its limit, the surface holding; the gap shows in movement, unnamed."
    return "surface intact, the inside shaking; the gap shows in movement, unnamed."


# =========================================================
# 10. gm_move (Slot 30)
# =========================================================

_DETAIL_DENSITY = {
    "combat": "dense", "intimate": "dense",
    "social": "moderate", "normal": "moderate",
    "exploration": "moderate", "rest": "sparse", "summary": "sparse",
}
_DENSITY_KR = {
    "dense": "high detail density; physical and sensory specifics render in full.",
    "moderate": "moderate detail; the key setting and only the senses it needs.",
    "sparse": "minimal detail; only the key events and the transitions.",
}


def translate_detail_density(scene_type: str = "normal", energy: str = "idle") -> str:
    """scene_type + energy → 디테일 밀도 힌트. 중립(moderate)은 침묵.

    [2026-08-03 침묵 경로 — Slot 16 합류점 감사]
    종전엔 빈 문자열이 나올 경로가 없어 **매 턴 무조건** 켜졌다(기본 인자 normal/idle,
    맵 폴백 moderate, 최종 _DENSITY_KR 조회까지 전부 값 보장). Slot 16 공급자 20 중
    침묵 못 하는 유일한 자리였다 — 자매 함수 translate_energy_direction은
    `if not energy: return ""`를 갖고 있다.
    ★moderate를 침묵시키는 근거는 길이가 아니라 원칙 #8("모델이 알아서 하는 건 쓰지 말고,
      기본값으로 못하는 것만 써라"): moderate = "the key setting and only the senses it needs"
      는 지시가 없을 때 모델이 하는 그것이다. 게다가 이 블록의 입력(scene_type·energy)은
      같은 슬롯 안 다른 블록으로 **이미 도착**한다 — 재료와 그 재료의 파생 결론이 이중 투입.
    sparse/dense만 발화 = 중립에서 밀려났을 때만 말한다. 롤백 = 아래 두 줄 삭제.
    """
    base = _DETAIL_DENSITY.get(scene_type, "moderate")
    # energy 보정: detonation/aftershock → +1, idle → -1
    density_order = ["sparse", "moderate", "dense"]
    idx = density_order.index(base) if base in density_order else 1
    if energy in ("detonation", "aftershock"):
        idx = min(idx + 1, 2)
    elif energy == "idle":
        idx = max(idx - 1, 0)
    final = density_order[idx]
    if final == "moderate":
        return ""
    return _DENSITY_KR.get(final, "")


# translate_gm_move 제거 (2026-07-02): dai["gm_move"] 생산자가 Theoria 스키마에서 사라져
# 리더(slot_manager Slot 30)가 매 턴 빈손 호출이었음. 판정 기반 무브는 une_facade._mc_move가
# 담당 — 별개 라인, 무영향. 부활 시 Theoria 스키마에 생산 필드부터 복원할 것.


def translate_offscreen_trace(trace: Optional[dict]) -> str:
    """[2026-07-02 Offscreen Motion — 뮈토스 이식] 부재 캐스트의 흔적 → Slot 30 장면 압력 힌트.

    입력: dai["offscreen_trace"] = {"name", "movement", "visible_sign"} or None (null이 상례).
    출력: 흔적만 장면에 닿게 하는 디렉티브. 도착/폭로/사인 확정 금지 프레임 내장.
    """
    if not trace or not isinstance(trace, dict):
        return ""
    name = str(trace.get("name", "") or "").strip()
    sign = str(trace.get("visible_sign", "") or "").strip()
    movement = str(trace.get("movement", "") or "").strip()
    if not name or not (sign or movement):
        return ""
    line = sign if sign else movement
    return (
        f"[offscreen] {name}: {line}\n"
        "It reaches the scene only as a trace (rumor, delay, absence, changed readiness); "
        "the cause stays uncertain. No arrival, no reveal: the world has simply kept moving, "
        "and the scene may notice or ignore it."
    )


# =========================================================
# 11. telescope [Who] (Slot 34 prefill)
# =========================================================

def translate_telescope_who(psyche_states: Optional[dict]) -> str:
    """프리필 — 이름만 반환 (라벨은 호출자가 씌움)."""
    if not psyche_states or not isinstance(psyche_states, dict):
        return ""
    names = [str(name) for name in psyche_states]
    return " | ".join(names) if names else ""


# =========================================================
# 12. narrative_chain (Slot 28)
# =========================================================

_CHAIN_STATUS_HINTS = {
    "OPEN": "exchange open",
    "CLOSED": "exchange closed",
    "DORMANT": "exchange dormant; the thread rests, not resolved",
}

# conclusion_proximity: 0-100 → 서사 페이싱 힌트
_PROXIMITY_HINTS = [
    (20, ""),  # still far off — no hint needed
    # [2026-09-29 배치2 2a-6] 45 구간 "a new thread can be let loose" 삭제 — RB_WORLD "A future beat is
    #   seeded only where … pull it forward"와 부딪치는 조건 없는 허가(C16). 20 미만처럼 빈 값.
    (45, ""),
    (70, "tension is climbing; the existing threads tighten rather than new ones opening."),
    (90, "the climax is near; every action carries weight."),
    (100, "the narrative is at its peak; every action produces a consequence."),
]

_SILENCE_NOTATION = {
    "companionable": "♪ mp, andante, legato | ◎ midground, warm",  # [2026-07-16 tone_gravity L3]
    "reflective": "♪ pp, adagio, legato | ◎ background",
    "hesitant":   "♪ p, andante, staccato | ◎ foreground",
    "heavy":      "♪ pp, largo, legato | ◎ spotlight",
    "tense":      "♪ p, allegro, staccato | ◎ foreground",
}


def translate_narrative_chain(chain_data: Optional[dict]) -> str:
    """narrative_chain 라벨 → prose + silence notation."""
    if not chain_data or not isinstance(chain_data, dict):
        return ""
    parts = []

    # chain_status
    status = chain_data.get("chain_status", "OPEN")
    status_hint = _CHAIN_STATUS_HINTS.get(status, status)
    parts.append(status_hint)

    # topic_lock
    topic = chain_data.get("topic_lock")
    if topic and str(topic).lower() != "none":
        parts.append(f"topic: {topic}")

    # conclusion_proximity: 0-100 → 페이싱 힌트
    proximity = chain_data.get("conclusion_proximity")
    if proximity is not None and isinstance(proximity, (int, float)) and proximity > 20:
        for threshold, hint in _PROXIMITY_HINTS:
            if proximity <= threshold:
                if hint:
                    parts.append(hint)
                break

    # [2026-09-29 배치2] 부품이 이미 마침표로 끝나면 ".."가 났다 — 끝 마침표를 벗기고 한 번만 붙인다.
    result = ". ".join(str(p).rstrip(". ") for p in parts) + "." if parts else ""

    # silence_type → ♪◎ notation (별도 줄)
    silence = chain_data.get("silence_type")
    if silence and isinstance(silence, str):
        silence_n = _SILENCE_NOTATION.get(silence.lower())
        if silence_n:
            result = f"{result}\n  {silence_n}" if result else f"  {silence_n}"

    return result


# =========================================================
# 13. open_threads (Slot 28)
# =========================================================

_THREAD_CATEGORY_RE = re.compile(
    r"^(Mystery|Threat|Desire|Interpersonal|Goal|Fear|Secret|Conflict)\s*:\s*",
    re.IGNORECASE,
)


def translate_open_threads(threads: Optional[list]) -> str:
    """open_threads에서 카테고리 라벨(Mystery:, Threat: 등) 제거."""
    if not threads or not isinstance(threads, list):
        return ""
    cleaned = []
    for t in threads:
        if not isinstance(t, str) or not t.strip():
            continue
        cleaned_thread = _THREAD_CATEGORY_RE.sub("", t.strip())
        cleaned.append(f"- {cleaned_thread}")
    return "\n".join(cleaned)


# =========================================================
# 14. trait_connections (Slot 16 Apophenia Guard)
# =========================================================

def translate_trait_connections(trait_conn: Optional[dict]) -> str:
    """[2026-09-30 wave8_2nd F] 렌더엔 인물별 행동 손잡이(render_hint)만 싣는다.
    짝(trait_pair)·뻔한 읽기(primary_link)·굴절 해석(deflection)은 분석 안에 남는다(스키마 무변경 —
    힌트가 굴절과 한 번에 만들어지므로 분석 쪽을 건드리면 힌트 질이 흔들린다).
    근거: 리플레이(gt_s1 T2, 3인) — 블록 통째 삭제 = 5중 3 폭주·대사 1줄로 붕괴·분석 받아쓰기,
    힌트만 = 산문 orig급·추론 최단, 굴절 해석이 산문에 심리 서술로 드러난 건 전 팔 0.
    레티어스 09-30: 2중뇌는 산문 착지에 무리가 안 가게 한 것 — 렌더엔 쓸 손잡이만.
    스펙: 파티쳇수정/composition/wave8_2nd_이식_구현스펙_2026-09-30.md §4-b."""
    if not trait_conn or not isinstance(trait_conn, dict):
        return ""
    lines = []
    for npc_name, conn in trait_conn.items():
        if not isinstance(conn, dict):
            continue
        hint = str(conn.get("render_hint", "") or "").strip()
        if not hint:
            continue
        lines.append(f"- {npc_name}: {hint}")
    if not lines:
        return ""
    return "### small tells\n" + "\n".join(lines)


# =========================================================
# NPCKnowledge (Slot 17) — 예측 라벨만 제거
# =========================================================

def _secret_surfaces(info: dict) -> list:
    """[V10 Secret Ledger 게이트① 2026-07-14] 렌더러 공급용 비밀 표시 목록.
    secret_updates에 surface가 있으면 truth 대신 surface(겉모습)를 공급 —
    렌더러가 진실 문자열을 모르면 산문 누출 자체가 불가능. surface 없으면
    truth 폴백(기존 동작 무변경 = 회귀 0)."""
    secrets = info.get("secrets_held", [])
    if not secrets or not isinstance(secrets, list):
        return []
    surface_map = {}
    for up in (info.get("secret_updates") or []):
        if isinstance(up, dict) and up.get("surface") and up.get("truth_ref"):
            surface_map[str(up["truth_ref"]).strip().lower()] = str(up["surface"])
    out = []
    for s in secrets:
        s = str(s)
        matched = next((v for k, v in surface_map.items() if k and k in s.lower()), None)
        out.append(matched if matched else s)
    return out


def translate_npc_knowledge(npc_knowledge: Optional[dict]) -> str:
    """NPCKnowledge — knows/secrets/false_beliefs/deception_cues/would_share 유지. leak_risk는 compose_dialogue_directives에서 소비."""
    if not npc_knowledge or not isinstance(npc_knowledge, dict):
        return ""
    lines = []
    for npc_name, info in npc_knowledge.items():
        if not isinstance(info, dict):
            continue
        parts_k = []
        knows = info.get("knows", [])
        if knows and isinstance(knows, list):
            parts_k.append(f"  knows: {', '.join(str(k) for k in knows)}")
        # [V10 지식 lite] suspects(의심, 불확실) — 플래그 ON 시만. 확신(knows)과 구분.
        try:
            import config as _cfg_kb
            if getattr(_cfg_kb, "V10_KNOWLEDGE_BOUNDARY_INJECT", False):
                suspects = info.get("suspects", [])
                if suspects and isinstance(suspects, list):
                    parts_k.append(f"  suspects (unsure): {', '.join(str(s) for s in suspects)}")
        except Exception:
            pass
        secrets = _secret_surfaces(info)
        if secrets:
            parts_k.append(f"  hides: {', '.join(secrets)}")
        false_beliefs = info.get("false_beliefs", [])
        if false_beliefs and isinstance(false_beliefs, list):
            parts_k.append(f"  believes wrongly: {', '.join(str(f) for f in false_beliefs)}")
        deception = info.get("deception_cues")
        if isinstance(deception, str) and deception.strip() and deception.strip().lower() != "null":
            parts_k.append(f"  tells of lying: {deception.strip()}")
        elif isinstance(deception, list) and deception:
            parts_k.append(f"  tells of lying: {', '.join(str(d) for d in deception)}")
        # would_share: NPC가 자발적으로 정보를 공유하려는 의향
        if info.get("would_share"):
            parts_k.append("  wants to tell it themselves; given the chance, it comes out naturally")
        if parts_k:
            lines.append(f"- {npc_name}\n" + "\n".join(parts_k))
    if not lines:
        return ""
    return (
        "### NPC knowledge state\n"   # [2026-09-29 반죽] 읽기 머리 → RB_TABLE
        + "\n".join(lines)
    )


# =========================================================
# 15. Dialogue Directives (Slot 17) — 대사 방향 지시
# =========================================================

# [2026-10-09 묶음B] 행위형 값 7개(changing the subject, cutting in first …)를 기질 꼴로 바꿨다. 이번 턴 누가 무엇으로
#   답하나는 Mira response가 쥔다. "changing the subject"는 응답과 맞는 게 14건 중 5건, 말하지 않는 응답에 붙은 게 7건이었다.
#   avoidant는 시트 폴백(_COPING_STYLE_HINTS)과 같은 문장 — 동적 값이 있으면 폴백은 안 실리므로 겹치지 않는다.
#   결 값(directly, off the cuff, calculating …)은 말의 결이라 그대로. 측정·스펙: analysis_line/묶음B_렌더래퍼_측정·스펙_2026-10-09 §2.
_STRATEGY_HINTS = {
    # coping (Lazarus)
    "problem_focused": "directly",
    "emotion_focused": "circling through emotion",
    "avoidant": "under pressure the subject gets changed, not refused",
    # stage (Goffman)
    "front": "keeping up appearances",
    "back": "without pretense",
    # decision_mode (Kahneman)
    "reactive": "off the cuff",
    "deliberate": "calculating",
    # negotiation_stance (NEGOTIATION 모듈)
    "cooperative": "cooperatively",
    "competitive": "reaches for the first word when it is contested",
    "exploitative": "listens for the weak spot in what's said",
    # group_dynamic (GROUP_DYNAMICS 모듈)
    "conformity": "tends to speak once the room has leaned",
    "obedience": "under orders, answers run short",
    "groupthink": "takes up the room's conclusions as its own",
    "diffusion": "under blame, the subject blurs toward someone else",
}

# relation.phase → 관계 단계별 대화 전략 힌트
_PHASE_HINTS = {
    "orientation": "feeling it out: carefully drawing the lines",
    "identification": "building rapport: looking for common ground",
    "exploitation": "drawing on the bond: asking easily, leaning on it",
    "resolution": "winding down: retracing what the relationship meant",
}

_NEEDS_HINTS = {
    "safety": "to secure safety",
    "belonging": "to gain belonging",
    "esteem": "to win recognition",
    "autonomy": "to protect autonomy",
    "competence": "to prove competence",
    "relatedness": "to form a bond",
    "trust": "to build trust",
    "identity": "to confirm identity",
    "control": "to take control",
    "understanding": "to read the other",
    "intimacy": "to close the distance",
    "power": "to gain the upper hand",
    "survival": "to survive",
    "justice": "to uphold fairness",
    "meaning": "to find meaning",
}

# relation.attachment → 소유욕 대체 행동 힌트 (secure=없음, non-secure=구체 행동)
_ATTACHMENT_POSSESSIVENESS = {
    "secure":       "",
    "anxious":      "asks first when distance opens, and asks again when the answer is slow",
    "avoidant":     "steps back when feeling runs high, looks away when it gets close",
    "disorganized": "moves close then suddenly pulls away, treats the same person differently",
}

# [2026-07-28] 시트에서 뽑은 **정적** 대처 방식(static_traits.coping_style) → 대사 결.
# psyche.coping(매 턴 Theoria 판단)의 enum과 다른 층이라 별도 매핑이 필요하다.
#   동적 coping = "이번 장면에서 이렇게 대처 중"
#   정적 coping_style = "이 인물은 원래 압박을 이렇게 넘긴다"
# 그래서 **동적 값이 빈 턴의 폴백**으로 쓴다 — 분석이 얇은 턴에도 인물의 결이 유지된다.
# adaptive(기본값)는 빈 문자열: 기본값이 매 턴 주입되면 전 인물이 같은 말을 달고 나간다.
_COPING_STYLE_HINTS = {
    "adaptive":        "",
    "avoidant":        "under pressure the subject gets changed, not refused",
    "confrontational": "under pressure the answer comes straight, and lands first",
    "intellectual":    "under pressure it turns into explaining; reasons offered where feeling was asked for",
}

# [2026-10-11 C1 logos] transient 추가(정의 낱말 셋 모두). 근거 analysis_line/C1_logos머리말_측정·스펙_2026-10-11 §3-2.
# [2026-10-10 칸이관] 앞 관사도 같이 뗀다 — logos_layer를 Mira가 문장꼴로 쓰면서("the membrane his evenings have opened")
#   용어만 빠지고 "the his evenings …"처럼 관사가 남았다(헤이젤 라이브 T3~T5 dialogue direction).
_FRAMEWORK_TERMS_RE = re.compile(
    r'(?:\b(?:the|a|an)\s+)?\b(membrane|monolithic|transient|interleaving|fracture|collapse|logos|layer|'
    r'peplau|goffman|bowlby|lazarus|kahneman|erikson|henderson|'
    r'front stage|back stage|orientation phase|identification phase|'
    r'exploitation phase|resolution phase|'
    r'ventral|sympathetic|dorsal)\b',
    re.IGNORECASE,
)


def _strip_framework_terms(text: str) -> str:
    """logos_layer 등에서 프레임워크 용어 제거."""
    result = _FRAMEWORK_TERMS_RE.sub('', text)
    result = re.sub(r'\s+', ' ', result).strip()
    # [2026-10-11 C1 logos] 용어를 뗀 자리의 문장부호 앞 공백("performance , thin")을 붙이고, 박자 화살표는 ;로 싣는다
    #   (렌더 입력에서 →는 Psyche_States의 원함 줄 표지라 겹치지 않게).
    result = re.sub(r'\s+([,;:.])', r'\1', result)
    result = re.sub(r'\s*→\s*', '; ', result)
    result = re.sub(r'^[\s—\-:]+|[\s—\-:]+$', '', result)
    return result


def _extract_actual(opacity_str: str) -> str:
    """'claims X — actual: Y' 형식에서 Y만 추출."""
    low = opacity_str.lower()
    if "actual:" in low:
        idx = low.index("actual:")
        return opacity_str[idx + 7:].strip().rstrip(".")
    if "—" in opacity_str:
        return opacity_str.split("—")[-1].strip().rstrip(".")
    return ""


def compose_dialogue_directives(
    psyche_states: Optional[dict],
    npc_knowledge: Optional[dict],
    prev_gaze: str = "",
    npc_depths: Optional[Dict[str, float]] = None,
    npc_imprints: Optional[Dict[str, list]] = None,
    voice_quirks: Optional[Dict[str, str]] = None,
    foreground: Optional[List[str]] = None,
    static_traits: Optional[Dict[str, dict]] = None,
) -> str:
    """psyche_states + NPCKnowledge + 이전 gaze → NPC별 대사 방향 지시.

    [2026-07-22 카드1] foreground 전달 시 bg는 skip(구 depth>=0.8 skip 대체).
    [2026-10-09] 아래 침묵 커밋 사례는 can 줄("can: …")로 바뀌었다 — 손에 든 수단을 공급한다.
    [2026-10-09 묶음B] 그 can 줄도 뺐다 — Psyche_States fg `can:`과 같은 줄의 이중 주입이었다(71/71).
    (옛) 침묵 커밋: pressure.cannot이 발화를 막고 있으면 그 침묵이 *무슨 대답인지*를 공급한다
    (PROSE_CRAFT "a silent reply still commits"가 처음으로 공급을 갖는 자리 —
    종전엔 렌더러가 매 턴 발명해야 했고 V4는 관찰 보고서로 대체했다).

    Gaze 심도:
      이름 in gaze → full directive (전 축)
      이름 not in gaze → minimal (logos_layer만)
      gaze 없음 (첫 턴) → moderate (logos_layer + purpose)

    Returns: Slot 17 주입용 한국어 텍스트. ~60-100 tokens for 2-3 NPCs.
    """
    if not psyche_states or not isinstance(psyche_states, dict):
        return ""

    knowledge = npc_knowledge if isinstance(npc_knowledge, dict) else {}
    has_gaze = bool(prev_gaze and prev_gaze.strip())

    # [2026-08-12 fingerprint 프레임 소급] 무매칭 가드 — gaze는 이름 쉼표 나열 계약이지만,
    #   형식을 벗어난 값(구 계약의 서술 조각 등)이 오면 아래 exact match가 전멸해 **전 NPC MINIMAL**로
    #   강등된다(gaze 빈손 시절의 전원 moderate보다 나쁜 결과). 매칭이 하나도 없으면 gaze 없음으로
    #   간주하고 기존 경로(moderate)로 폴백한다 — 형식 이탈의 바닥이 종전 동작.
    _gaze_names = set()
    if has_gaze:
        _gaze_names = {g.strip() for g in prev_gaze.replace("\n", ",").split(",") if g.strip()}
        if not (_gaze_names & set(psyche_states.keys())):
            logger.debug(
                "[Iceberg] gaze no-match → depth fallback (gaze=%r)", prev_gaze[:80]
            )
            has_gaze = False

    lines = []
    for name, state in psyche_states.items():
        if not isinstance(state, dict):
            continue

        # [카드1] bg는 대사 지시 생략(교환은 fg가 진다). foreground 미전달 시 구 경로(depth skip).
        if foreground is not None:
            if name not in foreground:
                continue
        elif npc_depths and npc_depths.get(name, 0.5) >= 0.8:
            continue

        relation = state.get("relation", {})
        if not isinstance(relation, dict):
            relation = {}
        psyche = state.get("psyche", {})
        if not isinstance(psyche, dict):
            psyche = {}

        # [2026-10-09 묶음B] 대사 방향의 can 줄(옛 침묵 커밋 자리)을 뺐다 — Psyche_States fg `can:`과 글자까지 같은
        #   줄이 두 번 실렸다(렌더 37턴 71/71, 이중 주입). can은 Psyche_States 한 곳에서 '손에 든 수단'으로 간다.
        #   계보: 07-22 카드1 침묵 커밋(cannot → 그 침묵이 무슨 대답인지) → 08-28 C-3 예시목록 제거 →
        #   10-09 압력 want·can("held back:" → "can:") → 10-09 묶음B 삭제. "A silent reply still commits"는 RB_SPEECH 일반 규칙.
        #   측정·스펙: analysis_line/묶음B_렌더래퍼_측정·스펙_2026-10-09 §5.

        # logos_layer 없으면 skip (분석 안 된 NPC).
        logos = relation.get("logos_layer", "")
        if not logos or not isinstance(logos, str):
            continue

        # Gaze 기반 심도 결정 (exact match — substring 위양성 방지)
        if has_gaze:
            in_focus = name in _gaze_names
        else:
            in_focus = True  # 첫 턴: moderate for all

        # === MINIMAL DIRECTIVE (배경 NPC) ===
        if has_gaze and not in_focus:
            clean_logos = _strip_framework_terms(logos)
            if clean_logos:
                lines.append(f"- {name}: {clean_logos}")
            continue

        # === FULL / MODERATE DIRECTIVE (초점 NPC) ===
        directive_parts = []

        # [2026-10-01 3단계 D1] 목적(active_needs → "to secure safety" …, 표 밖이면 enum 원문) 힌트 삭제 — 기계 라벨
        #   이어붙이기("to secure safety ego_integrity.")가 추론 붙잡이였다(신장 62/22). 동기는 Psyche_States drives가 쥔다.
        #   스펙 composition/분석렌더_3단계_스레드대사방향_스펙_2026-10-01.md. _NEEDS_HINTS 표는 참조용으로 남는다.

        # 전략 (Strategy): logos_layer (core)
        clean_logos = _strip_framework_terms(logos)
        if clean_logos:
            directive_parts.append(clean_logos)

        # [2026-10-01 3단계 D1] 관계 단계 힌트("feeling it out: carefully drawing the lines" …) 삭제 — 같은 라벨 꼴.

        # [2026-07-28] 시트 기반 정적 트레잇 — **동적 값이 빈 턴의 폴백**으로만 쓴다.
        # 그동안 static_traits는 capability_hints(Flash 프롬프트)에만 실렸고 렌더 경로엔
        # 도달한 적이 없었다. 여기 연결되면 "시트에 쓴 성향이 대사 결에 남는다"가 성립한다.
        _st = (static_traits or {}).get(name) if isinstance(static_traits, dict) else None
        if not isinstance(_st, dict):
            _st = {}

        # 애착 유형 → 소유욕 대체 행동 (동적 relation.attachment 우선, 없으면 시트값)
        attachment = relation.get("attachment", "")
        if not (attachment and isinstance(attachment, str) and attachment != "null"):
            attachment = _st.get("attachment_style", "")   # enum이 동일해 그대로 폴백 가능
        if attachment and isinstance(attachment, str) and attachment != "null":
            att_hint = _ATTACHMENT_POSSESSIVENESS.get(attachment.lower().strip(), "")
            if att_hint:
                directive_parts.append(att_hint)

        # 전략 수식어: coping, decision_mode, stage, negotiation_stance, group_dynamic
        strategy_mods = []
        _has_dynamic_coping = False
        for field in ("coping", "decision_mode"):
            val = psyche.get(field, "")
            if val and isinstance(val, str) and val != "null":
                if field == "coping":
                    _has_dynamic_coping = True
                mod = _STRATEGY_HINTS.get(val, "")
                if mod:
                    strategy_mods.append(mod)
        # 이번 턴 동적 coping이 없으면 시트의 정적 대처 방식으로 결을 유지
        if not _has_dynamic_coping:
            _cs = str(_st.get("coping_style", "") or "").lower().strip()
            _cs_hint = _COPING_STYLE_HINTS.get(_cs, "")
            if _cs_hint:
                strategy_mods.append(_cs_hint)
        for field in ("stage", "negotiation_stance", "group_dynamic"):
            val = relation.get(field, "")
            if val and isinstance(val, str) and val != "null":
                mod = _STRATEGY_HINTS.get(val, "")
                if mod:
                    strategy_mods.append(mod)
        if strategy_mods:
            directive_parts.append(", ".join(strategy_mods))

        # 숨김 (Hidden): self_opacity
        # [Sprint J 2026-04-28] depth < 0.4 시 추상 압축 — 거울공방 axiom (named+explained=죽음)
        # 더 깊은 NPC는 alpha 그대로 박지 X. signal은 보존, 라벨화 약화
        _depth_for_npc = (npc_depths or {}).get(name, 0.5)
        opacity = psyche.get("self_opacity")
        if opacity and isinstance(opacity, str) and opacity != "null":
            actual = _extract_actual(opacity)
            if actual:
                if _depth_for_npc < 0.4:
                    directive_parts.append("(interior sealed)")
                else:
                    directive_parts.append(f"(actually {actual})")

        # 숨김: apprehension_gap (인식 왜곡)
        ag = psyche.get("apprehension_gap")
        if ag and isinstance(ag, str) and ag != "null":
            if _depth_for_npc < 0.4:
                directive_parts.append("(perception blurred)")
            else:
                directive_parts.append(f"(perception skewed: {ag})")

        # 숨김: NPCKnowledge (leak_risk >= medium 일 때만)
        nk = knowledge.get(name, {})
        if isinstance(nk, dict):
            leak = nk.get("leak_risk", "none")
            if leak in ("medium", "high"):
                # [2026-09-29 배치2 2a-7] 내용 재수록 삭제 — 같은 npc_knowledge를 knowledge state 블록이
                #   "hides:"·"believes wrongly:"로 이미 싣는다(글자 그대로 중복, C5). 여기선 leak_risk 신호만.
                if _secret_surfaces(nk):
                    directive_parts.append("the secret presses near the surface")

        # 갈등 (value_conflict)
        vc = relation.get("value_conflict")
        if vc and isinstance(vc, str) and vc != "null":
            conflict = vc.split("+")[0].strip() if "+" in vc else vc
            directive_parts.append(f"conflict: {conflict}")

        # 행동 각인 (imprints) — 최근 1-2개만
        if npc_imprints and isinstance(npc_imprints, dict):
            imp_list = npc_imprints.get(name, [])
            if isinstance(imp_list, list):
                for imp in imp_list[-2:]:
                    if isinstance(imp, dict) and imp.get("mark"):
                        directive_parts.append(f"imprint: {imp['mark']}")

        # 말투 (voice quirks) — gaze=Full인 NPC만 (in_focus)
        if voice_quirks and isinstance(voice_quirks, dict) and in_focus:
            vq = voice_quirks.get(name, "")
            if vq:
                directive_parts.append(f"voice: {vq}")

        if directive_parts:
            # [2026-10-11 C1 logos] 조각 끝 마침표를 떼고 잇는다(logos 칸 끝 '.' + '. ' → '..' 막기).
            _dp = [_p.rstrip(' .') for _p in directive_parts if _p.rstrip(' .')]
            lines.append(f"- {name}: {'. '.join(_dp)}")

    if not lines:
        return ""

    return (
        "### dialogue direction\n"   # [2026-09-29 반죽] 읽기 머리 → RB_TABLE
        + "\n".join(lines)
    )


# =========================================================
# [2026-07-22 단일 관문화] slot_manager 인라인 조립 → iceberg 이관
# =========================================================
# 계약 §2 원칙 2 "경계는 하나". 종전엔 새 정보원이 생길 때마다 slot_manager 빌더에 문자열을
# 한 줄 append하는 게 제일 싸서, 번역이 iceberg와 빌더 두 곳에 나뉘어 있었다(주입 원천 45개로
# 자란 경로 그 자체). 문안은 그대로 옮기고, 앞으로 새 정보는 여기 함수로만 들어온다.
#   iceberg = 번역 단일 관문 / slot_manager = 순서·조립.
# 전부 순수 함수(dai 조각 in → 문장 out). ctx·domain 접근 없음.

def translate_flashback(dai_flashback_eval: Optional[Dict[str, Any]] = None,
                        declaration: str = "") -> str:
    """회상 확정 → 장면 지시 문장."""
    fb = dai_flashback_eval if isinstance(dai_flashback_eval, dict) else {}
    decl = str(declaration or fb.get("declaration", "") or "").strip()
    plaus = str(fb.get("plausibility", "plausible") or "").strip()
    tier = str(fb.get("tier", "standard") or "").strip()
    plaus_hint = ""
    if plaus == "stretch":
        plaus_hint = " possible but unexpected: the surprise of it carries."
    elif plaus == "impossible":
        plaus_hint = " an overreaching claim: it fails, or a price follows."
    # [2026-08-11 로드아웃 삭제] flashback_type 분기 제거 — 두 값 중 하나가 로드아웃(장비 소환)이었고,
    # 그쪽이 폐기돼 남은 값은 소급 선언뿐. 스키마에서도 필드를 뺐다.
    return (f"\nA memory opens on \"{decl}\": retroactive declaration, carrying {tier} weight."
            f"{plaus_hint} Two or three sentences inside it, then the present resumes.")


# [2026-09-06 P8b] `translate_downtime` + _REST_ACTIVITY/_REST_QUALITY 삭제 — 생산자였던
#   Theoria `rest_eval` 이 스키마에서 사라져 호출자가 0이 됐다(slot_manager 한 곳).
#   "부재를 감지하지 않는다": 휴식은 감지 대상이 아니라, 산문에 있으면 관측 델타의 근거다.


def translate_idle_direction(story_direction: Optional[Dict[str, Any]] = None) -> str:
    """무입력 턴 → 세계가 주도한다는 문장."""
    sd = story_direction if isinstance(story_direction, dict) else {}
    if not (sd.get("is_idle_input") and sd.get("idle_direction")):
        return ""
    idle = sd.get("idle_direction") or {}
    if not isinstance(idle, dict):
        return ""
    # [2026-08-28 코드↔코드 중복 수리] 같은 idle 사실이 두 슬롯으로 갔다 —
    #   Slot 16(`translate_story_direction`)의 `[active advance] … leading NPC: X`와
    #   여기 Slot 30 문장. 완전판(hint 포함)이자 자리가 맞는 쪽(World_Response)이 여기라
    #   Slot 16 블록을 걷고 저쪽이 갖고 있던 **source 해석**(_IDLE_SOURCE_KR)을 흡수한다.
    #   ★raw 태그 `(ambient)`는 해석이 들어오면 잉여라 함께 제거.
    parts = ["The player made no active move; the world and its people take the lead this turn"]
    _src_read = _IDLE_SOURCE_KR.get(str(idle.get("source", "ambient")), "")
    if _src_read:
        parts.append(f"what leads: {_src_read.rstrip('.')}")
    if idle.get("hint"):
        parts.append(f"what stirs: {idle['hint']}")
    if idle.get("npc"):
        parts.append(f"it moves through {idle['npc']}")
    return "\n" + ", ".join(parts) + "."


_PERCEPTION_HINTS = {
    "veridical": "it actually happened: depicted clearly",
    "illusory": "the senses are distorted: confusion and mismatch run through it",
    "hallucinatory": "perception with no stimulus: vivid, yet others don't react to it",
    "delusional": "a conviction-laden misreading: to the one holding it, absolute truth",
}


def translate_anomaly_perception(anomaly_profile: Optional[Dict[str, Any]] = None) -> str:
    """이상현상 인식 유형 → 문장."""
    ap = anomaly_profile if isinstance(anomaly_profile, dict) else {}
    t = ap.get("perception_type")
    if not t or not isinstance(t, str) or t.lower() == "null":
        return ""
    hint = _PERCEPTION_HINTS.get(t.lower().strip(), "")
    return f"\nWhat is perceived: {hint}." if hint else ""


def translate_input_mode(input_mode: str = "") -> str:
    """probe 입력 → 이번 턴의 모드 표기(깃발).

    [2026-08-28 이중 투입 수리] 구 문안은 Slot 21 INPUT_AUTHORITY의 PROBE 조항을
    **4채널 열거까지 축자 복제**했다("perception, body memory, social habit, environment").
    그런데 그 상수 자신이 `Current mode is signaled upstream; apply the marked mode`로
    ★**코드=깃발 / 지시문=규칙**이라고 이미 계약을 끊어 놨다 — 코드가 규칙까지 다시 쓸 이유가 없다.
    규칙은 Slot 21이 상시 갖고 있으므로 여기서는 **어느 모드인지만** 말한다.
    """
    if str(input_mode or "").strip().lower() != "probe":
        return ""
    return "\nThis turn's input arrives in PROBE mode."


def translate_inertia(energy_direction: str = "") -> str:
    """정체 에너지 → 반박자 지연 신호."""
    if str(energy_direction or "").lower() not in ("stagnant", "idle"):
        return ""
    return ("\nThe sequence carries inertia: the predicted move arrives half a beat late, "
            "and a suppressed tone gets room to surface.")


def translate_climate(last_climate: Optional[Dict[str, Any]] = None) -> str:
    """직전 턴 감정 포화·발명 신호 → 이번 턴 환기 문장."""
    lc = last_climate if isinstance(last_climate, dict) else {}
    parts: List[str] = []
    try:
        sat = float(lc.get("saturation", 0.0) or 0.0)
    except Exception:
        sat = 0.0
    if sat >= 0.6:
        parts.append(
            "The recent thread has been sitting in negative dwell (loneliness, grief, possession); "
            "an alternate texture surfaces this turn: light, a banal detail, a third-element "
            "distraction, or a shift in time. The identity rests on more than its absence."
        )
    elif sat >= 0.4:
        parts.append("Negative weight is present; the weather passes, and the wound is not deepened by default.")
    try:
        vfc = int(lc.get("voidfill_count", 0) or 0)
    except Exception:
        vfc = 0
    if vfc > 0:
        samples = lc.get("voidfill_samples") or []
        names = ", ".join((s.get("npc", "?") for s in samples if isinstance(s, dict)))[:60]
        parts.append(
            f"Last turn put {vfc} thing(s) on the page that the sheet never held ({names or '?'}). "
            "This turn renders only what is stated; stock backstory, defence, and trauma arcs stay out."
        )
    return ("\n" + "\n".join(parts)) if parts else ""


# [2026-10-07 a묶음 A2] translate_pc_autonomy 삭제 — PCAutonomyCheck 칸 폐기(154판 켜짐 0, 렌더 뒤 detect_pc_impersonation과 중복).
# [삭제 2026-10-23 C61] translate_item_usage — item_usage 은퇴. 소비자(slot_manager Slot 29) 같이 삭제.


def translate_degraded_stages(degraded: Optional[list] = None) -> str:
    """파이프 강하 → 분석 제한 고지."""
    names = [d.get("stage", "?") for d in (degraded or []) if isinstance(d, dict)]
    return f"Some analysis was limited this turn ({', '.join(names)})." if names else ""


def translate_foreshadowing(items: Optional[list] = None) -> str:
    """복선 → ambient 사실 문장."""
    seeds = [str(f).strip() for f in (items or [])[:5] if f and str(f).strip()]
    if not seeds:
        return ""
    return ("Seeds already in the world, still unresolved: " + "; ".join(seeds) + ". "
            "They surface only as background texture (an environmental detail, a micro-behaviour), "
            "staying short of reveal or resolution until the player's action engages them.")


_HAND_TAIL = re.compile(r"\s+(?:—|–|--?)\s+")   # [C91 E4] 손 칸 항목 꼬리 자르기


def translate_open_invitations(items: Optional[list] = None) -> str:
    """플레이어향 전방 affordance → 문장.

    [2026-10-10 끝 긍정문] RB_PC의 '손 뒤 지면 = 내민 쪽의 몸·기다림·방' 허가 절은 걷혔다(A1·A2가 그 수를 마지막 줄로 정함).
    자답 가드 두 절(받았는지는 보고하지 않음·대신 답하지 않음)은 RB_PC에 그대로다.
    [2026-08-28] 꼬리 2절 추가. 구 문안은 답을 **쓰지 말라**고만 해서
    "무응답 서술 = 답을 쓴 게 아님"이라는 우회로가 열려 있었다(실측: NPC가 되묻고
    같은 턴에 "대답이 없네"로 자답). 앞 절=허가(손 내민 뒤 남은 지면의 주인 지정),
    뒤 절=**양방향** 관측 차단(잡혔든 아니든 이번 턴이 보고할 것이 아니다).
    주범 수리는 slot_manager TURN MOTION 쪽 — 여기는 우회로 봉쇄.
    """
    # [2026-09-29 배치2 2a-8] 항목 끝 마침표를 벗긴다 — ".;"·".."가 났다.
    # [2026-10-28 C91 E4] 항목을 첫 대시(앞뒤 띄운 —·–·-)에서 자른다. Mira 가 그 뒤에 '받거나 말거나'·'아직 걸려 있다' 꼬리를
    #   붙이고(합성 판 13턴 중 대시 꼬리 9 · 양자택일 8), 렌더 NPC 가 그 양자택일을 입으로 옮겼다. 놓인 행위와 물건만 넘긴다. 근거: C91 §11
    inv = [_HAND_TAIL.split(str(v).strip(), 1)[0].strip()[:160].rstrip(". ,;") for v in (items or [])[:2] if v and str(v).strip()]
    inv = [v for v in inv if v]
    if not inv:
        return ""
    # [2026-09-29 반죽] 손의 규칙(열려 있음·뒤 지면의 주인·PC 답은 플레이어) → RB_PC. 값만.
    return "Hands the scene already extends toward the player: " + "; ".join(inv) + "."


def translate_narrative_hook(hook: str = "") -> str:
    """서사 훅 → 문장(태그 없음)."""
    h = str(hook or "").strip()
    return f"A pull the scene could take: {h}" if h else ""


def translate_dice_constraint(dice: Optional[Dict[str, Any]] = None) -> str:
    """Seven Dice 가시면 → 이번 턴 조건 문장."""
    d = dice if isinstance(dice, dict) else {}
    if not d.get("visible") or not d.get("effect"):
        return ""
    # [2026-09-29 배치2 2a-4] 이름표의 한국어 반쪽("Agon/적")은 싣지 않는다 — 효과문은 config에서 영어.
    _nm = str(d.get("name", "") or "").split("/")[0].strip()
    _eff = str(d["effect"]).rstrip(". ")
    return (f"\n\nOne condition binds this response and no other: {_eff}"
            + (f" ({_nm})" if _nm else "") + ". Apply it once, then let it go.")


# [2026-10-09 SD개편] translate_next_beat("This turn lands: …") 은퇴 — Slot 33 착지 줄과 함께.


def translate_arc_foreground(arc: Optional[Dict[str, Any]] = None) -> str:
    """전경 arc → 문장. (2026-07-22 단일 관문화: slot_manager `_render_arc_foreground`에서 이관.
    declared_goal/current_phase는 typological, next_waypoint는 라벨+변환 지시, foreshadowing은 요약 노출.)"""
    a = arc if isinstance(arc, dict) else {}
    parts: List[str] = []

    decl = a.get("declared_goal", "")
    phases = a.get("phases", []) or []
    current_phase = phases[-1] if phases else ""
    next_wp = a.get("next_waypoint", "")
    pacing = a.get("pacing", 0.3)
    mode = "crucial" if (isinstance(pacing, (int, float)) and pacing >= 0.6) else "mundane"

    if decl or current_phase:
        tone_hint = []
        if decl:
            tone_hint.append(f"this thread's intent: {decl}")
        if current_phase:
            tone_hint.append(f"current grain: {current_phase}")
        parts.append(" / ".join(tone_hint))

    if next_wp:
        parts.append(
            f"an approaching shadow: {next_wp}\n"
            "(stays unnamed; hinted only as grain in the environment, NPC behavior, events.)"
        )

    if mode == "crucial":
        parts.append("pacing: a careful build-up. Iceberg: a truth only the author knows presses up against the surface.")
    else:
        parts.append("pacing: an ordinary grain. The vivid detail of daily life comes first; intrigue and twists arrive only when earned.")

    sens = a.get("sensory_foreshadowing") or []
    if sens:
        cap = getattr(config, "ARC_FORESHADOWING_DISPLAY_CAP", 5)
        summaries = [s.get("summary", "") for s in sens[-cap:] if isinstance(s, dict)]
        summaries = [s for s in summaries if s]
        if summaries:
            parts.append("this breath's threads:\n  - " + "\n  - ".join(summaries))

    # [2026-10-25 C75 G3] 결전 — 익은 우물 중심(안)에 PC 가 섰다. 결만, 무엇이 오는지는 위 줄들이 이미 든다.
    #   싸움 말을 뺐다(연애 · 코미디 · 일상에도 같은 줄 — 레티어스 10-25 "장르를 최대한 안 타게"). 실테스트로 고친다.
    if a.get("climax"):
        parts.append(CLIMAX_LINE)

    return "\n".join(parts)


CLIMAX_LINE = ("this current has ripened and comes to a head here, in this scene — what it gathered is all present now; "
               "let it play out at full weight.")


def translate_arc_background(arc: Optional[Dict[str, Any]] = None) -> str:
    """배경 arc → 문장 (전언 톤). slot_manager `_render_arc_background`에서 이관."""
    a = arc if isinstance(arc, dict) else {}
    parts: List[str] = []

    decl = a.get("declared_goal", "")
    if decl:
        parts.append(f"a current far off: {decl}")

    off = a.get("offscreen_actions") or []
    if off:
        cap = getattr(config, "ARC_OFFSCREEN_DISPLAY_CAP", 5)
        summaries = [s.get("summary", "") for s in off[-cap:] if isinstance(s, dict)]
        summaries = [s for s in summaries if s]
        if summaries:
            parts.append("far away: " + " / ".join(summaries)
                         + "\n(hearsay / rumor tone; carried as word-of-mouth, not directly depicted.)")

    return ("[background breath] " + "\n".join(parts)) if parts else ""


def wrap_open_threads(thread_list: str = "") -> str:
    """열린 스레드 목록 → ambient 유지 계약 블록. (단일 관문화: slot_manager 인라인 래퍼 이관.
    뮈토스 이식 B의 스레드 위계 1줄 포함 — primary 1 + ambient 나머지.)"""
    if not thread_list or not thread_list.strip():
        return ""
    # [2026-09-29 반죽] 스레드 위계·전진 계약 → RB_TABLE("first listed is primary")·RB_WORLD. 값만.
    return "\n\n" + thread_list


# =========================================================
# 세션 NPC 시드 카드 (Slot 7 꼬리) — [2026-09-22] 배선 스펙 §2 E
# =========================================================
# 머리 한 줄 = 스펙 §5 의 영문. 카드는 **자료**다 — 명령문도 수량·형식 지시도 없다
# (약한 모델은 어차피 무시하고, 강한 모델은 없어도 한다).
_NEWCOMER_SEED_HEAD = "New faces this turn:"   # [2026-09-29 반죽] 읽기 절 → RB_TABLE(NPC profiles)


def translate_newcomer_seeds(seeds: Optional[dict], registered=None) -> str:
    """이번 턴 굴린 미등록 인물 → 프로필 블록과 같은 급의 카드 묶음 (배선 스펙 §2 E).

        New faces this turn — ...
        ### <이름>
        Core Traits: <기전 1> / <기전 2> / <seam>
        Aside: <aside>

    · 본문 조립은 `voice_seed.seed_card_text` 하나가 한다 — 라벨·앵커·칸 번호가 새지 않는
      **단일 관문**이고(스펙 §2.1), 스모크 ⑤가 그 함수 출력을 표 전 칸으로 훑는다.
      여기서 문장을 다시 짜면 그 관문 밖에 텍스트가 하나 더 생긴다. 하지 않는다.
    · `registered(name)` 이 참이면 그 이름은 건너뛴다 — 렌더 전에 이미 등록됐다는 뜻이고
      (orchestration psyche relation 자동생성), 그 인물은 `get_npc_renderer_profiles` 가
      같은 내용을 lore 절로 이미 렌더한다(이중 투입 금지, W3a 선례).
    · 굴림이 없으면 빈 문자열 — 빈 껍데기 머리줄만 내보내지 않는다.
    """
    if not isinstance(seeds, dict) or not seeds:
        return ""
    try:
        import voice_seed as _vs
    except Exception:
        logger.debug("[Iceberg] voice_seed 미탑재 — 시드 카드 생략")
        return ""

    blocks: List[str] = []
    for name, entry in seeds.items():
        if not isinstance(name, str) or not name.strip():
            continue
        if callable(registered):
            try:
                if registered(name):
                    continue
            except Exception:
                pass                      # 대조 실패는 "모른다" — 카드는 내보낸다(빈손보다 낫다)
        card = _vs.seed_card_text(entry, name=name.strip())
        if card:
            blocks.append(card)
    if not blocks:
        return ""
    return _NEWCOMER_SEED_HEAD + "\n\n" + "\n\n".join(blocks)
