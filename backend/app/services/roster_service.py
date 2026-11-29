"""저장된 경기의 선수 조각을 팀당 정원(필드 10 + GK 1)에 맞춰 자동으로 합친다 (되돌릴 수 있음).

분석 결과에는 경기장 좌표 궤적이 남지 않아, 영상 검수용 오버레이(장면별 화면 박스)·썸네일·선수 기록에서
조각 정보를 다시 만든다:
- 시간: 오버레이에 처음·마지막으로 나온 장면
- 위치: 첫·마지막 박스의 발 위치(화면 픽셀). 카메라가 돌면 화면 좌표가 의미 없어 3초 넘는 공백에는 쓰지 않는다
- 옆 위치(왼쪽·오른쪽 자리): 기록의 평균 위치
- 외형: 썸네일의 머리·반바지·양말 색
합치기는 merged_into로 저장하고 auto_merged로 표시해 '자동 정리 되돌리기'로 한 번에 풀 수 있다.
"""

from __future__ import annotations

import base64
import gzip
import json
from typing import Dict, List, Optional

import numpy as np
from sqlalchemy.orm import Session

from app.models import Match, MatchPlayer
from app.services.result_service import _heads, _loads
from app.vision import color as C
from app.vision.tracker import RosterPiece, assign_roster_slots

BODY_H_M = 1.75            # 박스 높이 ≈ 키
SCREEN_POS_MAX_GAP_S = 3.0


def _overlay(match: Match) -> Optional[Dict]:
    if not match.overlay_gz:
        return None
    return json.loads(gzip.decompress(base64.b64decode(match.overlay_gz)))


def _thumb_appearance(b64: Optional[str]) -> Optional[np.ndarray]:
    if not b64:
        return None
    import cv2
    img = cv2.imdecode(np.frombuffer(base64.b64decode(b64), np.uint8), cv2.IMREAD_COLOR)
    if img is None:
        return None
    h, w = img.shape[:2]
    pad = h / 12.0       # 썸네일은 박스 위아래·양옆에 키의 10%씩 여백 (pipeline._encode_thumb)
    return C.body_appearance(cv2.cvtColor(img, cv2.COLOR_BGR2RGB), (pad, pad, w - pad, h - pad))


def _kit_refs(match: Match) -> Dict[str, np.ndarray]:
    meta = _loads(match.result_meta_json, {}) or {}
    snapped = meta.get("snapped_colors") or {}
    refs = {}
    for key, hexv in (("home", snapped.get("home") or match.home_team_color),
                      ("away", snapped.get("away") or match.away_team_color),
                      ("referee", snapped.get("referee") or match.referee_color)):
        if hexv:
            refs[key] = C.rgb_to_lab(np.array([C.hex_to_rgb(hexv)], dtype=float))[0]
    return refs


def _thumb_torso_lab(b64: Optional[str]) -> Optional[np.ndarray]:
    """썸네일 몸통(키의 25~55%, 가운데 40%) 색 중앙값 LAB. 잔디로 보이는 픽셀은 뺀다(흐린 썸네일은 잔디가 섞인다)."""
    if not b64:
        return None
    import cv2
    img = cv2.imdecode(np.frombuffer(base64.b64decode(b64), np.uint8), cv2.IMREAD_COLOR)
    if img is None:
        return None
    h, w = img.shape[:2]
    pad = h / 12.0
    bh = h - 2 * pad
    y0, y1 = int(pad + 0.25 * bh), int(pad + 0.55 * bh)
    x0, x1 = int(w * 0.3), int(w * 0.7)
    px = cv2.cvtColor(img[y0:y1, x0:x1], cv2.COLOR_BGR2RGB).reshape(-1, 3)
    px = px[~C.grass_mask_rgb(px)] if len(px) else px
    if len(px) < 5:
        return None
    return np.median(C.rgb_to_lab(px.astype(float)), axis=0)


