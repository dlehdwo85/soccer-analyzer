"""사람이 넣은 이름으로 나머지 조각의 이름을 추정한다 ('이름 배우기').

카메라가 돌 때마다 선수 추적이 끊겨 한 쿼터에 조각이 수십 개 생긴다. 사람이 이름을 넣은(확인한) 조각이 쌓이면
아직 이름 없는 조각 하나하나에 대해 다음을 본다:
- 시간: 그 조각이 보인 장면에 이미 다른 자리에서 보이는 선수는 그 사람일 수 없다(같은 장면에 함께 잡힘 = 다른 사람).
  남은 후보 중, 그 시간에 화면에서 사라져 있던 선수가 이 조각이다. 사라져 있던 틈이 조각 길이에 꼭 맞을수록 유력하다.
- 자리: 조각의 경기장 평균 위치가 그 선수가 그 무렵(앞뒤로 확인된 조각) 있던 자리와 가까울수록 유력하다.
  교체(예: 성현 → 진원랑)로 들어온 선수도 그 자리를 이어받으므로 자리와 시간으로 함께 잡힌다.
- 외형: 썸네일의 머리·반바지·양말 색이 그 선수의 확인된 조각과 비슷할수록 유력하다(같은 유니폼이라 약한 단서).
- 배치: 경기 설정에 포지션 배치(예: 4-1-3-2, 줄마다 왼쪽→오른쪽 이름)가 있으면, 조각의 경기장 평균 위치가 그 선수의
  배치 자리와 가까울수록 유력하다. 확인된 조각이 하나도 없는 이름도 배치만으로 후보가 된다(이름을 넣기 전 첫 장면부터).
점수가 가장 좋은 이름과 두 번째 이름의 차이(여유)가 충분할 때만 추정(물음표)으로 붙인다. 사람이 '맞음'을 눌러 확인한다.
확인된 조각을 하나씩 가리고 맞혀 보는 방식(leave-one-out)으로 정확도를 함께 잰다.
"""

from __future__ import annotations

import json
from dataclasses import dataclass, field
from typing import Dict, List, Optional, Tuple

import numpy as np
from sqlalchemy.orm import Session

from app.models import Match, MatchPlayer
from app.services.result_service import _heads, _loads
from app.services.roster_service import _overlay, _thumb_appearance
from app.vision import color as C

MIN_PIECE_S = 3.0          # 이보다 짧게 보인 조각은 추정하지 않는다
CO_VISIBLE_TOL_S = 3.0     # 이만큼 넘게 같은 장면에 함께 보이면 다른 사람 (추적 끝의 짧은 옮겨 붙음은 봐준다)
NEAR_S = 90.0              # 자리 비교에 쓰는 '그 무렵' 범위
W_GAP, W_POS, W_APP, W_EDGE = 0.005, 5.0, 0.15, 1.0
# 포지션 배치 자리와의 거리(경기장 길이 기준 비율). 3경기 2쿼터(4-1-3-2)에서 배치만으로 1순위 67%·3순위 안 95%였다
W_FORM = 6.0
# 팀은 경기장 전체가 아니라 좁게 뭉쳐 움직인다: 수비 줄 ~ 공격 줄의 길이 방향 범위, 좌우 폭(경기장 폭 대비)
FORM_X, FORM_Y_SCALE = (0.36, 0.64), 0.5
FORM_MIN_FIT = 6           # 확인된 선수가 이만큼 넘으면 이 팀의 실제 간격에 맞춰 틀을 다시 맞춘다
# 팀은 한 덩어리로 경기장을 오르내린다 → 배치 자리는 '그때 함께 보인 동료들의 가운데'를 기준으로 잰다.
# 3경기 2쿼터(확인된 183조각)에서 이름을 하나도 모를 때: 경기장 고정 자리 1순위 37%·3순위 안 69% → 동료 가운데 기준 60%·89%,
# 한 장면에 함께 보이는 조각을 이름과 1:1로 맞추면(동시 배정) 1순위 70%. 실제 간격: 수비~공격 줄 0.26, 좌우 끝 0.45(경기장 비율)
FORM_REL = (0.24, 0.5)     # 줄 사이 전체 길이(경기장 길이 대비), 좌우 전체 폭(경기장 폭 대비)
FORM_REL_MIN_MATES = 4.0   # 평균 이만큼(자기 포함)은 함께 보여야 가운데를 믿는다
# 1등과 2등 점수 차이가 이만큼 넘을 때만 추정으로 붙인다: 3경기 2쿼터 가리고 맞히기에서 절반을 92%로 맞혔다
DEFAULT_MARGIN = 0.8


