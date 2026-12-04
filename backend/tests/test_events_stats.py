
import pytest

from app.vision.events import EventConfig, Frame, PlayerObs, detect_events
from app.vision.simulate import simulate_match
from app.vision.stats import (
    add_event_stats, compute_player_stats, empty_stats, finalize, merge_player_stats,
    pass_network, possession_timeline, presence_stats, team_stats,
)

R = 1.6


def _frames(duration, fps, players_fn, ball_fn):
    out = []
    n = int(duration * fps) + 1
    for i in range(n):
        t = round(i / fps, 3)
        ps = [PlayerObs(tid, team, x, y, R, 1.0) for tid, team, x, y in players_fn(t)]
        out.append(Frame(t, ps, ball_fn(t)))
    return out


def _lerp(a, b, f):
    return (a[0] + (b[0] - a[0]) * f, a[1] + (b[1] - a[1]) * f)


def test_simple_pass_between_teammates():
    a, b = (40.0, 30.0), (60.0, 30.0)

    def players(t):
        return [("H1", "home", *a), ("H2", "home", *b), ("A1", "away", 50.0, 50.0), ("A2", "away", 80.0, 40.0)]

    def ball(t):
        if t < 2.0:
            return (a[0] + 0.5, a[1])
        if t < 3.0:  # 20m를 1초에 (20 m/s)
            return _lerp((a[0] + 0.5, a[1]), (b[0] - 0.5, b[1]), t - 2.0)
        return (b[0] - 0.5, b[1])

    events, spells, _ = detect_events(_frames(5, 5, players, ball), EventConfig())
    passes = [e for e in events if e.kind == "pass"]
    assert len(passes) == 1
    p = passes[0]
    assert (p.player, p.target, p.success) == ("H1", "H2", True)
    assert p.detail["length_m"] == pytest.approx(19, abs=1.5)
    assert p.detail["forward"] is True   # 홈팀이 오른쪽으로 공격 (평균 x가 더 작음)
    assert [s.tid for s in spells] == ["H1", "H2"]


def test_interception_and_tackle():
    def players(t):
        a2 = (55.0, 30.0) if t < 5 else (60.5, 30.0)
        return [("H1", "home", 40.0, 30.0), ("H2", "home", 70.0, 30.0), ("A1", "away", 55.0, 30.0 if t < 3 else 31.0),
                ("A2", "away", *a2)]

    def ball(t):
        if t < 1.0:
            return (40.5, 30.0)
        if t < 2.0:  # H1이 H2에게 찼지만 A1이 중간에서 끊음
            return _lerp((40.5, 30.0), (54.6, 30.0), t - 1.0)
        return (54.6, 30.0) if t < 3 else (54.6, 31.0)

    events, _, _ = detect_events(_frames(4, 5, players, ball), EventConfig())
    fails = [e for e in events if e.kind == "pass"]
    assert len(fails) == 1 and fails[0].success is False
    assert fails[0].detail["reason"] == "intercepted" and fails[0].target == "A1"

    # 몸싸움으로 빼앗기 (공이 날지 않음)
    def players2(t):
        return [("H1", "home", 40.0 + t, 30.0), ("A1", "away", 41.6 + t if t >= 2 else 45.0, 30.0)]

    def ball2(t):
        return (40.5 + t, 30.0) if t < 2.0 else (41.4 + t, 30.0)

    ev2, _, _ = detect_events(_frames(4, 5, players2, ball2), EventConfig())
    rec = [e for e in ev2 if e.kind == "recovery"]
    assert len(rec) == 1 and (rec[0].player, rec[0].target) == ("A1", "H1")
    assert not [e for e in ev2 if e.kind == "pass"]