def build_pieces(rows: List[MatchPlayer], overlay: Dict, refs: Optional[Dict[str, np.ndarray]] = None
                 ) -> List[RosterPiece]:
    heads = _heads(rows)
    step, tracks = float(overlay["step"]), overlay["tracks"]
    groups: Dict[str, List[MatchPlayer]] = {}
    for r in rows:
        groups.setdefault(heads[r.track_id], []).append(r)
    by_id = {r.track_id: r for r in rows}
    pieces = []
    for head, mem in groups.items():
        lead = by_id[head]
        if lead.excluded or lead.display_name:
            continue   # 제외했거나 사람이 이름을 붙인 선수는 건드리지 않는다
        boxes = sorted((b for r in mem for b in tracks.get(r.track_id, [])), key=lambda b: b[0])
        if len(boxes) < 2:
            continue
        hts = [b[4] - b[2] for b in boxes]
        scale = BODY_H_M / max(float(np.median(hts)), 1.0)
        secs = [(_loads(r.stats_json, {}).get("seconds_tracked") or 0, r) for r in mem]
        w = sum(s for s, _ in secs) or 1.0
        lateral = sum(s * (_loads(r.stats_json, {}).get("avg_y") or 0) for s, r in secs) / w
        best = max(secs, key=lambda x: x[0])[1]
        if refs and C.kit_mismatch(_thumb_torso_lab(best.thumbnail), lead.team, refs):
            continue   # 심판·상대 선수가 이 팀으로 잘못 잡힌 조각은 칸에 넣지 않는다
        first, last = boxes[0], boxes[-1]
        pieces.append(RosterPiece(
            head, lead.team, (lead.label or "").endswith("_gk"), first[0] * step, last[0] * step,
            ((first[1] + first[3]) / 2, first[4]), ((last[1] + last[3]) / 2, last[4]),
            _thumb_appearance(best.thumbnail), float(lateral), scale, SCREEN_POS_MAX_GAP_S))
    return pieces


def auto_roster(db: Session, match: Match) -> Dict:
    overlay = _overlay(match)
    if overlay is None:
        raise ValueError("영상 검수 데이터가 없어 자동 정리를 할 수 없습니다")
    rows = db.query(MatchPlayer).filter(MatchPlayer.match_id == match.id).all()
    slots, extra = assign_roster_slots(build_pieces(rows, overlay, _kit_refs(match)), C.appearance_distance)
    by_id = {r.track_id: r for r in rows}
    merged = 0
    for head, lead in slots.items():
        if head != lead:
            r = by_id[head]
            r.merged_into, r.auto_merged = lead, True
            merged += 1
    db.flush()
    # 이름 붙은 골키퍼에게 남은 골키퍼 조각을 붙인다 (칸 배정은 이름 붙은 선수를 건드리지 않아 따로 한다)
    for r in rows:
        if r.display_name and not r.merged_into and not r.excluded:
            merged += attach_gk_guesses(db, match, r, overlay)
            db.flush()
    db.commit()
    teams: Dict[str, int] = {}
    for lead in set(slots.values()):
        teams[by_id[lead].team] = teams.get(by_id[lead].team, 0) + 1
    return {"merged": merged, "players": teams, "over_capacity": len(extra)}


GK_SAME_GOAL_X = 0.15      # 같은 골문 쪽: 경기장 길이 방향 평균 위치(0~1) 차이
GK_OVERLAP_FRAMES = 15     # 이만큼(약 1초) 넘게 같은 장면에 함께 보이면 다른 사람


