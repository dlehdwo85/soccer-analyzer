"""분석 결과 저장과 조회용 뷰 생성.

DB에는 원시값만 저장한다 — 트랙별 합산 가능한 통계(stats_json)와 이벤트.
팀 통계·패스 네트워크·점유율 추이·파생 지표는 조회할 때마다 다시 계산하므로
사용자가 트랙을 병합/제외하거나 팀을 바꾸거나 이벤트를 고쳐도 모든 수치가 일관되게 반영된다.
"""

from __future__ import annotations

import csv
import io
import json
from typing import Dict, List, Optional, Tuple

from sqlalchemy.orm import Session

from app.models import Match, MatchEvent, MatchPlayer
from app.vision.events import Event, Spell, bogus_pass
from app.vision.stats import (BALL_KEYS, add_event_stats, empty_stats, finalize, merge_player_stats,
                              pass_network, possession_timeline, team_stats)

CURRENT_VERSION = 2


def _loads(s: Optional[str], default):
    if not s:
        return default
    try:
        return json.loads(s)
    except (TypeError, ValueError):
        return default


# ── 영상 검수 오버레이 ───────────────────────────────────────────────────────

def pack_overlay(overlay: Dict) -> str:
    import base64
    import gzip
    raw = json.dumps(overlay, separators=(",", ":")).encode()
    return base64.b64encode(gzip.compress(raw, 6)).decode()


def overlay_gzip_bytes(match: Match) -> Optional[bytes]:
    """저장된 오버레이를 gzip 바이트 그대로 돌려준다 (응답에 Content-Encoding: gzip으로 실어 보낸다)."""
    import base64
    if not match.overlay_gz:
        return None
    try:
        return base64.b64decode(match.overlay_gz)
    except (ValueError, TypeError):
        return None


# ── 저장 ────────────────────────────────────────────────────────────────────

def _clean_detail(d: Dict) -> Dict:
    """워커가 numpy 참/거짓을 글자("True"/"False")로 저장한 경우(v2.0.6) 진짜 참/거짓으로 되돌린다.
    그대로 두면 "False"도 참으로 읽혀 전진 패스·유효 슈팅이 부풀려진다."""
    return {k: (v == "True") if v in ("True", "False") else v for k, v in (d or {}).items()}


def save_result(db: Session, match: Match, result: Dict, source: str) -> None:
    if result.get("version") != CURRENT_VERSION:
        raise ValueError("지원하지 않는 결과 형식입니다. 분석 워커 이미지를 최신 버전으로 갱신하세요.")
    # 다시 분석이면 사람이 해 둔 작업(이름·역할·제외·이벤트 검수)을 지우기 전에 적어 두었다가 새 결과로 옮긴다
    from app.services import carryover_service
    carry = carryover_service.snapshot(db, match)
    db.query(MatchEvent).filter(MatchEvent.match_id == match.id).delete()
    db.query(MatchPlayer).filter(MatchPlayer.match_id == match.id).delete()
    db.flush()
    for p in result.get("players", []):
        db.add(MatchPlayer(
            match_id=match.id, track_id=p["track_id"], team=p["team"], label=p.get("label") or "",
            color_hex=p.get("color_hex"), thumbnail=p.get("thumbnail"), minor=p.get("minor") in (True, "True"),
            display_name=p.get("display_name"), jersey_number=p.get("jersey_number"),
            stats_json=json.dumps(p.get("stats") or {}),
        ))
    # 분석이 팀당 정원(필드 10 + GK 1)에 맞춰 묶은 조각 — 되돌릴 수 있는 자동 합치기로 저장
    db.flush()
    slots = (result.get("meta") or {}).get("roster_slots") or {}
    if slots:
        by_id = {r.track_id: r for r in db.query(MatchPlayer).filter(MatchPlayer.match_id == match.id).all()}
        for pid, lead in slots.items():
            if pid != lead and pid in by_id and lead in by_id:
                by_id[pid].merged_into, by_id[pid].auto_merged = lead, True
    rows = []
    for i, e in enumerate(result.get("events", [])):
        rows.append(MatchEvent(
            match_id=match.id, seq=i, kind=e["kind"], t=e["t"], t_end=e.get("t_end"), team=e["team"],
            player=e["player"], target=e.get("target"), x=e.get("x"), y=e.get("y"),
            x2=e.get("x2"), y2=e.get("y2"), success=e.get("success"),
            detail_json=json.dumps(_clean_detail(e.get("detail"))),
        ))
    db.add_all(rows)
    meta = dict(result.get("meta") or {})
    carried = carryover_service.apply(db, match, carry, result)   # 실패해도 새 결과는 그대로 저장된다
    if carried:
        meta["carried_over"] = carried
    match.result_meta_json = json.dumps(meta, ensure_ascii=False)
    overlay = result.get("overlay")
    match.overlay_gz = pack_overlay(overlay) if overlay else None
    match.analysis_version = CURRENT_VERSION
    match.data_source = source
    match.status = "done"
    match.analysis_progress = 100.0
    match.analysis_message = "분석 완료"
    match.analysis_error = None


