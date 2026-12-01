"""심판 색 옷의 골키퍼 가리기: 골문 앞에 머문 조각만 골키퍼 후보다."""
from app.vision.situations import keeper_zone_side

L, W = 105.0, 68.0


def _pts(xy, t0=0.0, dt=0.5):
    return [(t0 + i * dt, x, y) for i, (x, y) in enumerate(xy)]


def test_stays_in_front_of_right_goal():
    # 오른쪽 골문 앞 4m 안팎에서 20초 — 형광 옷 골키퍼
    pts = _pts([(101.0 + (i % 3), 34.0 + (i % 5) - 2) for i in range(40)])
    assert keeper_zone_side(pts, L, W) == "right"


def test_left_goal():
    pts = _pts([(3.0 + (i % 4), 30.0 + (i % 6)) for i in range(40)])
    assert keeper_zone_side(pts, L, W) == "left"


def test_referee_following_play_is_not_keeper():
    # 미드필드에서 박스까지 오가는 심판
    pts = _pts([(40.0 + i * 1.5, 30.0) for i in range(40)])
    assert keeper_zone_side(pts, L, W) is None


def test_too_short_is_ignored():
    pts = _pts([(102.0, 34.0)] * 10)          # 4.5초
    assert keeper_zone_side(pts, L, W) is None


def test_corner_area_is_not_goal_front():
    # 골라인 근처지만 코너 쪽(골문 가운데에서 25m) — 부심 자리
    pts = _pts([(103.0, 59.0)] * 40)
    assert keeper_zone_side(pts, L, W) is None


def test_mostly_in_zone_but_below_threshold():
    # 절반만 골문 앞 — 수비하러 내려온 사람
    pts = _pts([(102.0, 34.0)] * 20 + [(70.0, 34.0)] * 20)
    assert keeper_zone_side(pts, L, W) is None


def test_second_half_sides_flip():
    # 후반에 오른쪽 골문 앞 = 전반 기준 왼쪽 골문을 지키던 팀
    pts = _pts([(102.0, 34.0)] * 40, t0=1500.0)
    assert keeper_zone_side(pts, L, W, halftime_s=1400.0) == "left"