def attach_gk_guesses(db: Session, match: Match, head: MatchPlayer, overlay: Optional[Dict] = None) -> int:
    """골키퍼는 팀에 한 명이다. 이름이 붙은 골키퍼가 있으면, 같은 팀·같은 골문 쪽에서 잡힌 이름 없는 골키퍼 조각 중
    그 선수와 같은 장면에 함께 보인 적이 없는 것을 그 선수의 추정 조각(물음표)으로 붙인다.
    카메라가 돌 때마다 골키퍼가 새 조각으로 끊겨 이름 없는 '?' 상자가 계속 남던 문제(3경기 2쿼터: 8조각 약 3분).
    반환: 붙인 조각 수."""
    if not head.display_name or head.excluded or head.merged_into:
        return 0
    rows = db.query(MatchPlayer).filter(MatchPlayer.match_id == match.id).all()
    heads = _heads(rows)
    groups: Dict[str, List[MatchPlayer]] = {}
    for r in rows:
        groups.setdefault(heads[r.track_id], []).append(r)
    mine = groups.get(head.track_id, [head])
    if not any((r.label or "").endswith("_gk") for r in _confirmed(sorted(mine, key=lambda r: r is not head))):
        return 0
    overlay = overlay if overlay is not None else _overlay(match)
    if overlay is None:
        return 0
    tracks = overlay.get("tracks") or {}

    def frames(rs: List[MatchPlayer]) -> set:
        return {b[0] for r in rs for b in tracks.get(r.track_id, [])}

    def avg_x(r: MatchPlayer) -> Optional[float]:
        v = (_loads(r.stats_json, {}) or {}).get("avg_x")
        return float(v) if v is not None else None

    gx = avg_x(head)
    taken = frames(mine)
    cands = [r for r in rows if r.track_id != head.track_id and not r.merged_into and not r.excluded
             and not r.display_name and r.team == head.team and (r.label or "").endswith("_gk")]
    cands.sort(key=lambda r: -float((_loads(r.stats_json, {}) or {}).get("seconds_tracked") or 0))
    n = 0
    for c in cands:
        cx = avg_x(c)
        if gx is not None and cx is not None and abs(cx - gx) > GK_SAME_GOAL_X:
            continue   # 반대편 골문 쪽 — 상대 골키퍼가 우리 팀으로 잘못 잡혔을 수 있다
        mem = groups.get(c.track_id, [c])
        fr = frames(mem)
        if not fr or len(fr & taken) > GK_OVERLAP_FRAMES:
            continue
        for r in mem:
            r.merged_into, r.auto_merged = head.track_id, True
        taken |= fr
        n += len(mem)
    return n


def undo_auto_roster(db: Session, match: Match) -> int:
    rows = db.query(MatchPlayer).filter(MatchPlayer.match_id == match.id, MatchPlayer.auto_merged.is_(True)).all()
    for r in rows:
        r.merged_into, r.auto_merged = None, False
    db.commit()
    return len(rows)


# ── 이름으로 합칠 때 같은 시간에 두 곳에 있는지 확인 ─────────────────────────────

# 같은 장면에 이만큼 넘게 함께 보이면 다른 사람. 추적이 끝날 무렵 몇 초 다른 사람에게 옮겨 붙는 일이 흔해(3경기 2쿼터 정건 2.3초)
# 1초로는 같은 사람의 이어진 조각까지 막았다
OVERLAP_TOL_S = 3.0


def _span(r: MatchPlayer):
    st = _loads(r.stats_json, {}) or {}
    a, b = st.get("first_seen_s"), st.get("last_seen_s")
    return (float(a), float(b)) if a is not None and b is not None else None


def _overlap_s(a, b) -> float:
    if a is None or b is None:
        return 0.0
    return min(a[1], b[1]) - max(a[0], b[0])


def _confirmed(rows: List[MatchPlayer]) -> List[MatchPlayer]:
    """대표 조각과 사람이 합친 조각. 자동 정리(auto_merged)가 짐작으로 붙인 조각은 뺀다."""
    return [r for i, r in enumerate(rows) if i == 0 or not r.auto_merged]


def _clock(t: float) -> str:
    return f"{int(t // 60)}:{int(t % 60):02d}"


def name_conflict(groups: Dict[str, List[MatchPlayer]], tol_s: float = OVERLAP_TOL_S,
                  overlay: Optional[Dict] = None) -> Optional[str]:
    """같은 이름으로 합치려는 선수들(대표 → [대표, 합쳐진 조각...]) 중 확인된 조각끼리 같은 시간에 보이면 그 시각(m:ss~m:ss).
    같은 사람은 같은 시간에 두 곳에 있을 수 없다 — 다른 사람에게 같은 이름을 넣은 것이다.
    영상 위치 데이터(overlay)가 있으면 실제로 같은 장면에 함께 잡힌 장면만 센다(처음~마지막 시각만 보면 화면 밖 공백도 겹친다)."""
    tracks = (overlay or {}).get("tracks") or {}
    step = float((overlay or {}).get("step") or 0)
    start = float((overlay or {}).get("start_s") or 0)
    heads = list(groups)
    for i, a in enumerate(heads):
        for b in heads[i + 1:]:
            for ra in _confirmed(groups[a]):
                for rb in _confirmed(groups[b]):
                    if step and ra.track_id in tracks and rb.track_id in tracks:
                        co = sorted({x[0] for x in tracks[ra.track_id]} & {x[0] for x in tracks[rb.track_id]})
                        if len(co) * step > tol_s:
                            return f"{_clock(start + co[0] * step)}~{_clock(start + co[-1] * step)}"
                        continue
                    sa, sb = _span(ra), _span(rb)
                    if _overlap_s(sa, sb) > tol_s:
                        return f"{_clock(max(sa[0], sb[0]))}~{_clock(min(sa[1], sb[1]))}"
    return None