def test_shot_on_target_and_off_target():
    def make(aim_y):
        def players(t):
            return [("H9", "home", 85.0, 34.0), ("H2", "home", 30.0, 30.0), ("A1", "away", 104.0, 34.0),
                    ("A5", "away", 70.0, 30.0)]

        def ball(t):
            if t < 1.0:
                return (85.5, 34.0)
            f = min(1.0, (t - 1.0) / 1.0)  # 1초에 골라인 도달 (~20m/s)
            return _lerp((85.5, 34.0), (105.5, aim_y), f)
        return players, ball

    on, _, _ = detect_events(_frames(3, 5, *make(35.5)), EventConfig())
    shots = [e for e in on if e.kind == "shot"]
    assert len(shots) == 1 and shots[0].success is True and shots[0].detail["outcome"] == "on_target"

    off, _, _ = detect_events(_frames(3, 5, *make(40.5)), EventConfig())
    shots = [e for e in off if e.kind == "shot"]
    assert len(shots) == 1 and shots[0].success is False
    assert not [e for e in off if e.kind == "pass"]


def test_long_unknown_gap_creates_no_guess():
    def players(t):
        return [("H1", "home", 40.0, 30.0), ("A1", "away", 70.0, 30.0)]

    def ball(t):
        if t < 1:
            return (40.5, 30.0)
        if t < 5:
            return None          # 4초 동안 공 미검출
        return (69.5, 30.0)

    ev, _, _ = detect_events(_frames(7, 5, players, ball), EventConfig())
    assert not [e for e in ev if e.kind in ("pass", "recovery")]
    assert len([e for e in ev if e.kind == "possession"]) == 2


def test_attack_direction_override_and_halftime():
    def players(t):
        return [("H1", "home", 80.0, 30.0), ("A1", "away", 20.0, 30.0)]

    frames = _frames(10, 2, players, lambda t: None)
    from app.vision.events import attack_dir, resolve_attack_direction
    cfg = EventConfig(halftime_s=5)
    d = resolve_attack_direction(frames, cfg)
    assert attack_dir(d, "home", 1, cfg) == -1 and attack_dir(d, "home", 6, cfg) == 1
    cfg2 = EventConfig(home_attacks="right")
    d2 = resolve_attack_direction(frames, cfg2)
    assert attack_dir(d2, "home", 1, cfg2) == 1


@pytest.mark.parametrize("seed", [11, 12])
def test_detector_accuracy_on_simulated_match(seed):
    sim = simulate_match(duration_s=900, seed=seed)
    events, _, _ = detect_events(sim.frames, EventConfig(length=sim.length, width=sim.width))

    def score(kind):
        det = [e for e in events if e.kind == kind]
        truth = [e for e in sim.truth if e.kind == kind]
        used, tp, ok = set(), 0, 0
        for te in truth:
            m = [i for i, de in enumerate(det) if i not in used and de.player == te.player and abs(de.t - te.t) <= 1.0]
            if m:
                i = min(m, key=lambda i: abs(det[i].t - te.t))
                used.add(i)
                tp += 1
                ok += det[i].success == te.success
        return tp / max(1, len(truth)), tp / max(1, len(det)), ok / max(1, tp)

    poss = score("possession")
    passes = score("pass")
    shots = score("shot")
    assert poss[0] >= 0.95 and poss[1] >= 0.95
    assert passes[0] >= 0.93 and passes[1] >= 0.93 and passes[2] >= 0.95
    assert shots[0] >= 0.6 and shots[1] >= 0.8
    rec = score("recovery")
    assert rec[0] >= 0.7


def test_presence_stats_time_and_average_position():
    pts = [(i * 0.2, 52.5, 34.0, 1.0) for i in range(101)]  # 20초 동안 센터서클
    st = presence_stats(pts, 105, 68)
    assert st["seconds_tracked"] == pytest.approx(20, abs=0.01)
    fin = finalize(st)
    assert fin["avg_x"] == pytest.approx(0.5) and fin["avg_y"] == pytest.approx(0.5)
    assert fin["minutes_tracked"] == pytest.approx(0.3, abs=0.01)
    # 추적이 끊긴 구간은 출전 시간에 넣지 않는다
    gap = [(0, 10.0, 10.0, 1.0), (1, 10.0, 10.0, 1.0), (10, 10.0, 10.0, 1.0), (11, 10.0, 10.0, 1.0)]
    assert presence_stats(gap, 105, 68)["seconds_tracked"] == pytest.approx(2)
    assert "distance_m" not in st and "heat" not in st