# ── 조회 뷰 ─────────────────────────────────────────────────────────────────

def _heads(rows: List[MatchPlayer]) -> Dict[str, str]:
    """track_id → 최종 병합 대상 track_id."""
    nxt = {r.track_id: r.merged_into for r in rows}
    out = {}
    for tid in nxt:
        cur, seen = tid, set()
        while nxt.get(cur) and nxt[cur] in nxt and cur not in seen:
            seen.add(cur)
            cur = nxt[cur]
        out[tid] = cur
    return out


def _remap_events(ev_rows: List[MatchEvent], head: Dict[str, str], team_of: Dict[str, str],
                  excluded: set, untrusted_bounds: bool = False,
                  spans: Optional[Dict[str, Tuple[float, float]]] = None) -> List[Tuple[MatchEvent, Event]]:
    """DB 이벤트 → 병합/제외/팀 변경을 반영한 이벤트. (원본 행, 이벤트) 쌍.

    untrusted_bounds: 보정 없이 카메라가 움직인 영상. 예전 엔진은 화면 밖으로 사라진 공을 '아웃'으로 보고
    그 뒤 점유를 모두 세트피스로 셌다 (경기 1: 21분에 102개). 공이 멈춘 근거가 없는 그런 세트피스는 뺀다."""
    out: List[Tuple[MatchEvent, Event]] = []
    for r in ev_rows:
        if r.deleted:
            continue
        if untrusted_bounds and r.kind == "set_piece" and not r.manual:
            d = _loads(r.detail_json, {})
            if d.get("still_s") is None and d.get("type") not in ("whistle", "kick_off"):
                continue
        p = head.get(r.player, r.player)
        if p in excluded or p not in team_of:
            continue
        tgt = head.get(r.target, r.target) if r.target else None
        if tgt is not None and (tgt in excluded or tgt not in team_of):
            tgt = None
        team = team_of[p]
        detail = _loads(r.detail_json, {})
        success = r.success
        if r.kind == "pass":
            if tgt == p:
                continue  # 병합으로 자기 자신에게 한 패스가 됨 → 점유 지속
            if not r.manual and not r.edited and bogus_pass(
                    r.t, r.t_end, detail.get("length_m"), (spans or {}).get(r.player),
                    (spans or {}).get(r.target) if r.target else None,
                    tgt is not None and team_of.get(tgt) == team):
                continue
            was = detail.get("reason")
            if tgt is not None and detail.get("reason") != "out":
                success = team_of[tgt] == team
                detail["reason"] = "completed" if success else "intercepted"
            elif tgt is None and detail.get("reason") in ("intercepted", "completed", None):
                success = False
                detail["reason"] = "lost"
            if (r.edited or r.manual) and was is not None and detail["reason"] != was:
                # 사람이 확인한 뒤 선수 제외·팀 이동·합치기로 결과가 바뀌었다 → 검수 목록에 다시 올린다
                detail["recheck"] = True
        elif r.kind == "recovery":
            if tgt == p or (tgt is not None and team_of[tgt] == team):
                continue
        elif r.kind == "shot":
            if tgt is not None and team_of[tgt] == team:
                tgt = None
                if r.edited and detail.get("outcome") == "blocked":
                    detail["recheck"] = True
            success = detail.get("outcome") == "on_target"
        out.append((r, Event(r.kind, r.t, team, p, t_end=r.t_end, target=tgt, x=r.x, y=r.y,
                             x2=r.x2, y2=r.y2, success=success, detail=detail)))
    return out


def _spells_from_events(events: List[Event]) -> List[Spell]:
    return [Spell(e.player, e.team, e.t, e.t_end if e.t_end is not None else e.t,
                  e.x or 0.0, e.y or 0.0, e.x or 0.0, e.y or 0.0)
            for e in events if e.kind == "possession"]