@dataclass
class Piece:
    tid: str
    frames: set
    t0: float
    t1: float
    secs: float
    pos: Optional[Tuple[float, float]]
    app: Optional[np.ndarray]
    gk: bool = False
    # 함께 보인 같은 팀 필드 선수들의 가운데에서 본 자리(경기장 비율). 함께 보인 사람이 적으면 None
    rel: Optional[Tuple[float, float]] = None


@dataclass
class Player:
    name: str
    head: str
    pieces: List[Piece] = field(default_factory=list)
    frames: set = field(default_factory=set)
    # 교체: 들어온 선수는 나간 선수가 마지막으로 보인 뒤에만, 나간 선수는 들어온 선수가 처음 보이기 전에만 뛰었다
    not_before: Optional[float] = None
    not_after: Optional[float] = None
    # 포지션 배치의 자리(경기장 좌표 0~1, 전반 기준). 후반(flip_after 뒤)에는 좌우·앞뒤가 뒤집힌다
    slot: Optional[Tuple[float, float]] = None
    # 같은 자리를 팀 가운데 기준으로 (전반 기준, 후반에는 부호가 뒤집힌다)
    slot_rel: Optional[Tuple[float, float]] = None
    flip_after: Optional[float] = None
    gk_slot: bool = False


def _piece(r: MatchPlayer, tracks: Dict, step: float, start: float, app_cache: Dict) -> Optional[Piece]:
    rows = tracks.get(r.track_id) or []
    if not rows:
        return None
    st = _loads(r.stats_json, {}) or {}
    ax, ay = st.get("avg_x"), st.get("avg_y")
    if (ax is None or ay is None) and st.get("pos_weight"):
        # 조각별 기록에는 평균 대신 합계(pos_sum)와 가중치가 저장돼 있다 (평균은 결과를 볼 때 계산)
        w = float(st["pos_weight"])
        ax, ay = float(st.get("pos_sum_x") or 0) / w, float(st.get("pos_sum_y") or 0) / w
    if r.track_id not in app_cache:
        app_cache[r.track_id] = _thumb_appearance(r.thumbnail)
    return Piece(r.track_id, {x[0] for x in rows}, start + rows[0][0] * step, start + rows[-1][0] * step,
                 len(rows) * step, (float(ax), float(ay)) if ax is not None and ay is not None else None,
                 app_cache[r.track_id], (r.label or "").endswith("_gk"))


def _model(db: Session, match: Match, team: str):
    overlay = _overlay(match)
    if overlay is None:
        raise ValueError("영상 위치 데이터가 없어 이름을 배울 수 없습니다")
    tracks, step, start = overlay.get("tracks") or {}, float(overlay["step"]), float(overlay.get("start_s") or 0)
    rows = db.query(MatchPlayer).filter(MatchPlayer.match_id == match.id).all()
    by_id = {r.track_id: r for r in rows}
    heads = _heads(rows)
    cache: Dict = {}
    players: Dict[str, Player] = {}
    unknown: List[Tuple[MatchPlayer, Piece]] = []
    mine: List[Tuple[MatchPlayer, MatchPlayer, Piece]] = []
    for r in rows:
        h = by_id[heads[r.track_id]]
        if h.excluded or h.team != team or r.excluded:
            continue
        pc = _piece(r, tracks, step, start, cache)
        if pc is not None:
            mine.append((r, h, pc))
    _relative_positions([pc for _, _, pc in mine])
    for r, h, pc in mine:
        confirmed = bool(h.display_name) and (r is h or not r.auto_merged)
        if confirmed:
            pl = players.setdefault(h.display_name, Player(h.display_name, h.track_id))
            pl.pieces.append(pc)
            pl.frames |= pc.frames
        elif pc.secs >= MIN_PIECE_S:
            unknown.append((r, pc))
    try:
        lj = json.loads(match.lineup_json or "{}")
    except ValueError:
        lj = {}
    subs = [p for p in ((lj.get("subs") or {}).get(team) or []) if isinstance(p, list) and len(p) >= 2]
    _apply_formation(players, (lj.get("formation") or {}).get(team), subs, match, team, start)
    conflicts = _apply_subs(players, subs)
    return players, unknown, step, subs, conflicts