def test_merge_is_additive():
    a = presence_stats([(i, i * 3.0, 10.0, 1.0) for i in range(10)], 105, 68)
    b = presence_stats([(20 + i, 50 + i * 4.0, 10.0, 1.0) for i in range(10)], 105, 68)
    a["touches"], b["touches"] = 3, 4
    a["xg"], b["xg"] = 0.25, 0.5
    m = merge_player_stats([a, b])
    assert m["seconds_tracked"] == pytest.approx(a["seconds_tracked"] + b["seconds_tracked"])
    assert m["touches"] == 7 and m["xg"] == pytest.approx(0.75)
    assert m["first_seen_s"] == 0 and m["last_seen_s"] == 29


def test_key_pass_counts_pass_followed_by_receiver_shot():
    from app.vision.events import Event
    ev = [
        Event("pass", 10, "home", "A", t_end=11, target="B", success=True, detail={"length_m": 12}),
        Event("shot", 14, "home", "B", success=True, detail={"outcome": "on_target", "xg": 0.3}),
        Event("pass", 30, "home", "A", t_end=31, target="C", success=True),
        Event("recovery", 33, "away", "X", target="C"),
        Event("shot", 35, "home", "C", success=False, detail={"outcome": "off_target"}),   # 중간에 뺏김 → 키패스 아님
        Event("pass", 50, "home", "D", t_end=51, target="B", success=True),
        Event("shot", 70, "home", "B", success=False, detail={"outcome": "off_target"}),   # 너무 늦음
    ]
    st = {}
    add_event_stats(st, ev)
    assert st["A"]["key_passes"] == 1 and st["D"]["key_passes"] == 0
    assert st["B"]["shots"] == 2 and st["B"]["xg"] == pytest.approx(0.3)


def test_full_stats_pipeline_on_simulation():
    sim = simulate_match(duration_s=600, seed=5)
    events, spells, _ = detect_events(sim.frames, EventConfig(length=sim.length, width=sim.width))
    ps = compute_player_stats(sim.frames, events, sim.length, sim.width)
    assert len(ps) == 22
    ts = team_stats(ps, spells)
    assert ts["home"]["possession_pct"] + ts["away"]["possession_pct"] == pytest.approx(100, abs=0.2)
    total_pass = sum(1 for e in events if e.kind == "pass")
    assert ts["home"]["passes_attempted"] + ts["away"]["passes_attempted"] == total_pass
    fin = finalize(ps["H7"])
    assert fin["passes_attempted"] == fin["passes_completed"] + fin["passes_failed"]
    assert 0 <= fin["avg_x"] <= 1 and fin["minutes_tracked"] > 9
    # 골키퍼 평균 위치는 자기 골문 근처
    gk = finalize(ps["H1"])
    assert min(gk["avg_x"], 1 - gk["avg_x"]) < 0.2
    assert ts["home"]["key_passes"] + ts["away"]["key_passes"] >= 1
    net = pass_network(events, ps)
    assert net["home"]["nodes"] and net["home"]["edges"]
    tl = possession_timeline(spells, sim.duration_s)
    assert len(tl) == 10 and all(b["home_pct"] is None or 0 <= b["home_pct"] <= 100 for b in tl)


def test_event_stats_counts():
    from app.vision.events import Event
    st = {}
    add_event_stats(st, [
        Event("possession", 0, "home", "H1", t_end=2),
        Event("pass", 2, "home", "H1", target="H2", success=True, detail={"length_m": 10, "forward": True}),
        Event("pass", 5, "home", "H2", target="A1", success=False, detail={"reason": "intercepted"}),
        Event("recovery", 8, "away", "A2", target="H1"),
        Event("shot", 9, "away", "A2", success=True, detail={"outcome": "on_target"}),
    ])
    assert st["H1"]["passes_completed"] == 1 and st["H1"]["dispossessed"] == 1 and st["H1"]["possession_s"] == 2
    assert st["H2"]["passes_received"] == 1 and st["H2"]["passes_failed"] == 1
    assert st["A1"]["interceptions"] == 1
    assert st["A2"]["recoveries"] == 1 and st["A2"]["shots_on_target"] == 1
    assert finalize(st["H2"])["pass_accuracy"] == 0.0
    assert finalize(empty_stats())["pass_accuracy"] is None


