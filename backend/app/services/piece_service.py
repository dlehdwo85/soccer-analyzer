"""경기 화면의 한 장면에서 넣은 이름을 '그 장면의 그 사람'에게만 붙인다 — 사람이 확인한 이름은 잠근다.

추적 조각(트랙) 하나가 처음부터 끝까지 같은 사람이라는 보장이 없다. 카메라가 돌거나 선수가 겹칠 때 상자가 다른
사람에게 옮겨 붙는다. 예전에는 이름을 조각 전체에 붙이고 뗐기 때문에:
- 한 장면에서 이름을 고치면 같은 조각의 다른 장면(맞게 넣어 둔 곳)의 이름까지 함께 바뀌었고,
- 같은 이름이 한 장면에 둘이라 '이 사람이 맞음'을 누르면, 몇 초 겹쳤을 뿐인 몇 분짜리 확인된 조각이 통째로 이름을 잃었다
  (3경기 2쿼터: 동재 384초, 국재 371초 등 9조각 — 넣은 이름이 계속 사라져 다시 넣어야 했다).

여기서는 조각을 자른다:
- 사람이 이름을 넣거나 확인한 장면(프레임)을 조각에 적어 둔다(anchors).
- 이미 확인된 조각의 이름을 한 장면에서 바꾸면, 그 장면이 든 '끊기지 않은 구간'(다른 확인 장면과의 중간까지)만 새 조각으로
  잘라 새 이름을 붙인다. 나머지 구간은 예전 이름 그대로 남는다.
- 같은 이름이 한 장면에 겹치면, 사람이 '이 사람이 맞음'으로 정했을 때 겹친 구간만 잘라 이름을 뺀다.
자른 조각은 새 track_id(P402_2 …)의 MatchPlayer 행이 되고, 화면 상자(overlay)·이벤트·출전 시간이 프레임 수에 맞춰 나뉜다.
"""

from __future__ import annotations

import bisect
import json
from typing import Dict, List, Optional, Set, Tuple

from sqlalchemy.orm import Session

from app.models import Match, MatchEvent, MatchPlayer
from app.services.result_service import _heads, _loads, pack_overlay
from app.services.roster_service import OVERLAP_TOL_S, _detach_piece, _overlay
from app.vision.stats import BALL_KEYS, METRIC_SUM_KEYS, SUM_KEYS

RUN_GAP_S = 1.0        # 상자가 이만큼 넘게 사라졌다 다시 나타나면 다른 구간(그 사이 사람이 바뀌었을 수 있다)
SAME_SCENE_S = 1.5     # 이 안의 두 확인 장면은 같은 장면(다시 누른 것)
MIN_REST_S = 1.0       # 자르고 남는 쪽이 이보다 짧으면 자르지 않고 조각 전체를 다룬다


class NameClash(Exception):
    """같은 이름으로 확인된 다른 조각이 같은 장면에 함께 보인다."""

    def __init__(self, name: str, t0: float, t1: float):
        super().__init__(name)
        self.name, self.t0, self.t1 = name, t0, t1


def anchors(r: MatchPlayer) -> List[List]:
    try:
        v = json.loads(r.anchors_json or "[]")
    except ValueError:
        return []
    return [a for a in v if isinstance(a, list) and len(a) == 2 and isinstance(a[0], int)]