def dead_windows(events: List[Event], meta: Dict) -> List[Tuple[float, float]]:
    """경기가 멈춰 있던 구간: 호루라기 ~ 재개, 골 ~ 킥오프. 이때 공 옆에 서 있는 것은 점유가 아니다."""
    wins: List[Tuple[float, float]] = []
    for e in events:
        wt = (e.detail or {}).get("whistle_t") if e.kind == "set_piece" else None
        if wt is not None and wt < e.t:
            wins.append((float(wt), float(e.t)))
    goals = {g.get("t_board"): g for g in ((meta.get("scoreboard") or {}).get("goals") or [])}
    for k in meta.get("kickoffs") or []:
        g = goals.get(k.get("after_goal"))
        if g is not None and k.get("t") is not None:
            t0 = min(float(g.get("t", g["t_board"])), float(g["t_board"]))
            if t0 < k["t"]:
                wins.append((t0, float(k["t"])))
    return wins


def live_spells(spells: List[Spell], wins: List[Tuple[float, float]]) -> List[Spell]:
    """멈춘 구간에서 시작한 점유는 빼고, 걸친 점유는 멈추기 전까지만 남긴다."""
    out = []
    for sp in spells:
        if any(a <= sp.t0 < b for a, b in wins):
            continue
        end = min([sp.t1] + [a for a, b in wins if sp.t0 < a < sp.t1])
        out.append(Spell(sp.tid, sp.team, sp.t0, end, sp.x0, sp.y0, sp.x1, sp.y1, sp.s, sp.contested))
    return out


def apply_goals(pairs: List[Tuple[MatchEvent, Event]], meta: Dict) -> Dict:
    """점수가 바뀐 골마다 그 팀의 직전 킥을 골 슈팅으로 맞추고, 고친 점수판 정보를 돌려준다.

    카메라가 움직이는 영상은 경기장 위치가 부정확해, 골문 앞에서 찬 공도 '골문에서 먼 곳의 끊긴 패스'로 잡힌다
    (2쿼터 9:05 월넛 골: 박스 안 슈팅이 원정 선수에게 간 실패 패스로 기록됨). 골은 반드시 슈팅이므로:
    점수 자막이 바뀌기 전 20초 안에 그 팀 슈팅이 있으면 그 슈팅을 유효(골)로, 없으면 그 팀의 마지막 '이어지지 않은 패스'를
    골 슈팅으로 바꾼다. 사람이 직접 고친 이벤트는 건드리지 않는다.

    둘 다 없으면(공이 골문으로 가는 순간을 못 잡았다) 자막이 바뀌기 전 25초 안에 그 팀이 마지막으로 공을 잡은
    선수가 점유를 끝낸 시각에 골 슈팅을 하나 만든다 — 2쿼터 재분석(2026-11-21) 뒤 두 골 모두 근처에 슈팅·실패 패스가
    없어 1:1 경기가 유효 슈팅 0으로 나왔다. 자막은 골보다 2~10초 늦게 바뀐다. 만든 이벤트는 음수 id로 내보낸다."""
    sb = meta.get("scoreboard") or {}
    if not sb.get("found"):
        return meta
    goals = []
    made = 0
    for g in sb.get("goals") or []:
        tb, team = float(g["t_board"]), g.get("team")
        mine = [(r, e) for r, e in pairs if e.team == team and tb - 25.0 <= e.t <= tb + 1.0]
        # 사람이 빗나감·블록으로 확인한 슈팅은 골 장면 후보가 아니다 (그 선수가 득점자로 잡히면 틀린다)
        hand = [x for x in mine if x[1].kind == "shot" and (getattr(x[0], "manual", False) or getattr(x[0], "edited", False))
                and (x[1].detail or {}).get("outcome") not in ("off_target", "blocked")]
        near = [(r, e) for r, e in mine if e.t >= tb - 20.0
                and not (getattr(r, "manual", False) or getattr(r, "edited", False))]
        shots = [x for x in near if x[1].kind == "shot"]
        fails = [x for x in near if x[1].kind == "pass" and not x[1].success]
        pick = max(shots or fails, key=lambda x: x[1].t, default=None)
        if hand:
            # 사람이 넣거나 고친 슈팅이 있으면 그것이 골 장면이다 — 건드리지 않고 득점자만 표시
            e = max(hand, key=lambda x: x[1].t)[1]
            g = dict(g, t=round(e.t, 2), player=e.player)
        elif pick is not None:
            e = pick[1]
            if e.kind == "pass":
                e.kind, e.target = "shot", None
            e.success = True
            e.detail = dict(e.detail or {}, outcome="on_target", goal=True)
            g = dict(g, t=round(e.t, 2), player=e.player)
        else:
            # 자막은 골보다 1~3초 늦게 바뀐다(2쿼터 영상 대조). 그 팀 점유가 자막 6초 안에 끝났으면 그 선수의 슈팅으로,
            # 아니면 득점자를 모르는 슈팅으로 둔다 — 2쿼터 1:35 골은 카메라가 반대편 골문으로 급히 돌아가는 사이에 들어가
            # 아무 점유도 안 잡혔고, 10초 전 미드필드에서 공을 잡은 선수를 득점자로 잡으면 틀린다.
            last = max((x for x in mine if x[1].kind == "possession" and tb - 6.0 <= (x[1].t_end or x[1].t) <= tb + 1.0),
                       key=lambda x: x[1].t_end or x[1].t, default=None)
            made += 1
            detail = {"outcome": "on_target", "goal": True, "from_scoreboard": True}
            if last is not None:
                p = last[1]
                t = round(p.t_end or p.t, 2)
                x, y = (p.x2 if p.x2 is not None else p.x), (p.y2 if p.y2 is not None else p.y)
                ev = Event("shot", t, team, p.player, t_end=t, x=x, y=y, success=True, detail=detail)
            else:
                t = round(tb - 2.0, 2)
                ev = Event("shot", t, team, "", t_end=t, x=None, y=None, success=True, detail=dict(detail, scorer_unknown=True))
            pairs.append((_Synthetic(id=-made), ev))
            g = dict(g, t=t, player=ev.player or None)
        goals.append(g)
    if made:
        pairs.sort(key=lambda x: x[1].t)
    return dict(meta, scoreboard=dict(sb, goals=goals))