def test_set_piece_corner_detected_after_still_ball():
    corner = (0.6, 0.6)
    recv = (19.5, 10.0)

    def players(t):
        h1 = (1.2, 1.2) if t >= 2.0 else (6.0, 6.0)      # 2초부터 코너로 걸어와 선다
        return [("H1", "home", *h1), ("H2", "home", 20.0, 10.0), ("A1", "away", 50.0, 30.0), ("A2", "away", 80.0, 40.0)]

    def ball(t):
        if t < 3.0:
            return corner                                 # 공이 코너에 멈춰 있다
        if t < 4.0:
            return _lerp(corner, recv, t - 3.0)           # 코너킥
        return recv

    frames = _frames(7, 5, players, ball)
    events, spells, _ = detect_events(frames, EventConfig(calibrated=True))
    sps = [e for e in events if e.kind == "set_piece"]
    assert [(e.player, e.detail["type"]) for e in sps] == [("H1", "corner")]
    assert sps[0].detail["still_s"] >= 0.7
    st = compute_player_stats(frames, events, 105.0, 68.0)
    ts = team_stats(st, spells)
    assert (ts["home"]["corners"], ts["home"]["set_pieces"], ts["away"]["set_pieces"]) == (1, 1, 0)

    # 보정이 없으면 위치를 믿지 않으므로 종류 없이 '재개'로만 센다
    events_u, _, _ = detect_events(frames, EventConfig(calibrated=False))
    sps_u = [e for e in events_u if e.kind == "set_piece"]
    assert [e.detail["type"] for e in sps_u] == ["restart"]


def test_set_piece_free_kick_and_throw_in_by_location():
    def scenario(spot):
        def players(t):
            a1 = (spot[0] + 0.8, spot[1] + 0.8) if t >= 2.0 else (spot[0] + 8, spot[1] + 8)
            return [("A1", "away", *a1), ("A2", "away", 70.0, 34.0), ("H1", "home", 30.0, 34.0), ("H2", "home", 20.0, 20.0)]

        def ball(t):
            if t < 3.0:
                return spot
            if t < 4.0:
                return _lerp(spot, (70.0, 34.0), t - 3.0)
            return (70.0, 34.0)
        events, _, _ = detect_events(_frames(7, 5, players, ball), EventConfig(calibrated=True))
        return [(e.player, e.detail["type"]) for e in events if e.kind == "set_piece"]

    assert scenario((50.0, 30.0)) == [("A1", "free_kick")]
    assert scenario((50.0, 0.8)) == [("A1", "throw_in")]


def test_possession_timeline_spell_past_duration_terminates():
    """점유 구간이 경기 길이를 넘어도(반올림 차이) 끝나야 한다 — 예전에는 무한 반복에 빠졌다."""
    from app.vision.events import Spell
    sp = [Spell("H1", "home", 590.0, 600.4, 0, 0, 0, 0, 1.0), Spell("A1", "away", 10.0, 70.0, 0, 0, 0, 0, 1.0)]
    out = possession_timeline(sp, 600.0)
    assert out and out[-1]["home_pct"] == 100.0
    assert [b["home_pct"] for b in out[:3]] == [0.0, 0.0, None]  # 10~70초 원정 점유는 두 구간에 걸친다


def test_possession_timeline_fractional_bin_boundaries_terminate():
    """구간 길이가 소수(경기 길이/10)일 때 경계에 걸친 점유도 끝나고, 시간 합이 보존돼야 한다."""
    from app.vision.events import Spell
    dur = 1268.3
    bin_s = max(60.0, dur / 10)
    sp = [Spell("H1", "home", 3 * bin_s, 3 * bin_s + 5.0, 0, 0, 0, 0, 1.0),
          Spell("A1", "away", 2 * bin_s - 1.0, 2 * bin_s + 1.0, 0, 0, 0, 0, 1.0)]
    out = possession_timeline(sp, dur)
    assert len(out) == 10
    assert out[3]["home_pct"] == 100.0
    assert out[1]["home_pct"] == 0.0 and out[2]["home_pct"] == 0.0