class Scene:
    """한 경기의 조각·화면 상자를 함께 다룬다. 조각을 자르면 save()가 상자 데이터를 다시 저장한다."""

    def __init__(self, db: Session, match: Match):
        self.db, self.match = db, match
        self.overlay = _overlay(match)
        if self.overlay is None:
            raise ValueError("영상 위치 데이터가 없습니다")
        self.tracks: Dict[str, List[List]] = self.overlay.setdefault("tracks", {})
        self.step = float(self.overlay.get("step") or 0) or 1.0
        self.start = float(self.overlay.get("start_s") or 0)
        self.dirty = False

    # ── 프레임 ──
    def frame(self, at_s: float) -> int:
        return int(round((at_s - self.start) / self.step))

    def ks(self, tid: str) -> List[int]:
        return [x[0] for x in self.tracks.get(tid, [])]

    def nearest(self, tid: str, k: int) -> int:
        ks = self.ks(tid)
        if not ks:
            raise ValueError("이 조각은 영상 위치 데이터가 없습니다")
        i = bisect.bisect_left(ks, k)
        return min((c for c in (ks[max(i - 1, 0)], ks[min(i, len(ks) - 1)])), key=lambda c: abs(c - k))

    def _same(self) -> int:
        return int(round(SAME_SCENE_S / self.step))

    def set_anchor(self, r: MatchPlayer, k: int, name: str) -> None:
        """이 조각을 이 장면에서 사람이 이 이름으로 확인했다."""
        k = self.nearest(r.track_id, k)
        keep = [a for a in anchors(r) if abs(a[0] - k) > self._same()]
        r.anchors_json = json.dumps(sorted(keep + [[k, name]]), ensure_ascii=False)

    def scope(self, r: MatchPlayer, k: int) -> Set[int]:
        """프레임 k가 든 끊기지 않은 구간. 그 구간에 사람이 확인한 다른 장면이 있으면 그 장면과의 중간까지만."""
        ks = self.ks(r.track_id)
        k = self.nearest(r.track_id, k)
        i = ks.index(k)
        gap = RUN_GAP_S / self.step
        lo = i
        while lo > 0 and ks[lo] - ks[lo - 1] <= gap:
            lo -= 1
        hi = i
        while hi < len(ks) - 1 and ks[hi + 1] - ks[hi] <= gap:
            hi += 1
        k_lo, k_hi = ks[lo], ks[hi]
        for j, _name in anchors(r):
            if abs(j - k) <= self._same() or not (k_lo <= j <= k_hi):
                continue
            if j < k:
                k_lo = max(k_lo, (j + k) // 2 + 1)
            else:
                k_hi = min(k_hi, (j + k) // 2)
        return {x for x in ks if k_lo <= x <= k_hi}

    # ── 자르기 ──
    def split(self, r: MatchPlayer, frames: Set[int]) -> MatchPlayer:
        """조각 r에서 frames를 새 조각으로 떼어 낸다(이름 없음, 어디에도 묶이지 않음). r은 이름·묶음 그대로 남는다."""
        old = self.tracks.get(r.track_id, [])
        moved = [x for x in old if x[0] in frames]
        kept = [x for x in old if x[0] not in frames]
        if not moved or not kept:
            raise ValueError("자를 구간이 조각 전체이거나 비어 있습니다")
        taken = {t for (t,) in self.db.query(MatchPlayer.track_id).filter(MatchPlayer.match_id == self.match.id).all()}
        root = r.track_id.split("_")[0]
        n = 2
        while f"{root}_{n}" in taken or f"{root}_{n}" in self.tracks:
            n += 1
        new_id = f"{root}_{n}"
        st = _loads(r.stats_json, {}) or {}

        def part(rows: List[List], ball: bool) -> Dict:
            f = len(rows) / len(old)
            out = dict(st)
            for key in SUM_KEYS + METRIC_SUM_KEYS:
                if key in BALL_KEYS or key == "pass_length_sum":
                    if not ball and key in out:
                        out[key] = 0          # 볼 기록은 볼 때 이벤트에서 다시 센다(이벤트는 아래에서 시간에 맞춰 옮긴다)
                elif isinstance(out.get(key), (int, float)):
                    out[key] = round(out[key] * f, 3)
            out["first_seen_s"], out["last_seen_s"] = round(rows[0][0] * self.step, 3), round(rows[-1][0] * self.step, 3)
            return out

        mine = [a for a in anchors(r) if a[0] in frames]
        new = MatchPlayer(match_id=self.match.id, track_id=new_id, team=r.team, label=r.label, color_hex=r.color_hex,
                          thumbnail=r.thumbnail, minor=False, excluded=bool(r.excluded),
                          stats_json=json.dumps(dict(part(moved, False), split_from=r.track_id)),
                          anchors_json=json.dumps(mine, ensure_ascii=False) if mine else None)
        r.stats_json = json.dumps(part(kept, True))
        rest = [a for a in anchors(r) if a[0] not in frames]
        r.anchors_json = json.dumps(rest, ensure_ascii=False) if rest else None
        self.db.add(new)
        # 이벤트: 그 시각에 이 조각이 보인 프레임이 떼어 낸 쪽이면 새 조각의 이벤트
        ks = [x[0] for x in old]

        def moved_at(t: Optional[float]) -> bool:
            if t is None:
                return False
            k = int(round(t / self.step))
            i = bisect.bisect_left(ks, k)
            near = min((c for c in (ks[max(i - 1, 0)], ks[min(i, len(ks) - 1)])), key=lambda c: abs(c - k))
            return near in frames

        for e in self.db.query(MatchEvent).filter(MatchEvent.match_id == self.match.id,
                                                  (MatchEvent.player == r.track_id) | (MatchEvent.target == r.track_id)).all():
            if e.player == r.track_id and moved_at(e.t):
                e.player = new_id
            if e.target == r.track_id and moved_at(e.t_end if e.t_end is not None else e.t):
                e.target = new_id
        self.tracks[r.track_id], self.tracks[new_id] = kept, moved
        self.dirty = True
        self.db.flush()
        return new

    def detach(self, p: MatchPlayer) -> None:
        """조각 p를 그 선수 묶음에서 떼어 이름 없는 조각으로 만든다. 묶음의 나머지는 이름을 지킨다."""
        rows = self.db.query(MatchPlayer).filter(MatchPlayer.match_id == self.match.id).all()
        if not p.merged_into:
            kids = [x for x in rows if x.merged_into == p.track_id]
            if any(not x.auto_merged for x in kids):
                _detach_piece(self.db, self.match.id, p, rows)      # 가장 오래 보인 확인된 조각이 이름을 이어받는다
            else:
                for x in kids:                                      # 추정으로만 붙어 있던 조각은 풀어 준다
                    x.merged_into, x.auto_merged, x.display_name, x.jersey_number = None, False, None, None
        p.merged_into, p.auto_merged, p.display_name, p.jersey_number = None, False, None, None
        self.db.flush()

    def save(self) -> bool:
        if self.dirty:
            self.match.overlay_gz = pack_overlay(self.overlay)
            self.dirty = False
            return True
        return False

    # ── 장면에서 이름 넣기 ──
    def _state(self, p: MatchPlayer) -> Tuple[Optional[str], bool]:
        """(지금 이름, 사람이 확인한 연결인지)"""
        rows = self.db.query(MatchPlayer).filter(MatchPlayer.match_id == self.match.id).all()
        by_id = {r.track_id: r for r in rows}
        head = by_id[_heads(rows)[p.track_id]]
        name = head.display_name if not head.excluded else None
        return name, bool(name) and (p is head or not p.auto_merged)

    def scoped(self, p: MatchPlayer, k: int) -> MatchPlayer:
        """확인된 조각 p에서 프레임 k의 구간만 따로 다룰 조각으로 만든다(자르거나, 구간이 조각 전체면 묶음에서 뗀다).
        돌려준 조각은 이름 없이 따로 떨어져 있다."""
        sc = self.scope(p, k)
        if (len(self.ks(p.track_id)) - len(sc)) * self.step >= MIN_REST_S:
            return self.split(p, sc)
        self.detach(p)
        p.anchors_json = None
        return p

    def clashes(self, frames: Set[int], name: str, team: str, skip: MatchPlayer) -> List[Tuple[MatchPlayer, int, int]]:
        """frames와 같은 장면에 함께 보이는, name으로 확인된 다른 조각 [(조각, 겹침 첫 프레임, 끝 프레임)]."""
        rows = self.db.query(MatchPlayer).filter(MatchPlayer.match_id == self.match.id).all()
        by_id = {r.track_id: r for r in rows}
        heads = _heads(rows)
        out = []
        for y in rows:
            h = by_id[heads[y.track_id]]
            if y is skip or h.excluded or y.excluded or h.team != team or h.display_name != name:
                continue
            if y is not h and y.auto_merged:
                continue
            co = frames & set(self.ks(y.track_id))
            if len(co) * self.step > OVERLAP_TOL_S:
                out.append((y, min(co), max(co)))
        return out

    def prepare_name(self, p: MatchPlayer, at_s: float, name: str, force: bool) -> Tuple[MatchPlayer, Dict]:
        """장면(at_s)의 조각 p에 name을 넣기 전 준비. 돌려준 조각에 이름을 넣으면 된다.
        - p가 이미 다른 이름으로 확인돼 있으면 이 장면의 구간만 떼어 낸다(나머지 구간의 이름은 그대로).
        - name으로 확인된 다른 조각이 같은 장면에 함께 보이면 NameClash. force면 그 조각의 겹친 구간만 잘라 이름을 뺀다."""
        k = self.nearest(p.track_id, self.frame(at_s))
        if abs(k - self.frame(at_s)) * self.step > 3.0:
            raise ValueError("이 장면에는 그 상자가 없습니다. 화면을 새로 고쳐 주세요.")
        cur, confirmed = self._state(p)
        if confirmed and cur == name:
            self.set_anchor(p, k, name)
            return p, {"same": True, "cut": []}
        renaming = confirmed
        frames = self.scope(p, k) if renaming else set(self.ks(p.track_id))
        hits = self.clashes(frames, name, p.team, p)
        if hits and not force:
            lo, hi = min(h[1] for h in hits), max(h[2] for h in hits)
            raise NameClash(name, self.start + lo * self.step, self.start + hi * self.step)
        target = self.scoped(p, k) if renaming else p
        cut = self.cut(hits)
        self.set_anchor(target, k, name)
        return target, {"same": False, "cut": cut}

    def cut(self, hits: List[Tuple[MatchPlayer, int, int]]) -> List[str]:
        """겹친 조각마다 겹친 구간만 잘라 이름 없는 조각으로 만든다(구간이 조각 거의 전체면 조각째 이름을 뺀다)."""
        out = []
        for y, lo, hi in hits:
            yk = self.ks(y.track_id)
            seg = {x for x in yk if lo <= x <= hi}
            if (len(yk) - len(seg)) * self.step >= MIN_REST_S:
                out.append(self.split(y, seg).track_id)
            else:
                self.detach(y)
                y.anchors_json = None
                out.append(y.track_id)
        return out

    def isolate(self, p: MatchPlayer, k: int) -> MatchPlayer:
        """확인된 조각 p에서 프레임 k의 구간만 따로 떼되, 같은 선수의 확인된 조각으로 남긴다(이름 맞바꾸기용)."""
        _name, confirmed = self._state(p)
        if not confirmed:
            return p
        sc = self.scope(p, self.nearest(p.track_id, k))
        if (len(self.ks(p.track_id)) - len(sc)) * self.step < MIN_REST_S:
            return p
        new = self.split(p, sc)
        rows = self.db.query(MatchPlayer).filter(MatchPlayer.match_id == self.match.id).all()
        new.merged_into, new.auto_merged = _heads(rows)[p.track_id], False
        self.db.flush()
        return new
