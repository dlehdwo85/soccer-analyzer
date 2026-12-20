import base64
import json
import logging
import os
import re
import shutil
from datetime import datetime, timezone
from typing import Dict, List, Optional

from fastapi import APIRouter, BackgroundTasks, Depends, File, HTTPException, Query, Request, UploadFile
from fastapi.responses import Response, StreamingResponse
from sqlalchemy.orm import Session

from app.database import get_db
from app.models import Match, MatchEvent, MatchPlayer
from app.schemas import (AIMatchSummaryOut, AIReportOut, AnalyzeRequest, CalibrationIn, EventCreate, EventUpdate, MatchCreate, MatchOut, SwapRequest, ConfirmRequest,
                         MatchUpdate, MergeRequest, PlayerUpdate, StatusOut, VideoUrlBody)
from app.services import ai_match_service, ai_report_service, analysis_service
from app.services.ai_report_service import build_player_context, context_basis
from app.services.result_service import (CURRENT_VERSION, _heads, build_view, export_csv, export_xlsx, head_player, overlay_gzip_bytes,
                                         thumbnail_for)

logger = logging.getLogger(__name__)
router = APIRouter(prefix="/api/matches", tags=["matches"])

UPLOADS_DIR = analysis_service.UPLOADS_DIR
MAX_FILE_MB = int(os.environ.get("MAX_UPLOAD_SIZE_MB", "4096"))
VIDEO_EXTS = ("mp4", "mov", "m4v", "mkv", "avi")


def _get(db: Session, match_id: int) -> Match:
    m = db.get(Match, match_id)
    if not m:
        raise HTTPException(404, "경기를 찾을 수 없습니다")
    return m


def _out(m: Match) -> MatchOut:
    o = MatchOut.model_validate(m)
    o.calibrated = bool(m.calibration_json)
    try:
        lj = json.loads(m.lineup_json) if m.lineup_json else {}
        o.lineup = {k: v for k, v in lj.items() if k in ("home", "away")}
        o.subs = lj.get("subs") or {}
        o.formation = {k: v for k, v in (lj.get("formation") or {}).items() if v}
    except ValueError:
        o.lineup = {}
    return o


def _ext(filename: str) -> str:
    ext = (filename or "").rsplit(".", 1)[-1].lower()
    if ext not in VIDEO_EXTS:
        raise HTTPException(400, f"영상 파일만 업로드할 수 있습니다 ({', '.join(VIDEO_EXTS)})")
    return ext


def _safe_name(filename: str) -> str:
    base = os.path.basename(filename or "video.mp4")
    return re.sub(r"[^\w.\-가-힣]", "_", base)[:200] or "video.mp4"


# ── 경기 CRUD ───────────────────────────────────────────────────────────────

@router.get("", response_model=List[MatchOut])
def list_matches(db: Session = Depends(get_db)):
    return [_out(m) for m in db.query(Match).order_by(Match.created_at.desc()).all()]


@router.post("", response_model=MatchOut, status_code=201)
def create_match(body: MatchCreate, db: Session = Depends(get_db)):
    m = Match(**body.model_dump())
    db.add(m)
    db.commit()
    db.refresh(m)
    return _out(m)


@router.get("/{match_id}", response_model=MatchOut)
def get_match(match_id: int, db: Session = Depends(get_db)):
    return _out(_get(db, match_id))


@router.patch("/{match_id}", response_model=MatchOut)
def update_match(match_id: int, body: MatchUpdate, db: Session = Depends(get_db)):
    m = _get(db, match_id)
    for k, v in body.model_dump(exclude_unset=True).items():
        if k in ("title", "field_type", "home_team_color", "away_team_color", "home_attacks") and v is None:
            continue
        if k == "subs":
            cur = json.loads(m.lineup_json) if m.lineup_json else {}
            subs = cur.get("subs") or {}
            for side, pairs in (v or {}).items():
                subs[side] = [[a.strip(), b.strip()] for a, b in (p[:2] for p in pairs if len(p) >= 2)
                              if a.strip() and b.strip() and a.strip() != b.strip()]
            cur["subs"] = subs
            m.lineup_json = json.dumps(cur, ensure_ascii=False)
            continue
        if k == "formation":
            cur = json.loads(m.lineup_json) if m.lineup_json else {}
            cur["formation"] = {s: f for s, f in {**(cur.get("formation") or {}), **(v or {})}.items() if f}
            m.lineup_json = json.dumps(cur, ensure_ascii=False)
            continue
        if k == "lineup":
            cur = json.loads(m.lineup_json) if m.lineup_json else {}
            cur.update(v or {})
            m.lineup_json = json.dumps(cur, ensure_ascii=False)
            continue
        setattr(m, k, v)
    db.commit()
    db.refresh(m)
    return _out(m)


@router.delete("/{match_id}", status_code=204)
def delete_match(match_id: int, db: Session = Depends(get_db)):
    m = _get(db, match_id)
    if m.status == "analyzing":
        raise HTTPException(409, "분석 중인 경기는 삭제할 수 없습니다")
    local_dir = os.path.join(UPLOADS_DIR, str(match_id))
    db.delete(m)
    db.commit()
    shutil.rmtree(local_dir, ignore_errors=True)
    return Response(status_code=204)


# ── 영상 ────────────────────────────────────────────────────────────────────

@router.post("/{match_id}/upload")
async def upload_video(match_id: int, file: UploadFile = File(...), db: Session = Depends(get_db)):
    """서버 디스크에 직접 저장 (R2를 쓰지 않는 로컬/소규모 배포용)."""
    m = _get(db, match_id)
    ext = _ext(file.filename)
    save_dir = os.path.join(UPLOADS_DIR, str(match_id))
    os.makedirs(save_dir, exist_ok=True)
    dest = os.path.join(save_dir, f"video.{ext}")
    size = 0
    with open(dest, "wb") as f:
        while chunk := await file.read(8 * 1024 * 1024):
            size += len(chunk)
            if size > MAX_FILE_MB * 1024 * 1024:
                f.close()
                os.remove(dest)
                raise HTTPException(413, f"최대 {MAX_FILE_MB}MB까지 업로드할 수 있습니다")
            f.write(chunk)
    m.video_filename = _safe_name(file.filename)
    m.video_url = f"local:{match_id}/video.{ext}"
    m.status = "uploaded" if m.status != "done" else m.status
    db.commit()
    return {"filename": m.video_filename, "size_mb": round(size / 1024 / 1024, 2), "video_url": m.video_url}


@router.get("/{match_id}/upload-url")
def get_upload_url(match_id: int, filename: str, db: Session = Depends(get_db)):
    """브라우저 → R2 직접 업로드용 presigned URL. R2 미설정이면 404 (프론트가 서버 업로드로 전환)."""
    _get(db, match_id)
    _ext(filename)
    from app.services.storage_service import get_presigned_upload_url
    result = get_presigned_upload_url(match_id, _safe_name(filename))
    if not result:
        raise HTTPException(404, "R2 저장소가 설정되지 않았습니다")
    return result