def test_fit_to_extents_rescales_positions_but_keeps_meters():
    from app.vision.events import Frame, PlayerObs, fit_to_extents
    # 카메라가 돌아 경기장이 가로 2배로 늘어난 좌표 (0~210)
    frames = [Frame(t, [PlayerObs(f"P{i}", "home", i * 210 / 99, 34.0 + (i % 5), 2.0, 0.5) for i in range(100)],
                    (105.0, 34.0)) for t in range(3)]
    out = fit_to_extents(frames, 105.0, 68.0)
    xs = [p.x for p in out[0].players]
    assert min(xs) < 5 and 100 < max(xs) < 110
    p0, q0 = frames[0].players[10], out[0].players[10]
    assert abs((p0.r * p0.s) - (q0.r * q0.s)) < 1e-9      # 실제 거리(m)는 그대로
    assert abs(out[0].ball[0] - 52.5) < 3
    assert all(type(p.x) is float and type(p.s) is float for p in out[0].players)   # JSON으로 저장 가능해야 한다


def test_find_kickoff_reads_halves_and_direction():
    from app.vision.events import Frame, PlayerObs, find_kickoff
    def frame(t, home_xs, away_xs):
        ps = [PlayerObs(f"H{i}", "home", x, 30.0, 2.0) for i, x in enumerate(home_xs)]
        ps += [PlayerObs(f"A{i}", "away", x, 30.0, 2.0) for i, x in enumerate(away_xs)]
        return Frame(t, ps, None)
    mixed = frame(0.0, [20, 60, 40, 80, 30], [25, 70, 45, 85, 50])
    kick = frame(5.0, [10, 20, 30, 40, 50], [55, 65, 75, 85, 95])     # 홈이 왼쪽 진영 → 오른쪽으로 공격
    k = find_kickoff([mixed, kick], 0, 10)
    assert k and k["t"] == 5.0 and k["home_dir"] == 1 and k["sep"] == 1.0
    assert find_kickoff([mixed], 0, 10) is None


def test_scoreboard_left_team_from_kickoff():
    from app.vision.pipeline import scoreboard_left_team
    # 자막 오른쪽 숫자가 올랐고, 그 뒤 킥오프 직후 홈이 공을 잡았다 → 홈이 실점 → 원정 골 → 오른쪽 = 원정 → 왼쪽 = 홈
    ev = [{"kind": "possession", "t": 101.0, "team": "home", "player": "P1"}]
    assert scoreboard_left_team([{"t": 100.0, "after_goal": 80.0, "goal_side": "right", "home_dir": 1}], ev) == "home"
    # 같은 상황에서 원정이 킥오프했다면 → 홈 골인데 오른쪽 → 왼쪽 = 원정
    ev2 = [{"kind": "possession", "t": 101.0, "team": "away", "player": "P2"}]
    assert scoreboard_left_team([{"t": 100.0, "after_goal": 80.0, "goal_side": "right", "home_dir": 1}], ev2) == "away"


def test_contested_dribble_keeps_possession():
    from app.vision.events import EventConfig, Spell, merge_same_player
    cfg = EventConfig()
    a1 = Spell("P1", "home", 10.0, 12.0, 50, 30, 52, 30)
    opp = Spell("P9", "away", 12.2, 12.7, 52, 30, 52.5, 30)    # 0.5초 상대 발에 맞음
    a2 = Spell("P1", "home", 12.9, 15.0, 53, 30, 58, 31)
    out = merge_same_player([a1, opp, a2], cfg)
    assert len(out) == 1 and out[0].tid == "P1" and out[0].contested == 1 and out[0].t1 == 15.0
    # 상대가 오래(1.5초) 가지고 있었으면 경합이 아니라 진짜 뺏긴 것
    opp_long = Spell("P9", "away", 12.2, 13.7, 52, 30, 52.5, 30)
    a3 = Spell("P1", "home", 13.9, 15.0, 53, 30, 58, 31)
    assert len(merge_same_player([a1, opp_long, a3], cfg)) == 3