def _add_unknown_shots(ts: Dict, events: List[Event]) -> Dict:
    """득점자를 모르는 골 슈팅은 선수 기록에는 없지만 팀 슈팅·유효 슈팅에는 넣는다."""
    for e in events:
        if e.kind == "shot" and not e.player and e.team in ts:
            ts[e.team]["shots"] += 1
            if e.success:
                ts[e.team]["shots_on_target"] += 1
    return ts


class _Synthetic:
    """DB에 없는, 조회할 때 만든 이벤트의 자리표시 행 (편집 불가)."""

    def __init__(self, id: int):
        self.id, self.manual, self.edited = id, False, False


def confirm_goals(meta: Dict, spells: List[Spell]) -> Optional[Dict]:
    """점수 자막으로 잡은 골마다 영상 근거를 붙인다: 골 뒤에 양 팀이 자기 진영으로 갈라서는 킥오프가 있었고,
    그 킥오프를 한(직후 처음 공을 잡은) 팀이 실점한 팀이면 영상으로 확인된 골이다."""
    sb = meta.get("scoreboard")
    if not sb or not sb.get("found"):
        return sb
    kicks = {k.get("after_goal"): k for k in (meta.get("kickoffs") or []) if k.get("after_goal") is not None}
    order = sorted(spells, key=lambda s: s.t0)
    goals = []
    for g in sb.get("goals") or []:
        k = kicks.get(g.get("t_board"))
        first = next((s for s in order if k["t"] - 1.0 <= s.t0 <= k["t"] + 15.0), None) if k else None
        goals.append(dict(g, kickoff_t=k["t"] if k else None,
                          video_confirmed=bool(k and (first is None or first.team != g.get("team")))))
    return dict(sb, goals=goals)


def halftime_rel(match: Match, meta: Dict) -> Optional[float]:
    """후반 시작 시각을 이벤트 시각 기준(분석 시작점 기준)으로."""
    if match.halftime_s is None:
        return None
    return match.halftime_s - float(meta.get("start_s") or 0.0)


def load_event_rows(db: Session, match_id: int) -> List[MatchEvent]:
    return (db.query(MatchEvent).filter(MatchEvent.match_id == match_id)
            .order_by(MatchEvent.t, MatchEvent.seq).all())