@router.post("/{match_id}/set-video-url")
def set_video_url(match_id: int, body: VideoUrlBody, db: Session = Depends(get_db)):
    m = _get(db, match_id)
    if not body.video_url.startswith("https://"):
        raise HTTPException(400, "https URL만 허용됩니다")
    m.video_url = body.video_url
    m.video_filename = _safe_name(body.filename)
    m.status = "uploaded" if m.status != "done" else m.status
    db.commit()
    return {"video_url": m.video_url}


@router.get("/{match_id}/video")
def stream_video(match_id: int, request: Request, db: Session = Depends(get_db)):
    """서버에 저장된 영상 스트리밍 (Range 지원 — 이벤트 시점으로 이동 가능)."""
    m = _get(db, match_id)
    path = analysis_service.local_video_path(m)
    if not path or not os.path.exists(path):
        raise HTTPException(404, "서버에 저장된 영상이 없습니다")
    size = os.path.getsize(path)
    ctype = "video/quicktime" if path.endswith(".mov") else "video/mp4"
    rng = request.headers.get("range")
    start, end = 0, size - 1
    status = 200
    if rng and (mt := re.match(r"bytes=(\d*)-(\d*)", rng)):
        if mt.group(1):
            start = int(mt.group(1))
            end = int(mt.group(2)) if mt.group(2) else min(size - 1, start + 4 * 1024 * 1024)
        elif mt.group(2):
            start = max(0, size - int(mt.group(2)))
        end = min(end, size - 1)
        if start > end:
            raise HTTPException(416, "잘못된 범위")
        status = 206

    def body():
        with open(path, "rb") as f:
            f.seek(start)
            left = end - start + 1
            while left > 0:
                chunk = f.read(min(1024 * 1024, left))
                if not chunk:
                    break
                left -= len(chunk)
                yield chunk

    headers = {"Accept-Ranges": "bytes", "Content-Length": str(end - start + 1)}
    if status == 206:
        headers["Content-Range"] = f"bytes {start}-{end}/{size}"
    return StreamingResponse(body(), status_code=status, media_type=ctype, headers=headers)


# ── 경기장 보정 ─────────────────────────────────────────────────────────────

@router.put("/{match_id}/calibration", response_model=MatchOut)
def set_calibration(match_id: int, body: CalibrationIn, db: Session = Depends(get_db)):
    from app.vision.pitch import calibration_from_preset, field_dims, homography
    m = _get(db, match_id)
    length, width = field_dims(m.field_type or "soccer", body.length, body.width)
    if body.preset == "custom":
        if not body.pitch_points or len(body.pitch_points) != 4:
            raise HTTPException(422, "custom 보정에는 pitch_points 4개가 필요합니다")
        cal = {"preset": "custom", "image_points": body.image_points, "pitch_points": body.pitch_points,
               "length": length, "width": width}
    else:
        cal = calibration_from_preset(body.preset, body.image_points, length, width)
    try:
        homography(cal["image_points"], cal["pitch_points"])
    except ValueError as e:
        raise HTTPException(422, f"보정 점이 올바르지 않습니다: {e}")
    m.calibration_json = json.dumps(cal)
    db.commit()
    db.refresh(m)
    return _out(m)


@router.get("/{match_id}/calibration")
def get_calibration(match_id: int, db: Session = Depends(get_db)):
    m = _get(db, match_id)
    return json.loads(m.calibration_json) if m.calibration_json else None


@router.delete("/{match_id}/calibration", response_model=MatchOut)
def clear_calibration(match_id: int, db: Session = Depends(get_db)):
    m = _get(db, match_id)
    m.calibration_json = None
    db.commit()
    db.refresh(m)
    return _out(m)


# ── 분석 ────────────────────────────────────────────────────────────────────

@router.post("/{match_id}/analyze")
def start_analyze(match_id: int, body: AnalyzeRequest, background_tasks: BackgroundTasks,
                  db: Session = Depends(get_db)):
    m = _get(db, match_id)
    if m.status == "analyzing":
        raise HTTPException(409, "이미 분석 중입니다")
    mode = "sample" if body.use_sample else body.mode
    options = {"start_seconds": body.start_seconds, "max_seconds": body.max_seconds, "quality": body.quality}
    gpu = False
    if mode == "video":
        if not m.video_url:
            raise HTTPException(400, "먼저 영상을 업로드하세요")
        eng = analysis_service.engines()
        if not (eng["runpod"] or eng["local"]):
            raise HTTPException(503, "영상 분석 엔진이 설정되지 않았습니다. RunPod를 설정하거나 '샘플 분석'으로 화면을 체험하세요.")
        gpu = eng["runpod"] and m.video_url.startswith("http")
        if body.quality == "max" and not gpu:
            raise HTTPException(400, "고정밀 분석은 GPU 서버(RunPod)가 연결되어 있고 영상이 저장소(R2)에 있어야 합니다.")
        if body.quality == "max":
            from app.routers.billing import require_premium
            require_premium(db, m)
    m.status = "analyzing"
    m.analysis_progress = 0.0
    m.analysis_message = "분석 대기 중"
    m.analysis_error = None
    m.analysis_quality = body.quality if mode == "video" else None
    m.runpod_job_id = None
    from app.services import notify_service
    m.notify_phone = body.notify_phone if notify_service.is_configured() else None
    if gpu:
        # GPU 서버에 맡기고 바로 돌아온다. 진행률과 결과는 상태 조회(/status) 때 확인한다.
        import uuid
        from app.services import runpod_service
        cfg = analysis_service.build_config(m, options)
        m.runpod_result_key = f"results/{m.id}/{uuid.uuid4().hex}.json.gz"
        try:
            m.runpod_job_id = runpod_service.submit_job(m.video_url, cfg.__dict__, m.runpod_result_key)
        except Exception as e:  # noqa: BLE001
            db.rollback()
            raise HTTPException(502, f"GPU 서버에 작업을 맡기지 못했습니다: {e}")
        m.analysis_message = "GPU 서버 준비 중"
        db.commit()
        return {"status": "analyzing", "mode": mode, "engine": "runpod", "quality": body.quality}
    db.commit()
    background_tasks.add_task(analysis_service.run_analysis, match_id, mode, options)
    return {"status": "analyzing", "mode": mode, "engine": "local" if mode == "video" else "sample"}


@router.get("/{match_id}/status", response_model=StatusOut)
def get_status(match_id: int, db: Session = Depends(get_db)):
    m = _get(db, match_id)
    if m.status == "analyzing" and m.runpod_job_id:
        _poll_gpu_job(db, m)
    return StatusOut(status=m.status, progress=m.analysis_progress or 0, message=m.analysis_message or "",
                     error=m.analysis_error, has_result=(m.analysis_version or 0) == CURRENT_VERSION)


