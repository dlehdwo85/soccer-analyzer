"""옮긴 로컬 환경 점검: 패키지, 공 모델 읽기, 영상 한 장 읽기. 한글 경로('클로드코드', '자료')에서 되는지도 함께 본다.
python scripts/desktop_check.py <자료 폴더(…/자료/soccer-analyzer)>"""
import os
import sys

data = sys.argv[1] if len(sys.argv) > 1 else "."
ok = True


def step(name, fn):
    global ok
    try:
        print(f"[점검] {name}: {fn()}")
    except Exception as e:  # noqa: BLE001
        ok = False
        print(f"[점검] {name}: 실패 — {type(e).__name__}: {e}")


def packages():
    import cv2
    import numpy
    import onnxruntime
    import torch
    return f"numpy {numpy.__version__}, opencv {cv2.__version__}, onnxruntime {onnxruntime.__version__}, torch {torch.__version__}"


def model():
    import onnxruntime as ort
    models = os.path.join(data, "models")
    names = sorted(n for n in os.listdir(models) if n.endswith(".onnx"))
    sess = ort.InferenceSession(os.path.join(models, names[-1]), providers=["CPUExecutionProvider"])
    return f"{len(names)}개 중 {names[-1]} 읽음, 입력 {sess.get_inputs()[0].shape}"


def video():
    import cv2
    vdir = os.path.join(data, "video")
    names = sorted(n for n in os.listdir(vdir) if n.endswith(".mp4"))
    cap = cv2.VideoCapture(os.path.join(vdir, names[0]))
    got, frame = cap.read()
    cap.release()
    if not got:
        raise RuntimeError(f"{names[0]}에서 화면을 읽지 못했습니다 (한글 경로 문제일 수 있음)")
    return f"영상 {len(names)}개, {names[0]} 첫 화면 {frame.shape[1]}x{frame.shape[0]}"


def env_file():
    path = os.path.join(os.path.dirname(os.path.dirname(os.path.abspath(__file__))), "deploy.env")
    if not os.path.exists(path):
        raise FileNotFoundError("deploy.env가 코드 폴더에 없습니다")
    keys = [ln.split("=", 1)[0] for ln in open(path, encoding="utf-8") if "=" in ln and not ln.lstrip().startswith("#")]
    return f"항목 {len(keys)}개 (값은 보지 않음)"


step("패키지", packages)
step("공 모델", model)
step("영상", video)
step("비밀 값 파일", env_file)
print("[점검] 모두 통과" if ok else "[점검] 실패한 항목이 있습니다")
sys.exit(0 if ok else 1)