def _relative_positions(pieces: List[Piece]) -> None:
    """조각마다 '함께 보인 같은 팀 필드 선수들의 가운데'에서 본 자리를 붙인다(Piece.rel).
    프레임별 자리는 서버에 없어, 함께 보인 조각들의 평균 자리를 겹친 시간만큼 무게를 두어 가운데로 삼는다."""
    field = [q for q in pieces if q.pos and not q.gk and q.frames]
    for pc in field:
        sx = sy = den = 0.0
        for q in field:
            if q.t1 < pc.t0 or q.t0 > pc.t1:
                continue
            o = len(pc.frames) if q is pc else len(pc.frames & q.frames)
            if o:
                sx, sy, den = sx + q.pos[0] * o, sy + q.pos[1] * o, den + o
        if den / len(pc.frames) >= FORM_REL_MIN_MATES:
            pc.rel = (pc.pos[0] - sx / den, pc.pos[1] - sy / den)


def _attack_dirs(match: Match, team: str) -> Tuple[Optional[int], Optional[int]]:
    """(전반, 후반) 공격 방향: +1이면 경기장 좌표 x가 커지는 쪽으로 공격."""
    meta = _loads(match.result_meta_json, {}) or {}
    att = meta.get("attack") or {}
    d1 = (att.get("first") or {}).get(team)
    d2 = (att.get("second") or {}).get(team)
    if d1 not in (1, -1) and match.home_attacks in ("right", "left"):
        d1 = (1 if match.home_attacks == "right" else -1) * (1 if team == "home" else -1)
    return (d1 if d1 in (1, -1) else None), (d2 if d2 in (1, -1) else d1 if d1 in (1, -1) else None)


