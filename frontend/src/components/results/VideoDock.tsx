'use client'
import { forwardRef, useCallback, useEffect, useImperativeHandle, useMemo, useRef, useState } from 'react'
import { ChevronDown, Maximize2, Minimize2, Pause, Play, RotateCcw, SkipBack, SkipForward, Tag, X } from 'lucide-react'
import { api } from '@/lib/api'
import { MatchResult, Overlay, Team } from '@/lib/types'
import { fmtClock, playerName, teamInfo } from '@/lib/utils'
import { drawFrame, namesCfg, prepare } from './VideoReview'

/** player: 이 장면의 주인공 (영상 위에 이름과 굵은 테두리로 표시) */
/** pre/post: 기준 시각 앞뒤로 보여 줄 길이(초). 기본은 앞 3초·뒤 4초 */
export interface Clip { t: number; label: string; player?: string; pre?: number; post?: number; team?: Team }

export interface VideoDockHandle {
  /** 분석 기준 시각(초)으로 이동 — 3초 앞부터 재생 */
  seek: (t: number, label?: string, player?: string, team?: Team) => void
  /** 장면 여러 개를 이어서 재생 (하이라이트) */
  playClips: (clips: Clip[]) => void
  /** 지금 영상 위치를 분석 기준 시각으로 (영상이 열려 있지 않으면 null) */
  currentTime: () => number | null
  /** 장면 이동 없이 플레이어만 연다 — 처음 열 때는 분석 시작 지점에서 */
  open: () => void
}

const PRE = 3
const POST = 4

/**
 * 이벤트를 누르면 화면 구석에서 해당 장면을 재생하는 플레이어.
 * 영상 위에 선수 머리 위 이름표(영상 검수와 같은 그림)와 '누구의 장면인지' 자막을 겹친다.
 */