def test_shot_found_when_ball_crossed_line_before_possession_ended():
    """바모스전 2쿼터 8:39: 골문 바로 앞에서 찬 공이 라인을 넘은 뒤까지 공을 가진 것으로 잡혀,
    그 뒤 0.4초 속도(느림)로는 슈팅이 안 됐다 → 라인을 빠르게 넘어 머문 공은 슈팅(유효 아님)."""
    from app.vision.events import Spell, _BallIndex, _shot_check

    def index(path):
        return _BallIndex([Frame(t, [], b) for t, b in path])

    base = [(0.0, (98.0, 34.0)), (0.2, (100.0, 34.0)), (0.4, (102.0, 34.0)), (0.6, (103.8, 34.0)),
            (0.8, (105.9, 33.5)), (1.0, (107.5, 33.2))]
    after = [(1.2, (104.8, 34.0)), (1.4, (107.5, 33.2)), (1.6, (107.5, 33.2)), (2.0, (107.5, 33.2))]
    spell = Spell("A18", "away", 0.0, 1.2, 98.0, 34.0, 104.8, 34.0)
    cfg = EventConfig()
    shot = _shot_check(spell, index(base + after), cfg, 1)
    assert shot is not None and shot["outcome"] == "off_target" and shot["speed_ms"] >= 9

    # 골문에서 먼 곳(측면)으로 나간 공·천천히 굴러 나간 공·경계를 못 믿는 영상은 슈팅이 아니다
    wide = [(t, (x, 50.0)) for t, (x, _) in base + after]
    assert _shot_check(Spell("A18", "away", 0.0, 1.2, 98.0, 50.0, 104.8, 50.0), index(wide), cfg, 1) is None
    slow = [(i * 0.2, (103.0 + 0.6 * i, 34.0)) for i in range(12)]
    assert _shot_check(Spell("A18", "away", 0.0, 1.2, 103.0, 34.0, 106.6, 34.0), index(slow), cfg, 1) is None
    # 라인을 넘기 전에 다음 선수가 받았으면 슈팅이 아니다
    assert _shot_check(spell, index(base + after), cfg, 1, next_t0=1.25) is not None   # 넘은 뒤 받음 → 슈팅
    from app.vision.events import _shot_over_line
    early = Spell("A18", "away", 0.0, 0.5, 98.0, 34.0, 102.0, 34.0)
    assert _shot_over_line(early, index(base + after), cfg, 1) is not None
    assert _shot_over_line(early, index(base + after), cfg, 1, next_t0=0.7) is None      # 넘기 전에 받음
    cfg_moving = EventConfig()
    cfg_moving.trust_bounds = False
    assert _shot_check(spell, index(base + after), cfg_moving, 1) is None
    # 카메라가 움직여도 경기장 선 인식으로 위치(m)를 알면 판정한다 (바모스전 2쿼터: 정밀 판정 전·카메라 이동)
    cfg_moving.metric_positions = True
    assert _shot_check(spell, index(base + after), cfg_moving, 1) is not None


def test_wide_kick_is_cross_not_shot():
    from app.vision.events import EventConfig, Spell, _is_cross
    cfg = EventConfig()
    shot = {"goal_x": 105.0, "goal_y": 34.0, "half": 3.66, "y_cross": None, "speed_ms": 15}
    wing = Spell("P1", "home", 0, 1, 95, 3, 97, 4)                  # 측면 끝에서 골문 앞으로
    mate = Spell("P2", "home", 2.0, 2.5, 100, 33, 100, 33)
    assert _is_cross(wing, mate, cfg, shot)
    box = Spell("P1", "home", 0, 1, 90, 30, 92, 30)                 # 박스 안 정면
    assert not _is_cross(box, None, cfg, {**shot, "y_cross": 33.0})
    # 측면이지만 골문 안쪽으로 향했고 받은 사람이 없으면 슈팅으로 둔다
    assert not _is_cross(wing, None, cfg, {**shot, "y_cross": 35.0})


