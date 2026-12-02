"""워커의 작업별 공 모델·기준값 지정: 지정한 작업에만 적용되고 끝나면 운영 설정으로 돌아간다."""
import os
import sys
import types

import pytest

sys.modules.setdefault("runpod", types.SimpleNamespace(serverless=types.SimpleNamespace(progress_update=lambda *a, **k: None,
                                                                                         start=lambda *a, **k: None)))
import worker_handler as W  # noqa: E402


def test_no_override_changes_nothing(monkeypatch):
    monkeypatch.setenv("YOLO_BALL_MODEL", "/app/models/ball_night.onnx")
    assert W.ball_overrides({}, fetch=lambda k: "x") == {}
    assert os.environ["YOLO_BALL_MODEL"] == "/app/models/ball_night.onnx"


def test_override_and_restore(monkeypatch):
    monkeypatch.setenv("YOLO_BALL_MODEL", "/app/models/ball_night.onnx")
    monkeypatch.delenv("YOLO_BALL_CONF_NEW", raising=False)
    old = W.ball_overrides({"ball_model_key": "balltrain/x/best.onnx", "ball_conf_new": 0.4}, fetch=lambda k: "/tmp/" + k[-9:])
    assert os.environ["YOLO_BALL_MODEL"] == "/tmp/best.onnx" and os.environ["YOLO_BALL_CONF_NEW"] == "0.4"
    W.restore_env(old)
    assert os.environ["YOLO_BALL_MODEL"] == "/app/models/ball_night.onnx" and "YOLO_BALL_CONF_NEW" not in os.environ


@pytest.mark.parametrize("inp", [{"ball_model_key": "results/1/best.onnx"}, {"ball_model_key": "balltrain/../x.onnx"},
                                 {"ball_model_key": "balltrain/x/best.pt"}, {"ball_conf_new": 0.99}])
def test_bad_values_rejected(monkeypatch, inp):
    monkeypatch.setenv("YOLO_BALL_MODEL", "keep")
    with pytest.raises(ValueError):
        W.ball_overrides(inp, fetch=lambda k: "x")
    assert os.environ["YOLO_BALL_MODEL"] == "keep"


def test_handler_rejects_bad_override_before_analysis():
    out = W.handler({"input": {"video_url": "http://x/v.mp4", "ball_model_key": "nope.onnx"}})
    assert out["status"] == "failed"