def build_view(db: Session, match: Match, include_events: bool = True, period: Optional[int] = None) -> Dict:
    """period: None=전체, 1=전반, 2=후반 (경기 설정에 후반 시작 시각이 있어야 함)."""
    rows = db.query(MatchPlayer).filter(MatchPlayer.match_id == match.id).all()
    ev_rows = load_event_rows(db, match.id)
    meta = _loads(match.result_meta_json, {})
    head = _heads(rows)
    by_tid = {r.track_id: r for r in rows}
    heads = [r for r in rows if head[r.track_id] == r.track_id]
    excluded = {r.track_id for r in heads if r.excluded}
    team_of = {r.track_id: r.team for r in heads if not r.excluded}

    untrusted = bool(meta.get("camera_moving")) and not meta.get("calibrated")
    spans = {}
    for r in rows:
        st = _loads(r.stats_json, {})
        if st.get("first_seen_s") is not None and st.get("last_seen_s") is not None:
            spans[r.track_id] = (float(st["first_seen_s"]), float(st["last_seen_s"]))
    pairs = _remap_events(ev_rows, head, team_of, excluded, untrusted_bounds=untrusted, spans=spans)
    meta = apply_goals(pairs, meta)
    ht = halftime_rel(match, meta)
    duration = meta.get("duration_s") or (max((e.t_end or e.t) for _, e in pairs) if pairs else 0)
    t_from, t_to = 0.0, float(duration or 0)
    if period in (1, 2) and ht is not None:
        if period == 1:
            pairs = [(r, e) for r, e in pairs if e.t < ht]
            t_to = min(t_to, ht)
        else:
            pairs = [(r, e) for r, e in pairs if e.t >= ht]
            t_from = max(0.0, ht)
    events = [e for _, e in pairs]
    # 사람이 넣거나 확인한 기록이 있는 선수는 '짧은 조각'으로 숨기지 않는다 (엑셀·기본 표에서 빠지면 안 됨)
    human = {tid for r, e in pairs if r.manual or r.edited for tid in (e.player, e.target) if tid}

    # 출전 시간·평균 위치는 병합된 트랙의 원시값을 더하고, 볼 기록은 이벤트에서 다시 센다
    members: Dict[str, List[Dict]] = {}
    for r in rows:
        members.setdefault(head[r.track_id], []).append(_loads(r.stats_json, {}))
    raw: Dict[str, Dict] = {}
    for tid in team_of:
        st = merge_player_stats(members.get(tid, []))
        for k in BALL_KEYS + ("pass_length_sum",):
            st[k] = 0
        raw[tid] = st
    add_event_stats(raw, events)
    for tid in list(raw):
        if tid not in team_of:
            raw.pop(tid)
        else:
            raw[tid]["team"] = team_of[tid]

    spells = _spells_from_events(events)
    # 점유율은 경기가 멈춘 시간을 빼고, 공을 잡은 횟수의 비율로 낸다 (선수별 점유 시간은 그대로)
    live = live_spells(spells, dead_windows(events, meta))

    players = []
    for r in heads:
        st = finalize(raw[r.track_id]) if r.track_id in raw else finalize(merge_player_stats(members.get(r.track_id, [])))
        st.pop("team", None)
        for k, v in list(st.items()):
            if isinstance(v, float):
                st[k] = round(v, 3)
        merged_from = sorted(t for t, h in head.items() if h == r.track_id and t != r.track_id)
        players.append({
            "track_id": r.track_id,
            "team": r.team,
            "label": r.label,
            "color_hex": r.color_hex,
            "has_thumbnail": bool(r.thumbnail) or any(by_tid[t].thumbnail for t in merged_from),
            "minor": bool(r.minor) and not merged_from and st["touches"] == 0 and not r.display_name
                     and r.track_id not in human,
            "excluded": bool(r.excluded),
            "display_name": r.display_name,
            "jersey_number": r.jersey_number,
            "merged_from": merged_from,
            # 자동 정리(정원 칸)가 짐작으로 붙인 조각 — 사람이 이름으로 확인한 조각과 구분해 화면에 '추정'으로 보인다
            "guessed_from": [t for t in merged_from if getattr(by_tid[t], "auto_merged", False)],
            "stats": st,
        })
    players.sort(key=lambda p: (p["team"], p["excluded"], p["minor"], 999 if p["jersey_number"] is None else p["jersey_number"], p["track_id"]))

    timeline = possession_timeline([Spell(sp.tid, sp.team, sp.t0 - t_from, sp.t1 - t_from, 0, 0, 0, 0)
                                    for sp in live], max(0.0, t_to - t_from), by_touch=True)
    for b in timeline:
        b["start_s"] = round(b["start_s"] + t_from, 1)
        b["end_s"] = round(b["end_s"] + t_from, 1)
    out = {
        "version": match.analysis_version or 0,
        "meta": dict(meta, halftime_rel_s=ht, possession_basis="touches",
                     **({"scoreboard": confirm_goals(meta, spells)} if meta.get("scoreboard") else {})),
        "period": period if (period in (1, 2) and ht is not None) else None,
        "players": players,
        "team_stats": _add_unknown_shots(team_stats(raw, live, by_touch=True), events),
        "pass_network": pass_network(events, raw),
        "possession_timeline": timeline,
    }
    if include_events:
        out["events"] = [dict(e.to_dict(), id=r.id, manual=bool(r.manual), edited=bool(r.edited))
                         for r, e in pairs if e.kind != "possession"]
        out["possessions"] = [[round(e.t, 2), round(e.t_end or e.t, 2), e.team, e.player]
                              + ([e.detail["contested"]] if (e.detail or {}).get("contested") else [])
                              for e in events if e.kind == "possession"]
    return out