def _apply_formation(players: Dict[str, Player], form: Optional[Dict], subs: List, match: Match, team: str,
                     start: float) -> None:
    """포지션 배치를 선수마다의 경기장 자리로 바꿔 붙인다(Player.slot). 배치에 있지만 아직 확인된 조각이 없는 이름도 후보로 넣는다.
    배치: lines = 수비 줄부터 공격 줄까지, 줄마다 왼쪽 → 오른쪽 이름(왼쪽 = 공격 방향을 보고 선 선수의 왼쪽).
    경기장 좌표는 화면 먼 쪽이 y 작은 쪽이라, 오른쪽(x 커지는 쪽)으로 공격할 때 왼쪽 자리가 y 작은 쪽이다."""
    lines = [[n for n in ln] for ln in ((form or {}).get("lines") or []) if isinstance(ln, list) and ln]
    d1, d2 = _attack_dirs(match, team)
    if not lines or d1 is None:
        return
    raw: Dict[str, Tuple[float, float]] = {}
    for li, ln in enumerate(lines):
        for j, n in enumerate(ln):
            if n:
                raw[n] = (li / max(len(lines) - 1, 1), (j + 0.5) / len(ln))
    for _ in range(3):                      # 교체로 들어온 선수는 나간 선수의 자리를 이어받는다
        for pair in subs:
            if pair[0] in raw and pair[1] not in raw:
                raw[pair[1]] = raw[pair[0]]
    ht = None
    if match.halftime_s is not None:
        meta = _loads(match.result_meta_json, {}) or {}
        ht = float(match.halftime_s) - float(meta.get("start_s") or 0.0) + start
    # 공격 방향 기준 좌표(앞 0→1, 왼쪽 0→오른쪽 1)로 틀을 맞춘다: 기본 틀, 확인된 선수가 충분하면 이 팀의 실제 간격
    ax, bx = FORM_X[1] - FORM_X[0], FORM_X[0]
    ay, by = FORM_Y_SCALE, 0.5 - FORM_Y_SCALE / 2
    obs = []
    for n, pl in players.items():
        if n not in raw:
            continue
        for q in pl.pieces:
            if q.pos and not q.gk:
                d = d1 if ht is None or q.t0 < ht else d2
                obs.append((raw[n], (q.pos[0] if d == 1 else 1 - q.pos[0], q.pos[1] if d == 1 else 1 - q.pos[1]), q.secs))
    if len({o[0] for o in obs}) >= FORM_MIN_FIT:
        w = np.sqrt(np.array([o[2] for o in obs]))
        fit = []
        for axis in (0, 1):
            t = np.array([o[0][axis] for o in obs])
            y = np.array([o[1][axis] for o in obs])
            if np.ptp(t) < 0.3:
                fit.append(None)
                continue
            a, b = np.linalg.lstsq(np.stack([t, np.ones_like(t)], 1) * w[:, None], y * w, rcond=None)[0]
            fit.append((float(a), float(b)))
        if fit[0] and 0.1 <= fit[0][0] <= 0.6:
            ax, bx = fit[0]
        if fit[1] and 0.15 <= fit[1][0] <= 1.0:
            ay, by = fit[1]
    # 팀 가운데 기준 틀: 처음 배치(교체로 들어온 선수는 빼고)의 가운데가 0. 확인된 선수가 충분하면 이 팀의 실제 간격으로
    base = [v for n, v in raw.items() if not any(n == pair[1] for pair in subs)] or list(raw.values())
    mx, my = sum(v[0] for v in base) / len(base), sum(v[1] for v in base) / len(base)
    rx, ry = FORM_REL
    robs = []
    for n, pl in players.items():
        if n not in raw:
            continue
        for q in pl.pieces:
            if q.rel:
                d = d1 if ht is None or q.t0 < ht else d2
                robs.append((raw[n], (q.rel[0] * d, q.rel[1] * d), q.secs))
    ox = oy = 0.0
    if len({o[0] for o in robs}) >= FORM_MIN_FIT:
        w = np.sqrt(np.array([o[2] for o in robs]))
        for axis in (0, 1):
            t = np.array([o[0][axis] for o in robs]) - (mx, my)[axis]
            y = np.array([o[1][axis] for o in robs])
            if np.ptp(t) < 0.3:
                continue
            a, b = np.linalg.lstsq(np.stack([t, np.ones_like(t)], 1) * w[:, None], y * w, rcond=None)[0]
            if axis == 0 and 0.1 <= a <= 0.5:
                rx, ox = float(a), float(b)
            if axis == 1 and 0.2 <= a <= 0.9:
                ry, oy = float(a), float(b)
    gk = (form or {}).get("gk")
    for n, (fx, fy) in raw.items():
        pl = players.setdefault(n, Player(n, ""))
        x, y = ax * fx + bx, ay * fy + by
        pl.slot = (x, y) if d1 == 1 else (1 - x, 1 - y)
        pl.slot_rel = ((rx * (fx - mx) + ox) * d1, (ry * (fy - my) + oy) * d1)
        pl.flip_after = ht if (d2 is not None and d2 != d1) else None
    if gk:
        players.setdefault(gk, Player(gk, "")).gk_slot = True


SUB_CONFLICT_S = 10.0      # 교체 시각을 이만큼 넘겨 확인돼 있는 조각은 교체 기록과 이름이 어긋난 것