const VideoDock = forwardRef<VideoDockHandle, { src: string; offset?: number; matchId?: number; result?: MatchResult }>(
  function VideoDock({ src, offset = 0, matchId, result }, ref) {
  const video = useRef<HTMLVideoElement>(null)
  const canvas = useRef<HTMLCanvasElement>(null)
  const [open, setOpen] = useState(false)
  const [big, setBig] = useState(false)
  const [clip, setClip] = useState<Clip | null>(null)
  const [error, setError] = useState(false)
  const [showNames, setShowNames] = useState(true)
  const [overlay, setOverlay] = useState<Overlay | null>(null)
  const queue = useRef<Clip[]>([])
  const [qInfo, setQInfo] = useState<{ i: number; n: number } | null>(null)
  // 이어보기가 마지막 장면까지 끝났다 — 장면 목록은 그대로 두고 멈춘다 (되감아도 그 장면 안에서만 재생)
  const [ended, setEnded] = useState(false)
  const clipEnd = useRef<number | null>(null)
  const startAtOffset = useRef(false)
  const pendingSeek = useRef<number | null>(null)
  // 휴대폰(폭 640 미만): 유튜브처럼 영상을 맨 위에 고정하고 내용은 그 아래에서 넘긴다. 접으면 아래 작은 플레이어
  const [mobile, setMobile] = useState(false)
  const [mini, setMini] = useState(false)
  const [paused, setPaused] = useState(true)
  const box = useRef<HTMLDivElement>(null)
  useEffect(() => {
    const mq = window.matchMedia('(max-width: 639px)')
    const on = () => setMobile(mq.matches)
    on()
    mq.addEventListener('change', on)
    return () => mq.removeEventListener('change', on)
  }, [])
  const pinned = open && mobile && !mini
  const minied = open && mobile && mini
  useEffect(() => {
    if (!minied) return
    document.documentElement.classList.add('player-mini')
    return () => document.documentElement.classList.remove('player-mini')
  }, [minied])
  useEffect(() => {
    const root = document.documentElement
    if (!pinned || !box.current) return
    const el = box.current
    const set = () => root.style.setProperty('--player-h', `${Math.ceil(el.getBoundingClientRect().height)}px`)
    set()
    root.classList.add('player-pinned')
    const ro = new ResizeObserver(set)
    ro.observe(el)
    return () => { ro.disconnect(); root.classList.remove('player-pinned'); root.style.removeProperty('--player-h') }
  }, [pinned])

  // 이름표용 선수 위치 — 처음 열 때 한 번 받는다
  useEffect(() => {
    if (!open || overlay || !matchId) return
    api.getOverlay(matchId).then(d => setOverlay(d)).catch(() => setOverlay(null))
  }, [open, overlay, matchId])
  const prep = useMemo(() => (overlay ? prepare(overlay) : null), [overlay])

  /** 재생 시작. 자동재생이 막히면(휴대폰) 소리를 끄고 다시 시도한다 — 안 그러면 검은 화면으로 멈춰 있다 */
  const play = useCallback((v: HTMLVideoElement) => {
    v.play().catch(() => { v.muted = true; v.play().catch(() => { /* 사용자가 재생 버튼을 누른다 */ }) })
  }, [])

  const go = useCallback((t: number, pre: number = PRE) => {
    startAtOffset.current = false
    const target = Math.max(0, t + offset - pre)
    const v = video.current
    // 영상 정보가 오기 전에 위치를 바꾸면 무시되거나 첫 화면이 안 그려진다 → 정보가 오면 그때 이동한다
    if (!v || v.readyState < 1) { pendingSeek.current = target; return }
    v.currentTime = target
    play(v)
  }, [offset, play])

  const playIndex = useCallback((i: number) => {
    const c = queue.current[i]
    if (!c) {
      // 마지막 장면이 끝났다: 목록을 지우면 되감았을 때 경기 전체가 이어서 나온다 → 목록을 남기고 멈춘다
      video.current?.pause()
      if (queue.current.length) setEnded(true)
      else { setQInfo(null); clipEnd.current = null }
      return
    }
    setEnded(false)
    setQInfo({ i, n: queue.current.length })
    setClip(c)
    clipEnd.current = c.t + offset + (c.post ?? POST)
    go(c.t, c.pre ?? PRE)
  }, [go, offset])

  useImperativeHandle(ref, () => ({
    seek: (t, label, player, team) => {
      setMini(false)
      queue.current = []
      setEnded(false)
      setQInfo(null)
      clipEnd.current = null
      setOpen(true)
      setClip({ t, label: label ?? '장면', player, team })
      go(t)
    },
    playClips: clips => {
      if (!clips.length) return
      setMini(false)
      queue.current = clips
      setOpen(true)
      playIndex(0)
    },
    currentTime: () => (open && video.current ? Math.max(0, video.current.currentTime - offset) : null),
    open: () => {
      setMini(false)
      queue.current = []
      setEnded(false)
      setQInfo(null)
      clipEnd.current = null
      if (!open) {
        startAtOffset.current = true
        setClip(null)
      }
      setOpen(true)
    },
  }), [go, playIndex, open, offset])

  // 이름표 그리기: 재생 중에는 매 프레임, 멈추면 한 번
  const star = clip?.player && result ? result.players.find(p => p.track_id === clip.player || p.merged_from.includes(clip.player!)) : null
  const action = star && clip ? clip.label.replace(`${playerName(star)} · `, '').replace(playerName(star), '').trim() : ''
  // 장면 주인공 이름은 고정 자막이 아니라 그 선수 머리 위에 붙어 다닌다
  const cfg = useMemo(() => (result && prep ? namesCfg(result, prep, star?.track_id ?? '', showNames,
    star ? `${playerName(star)}${action ? ` · ${action}` : ''}` : undefined, clip?.team) : null),
    [result, prep, star, action, showNames, clip?.team])
  useEffect(() => {
    const v = video.current, cv = canvas.current
    if (!open || !v || !cv) return
    let raf = 0
    const dpr = Math.min(2, window.devicePixelRatio || 1)
    const resize = () => {
      const r = cv.getBoundingClientRect()
      cv.width = Math.round(r.width * dpr)
      cv.height = Math.round(r.height * dpr)
    }
    const draw = () => drawFrame(cv, v, dpr, cfg)
    const loop = () => { draw(); raf = !v.paused && !v.ended ? requestAnimationFrame(loop) : 0 }
    const onPlay = () => { if (!raf) raf = requestAnimationFrame(loop) }
    const onStill = () => { if (raf) cancelAnimationFrame(raf); raf = 0; draw() }
    resize()
    const ro = new ResizeObserver(() => { resize(); draw() })
    ro.observe(cv)
    v.addEventListener('play', onPlay)
    v.addEventListener('pause', onStill)
    v.addEventListener('seeked', onStill)
    v.addEventListener('loadeddata', onStill)
    if (!v.paused) onPlay(); else draw()
    return () => {
      cancelAnimationFrame(raf)
      ro.disconnect()
      v.removeEventListener('play', onPlay)
      v.removeEventListener('pause', onStill)
      v.removeEventListener('seeked', onStill)
      v.removeEventListener('loadeddata', onStill)
    }
  }, [open, cfg, big, mobile, mini])

  if (!open) return null
  const starTeam = star && result ? teamInfo(result.match, star.team) : null
  const close = () => { video.current?.pause(); queue.current = []; setQInfo(null); setEnded(false); clipEnd.current = null; setMini(false); setOpen(false) }
  const title = clip ? `${fmtClock(clip.t)} ${clip.label}` : '경기 영상'
  const togglePlay = () => { const v = video.current; if (v) { if (v.paused) play(v); else v.pause() } }
  const miniMode = mobile && mini
  // 같은 <video>를 그대로 두고 겉모양만 바꾼다 (모양이 바뀔 때 영상이 처음부터 다시 불러와지지 않게)
  const shell = mobile
    ? (mini
      ? 'fixed z-[68] inset-x-0 bottom-[var(--bottom-h)] bg-ink-900 border-t border-ink-700 flex items-center shadow-2xl'
      : 'fixed z-[68] inset-x-0 top-0 bg-black flex flex-col')
    : `fixed z-[68] bottom-4 right-4 bg-black rounded-lg shadow-2xl overflow-hidden border border-ink-700 transition-all flex flex-col
      ${big ? 'left-4 sm:left-auto sm:w-[760px]' : 'w-[min(380px,calc(100vw-2rem))]'}`
  return (
    <div ref={box} className={shell} style={mobile && !mini ? { paddingTop: 'env(safe-area-inset-top)' } : undefined}>
      <div className={miniMode
        ? 'order-2 flex-1 min-w-0 flex items-center gap-1 pl-3 pr-1 text-ink-100'
        : `${mobile ? 'order-2 bg-ink-950 border-b border-ink-800 py-1.5' : 'order-1 bg-ink-900 py-2'} flex items-center gap-2 px-3 text-xs text-ink-200`}>
        {miniMode ? (
          <button type="button" onClick={() => setMini(false)} className="flex-1 min-w-0 text-left py-2" aria-label="영상 크게 보기">
            <span className="block text-[13px] font-semibold truncate">{title}</span>
            <span className="block text-[11px] text-ink-400 truncate">{result?.match.title ?? ''}</span>
          </button>
        ) : (
          <span className="flex-1 truncate font-semibold">{title}</span>
        )}
        {!miniMode && qInfo && (
          <>
            <span className="text-volt num">{qInfo.i + 1}/{qInfo.n}</span>
            {qInfo.n > 1 && (
              <button onClick={() => playIndex(Math.max(0, qInfo.i - 1))} aria-label="이전 장면" className="hover:text-white p-1.5 -m-1"><SkipBack className="w-4 h-4" /></button>
            )}
            <button onClick={() => playIndex(qInfo.i)} aria-label="이 장면 다시 보기" className="hover:text-white p-1.5 -m-1"><RotateCcw className="w-4 h-4" /></button>
            {qInfo.n > 1 && (
              <button onClick={() => playIndex(qInfo.i + 1)} aria-label="다음 장면" className="hover:text-white p-1.5 -m-1"><SkipForward className="w-4 h-4" /></button>
            )}
          </>
        )}
        {miniMode && (
          <button onClick={togglePlay} aria-label={paused ? '재생' : '일시정지'} className="p-2.5">
            {paused ? <Play className="w-5 h-5" fill="currentColor" /> : <Pause className="w-5 h-5" fill="currentColor" />}
          </button>
        )}
        {!miniMode && prep && (
          <button onClick={() => setShowNames(s => !s)} aria-label="선수 이름표" aria-pressed={showNames}
            className={`p-1.5 -m-1 ${showNames ? 'text-volt' : 'hover:text-white'}`}>
            <Tag className="w-4 h-4" />
          </button>
        )}
        {mobile ? (
          !miniMode && (
            <button onClick={() => setMini(true)} aria-label="작게 접기" className="hover:text-white p-1.5 -m-1">
              <ChevronDown className="w-5 h-5" />
            </button>
          )
        ) : (
          <button onClick={() => setBig(b => !b)} aria-label="크기 전환" className="hover:text-white">
            {big ? <Minimize2 className="w-4 h-4" /> : <Maximize2 className="w-4 h-4" />}
          </button>
        )}
        <button onClick={close} aria-label="닫기" className={miniMode ? 'p-2.5' : 'hover:text-white p-1.5 -m-1'}>
          <X className={miniMode ? 'w-5 h-5' : 'w-4 h-4'} />
        </button>
      </div>
      {error ? (
        <p className={`order-1 text-xs text-ink-300 ${miniMode ? 'w-32 p-2' : 'p-4'}`}>영상을 불러올 수 없습니다. 저장소 주소나 권한을 확인하세요.</p>
      ) : (
        <div className={`relative ${miniMode ? 'order-1 w-32 shrink-0' : mobile ? 'order-1' : 'order-2'}`}>
          <video ref={video} src={src} controls={!miniMode} playsInline preload="auto" className="w-full aspect-video bg-black block"
            onError={() => setError(true)}
            onPlay={() => setPaused(false)} onPause={() => setPaused(true)}
            onLoadedMetadata={e => {
              const v = e.currentTarget
              if (pendingSeek.current !== null) {
                v.currentTime = pendingSeek.current
                pendingSeek.current = null
                play(v)
                return
              }
              if (!startAtOffset.current) return
              startAtOffset.current = false
              if (v.currentTime < offset) v.currentTime = offset
            }}
            onTimeUpdate={e => {
              if (clipEnd.current === null || !qInfo || e.currentTarget.currentTime < clipEnd.current) return
              // 끝난 뒤 되감아 다시 보는 중이면 그 장면 끝에서 다시 멈춘다 (경기 전체로 넘어가지 않는다)
              if (ended) e.currentTarget.pause()
              else playIndex(qInfo.i + 1)
            }} />
          {miniMode && <button type="button" className="absolute inset-0" onClick={() => setMini(false)} aria-label="영상 크게 보기" />}
          {!miniMode && ended && qInfo && (
            <div className="absolute inset-x-0 top-1/2 -translate-y-1/2 flex justify-center gap-2 z-10">
              <button type="button" onClick={() => playIndex(0)} className="btn-primary !py-1.5 shadow-lg">
                <RotateCcw className="w-4 h-4" />{qInfo.n > 1 ? '처음부터 다시 보기' : '다시 보기'}
              </button>
            </div>
          )}
          {/* 선수 머리 위 이름표 — 클릭은 영상 조작 막대로 그대로 통과한다 */}
          <canvas ref={canvas} className={`absolute inset-0 w-full h-full pointer-events-none ${miniMode ? 'hidden' : ''}`} aria-hidden />
          {/* 선수 위치를 모르는 순간(오버레이 없음)에만 오른쪽 위에 누구의 장면인지 적는다 */}
          {!miniMode && clip && (!prep || !star) && (
            <div className="absolute right-2 top-2 max-w-[70%] pointer-events-none flex items-center gap-1.5 rounded-md bg-black/70 px-2 py-1 text-white">
              {starTeam && <span className="w-2.5 h-2.5 rounded-full shrink-0" style={{ background: starTeam.color }} />}
              <span className="text-[13px] font-semibold truncate">{star ? playerName(star) : clip.label}</span>
              {star && action && <span className="text-[11px] text-white/70 truncate">{action}</span>}
            </div>
          )}
        </div>
      )}
    </div>
  )
})

export default VideoDock