def head_player(db: Session, match_id: int, track_id: str) -> Optional[MatchPlayer]:
    """track_id가 다른 트랙에 병합돼 있으면 최종 병합 대상(대표) 트랙의 행. 없는 트랙이면 None."""
    rows = db.query(MatchPlayer).filter(MatchPlayer.match_id == match_id).all()
    by_tid = {r.track_id: r for r in rows}
    if track_id not in by_tid:
        return None
    return by_tid[_heads(rows)[track_id]]


def thumbnail_for(db: Session, match_id: int, track_id: str) -> Optional[str]:
    rows = db.query(MatchPlayer).filter(MatchPlayer.match_id == match_id).all()
    head = _heads(rows)
    group = [r for r in rows if head[r.track_id] == track_id and r.thumbnail]
    if not group:
        return None
    # 가장 오래 잡힌 트랙의 썸네일
    group.sort(key=lambda r: -(_loads(r.stats_json, {}).get("seconds_tracked") or 0))
    return group[0].thumbnail


# ── 내보내기 ────────────────────────────────────────────────────────────────

CSV_COLUMNS = [
    ("팀", lambda p, s, m: m.home_team_name if p["team"] == "home" else m.away_team_name),
    ("트랙", lambda p, s, m: p["track_id"]),
    ("이름", lambda p, s, m: p["display_name"] or ""),
    ("등번호", lambda p, s, m: "" if p["jersey_number"] is None else p["jersey_number"]),
    ("포지션", lambda p, s, m: "GK" if p["label"].endswith("_gk") else ""),
    ("출전(분)", lambda p, s, m: s["minutes_tracked"]),
    ("볼터치", lambda p, s, m: s["touches"]),
    ("점유시간(초)", lambda p, s, m: round(s["possession_s"], 1)),
    ("패스시도", lambda p, s, m: s["passes_attempted"]),
    ("패스성공", lambda p, s, m: s["passes_completed"]),
    ("패스실패", lambda p, s, m: s["passes_failed"]),
    ("패스성공률(%)", lambda p, s, m: s["pass_accuracy"] if s["pass_accuracy"] is not None else ""),
    ("전진패스", lambda p, s, m: s["forward_passes"]),
    ("키패스", lambda p, s, m: s["key_passes"]),
    ("받은패스", lambda p, s, m: s["passes_received"]),
    ("슈팅", lambda p, s, m: s["shots"]),
    ("유효슈팅", lambda p, s, m: s["shots_on_target"]),
    ("xG", lambda p, s, m: round(s["xg"], 2)),
    ("가로채기", lambda p, s, m: s["interceptions"]),
    ("볼탈취", lambda p, s, m: s["recoveries"]),
    ("볼뺏김", lambda p, s, m: s["dispossessed"]),
]


def export_csv(match: Match, view: Dict) -> str:
    buf = io.StringIO()
    w = csv.writer(buf)
    w.writerow([c[0] for c in CSV_COLUMNS])
    for p in view["players"]:
        if p["excluded"] or p["minor"]:
            continue
        w.writerow([fn(p, p["stats"], match) for _, fn in CSV_COLUMNS])
    return "﻿" + buf.getvalue()  # Excel 한글 깨짐 방지 BOM