def _apply_subs(players: Dict[str, Player], subs: List) -> List[Dict]:
    """교체 [나간, 들어온]: 들어온 선수는 나간 선수가 마지막으로 보인 뒤에만, 나간 선수는 들어온 선수가 처음 보이기 전에만.
    추정으로 조각을 붙일 때마다 다시 계산한다(나간 선수 조각이 늘면 들어온 선수의 시작도 늦춰진다).
    확인된 이름이 교체 기록과 어긋나면(나간 선수가 들어온 선수의 첫 장면 뒤에도 확인돼 있음) 교체 기록은 그대로 믿고,
    어긋나는 시간이 가장 적은 시각을 교체 시각으로 본다. 어긋난 조각은 바꾸지 않고 목록으로 돌려준다(사람이 보고 고친다).
    (3경기 2쿼터: 성현 → 진원랑인데 성현이 18분까지, 진원랑이 10분부터 확인돼 있었다)"""
    conflicts: List[Dict] = []
    for pair in subs:
        out, inn = players.get(pair[0]), players.get(pair[1])
        if out is not None:
            out.not_after = None
        if inn is not None:
            inn.not_before = None
        if not out or not inn or not (out.pieces or inn.pieces):
            continue
        if not inn.pieces:
            inn.not_before = max(q.t1 for q in out.pieces) - CO_VISIBLE_TOL_S
            continue
        if not out.pieces:
            out.not_after = min(q.t0 for q in inn.pieces) + CO_VISIBLE_TOL_S
            continue
        last_out, first_in = max(q.t1 for q in out.pieces), min(q.t0 for q in inn.pieces)
        if last_out <= first_in + SUB_CONFLICT_S:
            inn.not_before, out.not_after = last_out - CO_VISIBLE_TOL_S, first_in + CO_VISIBLE_TOL_S
            continue

        def cost(t: float) -> float:
            return sum(max(0.0, q.t1 - max(q.t0, t)) for q in out.pieces) + sum(max(0.0, min(q.t1, t) - q.t0) for q in inn.pieces)

        at = min(sorted({v for q in out.pieces + inn.pieces for v in (q.t0, q.t1)}), key=cost)
        inn.not_before, out.not_after = at - CO_VISIBLE_TOL_S, at + CO_VISIBLE_TOL_S
        bad = [(pair[0], q) for q in out.pieces if q.t1 - max(q.t0, at) > SUB_CONFLICT_S] \
            + [(pair[1], q) for q in inn.pieces if min(q.t1, at) - q.t0 > SUB_CONFLICT_S]
        conflicts.append({"out": pair[0], "in": pair[1], "at_s": round(at, 1),
                          "pieces": [{"track_id": q.tid, "name": n, "from_s": round(q.t0, 1), "to_s": round(q.t1, 1)}
                                     for n, q in sorted(bad, key=lambda x: x[1].t0)]})
    return conflicts


