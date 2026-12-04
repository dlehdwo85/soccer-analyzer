"""공 양방향 추적과 긴 공백 대략 위치(오버레이 표시 2) 확인."""
import numpy as np

from app.vision.ball import (drop_weak_at_feet, interpolate_gaps, merge_bidir, select_ball_positions,
                             select_ball_positions_bidir, soften_out_of_play)
from app.vision.pipeline import build_overlay

W = 1920.0


def _scene():
    """공이 오른쪽으로 굴러간다. 앞 10장면은 약한 후보(0.1)만, 뒤 10장면은 강한 후보(0.6)."""
    times = [i / 15 for i in range(20)]
    cands = []
    for i in range(20):
        x = 500 + 10 * i
        cands.append([(x, 400.0, 0.1 if i < 10 else 0.6)])
    return times, cands


def test_backward_pass_recovers_weak_candidates_before_reacquire():
    times, cands = _scene()
    fwd = select_ball_positions(cands, times, W, min_conf_new=0.25, memory_s=1.5)
    both = select_ball_positions_bidir(cands, times, W, min_conf_new=0.25, memory_s=1.5)
    assert sum(p is not None for p in fwd) == 10          # 앞으로만: 강한 후보가 나온 뒤부터
    assert sum(p is not None for p in both) == 20         # 뒤로 거슬러 올라가며 약한 후보도 받는다
    assert both[0] == (500, 400.0)


def test_backward_pass_does_not_start_on_weak_candidates_alone():
    times = [i / 15 for i in range(20)]
    cands = [[(500.0 + 10 * i, 400.0, 0.1)] for i in range(20)]
    assert all(p is None for p in select_ball_positions_bidir(cands, times, W, min_conf_new=0.25, memory_s=1.5))


def test_weak_candidate_at_feet_is_dropped_strong_kept():
    persons = [((100.0, 100.0, 140.0, 200.0), 0.9)]          # 발 자리: y 180~210
    balls = [(120.0, 195.0, 0.1), (120.0, 195.0, 0.5), (300.0, 195.0, 0.1)]
    assert drop_weak_at_feet(balls, persons) == [(120.0, 195.0, 0.5), (300.0, 195.0, 0.1)]


def test_out_of_play_candidate_continues_track_but_cannot_start_one():
    """경기 영역 밖 후보(예: 공중에 뜬 공)는 따라가던 공을 잇는 데만 쓰이고, 그것만으로는 공을 새로 찾지 않는다."""
    persons = [((x, 600.0, x + 30, 700.0), 0.9) for x in (800.0, 900.0, 1000.0, 1100.0, 1200.0)]
    far = (1900.0, 150.0, 0.6)                        # 선수들 영역에서 멀리 떨어진 강한 후보
    soft = soften_out_of_play([far, (1000.0, 690.0, 0.5), (900.0, 20.0, 0.9)], persons, 1080, cap_conf=0.2)
    assert soft == [(1900.0, 150.0, 0.2), (1000.0, 690.0, 0.5)]   # 맨 위 조명은 버린다
    times = [i / 15 for i in range(20)]
    # 영역 밖 후보만 있는 장면들: 새로 시작하지 않는다
    alone = [[(1900.0 - 5 * i, 150.0, 0.2)] for i in range(20)]
    assert all(p is None for p in select_ball_positions(alone, times, W, min_conf_new=0.25, memory_s=1.5))
    # 안쪽에서 잡던 공이 영역 밖으로 날아가면 계속 따라간다
    cands = [[(1500.0 + 20 * i, 400.0 - 10 * i, 0.5 if i < 5 else 0.2)] for i in range(20)]
    sel = select_ball_positions(cands, times, W, min_conf_new=0.25, memory_s=1.5)
    assert all(p is not None for p in sel)


def test_overlay_marks_long_gap_estimate_as_rough():
    n = 6
    sel = [(100.0, 100.0), None, None, None, None, (200.0, 100.0)]
    px = list(sel)                       # 짧은 공백 이음 없음
    est = interpolate_gaps(px, [i * 2.0 for i in range(n)], max_gap_s=20)
    ov = build_overlay({}, {}, sel, px, [np.eye(3)] * n, 1920, 1080, 0.0, 2.0, n, ball_est=est)
    flags = {row[0]: row[3] for row in ov["ball"]}
    assert flags[0] == 1 and flags[5] == 1
    assert all(flags[k] == 2 for k in range(1, 5))