def drop_conflicting_guesses(groups: Dict[str, List[MatchPlayer]], tol_s: float = OVERLAP_TOL_S) -> List[MatchPlayer]:
    """짐작으로 붙은 조각 중, 같은 이름의 다른 선수의 확인된 조각과 시간이 겹치는 것 — 그 시간에 그 선수는 다른 곳에 있었다."""
    out = []
    for h, rows in groups.items():
        others = [r for g, rs in groups.items() if g != h for r in _confirmed(rs)]
        for r in rows[1:]:
            if r.auto_merged and any(_overlap_s(_span(r), _span(o)) > tol_s for o in others):
                out.append(r)
    return out


def release_conflicting_pieces(db: Session, match_id: int, p: MatchPlayer, groups: Dict[str, List[MatchPlayer]],
                               overlay: Optional[Dict], tol_s: float = OVERLAP_TOL_S) -> int:
    """p에 이름을 넣는데 같은 이름의 다른 선수 조각이 같은 장면 다른 자리에 함께 보였다. 사용자가 p가 맞다고 정했으니
    그 겹친 조각(사람이 확인했던 조각)에서 이름을 빼고 따로 떼어 낸다(이름 없는 조각이 되어 다시 이름을 넣을 수 있다).
    떼어 낸 조각이 그 선수의 대표였으면 남은 조각 중 하나가 이름을 이어받는다. 반환: 떼어 낸 조각 수."""
    tracks = (overlay or {}).get("tracks") or {}
    step = float((overlay or {}).get("step") or 0) or 1.0
    mine = set()
    for r in _confirmed(groups.get(p.track_id, [p])):
        mine |= {x[0] for x in tracks.get(r.track_id, [])}
    mine_span = _span(p)
    rows = db.query(MatchPlayer).filter(MatchPlayer.match_id == match_id).all()
    n = 0
    for h, mem in groups.items():
        if h == p.track_id:
            continue
        for r in _confirmed(mem):
            if r.track_id in tracks and mine:
                hit = len(mine & {x[0] for x in tracks[r.track_id]}) * step > tol_s
            else:
                hit = _overlap_s(mine_span, _span(r)) > tol_s
            if not hit:
                continue
            _detach_piece(db, match_id, r, rows)
            r.display_name, r.jersey_number = None, None
            n += 1
    return n


# ── 같은 장면의 두 사람 이름 맞바꾸기 ─────────────────────────────────────────

def _detach_piece(db: Session, match_id: int, r: MatchPlayer, rows: List[MatchPlayer]) -> Optional[MatchPlayer]:
    """조각 r을 그 선수 묶음에서 떼어 낸다. 남은 묶음의 대표(없으면 None)를 돌려준다.
    r이 대표였으면 가장 오래 보인 조각(사람이 확인한 조각 우선)이 이름·번호를 이어받아 새 대표가 된다."""
    if r.merged_into:
        head = next((x for x in rows if x.track_id == r.merged_into), None)
        r.merged_into, r.auto_merged = None, False
        return head
    kids = [x for x in rows if x.merged_into == r.track_id]
    if not kids:
        return None
    secs = lambda x: float((_loads(x.stats_json, {}) or {}).get("seconds_tracked") or 0)  # noqa: E731
    lead = max(kids, key=lambda x: (not x.auto_merged, secs(x)))
    lead.merged_into, lead.auto_merged = None, False
    lead.display_name, lead.jersey_number = r.display_name, r.jersey_number
    if (r.label or "").endswith("_gk") and not (lead.label or "").endswith("_gk"):
        lead.label = r.label
    for x in kids:
        if x is not lead:
            x.merged_into = lead.track_id
    return lead