def _scores(pc: Piece, players: Dict[str, Player], step: float, skip: Optional[Piece] = None
            ) -> List[Tuple[float, str, Dict]]:
    """이름마다 점수(낮을수록 유력). 같은 장면에 함께 보인 이름은 뺀다."""
    out = []
    for name, pl in players.items():
        own = [q for q in pl.pieces if q is not skip]
        if not own and pl.slot is None and not pl.gk_slot:
            continue          # 확인된 조각도 배치 자리도 없는 이름은 가릴 단서가 없다
        frames = pl.frames if skip is None or skip not in pl.pieces else set().union(*(q.frames for q in own))
        if len(pc.frames & frames) * step > CO_VISIBLE_TOL_S:
            continue
        if (pl.not_before is not None and pc.t0 < pl.not_before) or (pl.not_after is not None and pc.t1 > pl.not_after):
            continue          # 교체로 그때는 경기장에 없었다
        # 골키퍼(다른 색 옷)와 필드 선수는 섞지 않는다: 확인된 조각 대부분이 골키퍼면 골키퍼 조각만 받는다
        if pc.gk != ((sum(q.gk for q in own) * 2 > len(own)) if own else pl.gk_slot):
            continue
        before = [q for q in own if q.t1 <= pc.t0 + CO_VISIBLE_TOL_S]
        after = [q for q in own if q.t0 >= pc.t1 - CO_VISIBLE_TOL_S]
        gb = pc.t0 - max(q.t1 for q in before) if before else None
        ga = min(q.t0 for q in after) - pc.t1 if after else None
        # 틀: 앞뒤로 그 선수가 안 보이던 시간(조각 길이를 뺀 여유). 한쪽만 있으면 그쪽 틈만 본다
        gaps = [g for g in (gb, ga) if g is not None]
        # 그 선수의 긴 조각이 이 조각 앞뒤에 걸쳐 있으면(같은 장면엔 없고 그 사이 틈에 끼어 있음) 틈은 0으로 본다
        gap = sum(max(g, 0.0) for g in gaps) / len(gaps) if gaps else 0.0
        # 경기에서 빠진(교체) 선수: 앞이나 뒤로 확인된 조각이 하나도 없고 멀리 떨어져 있으면 불리
        edge = 0.0 if (before and after) else 1.0
        # 자리: 그 무렵(앞뒤 NEAR_S초) 확인된 조각들의 평균 자리
        near = [q for q in own if q.pos and (abs(q.t1 - pc.t0) < NEAR_S or abs(q.t0 - pc.t1) < NEAR_S)] or \
               [q for q in own if q.pos]
        pos_d = None
        if pc.pos and near:
            w = sum(q.secs for q in near)
            mx = sum(q.pos[0] * q.secs for q in near) / w
            my = sum(q.pos[1] * q.secs for q in near) / w
            pos_d = float(np.hypot(pc.pos[0] - mx, pc.pos[1] - my))
        apps = [C.appearance_distance(pc.app, q.app) for q in own]
        apps = [a for a in apps if a is not None]
        app_d = float(np.median(apps)) if apps else None
        # 무게는 3경기 2쿼터에서 사람이 넣은 70조각을 하나씩 가리고 맞혀 본 결과로 정했다(2026-11-27):
        # 자리만 59%, 옷 색만 57%, 함께 쓰면 79%. 사라져 있던 틈은 약한 단서라 작게 둔다.
        # 배치 자리와의 거리(폭 방향은 경기장 비율로 줄여 길이 기준으로 맞춘다)
        form_d = None
        if pc.rel and pl.slot_rel:
            sgn = 1.0 if pl.flip_after is None or pc.t0 < pl.flip_after else -1.0
            form_d = float(np.hypot(pc.rel[0] - sgn * pl.slot_rel[0], (pc.rel[1] - sgn * pl.slot_rel[1]) * 0.65))
        elif pc.pos and pl.slot:
            sx, sy = pl.slot if pl.flip_after is None or pc.t0 < pl.flip_after else (1 - pl.slot[0], 1 - pl.slot[1])
            form_d = float(np.hypot(pc.pos[0] - sx, (pc.pos[1] - sy) * 0.65))
        score = W_GAP * min(gap, 120.0) + W_POS * (pos_d if pos_d is not None else 0.15) \
            + W_APP * (app_d if app_d is not None else 15.0) + W_EDGE * edge \
            + W_FORM * (form_d if form_d is not None else 0.15)
        out.append((score, name, {"gap": gap, "pos": pos_d, "app": app_d, "edge": edge, "form": form_d}))
    return sorted(out)


def evaluate(db: Session, match: Match, team: str, detail: bool = False) -> Dict:
    """확인된 조각을 하나씩 가리고 나머지로 맞혀 본다. 여유(margin)별 정답률."""
    players, _, step, _subs, _bad = _model(db, match, team)
    rows = []
    for name, pl in players.items():
        if len(pl.pieces) < 2:
            continue
        for q in pl.pieces:
            if q.secs < MIN_PIECE_S:
                continue
            sc = _scores(q, players, step, skip=q)
            if not sc:
                continue
            margin = sc[1][0] - sc[0][0] if len(sc) > 1 else 99.0
            rows.append({"name": name, "pred": sc[0][1], "margin": margin, "n_feasible": len(sc),
                         "ok": sc[0][1] == name, "secs": q.secs, "tid": q.tid, "t0": q.t0, "t1": q.t1,
                         "cands": [{"name": n, **f} for _, n, f in sc] if detail else None})
    out = {"tested": len(rows), "top1": sum(r["ok"] for r in rows) / max(len(rows), 1)}
    if detail:
        out["rows"] = rows
    for th in (0.5, 1.0, 1.5, 2.0, 3.0):
        sel = [r for r in rows if r["margin"] >= th]
        out[f"margin>={th}"] = {"coverage": len(sel) / max(len(rows), 1),
                                "precision": sum(r["ok"] for r in sel) / max(len(sel), 1), "n": len(sel)}
    out["only_one_feasible"] = {"n": sum(r["n_feasible"] == 1 for r in rows),
                                "precision": sum(r["ok"] for r in rows if r["n_feasible"] == 1)
                                / max(sum(r["n_feasible"] == 1 for r in rows), 1)}
    return out