def test_merge_does_not_alternate_between_two_balls():
    """앞·뒤 추적이 서로 다른 공을 따라가면, 빈 장면을 뒤쪽 점으로 무조건 채우지 않는다 (한 장면씩 두 공 사이를 튀던 문제)."""
    times = [i / 15 for i in range(10)]
    A, B = (500.0, 400.0), (1500.0, 300.0)
    fwd = [A, None, A, None, A, None, None, None, A, A]
    rev = [B, B, B, B, B, (505.0, 401.0), (510.0, 402.0), B, B, B]
    out = merge_bidir(fwd, rev, times, W)
    assert all(p is None or abs(p[0] - 500) < 20 for p in out)
    assert out[6] == (510.0, 402.0)          # 앞쪽 공과 이어지는 뒤쪽 점은 받는다


def test_reacquire_prefers_ball_near_last_position_and_players():
    """공을 놓쳤다 다시 찾을 때, 더 또렷한 벤치 옆 여분 공보다 마지막 위치 근처·선수 곁의 공을 고른다."""
    times = [i / 15 for i in range(60)]
    game = lambda i: (800.0 + 3 * i, 500.0)
    spare = (1850.0, 900.0, 0.9)
    cands, feet = [], []
    for i in range(60):
        c = [spare]
        if i < 10 or i >= 40:
            c.append((*game(i), 0.5))           # 20~40장면(약 2초) 동안 경기 공을 놓친다
        cands.append(c)
        feet.append([(game(i)[0] - 20, game(i)[1] + 5), (300.0, 300.0)])
    sel = select_ball_positions(cands, times, W, min_conf_new=0.25, memory_s=1.5, feet_per_frame=feet)
    assert all(p is None or p[0] < 1500 for p in sel)
    assert sel[45] is not None and abs(sel[45][0] - game(45)[0]) < 1
    old = select_ball_positions(cands, times, W, min_conf_new=0.25, memory_s=1.5)
    assert any(p is not None and p[0] > 1800 for p in old)        # 예전 규칙은 여분 공으로 건너뛰었다


def test_leaves_lone_still_ball_for_ball_near_players():
    """혼자 멈춰 있는 공을 따라가는 중에 선수 곁에 강한 후보가 보이면 그쪽으로 옮긴다."""
    times = [i / 15 for i in range(90)]
    spare = (1800.0, 950.0, 0.6)
    cands, feet = [], []
    for i in range(90):
        c = [spare] if i < 20 else [spare, (700.0 + 4 * i, 450.0, 0.5)]
        cands.append(c)
        feet.append([(700.0 + 4 * i - 15, 455.0)])
    sel = select_ball_positions(cands, times, W, min_conf_new=0.25, memory_s=1.5, feet_per_frame=feet)
    assert sel[5] is not None and sel[5][0] == 1800.0        # 처음엔 그것밖에 없다
    assert sel[-1] is not None and sel[-1][0] < 1200          # 2초 넘게 혼자 멈춰 있자 선수 곁의 공으로 옮겼다


def test_drop_short_hops_removes_short_branch_between_jumps():
    from app.vision.ball import drop_short_hops
    times = [i / 6 for i in range(30)]
    W = 1920.0
    pos = [(500.0 + 5 * i, 600.0) for i in range(30)]
    # 0.3초(3 장면) 동안 멀리 떨어진 흰 물체로 건너갔다가, 원래 공과 다른 자리로 이어짐
    for i in (12, 13, 14):
        pos[i] = (1500.0, 300.0)
    for i in range(15, 30):
        pos[i] = (520.0 + 5 * i, 610.0)
    out = drop_short_hops(pos, times, W)
    assert all(out[i] is None for i in (12, 13, 14))
    assert sum(p is not None for p in out) == 27


def test_drop_lone_points_removes_single_far_detection_inside_long_gap():
    from app.vision.ball import drop_lone_points
    times = [i / 15 for i in range(60)]
    W = 1920.0
    pos = [None] * 60
    for i in range(0, 10):
        pos[i] = (1000.0 + 2 * i, 200.0)
    pos[30] = (600.0, 340.0)            # 놓친 사이 다른 선수 발밑 한 장면
    for i in range(45, 60):
        pos[i] = (1010.0 + 2 * i, 205.0)
    out = drop_lone_points(pos, times, W)
    assert out[30] is None
    assert sum(p is not None for p in out) == 25