def _poll_gpu_job(db: Session, m: Match) -> None:
    """GPU 작업 상태를 한 번 확인하고, 끝났으면 결과를 저장한다. 실패해도 예외를 밖으로 내지 않는다."""
    from app.services import runpod_service
    from app.services.result_service import save_result
    job_id = m.runpod_job_id
    st = runpod_service.check_job(job_id, m.runpod_result_key)
    db.refresh(m)
    if m.runpod_job_id != job_id or m.status != "analyzing":
        return  # 다른 요청이 먼저 처리했다
    if st["state"] == "done":
        try:
            save_result(db, m, st["result"], "video")
            m.runpod_job_id = None
            db.commit()
            from app.services import notify_service
            notify_service.notify_if_requested(db, m)
        except Exception as e:  # noqa: BLE001
            logger.exception("GPU 결과 저장 실패: match=%s", m.id)
            db.rollback()
            m = db.get(Match, m.id)
            m.status, m.analysis_error, m.analysis_message = "failed", f"결과 저장 실패: {e}"[:2000], "분석 실패"
            m.runpod_job_id = None
            db.commit()
    elif st["state"] == "failed":
        m.status, m.analysis_error, m.analysis_message = "failed", (st.get("error") or "GPU 분석 실패")[:2000], "분석 실패"
        m.runpod_job_id = None
        m.notify_phone = None
        db.commit()
    else:
        if st.get("percent") is not None:
            m.analysis_progress = float(st["percent"])
        m.analysis_message = st.get("message") or m.analysis_message
        db.commit()


def _require_result(m: Match):
    if (m.analysis_version or 0) != CURRENT_VERSION:
        if m.status == "done":
            raise HTTPException(409, "이전 버전으로 분석된 경기입니다. 다시 분석해 주세요.")
        raise HTTPException(409, "분석 결과가 없습니다")


@router.get("/{match_id}/result")
def get_result(match_id: int, period: Optional[int] = Query(default=None, ge=1, le=2),
               db: Session = Depends(get_db)):
    """period=1 전반, 2 후반 (경기 설정의 후반 시작 시각 기준)."""
    m = _get(db, match_id)
    _require_result(m)
    view = build_view(db, m, period=period)
    view["match"] = _out(m).model_dump(mode="json")
    _annotate_ai_reports(db, m, view)
    return view


@router.get("/{match_id}/overlay")
def get_overlay(match_id: int, request: Request, db: Session = Depends(get_db)):
    """영상 검수용 프레임별 선수 박스·공 위치. 저장된 gzip을 그대로 보낸다(브라우저가 풀어 읽는다).

    형식: {v, w, h, start_s, step, n, tracks: {track_id: [[k, x1, y1, x2, y2], ...]}, ball: [[k, x, y, detected], ...]}
    k는 분석 프레임 번호(시각 = start_s + k*step), 좌표는 원본 영상 픽셀.
    """
    m = _get(db, match_id)
    _require_result(m)
    gz = overlay_gzip_bytes(m)
    if gz is None:
        raise HTTPException(404, "이 분석에는 영상 검수 데이터가 없습니다. 최신 엔진으로 다시 분석하세요.")
    # 경기 화면에서 조각을 자르면 상자 데이터가 바뀐다 → 브라우저가 매번 바뀌었는지 묻고(ETag), 그대로면 다시 받지 않는다
    import hashlib
    etag = '"' + hashlib.md5(gz).hexdigest() + '"'
    cache = {"Cache-Control": "private, no-cache", "ETag": etag}
    if request.headers.get("if-none-match") == etag:
        return Response(status_code=304, headers=cache)
    return Response(content=gz, media_type="application/json", headers={"Content-Encoding": "gzip", **cache})


@router.get("/{match_id}/export.csv")
def export_players_csv(match_id: int, period: Optional[int] = Query(default=None, ge=1, le=2),
                       db: Session = Depends(get_db)):
    m = _get(db, match_id)
    _require_result(m)
    data = export_csv(m, build_view(db, m, include_events=False, period=period))
    return Response(data, media_type="text/csv; charset=utf-8",
                    headers={"Content-Disposition": f'attachment; filename="match_{match_id}_players.csv"'})


@router.get("/{match_id}/export.xlsx")
def export_players_xlsx(match_id: int, period: Optional[int] = Query(default=None, ge=1, le=2),
                        db: Session = Depends(get_db)):
    """선수 기록 + 이벤트 목록 엑셀 파일."""
    from urllib.parse import quote
    m = _get(db, match_id)
    _require_result(m)
    data = export_xlsx(m, build_view(db, m, include_events=True, period=period))
    name = quote(f"{m.title or '경기'} 선수기록.xlsx")
    return Response(data, media_type="application/vnd.openxmlformats-officedocument.spreadsheetml.sheet",
                    headers={"Content-Disposition": f"attachment; filename=\"match_{match_id}_players.xlsx\"; filename*=UTF-8''{name}"})


# ── 트랙(선수) 편집 ─────────────────────────────────────────────────────────

def _player(db: Session, match_id: int, track_id: str) -> MatchPlayer:
    p = (db.query(MatchPlayer)
         .filter(MatchPlayer.match_id == match_id, MatchPlayer.track_id == track_id).first())
    if not p:
        raise HTTPException(404, "선수(트랙)를 찾을 수 없습니다")
    return p


@router.get("/{match_id}/players/{track_id}/thumbnail.jpg")
def player_thumbnail(match_id: int, track_id: str, db: Session = Depends(get_db)):
    b64 = thumbnail_for(db, match_id, track_id)
    if not b64:
        raise HTTPException(404, "썸네일 없음")
    return Response(base64.b64decode(b64), media_type="image/jpeg",
                    headers={"Cache-Control": "public, max-age=86400"})