def _event_text(e: Dict) -> str:
    d = e.get("detail") or {}
    if e["kind"] == "pass":
        kind = "크로스" if d.get("cross") else "패스"
        if e.get("success"):
            return f"{kind} 성공"
        return f"{kind} 실패 · " + {"out": "아웃", "intercepted": "차단"}.get(d.get("reason"), "기타")
    if e["kind"] == "shot":
        if d.get("goal"):
            return "골"
        return {"on_target": "유효 슈팅", "blocked": "슈팅 · 블록"}.get(d.get("outcome"), "슈팅 · 빗나감")
    return {"recovery": "볼 탈취", "set_piece": "세트피스"}.get(e["kind"], e["kind"])


def _clock_text(t: float) -> str:
    return f"{int(t // 60)}:{int(t % 60):02d}"


def export_rows(match: Match, view: Dict) -> Tuple[List[List], List[List]]:
    """엑셀 두 시트의 내용: 선수 기록, 이벤트 목록 (첫 줄은 제목)."""
    # 선수마다 찬·받은 패스·슈팅·볼 탈취 중 사람이 확인하거나 고친 수
    review: Dict[str, List[int]] = {}
    for e in view.get("events") or []:
        if e["kind"] not in ("pass", "shot", "recovery"):
            continue
        for tid in {e.get("player"), e.get("target")} - {None}:
            c = review.setdefault(tid, [0, 0])
            c[1] += 1
            if (e.get("edited") or e.get("manual")) and not (e.get("detail") or {}).get("recheck"):
                c[0] += 1
    head = [c[0] for c in CSV_COLUMNS]
    if view.get("period"):   # 전반·후반만 뽑아도 출전 시간은 경기 전체 추적값이다 — 표에 그렇게 적는다
        head = [h if h != "출전(분)" else "출전(분·경기 전체)" for h in head]
    players = [head + ["검수한 기록", "전체 기록"]]
    names = {}
    for p in view["players"]:
        team = match.home_team_name if p["team"] == "home" else match.away_team_name
        names[p["track_id"]] = p["display_name"] or f"{team} 선수"
        if p["excluded"] or p["minor"]:
            continue
        done, total = review.get(p["track_id"], [0, 0])
        players.append([fn(p, p["stats"], match) for _, fn in CSV_COLUMNS] + [done, total])
    events = [["시간", "초", "팀", "종류", "결과", "선수", "받은(가로챈) 선수", "거리(m)", "직접 고침"]]
    for e in sorted(view.get("events") or [], key=lambda x: x["t"]):
        if e["kind"] not in ("pass", "shot", "recovery"):
            continue
        d = e.get("detail") or {}
        events.append([_clock_text(e["t"]), round(e["t"], 1),
                       match.home_team_name if e["team"] == "home" else match.away_team_name,
                       {"pass": "패스", "shot": "슈팅", "recovery": "볼 탈취"}[e["kind"]], _event_text(e),
                       names.get(e.get("player"), ""), names.get(e.get("target"), "") if e.get("target") else "",
                       d.get("length_m", ""), "예" if e.get("edited") or e.get("manual") else ""])
    return players, events


def _xlsx_sheet(rows: List[List]) -> str:
    from xml.sax.saxutils import escape

    def col(i: int) -> str:
        s = ""
        i += 1
        while i:
            i, r = divmod(i - 1, 26)
            s = chr(65 + r) + s
        return s

    out = []
    for r, row in enumerate(rows, 1):
        cells = []
        for c, v in enumerate(row):
            ref = f"{col(c)}{r}"
            style = ' s="1"' if r == 1 else ""
            if isinstance(v, bool) or v is None or v == "":
                if v == "" or v is None:
                    continue
                v = str(v)
            if isinstance(v, (int, float)):
                cells.append(f'<c r="{ref}"{style}><v>{v}</v></c>')
            else:
                cells.append(f'<c r="{ref}"{style} t="inlineStr"><is><t xml:space="preserve">{escape(str(v))}</t></is></c>')
        out.append(f'<row r="{r}">{"".join(cells)}</row>')
    widths = "".join(f'<col min="{i + 1}" max="{i + 1}" width="{max(8, min(28, 2 + max(len(str(r[i])) * 1.8 for r in rows if i < len(r))))}" customWidth="1"/>'
                     for i in range(len(rows[0])))
    return ('<?xml version="1.0" encoding="UTF-8" standalone="yes"?>'
            '<worksheet xmlns="http://schemas.openxmlformats.org/spreadsheetml/2006/main">'
            '<sheetViews><sheetView workbookViewId="0"><pane ySplit="1" topLeftCell="A2" activePane="bottomLeft" state="frozen"/></sheetView></sheetViews>'
            f'<cols>{widths}</cols><sheetData>{"".join(out)}</sheetData></worksheet>')


