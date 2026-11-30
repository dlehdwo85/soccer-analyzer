"""이름 단추 순서: 팀 가운데 기준 자리와 한 장면 동시 배정."""
import numpy as np

from app.services import name_learning as NL


def _pc(tid, frames, pos):
    return NL.Piece(tid, set(frames), frames[0] / 10, frames[-1] / 10, len(frames) / 10, pos, None)


def test_assign_min_cost():
    cost = np.array([[1.0, 2.0, 9.0], [1.1, 9.0, 9.0]])
    assert sorted(NL._assign(cost)) == [(0, 1), (1, 0)]


def test_relative_position_follows_team_block():
    # 팀 전체가 상대 진영으로 올라가 있어도, 동료들 가운데에서 본 자리는 그대로다
    fr = list(range(100))
    for shift in (0.0, 0.3):
        ps = [_pc(f"P{i}", fr, (0.3 + shift + 0.05 * i, 0.5)) for i in range(5)]
        NL._relative_positions(ps)
        assert abs(ps[0].rel[0] + 0.10) < 1e-6 and abs(ps[4].rel[0] - 0.10) < 1e-6
    lone = [_pc("A", fr, (0.5, 0.5)), _pc("B", fr, (0.6, 0.5))]
    NL._relative_positions(lone)
    assert lone[0].rel is None      # 함께 보인 동료가 적으면 믿지 않는다


def test_scene_pick_splits_two_people_wanting_one_name():
    fr = list(range(100))
    a, b = _pc("A", fr, None), _pc("B", fr, None)
    scored = {"A": (a, [(1.0, "정욱", {}), (1.2, "성현", {})]), "B": (b, [(1.1, "정욱", {}), (3.0, "성현", {})])}
    assert NL._scene_pick("A", scored, []) == "성현"
    assert NL._scene_pick("B", scored, []) == "정욱"
    # 교체로 자리를 이어받는 두 이름은 한 자리로 친다: 둘이 한 장면에서 나란히 다른 사람에게 가지 않는다
    scored = {"A": (a, [(1.0, "성현", {}), (1.0, "진원랑", {}), (2.0, "정욱", {})]),
              "B": (b, [(1.5, "성현", {}), (1.5, "진원랑", {}), (1.6, "정욱", {})])}
    assert NL._scene_pick("B", scored, [["성현", "진원랑"]]) == "정욱"