@router.patch("/{match_id}/players/{track_id}")
def update_player(match_id: int, track_id: str, body: PlayerUpdate, db: Session = Depends(get_db)):
    p = _player(db, match_id, track_id)
    data = body.model_dump(exclude_unset=True)
    scene, cut = None, []
    new_name = (data.get("display_name") or "").strip()
    if data.get("at_s") is not None and new_name and not p.excluded and not data.get("excluded") and not data.get("team"):
        # 경기 화면의 한 장면에서 넣은 이름: 그 장면의 구간에만 붙인다. 사람이 확인한 다른 장면의 이름은 바뀌지 않는다
        from app.services.piece_service import NameClash, Scene
        from app.services.roster_service import _clock
        try:
            scene = Scene(db, _get(db, match_id))
        except ValueError:
            scene = None          # 위치 데이터가 없는 경기는 예전처럼 조각 전체에 넣는다
        if scene is not None:
            try:
                p, info = scene.prepare_name(p, data["at_s"], new_name, bool(data.get("force")))
            except NameClash as e:
                db.rollback()
                raise HTTPException(409, f"'{e.name}'(으)로 확인된 다른 상자가 {_clock(e.t0)}~{_clock(e.t1)}에 같은 화면 다른 자리에 함께 보입니다. "
                                         f"한 사람이 두 곳에 있을 수 없으니, 그 장면에서 누가 '{e.name}'인지 확인하세요.")
            except ValueError as e:
                db.rollback()
                raise HTTPException(400, str(e))
            cut = info["cut"]
            if info["same"]:
                db.commit()
                return {"ok": True, "merged_into": None, "track_id": p.track_id, "cut": [], "overlay_changed": False}
    if p.merged_into:
        # 경기 화면에서 '이 장면의 이 사람'(합쳐진 조각)에 이름을 넣었다 → 그 조각을 떼어 따로 이름을 붙인다.
        # 같은 이름이면 아래에서 다시 합쳐지고, 이제는 사람이 확인한 연결이 된다.
        if p.excluded or not ({"display_name", "jersey_number", "excluded", "team"} & set(data)):
            raise HTTPException(400, "다른 선수에 병합된 트랙입니다. 병합을 먼저 해제하세요.")
        parent = _player(db, match_id, p.merged_into)
        p.merged_into, p.auto_merged = None, False
        if ((data.get("display_name") or "").strip() and not data.get("excluded") and not data.get("team")
                and not parent.display_name and not parent.excluded and not parent.merged_into):
            # 이름 없는 묶음(자동 정리가 한 사람으로 짐작한 조각들)의 한 조각에 이름을 넣었다 → 나머지 조각도
            # 그 이름의 추정(물음표)으로 붙인다. 예전엔 넣은 조각만 이름을 받아, 같은 사람의 다른 장면이 계속 '?'로 남았다.
            db.flush()
            for r in [parent, *db.query(MatchPlayer).filter(MatchPlayer.match_id == match_id,
                                                            MatchPlayer.merged_into == parent.track_id).all()]:
                r.merged_into, r.auto_merged = p.track_id, True
    elif data.get("team") and data["team"] != p.team:
        # 다른 팀으로 옮기는 대표 조각에 붙어 있던 조각은 원래 팀에 남긴다 (가장 오래 보인 조각이 새 대표)
        db.flush()
        kids = db.query(MatchPlayer).filter(MatchPlayer.match_id == match_id,
                                            MatchPlayer.merged_into == p.track_id).all()
        if kids:
            lead = max(kids, key=lambda r: float(json.loads(r.stats_json or "{}").get("seconds_tracked") or 0))
            lead.merged_into, lead.auto_merged = None, False
            for r in kids:
                if r is not lead:
                    r.merged_into = lead.track_id
    if "display_name" in data:
        p.display_name = (data["display_name"] or "").strip() or None
    if "jersey_number" in data:
        p.jersey_number = data["jersey_number"]
    if data.get("team"):
        p.team = data["team"]
        p.label = data["team"] + ("_gk" if (p.label or "").endswith("_gk") else "")
    if data.get("excluded") is not None:
        p.excluded = data["excluded"]
    if data.get("role"):
        if data["role"] == "referee":
            p.label, p.excluded = "referee", True      # 심판은 기록에서 뺀다 (제외 목록에 '심판'으로)
        else:
            was_referee = p.label == "referee"
            p.label = p.team + ("_gk" if data["role"] == "gk" else "")
            if was_referee:
                p.excluded = False                     # 심판으로 잘못 지정했던 것을 되돌림
    merged_into = None
    if p.display_name and not p.excluded:
        # 같은 경기·같은 팀에 같은 이름의 선수가 이미 있으면 같은 사람이다 → 출전 시간이 긴 쪽으로 합친다
        from app.services.roster_service import (_confirmed, _overlay, drop_conflicting_guesses, name_conflict,
                                                 release_conflicting_pieces)
        overlay = None
        for _ in range(6):
            same = [o for o in db.query(MatchPlayer).filter(
                        MatchPlayer.match_id == match_id, MatchPlayer.team == p.team, MatchPlayer.merged_into.is_(None),
                        MatchPlayer.excluded.isnot(True), MatchPlayer.display_name == p.display_name,
                        MatchPlayer.track_id != p.track_id).all()]
            if not same:
                break
            # 위에서 떼어 낸 조각(p.merged_into=None)을 DB에 먼저 반영한다. 세션이 autoflush=False라 그대로 두면
            # 아래 조회가 DB의 옛 연결로 p를 다시 끌어오고, 메모리의 None으로 members[None]을 찾다 서버 오류가 났다.
            db.flush()
            members = {r.track_id: [r] for r in [p, *same]}
            for c in db.query(MatchPlayer).filter(MatchPlayer.match_id == match_id,
                                                  MatchPlayer.merged_into.in_(list(members))).all():
                if c.merged_into in members:
                    members[c.merged_into].append(c)
            # 장면 단위로 조각을 잘랐으면 저장 전의 (자른) 상자 데이터를 본다
            overlay = scene.overlay if scene is not None else overlay if overlay is not None else (_overlay(_get(db, match_id)) or {})
            conflict = name_conflict(members, overlay=overlay)
            if not conflict:
                break
            if not data.get("force"):
                raise HTTPException(409, f"'{p.display_name}'(으)로 이름 붙은 다른 선수가 {conflict}에 같은 화면 다른 자리에 함께 보입니다. "
                                         f"한 사람이 두 곳에 있을 수 없으니, 그 장면에서 누가 '{p.display_name}'인지 확인하세요.")
            # 사용자가 이 사람이 맞다고 정했다 → 이 사람과 같은 장면에 함께 보인, 같은 이름의 다른 조각은 이름을 뺀다
            if scene is not None:
                # 장면 단위: 겹친 구간만 잘라 이름을 뺀다(그 조각의 다른 장면 이름은 그대로)
                mine = [r for r in _confirmed(members[p.track_id])]
                fr = set().union(*(set(scene.ks(r.track_id)) for r in mine))
                hits = [h for h in scene.clashes(fr, p.display_name, p.team, p) if h[0] not in mine]
                if not hits:
                    break
                cut += scene.cut(hits)
                overlay = scene.overlay
            else:
                release_conflicting_pieces(db, match_id, p, members, overlay)
            db.flush()
        if same:
            def secs(r: MatchPlayer) -> float:
                return float(json.loads(r.stats_json or "{}").get("seconds_tracked") or 0)
            for r in drop_conflicting_guesses(members):
                # 짐작으로 붙었던, 확인된 선수와 시간이 겹치는 조각 (예전 이름이 남아 있으면 같은 이름의 딴 선수로 되살아난다)
                r.merged_into, r.auto_merged, r.display_name, r.jersey_number = None, False, None, None
            db.flush()   # 세션이 autoflush=False라, 아래 자식 조회가 떼어 낸 조각을 다시 끌어오지 않게
            group = [p, *same]
            target = max(group, key=secs)
            for src in group:
                if src is target:
                    continue
                src.merged_into = target.track_id
                for child in db.query(MatchPlayer).filter(MatchPlayer.match_id == match_id,
                                                          MatchPlayer.merged_into == src.track_id).all():
                    child.merged_into = target.track_id
            if target.jersey_number is None:
                target.jersey_number = next((g.jersey_number for g in group if g.jersey_number is not None), None)
            merged_into = target.track_id
        db.flush()
        # 마지막 점검: 합친 뒤 이 조각과 같은 선수로 묶인 확인된 조각이 같은 장면에 함께 보이면 안 된다
        # (위 검사는 대표끼리만 본다 — 묶음 안쪽 조각과 겹쳐 같은 이름이 한 장면에 둘 생기던 문제)
        from app.services.roster_service import _detach_piece, same_person_clash
        clash = same_person_clash(db, _get(db, match_id), p, overlay=scene.overlay if scene is not None else None) \
            if "display_name" in data else []
        if clash and not data.get("force"):
            db.rollback()
            raise HTTPException(409, f"'{p.display_name}'(으)로 확인된 다른 조각이 같은 화면 다른 자리에 함께 보입니다. "
                                     f"한 사람이 두 곳에 있을 수 없으니, 그 장면에서 누가 '{p.display_name}'인지 확인하세요.")
        if clash and scene is not None:
            fr = set(scene.ks(p.track_id))
            cut += scene.cut([(r, min(co), max(co)) for r in clash for co in [fr & set(scene.ks(r.track_id))] if co])
            db.flush()
        elif clash:
            all_rows = db.query(MatchPlayer).filter(MatchPlayer.match_id == match_id).all()
            for r in clash:
                was_head = not r.merged_into
                lead = _detach_piece(db, match_id, r, all_rows)
                r.display_name, r.jersey_number = None, None
                if was_head and lead is not None and merged_into == r.track_id:
                    merged_into = lead.track_id
            db.flush()
        from app.services.roster_service import attach_gk_guesses
        attach_gk_guesses(db, _get(db, match_id), _player(db, match_id, merged_into or p.track_id),
                          scene.overlay if scene is not None else None)
    changed = scene.save() if scene is not None else False
    db.commit()
    return {"ok": True, "merged_into": merged_into, "track_id": p.track_id, "cut": cut, "overlay_changed": changed}