def test_bogus_pass_speed_and_id_switch():
    from app.vision.events import bogus_pass
    assert bogus_pass(10.0, 10.2, 8.2, None, None, False)                       # 0.2초에 8m = 41m/s
    assert not bogus_pass(10.0, 11.0, 15.0, None, None, True)                   # 15m/s 정상 패스
    # 같은 팀: 주는 번호가 바로 끝나고 받는 번호가 바로 생김 = 한 사람의 번호 바뀜
    assert bogus_pass(100.0, 100.3, 2.0, (50.0, 100.2), (100.3, 160.0), True)
    # 받는 선수가 원래부터 있던 번호면 진짜 패스
    assert not bogus_pass(100.0, 100.5, 6.0, (50.0, 140.0), (20.0, 160.0), True)


def test_keeper_catch_of_weak_ball_from_box_is_saved_shot():
    """박스 안에서 약하게 굴러온 공을 상대 골키퍼가 골문 앞에서 잡으면 유효 슈팅(선방). 골키퍼를 모르면 가로채인 패스."""
    def make(start, keeper, dur=1.5):
        def players(t):
            return [("H9", "home", *start), ("H2", "home", 30.0, 30.0), ("A1", "away", *keeper),
                    ("A5", "away", 60.0, 30.0)]

        def ball(t):
            if t < 1.0:
                return (start[0] + 0.5, start[1])
            return _lerp((start[0] + 0.5, start[1]), (keeper[0] - 0.4, keeper[1]), min(1.0, (t - 1.0) / dur))
        return players, ball

    cfg = EventConfig(keepers=frozenset({"A1"}))
    ev, _, _ = detect_events(_frames(5, 5, *make((93.0, 38.0), (102.0, 35.0))), cfg)     # 약 6 m/s — 속도 기준 미달
    shots = [e for e in ev if e.kind == "shot"]
    assert len(shots) == 1 and shots[0].success is True
    assert (shots[0].player, shots[0].target, shots[0].detail["saved"]) == ("H9", "A1", True)
    assert not [e for e in ev if e.kind == "pass"]

    ev, _, _ = detect_events(_frames(5, 5, *make((93.0, 38.0), (102.0, 35.0))), EventConfig())
    assert not [e for e in ev if e.kind == "shot"]
    assert [e.detail["reason"] for e in ev if e.kind == "pass"] == ["intercepted"]

    # 박스 밖 먼 곳에서 온 공, 옆에서 올린 공은 골키퍼가 잡아도 슛이 아니다
    for start, dur in (((80.0, 34.0), 2.4), ((96.0, 8.0), 1.5)):       # 느린 공 (9 m/s 미만 · 약 18 m/s 크로스)
        ev, _, _ = detect_events(_frames(5, 5, *make(start, (102.0, 35.0), dur)), cfg)
        assert not [e for e in ev if e.kind == "shot" and e.detail.get("saved")]


def test_shot_caught_by_keeper_who_came_out_is_on_target_not_blocked():
    """골문 쪽으로 찬 공을 앞으로 나온 골키퍼(골라인에서 6m 넘게)가 잡으면 블록이 아니라 선방(유효 슈팅)."""
    def players(t):
        return [("H9", "home", 85.0, 34.0), ("H2", "home", 30.0, 30.0), ("A1", "away", 97.0, 34.5),
                ("A5", "away", 60.0, 20.0)]

    def ball(t):
        if t < 1.0:
            return (85.5, 34.0)
        return _lerp((85.5, 34.0), (96.6, 34.5), min(1.0, (t - 1.0) / 0.8))      # 약 14 m/s

    ev, _, _ = detect_events(_frames(4, 5, players, ball), EventConfig(keepers=frozenset({"A1"})))
    shots = [e for e in ev if e.kind == "shot"]
    assert len(shots) == 1 and shots[0].success is True and shots[0].target == "A1"
    assert shots[0].detail["outcome"] == "on_target" and shots[0].detail["saved"] is True

    ev, _, _ = detect_events(_frames(4, 5, players, ball), EventConfig())          # 골키퍼를 모르면 전처럼 블록
    shots = [e for e in ev if e.kind == "shot"]
    assert len(shots) == 1 and shots[0].detail["outcome"] == "blocked"