def learn(db: Session, match: Match, team: str, apply: bool, min_margin: float) -> Dict:
    """이름 없는 조각에 추정 이름을 붙인다(apply면 저장). 가장 자신 있는 조각부터 하나씩 붙이고,
    붙인 조각도 그 선수의 자리로 쳐서 다음 조각과 같은 장면에 겹치지 않게 한다."""
    players, unknown, step, subs, sub_conflicts = _model(db, match, team)
    done: List[Dict] = []
    assigned: set = set()
    left = list(unknown)
    while left:
        scored = [(r, pc, sc) for r, pc in left for sc in [_scores(pc, players, step)] if sc]
        best = None
        for r, pc, sc in scored:
            s0, name = sc[0][0], sc[0][1]
            if not players[name].head:
                continue      # 확인된 조각이 아직 없는 이름(배치만 아는 이름)은 붙일 대표가 없다 — 이름 단추 순서에만 쓴다
            margin = sc[1][0] - s0 if len(sc) > 1 else 99.0
            # 같은 시간대에 함께 보인 다른 이름 없는 조각도 이 이름이 1순위면, 그 조각보다 확실히 나을 때만 붙인다.
            # (예: 0~5분에 큰 조각 둘이 남은 이름 '성현' 하나를 두고 다툼 → 예전엔 아무 쪽에나 붙여, 사람이 다른 쪽을
            #  확인하면 붙였던 추정이 튕겨 나와 이름 없는 조각 수가 줄지 않았다)
            for r2, pc2, sc2 in scored:
                if r2 is r or sc2[0][1] != name or len(pc.frames & pc2.frames) * step <= CO_VISIBLE_TOL_S:
                    continue
                margin = min(margin, sc2[0][0] - s0)
            if margin >= min_margin and (best is None or margin > best[0]):
                best = (margin, r, pc, name)
        if best is None:
            break
        margin, r, pc, name = best
        left = [x for x in left if x[0] is not r]
        pl = players[name]
        pl.frames |= pc.frames
        pl.pieces.append(pc)          # 다음 조각의 시간·자리 판단에 쓴다
        _apply_subs(players, subs)      # 붙인 조각으로 교체 시각을 다시 잡는다
        done.append({"track_id": r.track_id, "name": name, "margin": round(margin, 2),
                     "from_s": round(pc.t0, 1), "to_s": round(pc.t1, 1)})
        if apply:
            head_id = pl.head
            # 이름 없는 묶음의 대표였으면 묶여 있던 조각은 원래대로 둔다(각자 따로 추정된다)
            for kid in db.query(MatchPlayer).filter(MatchPlayer.match_id == match.id,
                                                    MatchPlayer.merged_into == r.track_id).all():
                if kid.track_id not in assigned:
                    kid.merged_into, kid.auto_merged, kid.display_name, kid.jersey_number = None, False, None, None
            r.merged_into, r.auto_merged = head_id, True
            assigned.add(r.track_id)
    # 새로 붙이지 못한 예전 추정 중, 그 이름이 이제는 될 수 없는 것(그 이름의 확인된 조각과 같은 장면에 함께 보임,
    # 교체 전후, 골키퍼/필드 불일치)은 떼어 낸다. 아직 될 수 있는 추정은 그대로 둔다(눌러 볼 때마다 이름이 바뀌지 않게).
    cleared = 0
    rows = db.query(MatchPlayer).filter(MatchPlayer.match_id == match.id).all()
    by_id = {x.track_id: x for x in rows}
    heads = _heads(rows)
    for r, pc in left:
        if not (r.auto_merged and r.merged_into):
            continue
        name = by_id[heads[r.track_id]].display_name
        if name in players and name not in {n for _, n, _ in _scores(pc, players, step)}:
            cleared += 1
            if apply:
                r.merged_into, r.auto_merged, r.display_name, r.jersey_number = None, False, None, None
    if apply:
        db.commit()
    return {"suggested": len(done), "unknown": len(unknown), "cleared": cleared, "items": done, "sub_conflicts": sub_conflicts}