@router.post("/{match_id}/players/learn-names")
def learn_names(match_id: int, team: str = Query(default="home", pattern="^(home|away)$"), apply: bool = Query(default=False),
                min_margin: float = Query(default=0.8, ge=0), detail: bool = Query(default=False),
                db: Session = Depends(get_db)):
    """사람이 넣은 이름으로 이름 없는 조각의 이름을 추정한다. apply=false면 저장하지 않고 정확도(확인된 조각 가리고 맞히기)와
    추정 목록만 돌려준다. apply=true면 추정(물음표)으로 붙인다 — '자동 정리 되돌리기'로 한 번에 풀 수 있다."""
    from app.services import name_learning
    m = _get(db, match_id)
    try:
        ev = name_learning.evaluate(db, m, team, detail=detail and not apply)
        res = name_learning.learn(db, m, team, apply=apply, min_margin=min_margin)
    except ValueError as e:
        raise HTTPException(400, str(e))
    except Exception as e:   # noqa: BLE001 — 처리 안 된 서버 오류는 CORS 머리글 없이 나가 브라우저에 'Failed to fetch'로만 보인다
        logger.exception("이름 추정 실패 (경기 %s)", match_id)
        db.rollback()
        raise HTTPException(500, f"이름 추정 중 서버 오류: {type(e).__name__}: {e}")
    return {"eval": ev, **res, "applied": apply}


@router.get("/{match_id}/players/name-ranks")
def name_ranks(match_id: int, team: str = Query(default="home", pattern="^(home|away)$"), db: Session = Depends(get_db)):
    """확인 안 된 조각마다 유력한 이름 순서(경기 화면 이름 단추 순서). 위치 데이터가 없으면 빈 목록."""
    from app.services import name_learning
    try:
        return name_learning.rank_names(db, _get(db, match_id), team)
    except ValueError:
        return {"ranks": {}, "sub_conflicts": []}


@router.get("/{match_id}/players/team-suspects")
def team_suspects(match_id: int, db: Session = Depends(get_db)):
    """옷 색이 자기 팀보다 반대 팀에 확실히 가까운 조각 — 팀을 잘못 본 것일 수 있다(선수 정리에서 옮기기)."""
    from app.services.roster_service import team_color_suspects
    return {"items": team_color_suspects(db, _get(db, match_id))}


@router.post("/{match_id}/players/swap")
def swap_players(match_id: int, body: SwapRequest, db: Session = Depends(get_db)):
    """같은 장면의 두 사람 이름이 서로 바뀌었을 때 맞바꾼다 (다시 부르면 되돌아간다)."""
    from app.services.roster_service import swap_pieces
    m = _get(db, match_id)
    a_id, b_id, scene, names = body.a, body.b, None, {}
    try:
        if body.at_s is not None:
            # 이 장면의 구간끼리만 맞바꾼다 — 두 조각의 다른 장면(사람이 확인한 이름)은 그대로
            from app.services.piece_service import Scene
            try:
                scene = Scene(db, m)
            except ValueError:
                scene = None
            if scene is not None:
                k = scene.frame(body.at_s)
                a, b = _player(db, match_id, a_id), _player(db, match_id, b_id)
                names = {"a": scene._state(a)[0], "b": scene._state(b)[0]}
                a_id, b_id = scene.isolate(a, k).track_id, scene.isolate(b, k).track_id
        swap_pieces(db, m, a_id, b_id)
        if scene is not None:
            k = scene.frame(body.at_s)
            for tid, name in ((a_id, names["b"]), (b_id, names["a"])):
                if name:
                    scene.set_anchor(_player(db, match_id, tid), k, name)
    except ValueError as e:
        db.rollback()
        raise HTTPException(400, str(e))
    changed = scene.save() if scene is not None else False
    db.commit()
    return {"ok": True, "a": a_id, "b": b_id, "overlay_changed": changed}