def _join(piece: MatchPlayer, head: Optional[MatchPlayer], name: Optional[str], jersey: Optional[int]) -> None:
    if head is not None:
        piece.merged_into, piece.auto_merged = head.track_id, False
    else:
        piece.merged_into, piece.auto_merged = None, False
    piece.display_name, piece.jersey_number = name, jersey


def swap_pieces(db: Session, match: Match, a_id: str, b_id: str) -> None:
    """같은 장면에 함께 보인 두 조각 a, b가 서로 바뀌어 이름이 붙었을 때 맞바꾼다:
    a는 b가 속했던 선수로, b는 a가 속했던 선수로 들어간다(사람이 확인한 연결). 그 뒤 옮겨 간 조각과
    같은 장면에 함께 보인 추정(물음표) 조각은 그 선수일 수 없으니 떼어 낸다."""
    rows = db.query(MatchPlayer).filter(MatchPlayer.match_id == match.id).all()
    by_id = {r.track_id: r for r in rows}
    a, b = by_id.get(a_id), by_id.get(b_id)
    if a is None or b is None or a is b:
        raise ValueError("바꿀 두 선수를 찾을 수 없습니다")
    if a.team != b.team or a.excluded or b.excluded:
        raise ValueError("같은 팀의 두 선수만 이름을 바꿀 수 있습니다")
    heads = _heads(rows)
    ha, hb = by_id[heads[a_id]], by_id[heads[b_id]]
    if ha is hb:
        raise ValueError("두 조각이 이미 같은 선수로 묶여 있습니다")
    name_a, num_a, name_b, num_b = ha.display_name, ha.jersey_number, hb.display_name, hb.jersey_number
    rest_a = _detach_piece(db, match.id, a, rows)     # a가 빠진 뒤 A 선수의 대표
    rest_b = _detach_piece(db, match.id, b, rows)
    db.flush()
    _join(a, rest_b, name_b, num_b)
    _join(b, rest_a, name_a, num_a)
    db.flush()
    overlay = _overlay(match)
    tracks = (overlay or {}).get("tracks") or {}
    if not tracks:
        return
    rows = db.query(MatchPlayer).filter(MatchPlayer.match_id == match.id).all()
    for piece in (a, b):
        if not piece.merged_into:
            continue
        mine = {x[0] for x in tracks.get(piece.track_id, [])}
        for g in rows:
            if g.merged_into == piece.merged_into and g.auto_merged and g is not piece:
                if len(mine & {x[0] for x in tracks.get(g.track_id, [])}) > GK_OVERLAP_FRAMES:
                    g.merged_into, g.auto_merged = None, False


# ── 팀 색이 반대 팀에 가까운 조각 (팀을 잘못 본 조각) ─────────────────────────

TEAM_COLOR_MARGIN = 10.0


def team_color_suspects(db: Session, match: Match, min_s: float = 3.0) -> List[Dict]:
    """관측된 옷 색이 자기 팀보다 반대 팀 색에 확실히(TEAM_COLOR_MARGIN) 가까운 조각. 골키퍼·심판·제외 조각은 뺀다.
    예: 3경기 2쿼터 정건(하늘색)이 바모스(검정)로 잡혀 월넛 화면에 상자가 안 보였다 — 월넛 3, 바모스 33."""
    refs = _kit_refs(match)
    if "home" not in refs or "away" not in refs:
        return []
    rows = db.query(MatchPlayer).filter(MatchPlayer.match_id == match.id).all()
    heads = _heads(rows)
    by_id = {r.track_id: r for r in rows}
    out = []
    for r in rows:
        h = by_id[heads[r.track_id]]
        if r.excluded or h.excluded or not r.color_hex or (r.label or "").endswith("_gk") or (h.label or "").endswith("_gk"):
            continue
        secs = float((_loads(r.stats_json, {}) or {}).get("seconds_tracked") or 0)
        if secs < min_s:
            continue
        try:
            lab = C.rgb_to_lab(np.array([C.hex_to_rgb(r.color_hex)], dtype=float))[0]
        except (ValueError, TypeError):
            continue
        team = h.team
        other = "away" if team == "home" else "home"
        own_d, other_d = float(C.delta_e(lab, refs[team])[0]), float(C.delta_e(lab, refs[other])[0])
        if other_d + TEAM_COLOR_MARGIN < own_d:
            out.append({"track_id": r.track_id, "team": team, "looks_like": other, "secs": round(secs, 1),
                        "own_d": round(own_d, 1), "other_d": round(other_d, 1)})
    return sorted(out, key=lambda x: -x["secs"])