def export_xlsx(match: Match, view: Dict) -> bytes:
    """선수 기록·이벤트 목록 두 시트짜리 엑셀 파일 (추가 라이브러리 없이 직접 만든다)."""
    import zipfile
    sheets = list(zip(("선수 기록", "이벤트 목록"), export_rows(match, view)))
    ns = "http://schemas.openxmlformats.org/"
    files = {
        "[Content_Types].xml": '<?xml version="1.0" encoding="UTF-8" standalone="yes"?>'
        f'<Types xmlns="{ns}package/2006/content-types"><Default Extension="rels" ContentType="application/vnd.openxmlformats-package.relationships+xml"/>'
        '<Default Extension="xml" ContentType="application/xml"/>'
        '<Override PartName="/xl/workbook.xml" ContentType="application/vnd.openxmlformats-officedocument.spreadsheetml.sheet.main+xml"/>'
        '<Override PartName="/xl/styles.xml" ContentType="application/vnd.openxmlformats-officedocument.spreadsheetml.styles+xml"/>'
        + "".join(f'<Override PartName="/xl/worksheets/sheet{i}.xml" ContentType="application/vnd.openxmlformats-officedocument.spreadsheetml.worksheet+xml"/>'
                  for i in range(1, len(sheets) + 1)) + "</Types>",
        "_rels/.rels": '<?xml version="1.0" encoding="UTF-8" standalone="yes"?>'
        f'<Relationships xmlns="{ns}package/2006/relationships"><Relationship Id="rId1" Type="{ns}officeDocument/2006/relationships/officeDocument" Target="xl/workbook.xml"/></Relationships>',
        "xl/workbook.xml": '<?xml version="1.0" encoding="UTF-8" standalone="yes"?>'
        f'<workbook xmlns="{ns}spreadsheetml/2006/main" xmlns:r="{ns}officeDocument/2006/relationships"><sheets>'
        + "".join(f'<sheet name="{n}" sheetId="{i}" r:id="rId{i}"/>' for i, (n, _) in enumerate(sheets, 1)) + "</sheets></workbook>",
        "xl/_rels/workbook.xml.rels": '<?xml version="1.0" encoding="UTF-8" standalone="yes"?>'
        f'<Relationships xmlns="{ns}package/2006/relationships">'
        + "".join(f'<Relationship Id="rId{i}" Type="{ns}officeDocument/2006/relationships/worksheet" Target="worksheets/sheet{i}.xml"/>'
                  for i in range(1, len(sheets) + 1))
        + f'<Relationship Id="rId{len(sheets) + 1}" Type="{ns}officeDocument/2006/relationships/styles" Target="styles.xml"/></Relationships>',
        "xl/styles.xml": '<?xml version="1.0" encoding="UTF-8" standalone="yes"?>'
        f'<styleSheet xmlns="{ns}spreadsheetml/2006/main"><fonts count="2"><font><sz val="11"/><name val="맑은 고딕"/></font>'
        '<font><b/><sz val="11"/><name val="맑은 고딕"/></font></fonts>'
        '<fills count="2"><fill><patternFill patternType="none"/></fill><fill><patternFill patternType="gray125"/></fill></fills>'
        '<borders count="1"><border/></borders><cellStyleXfs count="1"><xf/></cellStyleXfs>'
        '<cellXfs count="2"><xf fontId="0"/><xf fontId="1" applyFont="1"/></cellXfs></styleSheet>',
    }
    for i, (_, rows) in enumerate(sheets, 1):
        files[f"xl/worksheets/sheet{i}.xml"] = _xlsx_sheet(rows)
    buf = io.BytesIO()
    with zipfile.ZipFile(buf, "w", zipfile.ZIP_DEFLATED) as z:
        for name, text in files.items():
            z.writestr(name, text)
    return buf.getvalue()


def empty_player_stats() -> Dict:
    return finalize(empty_stats())