@router.post("/{match_id}/players/confirm")
def confirm_players(match_id: int, body: ConfirmRequest, db: Session = Depends(get_db)):
    """한 장면의 추정(물음표) 조각을 한 번에 확정한다. 이미 확인된 같은 선수와 한 장면에 겹치는 조각은 건너뛴다."""
    from app.services.roster_service import confirm_guesses
    m = _get(db, match_id)
    res = confirm_guesses(db, m, body.track_ids)
    if body.at_s is not None and res["confirmed"]:
        # 사람이 이 장면에서 보고 확정했다 → 그 장면을 적어 둔다(나중에 이 조각의 다른 장면을 고쳐도 여기 이름은 남는다)
        from app.services.piece_service import Scene
        try:
            scene = Scene(db, m)
            db.flush()
            for tid in res["confirmed"]:
                h = head_player(db, match_id, tid)
                if h is not None and h.display_name:
                    scene.set_anchor(_player(db, match_id, tid), scene.frame(body.at_s), h.display_name)
        except ValueError:
            pass
    db.commit()
    return {"ok": True, **res}


@router.post("/{match_id}/players/merge")
def merge_players(match_id: int, body: MergeRequest, db: Session = Depends(get_db)):
    """같은 사람인데 여러 트랙으로 나뉜 경우 하나로 합친다 (되돌릴 수 있음)."""
    target = _player(db, match_id, body.target)
    if target.merged_into:
        raise HTTPException(400, "병합 대상이 이미 다른 선수에 병합되어 있습니다")
    for sid in body.sources:
        if sid == body.target:
            continue
        src = _player(db, match_id, sid)
        src.merged_into = target.track_id
        # src에 이미 병합돼 있던 트랙도 target으로 옮긴다
        for child in db.query(MatchPlayer).filter(MatchPlayer.match_id == match_id,
                                                  MatchPlayer.merged_into == sid).all():
            child.merged_into = target.track_id
        if not target.display_name and src.display_name:
            target.display_name = src.display_name
        if target.jersey_number is None and src.jersey_number is not None:
            target.jersey_number = src.jersey_number
    db.commit()
    return {"ok": True}


@router.post("/{match_id}/players/{track_id}/unmerge")
def unmerge_player(match_id: int, track_id: str, db: Session = Depends(get_db)):
    p = _player(db, match_id, track_id)
    p.merged_into, p.auto_merged = None, False
    db.commit()
    return {"ok": True}


@router.post("/{match_id}/players/auto-roster")
def auto_roster(match_id: int, db: Session = Depends(get_db)):
    """선수 조각을 팀당 필드 10 + GK 1 칸에 맞춰 자동으로 합친다 (되돌릴 수 있음)."""
    from app.services import roster_service
    m = _get(db, match_id)
    try:
        return roster_service.auto_roster(db, m)
    except ValueError as e:
        raise HTTPException(400, str(e))


@router.post("/{match_id}/players/auto-roster/undo")
def undo_auto_roster(match_id: int, db: Session = Depends(get_db)):
    from app.services import roster_service
    return {"ok": True, "unmerged": roster_service.undo_auto_roster(db, _get(db, match_id))}


# ── AI 선수 분석 ────────────────────────────────────────────────────────────

def _utc(dt: Optional[datetime]) -> Optional[datetime]:
    """DB에는 UTC naive로 저장 → 응답에는 시간대를 붙여 브라우저가 현지 시각으로 바꾸게 한다."""
    return dt.replace(tzinfo=timezone.utc) if dt is not None and dt.tzinfo is None else dt


def _full_view(db: Session, m: Match) -> Dict:
    view = build_view(db, m)
    view["match"] = _out(m).model_dump(mode="json")
    return view


def _head_player(db: Session, match_id: int, track_id: str) -> MatchPlayer:
    p = head_player(db, match_id, track_id)
    if not p:
        raise HTTPException(404, "선수(트랙)를 찾을 수 없습니다")
    return p


def _current_basis(view: Dict, track_id: str) -> Optional[str]:
    try:
        return context_basis(build_player_context(view, track_id))
    except KeyError:
        return None


def _report_out(p: MatchPlayer, basis: Optional[str]) -> Optional[AIReportOut]:
    try:
        data = json.loads(p.ai_report_json or "")
        return AIReportOut(track_id=p.track_id, report=data["report"], model=data.get("model") or "",
                           usage=data.get("usage") or {}, generated_at=_utc(p.ai_report_at),
                           stale=basis is not None and basis != p.ai_report_basis)
    except (ValueError, KeyError, TypeError):
        return None


def _annotate_ai_reports(db: Session, m: Match, view: Dict) -> None:
    """결과 뷰의 선수마다 ai_report_at·ai_report_stale. 분석이 있는 선수만 기록 해시를 다시 계산한다."""
    rows = {r.track_id: r for r in db.query(MatchPlayer).filter(MatchPlayer.match_id == m.id,
                                                                MatchPlayer.ai_report_at.isnot(None)).all()}
    full = None
    for p in view["players"]:
        r = rows.get(p["track_id"])
        p["ai_report_at"] = _utc(r.ai_report_at).isoformat() if r else None
        p["ai_report_stale"] = None
        if r is None:
            continue
        if full is None:  # 분석은 항상 전체 경기 기록 기준 — 전반/후반 뷰면 전체 뷰를 따로 만든다
            full = view if view.get("period") is None else _full_view(db, m)
        basis = _current_basis(full, p["track_id"])
        p["ai_report_stale"] = None if basis is None else basis != r.ai_report_basis


@router.get("/{match_id}/players/{track_id}/ai-report", response_model=AIReportOut)
def get_ai_report(match_id: int, track_id: str, db: Session = Depends(get_db)):
    """저장된 AI 분석. 없으면 404. stale = 분석 뒤 기록이 바뀜."""
    m = _get(db, match_id)
    _require_result(m)
    p = _head_player(db, match_id, track_id)
    if not p.ai_report_json or not p.ai_report_at:
        raise HTTPException(404, "아직 AI 분석이 없습니다")
    out = _report_out(p, _current_basis(_full_view(db, m), p.track_id))
    if out is None:
        raise HTTPException(404, "저장된 AI 분석을 읽을 수 없습니다. 다시 분석해 주세요.")
    return out


@router.post("/{match_id}/players/{track_id}/ai-report", response_model=AIReportOut)
def create_ai_report(match_id: int, track_id: str, db: Session = Depends(get_db)):
    """전체 경기 기록으로 AI 분석을 새로 만들어 저장한다 (있으면 덮어쓴다). 수십 초 걸릴 수 있다."""
    m = _get(db, match_id)
    _require_result(m)
    p = _head_player(db, match_id, track_id)
    if p.excluded:
        raise HTTPException(400, "제외된 선수는 AI 분석을 받을 수 없습니다")
    if not ai_report_service.is_configured():
        raise HTTPException(503, ai_report_service.NO_KEY_MESSAGE)
    from app.routers.billing import require_premium
    require_premium(db, m)
    head_id = p.track_id
    ctx = build_player_context(_full_view(db, m), head_id)
    db.rollback()  # AI 응답을 기다리는 동안 DB 연결을 붙잡지 않는다
    try:
        out = ai_report_service.generate_player_report(ctx)
    except ai_report_service.AIReportError as e:
        raise HTTPException(e.status_code, e.message)
    p = _head_player(db, match_id, head_id)
    p.ai_report_json = json.dumps({**out, "context_version": ai_report_service.CONTEXT_VERSION}, ensure_ascii=False)
    p.ai_report_at = datetime.utcnow()
    p.ai_report_basis = ctx["basis"]
    db.commit()
    return _report_out(p, ctx["basis"])