# ── 장면 단위 확인: 물음표(추정) 조각 여러 개를 한 번에 확정 ────────────────────

def _frames_of(tracks: Dict, tid: str) -> set:
    return {x[0] for x in tracks.get(tid, [])}


def confirm_guesses(db: Session, match: Match, track_ids: List[str], tol_s: float = OVERLAP_TOL_S) -> Dict:
    """경기 화면의 한 장면에서 사람이 보고 '전부 맞음'을 눌렀다 → 그 장면의 추정(물음표) 조각을 확인된 조각으로 바꾼다.
    그 선수의 이미 확인된 조각과 같은 장면에 함께 보이는 조각은 건너뛴다(둘 중 하나는 다른 사람).
    확정한 조각과 같은 장면에 함께 보이는, 같은 선수의 다른 추정 조각은 그 선수일 수 없으니 떼어 낸다."""
    rows = db.query(MatchPlayer).filter(MatchPlayer.match_id == match.id).all()
    by_id = {r.track_id: r for r in rows}
    heads = _heads(rows)
    overlay = _overlay(match) or {}
    tracks, step = overlay.get("tracks") or {}, float(overlay.get("step") or 0) or 1.0
    done, skipped, dropped = [], [], 0
    for tid in track_ids:
        r = by_id.get(tid)
        if r is None or not r.merged_into or not r.auto_merged or r.excluded:
            continue
        head = by_id[heads[tid]]
        if not head.display_name or head.excluded:
            continue
        mine = _frames_of(tracks, tid)
        group = [x for x in rows if heads[x.track_id] == head.track_id and x is not r]
        if any(len(mine & _frames_of(tracks, x.track_id)) * step > tol_s
               for x in group if x is head or not x.auto_merged):
            skipped.append(tid)
            continue
        r.merged_into, r.auto_merged = head.track_id, False
        done.append(tid)
        for x in group:
            if x.auto_merged and x is not head and len(mine & _frames_of(tracks, x.track_id)) * step > tol_s:
                x.merged_into, x.auto_merged, x.display_name, x.jersey_number = None, False, None, None
                dropped += 1
    return {"confirmed": done, "skipped": skipped, "dropped": dropped}


def same_person_clash(db: Session, match: Match, p: MatchPlayer, tol_s: float = OVERLAP_TOL_S,
                      overlay: Optional[Dict] = None) -> List[MatchPlayer]:
    """p와 같은 선수로 묶인 '확인된' 조각 중 p와 같은 장면에 함께 보이는 것 (묶음 안쪽·여러 단계로 묶인 조각까지 본다).
    이름을 합칠 때의 검사는 대표끼리만 보아, 묶음 안에서 같은 이름이 한 장면에 둘 생기는 일이 있었다."""
    try:
        overlay = overlay if overlay is not None else (_overlay(match) or {})
    except (ValueError, TypeError, OSError):      # 위치 데이터가 깨진 경기: 장면 겹침을 볼 수 없으니 점검을 건너뛴다
        return []
    rows = db.query(MatchPlayer).filter(MatchPlayer.match_id == match.id).all()
    heads = _heads(rows)
    tracks, step = overlay.get("tracks") or {}, float(overlay.get("step") or 0) or 1.0
    mine = _frames_of(tracks, p.track_id)
    if not mine or p.track_id not in heads:
        return []
    h = heads[p.track_id]
    return [x for x in rows if x is not p and x.track_id != p.track_id and heads[x.track_id] == h and not x.excluded
            and (x.track_id == h or not x.auto_merged)
            and len(mine & _frames_of(tracks, x.track_id)) * step > tol_s]