def rank_names(db: Session, match: Match, team: str, top: int = 4) -> Dict:
    """확인 안 된 조각(이름 없음·물음표)마다 유력한 이름 순서. 같은 장면에 이미 확인돼 보이는 이름은 뺀다.
    경기 화면의 이름 단추를 이 순서로 놓는다 — 사람이 명단 전체에서 찾지 않고 앞쪽 두세 개에서 고른다.
    3경기 2쿼터에서 확인된 69조각을 하나씩 가리고 재 보니, 정답이 후보에 남아 있는 52조각 중 50조각이 3순위 안이었다."""
    players, unknown, step, subs, sub_conflicts = _model(db, match, team)
    scored = {r.track_id: (pc, sc) for r, pc in unknown for sc in [_scores(pc, players, step)] if sc}
    ranks = {}
    for tid, (pc, sc) in scored.items():
        order = [n for _, n, _ in sc]
        first = _scene_pick(tid, scored, subs)
        if first and first in order:
            order.remove(first)
            order.insert(0, first)       # 한 장면의 사람들을 이름과 1:1로 맞춘 결과를 맨 앞에
        ranks[tid] = order[:top]
    return {"ranks": ranks, "sub_conflicts": sub_conflicts}


def _assign(cost: np.ndarray) -> List[Tuple[int, int]]:
    """비용 행렬(행 ≤ 열)의 최소 비용 1:1 짝짓기 [(행, 열)]."""
    n, m = cost.shape
    inf = float("inf")
    u, v, p, way = [0.0] * (n + 1), [0.0] * (m + 1), [0] * (m + 1), [0] * (m + 1)
    for i in range(1, n + 1):
        p[0], j0 = i, 0
        minv, used = [inf] * (m + 1), [False] * (m + 1)
        while True:
            used[j0] = True
            i0, delta, j1 = p[j0], inf, 0
            for j in range(1, m + 1):
                if not used[j]:
                    cur = cost[i0 - 1, j - 1] - u[i0] - v[j]
                    if cur < minv[j]:
                        minv[j], way[j] = cur, j0
                    if minv[j] < delta:
                        delta, j1 = minv[j], j
            for j in range(m + 1):
                if used[j]:
                    u[p[j]] += delta
                    v[j] -= delta
                else:
                    minv[j] -= delta
            j0 = j1
            if p[j0] == 0:
                break
        while True:
            j1 = way[j0]
            p[j0] = p[j1]
            j0 = j1
            if j0 == 0:
                break
    return [(p[j] - 1, j - 1) for j in range(1, m + 1) if p[j]]


NO_FIT = 1e6


def _scene_pick(tid: str, scored: Dict, subs: List) -> Optional[str]:
    """이 조각의 가운데 장면에 함께 보이는 확인 안 된 조각들을 이름과 1:1로 맞췄을 때 이 조각에 돌아오는 이름.
    한 사람씩 따로 보면 가까운 자리 둘(예: 가운데 수비 둘)이 같은 이름으로 몰리는데, 함께 맞추면 서로 갈린다.
    교체로 자리를 이어받는 두 이름(나간·들어온)은 한 자리로 친다."""
    pc, _ = scored[tid]
    k = sorted(pc.frames)[len(pc.frames) // 2]
    here = [t for t, (q, _) in scored.items() if k in q.frames and q.gk == pc.gk]
    if len(here) < 2:
        return None
    group: Dict[str, str] = {}
    for pair in subs:
        a, b = group.get(pair[0], pair[0]), group.get(pair[1], pair[1])
        group[pair[0]] = group[pair[1]] = a
        for n, g in list(group.items()):
            if g == b:
                group[n] = a
    cols: Dict[str, int] = {}
    best: Dict[Tuple[int, int], Tuple[float, str]] = {}
    for i, t in enumerate(here):
        for s, n, _ in scored[t][1]:
            j = cols.setdefault(group.get(n, n), len(cols))
            if (i, j) not in best or s < best[(i, j)][0]:
                best[(i, j)] = (s, n)
    if len(cols) < len(here):
        return None
    cost = np.full((len(here), len(cols)), NO_FIT)
    for (i, j), (s, _) in best.items():
        cost[i, j] = s
    me = here.index(tid)
    for i, j in _assign(cost):
        if i == me and (i, j) in best:
            return best[(i, j)][1]
    return None