def _summary_out(m: Match, basis: Optional[str]) -> Optional[AIMatchSummaryOut]:
    try:
        data = json.loads(m.ai_summary_json or "")
        return AIMatchSummaryOut(summary=data["report"], model=data.get("model") or "", usage=data.get("usage") or {},
                                 generated_at=_utc(m.ai_summary_at),
                                 stale=basis is not None and basis != m.ai_summary_basis)
    except (ValueError, KeyError, TypeError):
        return None


@router.get("/{match_id}/ai-summary", response_model=AIMatchSummaryOut)
def get_ai_summary(match_id: int, db: Session = Depends(get_db)):
    """저장된 AI 경기 요약. 없으면 404. stale = 요약 뒤 기록이 바뀜."""
    m = _get(db, match_id)
    _require_result(m)
    if not m.ai_summary_json or not m.ai_summary_at:
        raise HTTPException(404, "아직 AI 경기 요약이 없습니다")
    out = _summary_out(m, ai_match_service.build_match_context(_full_view(db, m))["basis"])
    if out is None:
        raise HTTPException(404, "저장된 AI 경기 요약을 읽을 수 없습니다. 다시 요약해 주세요.")
    return out


@router.post("/{match_id}/ai-summary", response_model=AIMatchSummaryOut)
def create_ai_summary(match_id: int, db: Session = Depends(get_db)):
    """두 팀 기록으로 AI 경기 요약(무엇이 승부를 갈랐나 + MOM 후보)을 새로 만들어 저장한다."""
    m = _get(db, match_id)
    _require_result(m)
    if not ai_report_service.is_configured():
        raise HTTPException(503, ai_report_service.NO_KEY_MESSAGE)
    from app.routers.billing import require_premium
    require_premium(db, m)
    ctx = ai_match_service.build_match_context(_full_view(db, m))
    db.rollback()  # AI 응답을 기다리는 동안 DB 연결을 붙잡지 않는다
    try:
        out = ai_match_service.generate_match_summary(ctx)
    except ai_report_service.AIReportError as e:
        raise HTTPException(e.status_code, e.message)
    m = _get(db, match_id)
    m.ai_summary_json = json.dumps({**out, "context_version": ai_match_service.CONTEXT_VERSION}, ensure_ascii=False)
    m.ai_summary_at = datetime.utcnow()
    m.ai_summary_basis = ctx["basis"]
    db.commit()
    return _summary_out(m, ctx["basis"])


# ── 이벤트 검수 (잘못 잡힌 기록 고치기·지우기·추가) ────────────────────────

def _track_ids(db: Session, match_id: int) -> set:
    return {tid for (tid,) in db.query(MatchPlayer.track_id).filter(MatchPlayer.match_id == match_id).all()}


def _apply_result(ev: MatchEvent, result: Optional[str], target_given: bool, target: Optional[str]):
    detail = json.loads(ev.detail_json or "{}")
    if target_given:
        ev.target = target
    if ev.kind == "pass":
        if result == "out":
            ev.target, ev.success = None, False
            detail["reason"] = "out"
        elif result == "lost":   # 받은 선수 없이 끊김 (받은 선수를 제외한 뒤 '실패 맞음'으로 확인할 때)
            ev.target, ev.success = None, False
            detail["reason"] = "lost"
        elif result in ("completed", "intercepted"):
            if not ev.target:
                raise HTTPException(422, "패스를 받은(가로챈) 선수를 지정하세요")
            detail["reason"] = result
            ev.success = result == "completed"
        elif target_given and ev.target and detail.get("reason") == "out":
            detail["reason"] = "completed"
    elif ev.kind == "shot":
        if result:
            if result not in ("on_target", "off_target", "blocked"):
                raise HTTPException(422, "슈팅 결과는 on_target / off_target / blocked 중 하나입니다")
            detail["outcome"] = result
            ev.success = result == "on_target"
        if detail.get("outcome") != "blocked":
            ev.target = None   # 빗나감·유효 슈팅에 남은 '막은 선수'는 엑셀·검수 수에 잘못 잡힌다
    elif result:
        raise HTTPException(422, "볼 탈취에는 결과를 지정하지 않습니다")
    ev.detail_json = json.dumps(detail)


def _check_sides(db: Session, match_id: int, ev: MatchEvent):
    """저장한 대로 보이게: 결과 화면은 두 선수의 팀으로 성공·차단을 다시 정하고 자기 자신에게 한 패스는 빼므로
    그렇게 바뀔 조합은 저장 전에 막는다 (합친 조각은 대표 조각 기준)."""
    if not ev.target:
        return
    rows = db.query(MatchPlayer).filter(MatchPlayer.match_id == match_id).all()
    head = _heads(rows)
    team = {r.track_id: r.team for r in rows}
    p, tg = head.get(ev.player, ev.player), head.get(ev.target, ev.target)
    if p == tg:
        raise HTTPException(422, "같은 선수를 상대로 고를 수 없습니다")
    same = team.get(p) == team.get(tg)
    reason = json.loads(ev.detail_json or "{}").get("reason")
    if ev.kind == "pass" and reason == "completed" and not same:
        raise HTTPException(422, "성공 패스는 같은 팀 선수가 받아야 합니다 — 상대가 받았으면 '차단'으로 고르세요")
    if ev.kind == "pass" and reason == "intercepted" and same:
        raise HTTPException(422, "가로챈 선수는 상대 팀이어야 합니다 — 같은 팀이 받았으면 '성공'으로 고르세요")
    if ev.kind in ("recovery", "shot") and same:
        raise HTTPException(422, "뺏긴(막은) 선수는 상대 팀이어야 합니다")


@router.patch("/{match_id}/events/{event_id}")
def update_event(match_id: int, event_id: int, body: EventUpdate, db: Session = Depends(get_db)):
    m = _get(db, match_id)
    _require_result(m)
    ev = db.get(MatchEvent, event_id)
    if not ev or ev.match_id != match_id or ev.kind == "possession":
        raise HTTPException(404, "이벤트를 찾을 수 없습니다")
    data = body.model_dump(exclude_unset=True)
    ids = _track_ids(db, match_id)
    for key in ("player", "target"):
        if data.get(key) and data[key] not in ids:
            raise HTTPException(422, f"없는 선수(트랙)입니다: {data[key]}")
    if data.get("deleted") is not None:
        ev.deleted = data["deleted"]
    if data.get("player"):
        ev.player = data["player"]
    if data.get("kind") and data["kind"] != ev.kind and ev.kind in ("pass", "shot"):
        ev.kind = data["kind"]
        detail = json.loads(ev.detail_json or "{}")
        detail.pop("reason" if ev.kind == "shot" else "outcome", None)
        ev.detail_json = json.dumps(detail)
        if ev.kind == "shot":
            ev.target = None
    if data.get("t") is not None:
        # 끝난 시각도 같이 옮긴다 — 시작만 옮기면 키패스(받은 시각→슈팅)가 틀어진다
        if ev.t_end is not None:
            ev.t_end = max(data["t"], ev.t_end + data["t"] - ev.t)
        ev.t = data["t"]
    _apply_result(ev, data.get("result"), "target" in data, data.get("target"))
    if not ev.deleted and {"player", "target", "result", "kind"} & set(data):
        _check_sides(db, match_id, ev)   # 지우기·시각만 옮기기는 (선수 정리로 팀이 바뀐 기록이라도) 막지 않는다
    ev.edited = True
    db.commit()
    return {"ok": True, "id": ev.id}


@router.post("/{match_id}/events", status_code=201)
def create_event(match_id: int, body: EventCreate, db: Session = Depends(get_db)):
    """자동 분석이 놓친 패스·슈팅·탈취를 직접 추가."""
    m = _get(db, match_id)
    _require_result(m)
    ids = _track_ids(db, match_id)
    for tid in (body.player, body.target):
        if tid and tid not in ids:
            raise HTTPException(422, f"없는 선수(트랙)입니다: {tid}")
    p = _player(db, match_id, body.player)
    last = db.query(MatchEvent.seq).filter(MatchEvent.match_id == match_id).order_by(MatchEvent.seq.desc()).first()
    ev = MatchEvent(match_id=match_id, seq=(last[0] + 1) if last else 0, kind=body.kind, t=body.t, t_end=body.t,
                    team=p.team, player=body.player, target=body.target, success=None, detail_json="{}",
                    manual=True, edited=True)
    default = {"pass": "completed" if body.target else "out", "shot": "off_target"}.get(body.kind)
    _apply_result(ev, body.result or default, False, None)
    _check_sides(db, match_id, ev)
    db.add(ev)
    db.commit()
    return {"ok": True, "id": ev.id}


@router.post("/{match_id}/events/reset")
def reset_events(match_id: int, db: Session = Depends(get_db)):
    """직접 추가한 이벤트를 지우고 지운 이벤트를 되살린다 (선수·결과 수정은 유지)."""
    _get(db, match_id)
    db.query(MatchEvent).filter(MatchEvent.match_id == match_id, MatchEvent.manual.is_(True)).delete()
    db.query(MatchEvent).filter(MatchEvent.match_id == match_id).update({MatchEvent.deleted: False})
    db.commit()
    return {"ok": True}


# ── 업로드된 영상 목록 (예전에 올린 영상 찾아 다시 분석) ──────────────────────

videos_router = APIRouter(prefix="/api/videos", tags=["videos"])


@videos_router.get("")
def list_videos(db: Session = Depends(get_db)):
    """영상이 연결된 경기 + 저장소(R2)에는 있지만 어느 경기에도 연결되지 않은 영상."""
    matches = db.query(Match).filter(Match.video_url.isnot(None)).order_by(Match.created_at.desc()).all()
    out = []
    for m in matches:
        out.append({
            "match_id": m.id, "title": m.title, "date": m.date, "video_filename": m.video_filename,
            "video_url": m.video_url, "status": m.status, "analysis_version": m.analysis_version or 0,
            "data_source": m.data_source,
            "needs_analysis": (m.analysis_version or 0) != CURRENT_VERSION or m.data_source != "video",
        })
    from app.services import storage_service
    linked = {m.video_url for m in matches}
    orphans = [o for o in storage_service.list_videos() if o["url"] not in linked]
    return {"matches": out, "orphans": orphans, "storage": storage_service.is_configured()}


# ── 선수 프로필 (여러 경기 누적, 이름 기준) ─────────────────────────────────

players_router = APIRouter(prefix="/api/players", tags=["players"])

PROFILE_SUM = ("touches", "passes_attempted", "passes_completed", "passes_failed", "forward_passes", "key_passes",
               "shots", "shots_on_target", "xg", "interceptions", "recoveries", "dispossessed", "seconds_tracked")


def _collect_profiles(db: Session) -> Dict[str, Dict]:
    match_ids = [mid for (mid,) in db.query(MatchPlayer.match_id)
                 .filter(MatchPlayer.display_name.isnot(None)).distinct().all()]
    profiles: Dict[str, Dict] = {}
    for mid in match_ids:
        m = db.get(Match, mid)
        if not m or (m.analysis_version or 0) != CURRENT_VERSION:
            continue
        view = build_view(db, m, include_events=False)
        for p in view["players"]:
            if not p["display_name"] or p["excluded"]:
                continue
            key = p["display_name"].strip()
            prof = profiles.setdefault(key, {"name": key, "jersey_number": p["jersey_number"],
                                             "matches": [], "totals": {k: 0 for k in PROFILE_SUM}})
            s = p["stats"]
            for k in PROFILE_SUM:
                prof["totals"][k] += s.get(k) or 0
            prof["matches"].append({
                "match_id": m.id, "title": m.title, "date": m.date, "data_source": m.data_source,
                "team_name": m.home_team_name if p["team"] == "home" else m.away_team_name,
                "track_id": p["track_id"], "stats": {k: s.get(k) for k in PROFILE_SUM + (
                    "pass_accuracy", "minutes_tracked")},
            })
    for prof in profiles.values():
        t = prof["totals"]
        t["pass_accuracy"] = round(t["passes_completed"] / t["passes_attempted"] * 100, 1) if t["passes_attempted"] else None
        t["xg"] = round(t["xg"], 2)
        t["minutes"] = round(t["seconds_tracked"] / 60, 1)
        prof["match_count"] = len(prof["matches"])
        prof["matches"].sort(key=lambda mm: mm["match_id"], reverse=True)
    return profiles


@players_router.get("")
def list_profiles(db: Session = Depends(get_db)):
    profs = _collect_profiles(db)
    return sorted(({k: v for k, v in p.items() if k != "matches"} for p in profs.values()),
                  key=lambda p: (-p["match_count"], p["name"]))


@players_router.get("/{name}")
def get_profile(name: str, db: Session = Depends(get_db)):
    prof = _collect_profiles(db).get(name.strip())
    if not prof:
        raise HTTPException(404, "해당 이름의 선수 기록이 없습니다")
    return prof
