'use client'
import { RefObject, useEffect, useMemo, useRef, useState } from 'react'
import { Check, ChevronLeft, ChevronRight, Pause, Play, SkipForward } from 'lucide-react'
import { toast } from 'sonner'
import { api, ApiError, SubConflict } from '@/lib/api'
import { MatchResult, Overlay, PlayerRow, RosterEntry, Team } from '@/lib/types'
import { cn, fmtClock, isGk, mainRoster, playerName, teamInfo } from '@/lib/utils'

type Box = [number, number, number, number]
/** 한 장면의 한 사람 = 트랙 조각 하나. p는 그 조각이 지금 속한 선수, guessed는 자동 정리가 짐작으로 붙인 조각,
 *  dup은 같은 장면에 같은 선수(확인된 조각)가 둘 이상 — 한 명은 다른 사람이다 */
type Seen = { tid: string; p: PlayerRow; box: Box; guessed: boolean; dup: boolean }

/** 선수 위치 데이터(수 MB)는 경기당 한 번만 받는다 */
const overlayCache = new Map<number, Promise<Overlay | null>>()
function loadOverlay(matchId: number) {
  let p = overlayCache.get(matchId)
  if (!p) {
    p = api.getOverlay(matchId).catch(() => null)
    overlayCache.set(matchId, p)
  }
  return p
}

interface Props {
  matchId: number
  result: MatchResult
  src: string
  rosters: Partial<Record<'home' | 'away', RosterEntry[]>>
  /** 이름을 넣을 팀 — 기본 우리 팀, 사용자가 고르면 상대 팀 */
  team: Team
  /** 이 경기 명단 — 이름 칸에서 누르기만 한다 */
  lineup: string[]
  /** 명단에 없는 이름을 직접 넣으면 명단에도 넣는다 */
  onAddName: (name: string) => Promise<void>
  onChanged: () => Promise<void>
}

/**
 * 경기 영상의 한 장면(처음엔 경기 시작 무렵, 선수가 가장 많이 보이는 장면)을 멈춰 놓고
 * 그 화면에 잡힌 선수마다 상자를 그린다. 상자나 아래 확대 사진 옆 칸에 번호·이름을 넣는다.
 * 같은 이름을 넣은 트랙은 서버가 한 선수로 합친다.
 */
export default function KickoffNaming({ matchId, result, src, rosters, team, lineup, onAddName, onChanged }: Props) {
  const [overlay, setOverlay] = useState<Overlay | null | undefined>(undefined)
  useEffect(() => { loadOverlay(matchId).then(setOverlay) }, [matchId])
  // 이름을 장면 구간에만 붙이려고 서버가 조각을 자르면 상자 데이터가 바뀐다 → 다시 받는다
  const reloadOverlay = async () => {
    overlayCache.delete(matchId)
    setOverlay(await loadOverlay(matchId))
  }

  // 조각 id → 지금 기록상의 선수, 그리고 자동 정리가 짐작으로 붙인 조각인지
  const head = useMemo(() => {
    const m = new Map<string, { p: PlayerRow; guessed: boolean }>()
    for (const p of result.players) {
      m.set(p.track_id, { p, guessed: false })
      const g = new Set(p.guessed_from ?? [])
      for (const id of p.merged_from) m.set(id, { p, guessed: g.has(id) })
    }
    return m
  }, [result.players])
  const main = useMemo(() => mainRoster(result.players), [result.players])
  // 고른 팀(기본 우리 팀) 선수에만 상자를 그린다
  const us = team
  const usName = teamInfo(result.match, us).name

  // 프레임 번호 → 그 프레임에 잡힌 [트랙, 박스]
  const byK = useMemo(() => {
    const m = new Map<number, [string, Box][]>()
    if (!overlay) return m
    for (const [tid, rows] of Object.entries(overlay.tracks ?? {})) {
      for (const r of rows) {
        let a = m.get(r[0])
        if (!a) m.set(r[0], (a = []))
        a.push([tid, [r[1], r[2], r[3], r[4]]])
      }
    }
    return m
  }, [overlay])

  // 조각마다 처음·마지막으로 보인 시각(초)
  const spans = useMemo(() => {
    const m = new Map<string, [number, number]>()
    if (!overlay) return m
    for (const [tid, rows] of Object.entries(overlay.tracks ?? {})) {
      if (rows.length) m.set(tid, [overlay.start_s + rows[0][0] * overlay.step, overlay.start_s + rows[rows.length - 1][0] * overlay.step])
    }
    return m
  }, [overlay])

  /** 프레임 k에 보이는 우리 팀 사람마다 상자 하나 (같은 선수로 묶인 조각이 둘이어도 둘 다 보여 준다), 왼쪽부터 */
  const seenAt = (k: number): Seen[] => {
    const out: Seen[] = []
    for (const [tid, box] of byK.get(k) ?? []) {
      const h = head.get(tid)
      if (!h || h.p.excluded || h.p.team !== us) continue
      out.push({ tid, p: h.p, box, guessed: h.guessed, dup: false })
    }
    // 같은 장면에 같은 선수가 둘: 확인된 조각끼리면 이름이 잘못 들어간 것이고, 짐작 조각은 그 사람이 아니다
    const conf = new Map<string, number>()
    for (const x of out) if (!x.guessed) conf.set(x.p.track_id, (conf.get(x.p.track_id) ?? 0) + 1)
    for (const x of out) {
      const n = conf.get(x.p.track_id) ?? 0
      if (x.guessed && n > 0) {
        x.guessed = false
        x.p = { ...x.p, display_name: null, jersey_number: null }
      } else if (!x.guessed && n > 1 && x.p.display_name) {
        x.dup = true
      }
    }
    return out.sort((a, b) => a.box[0] - b.box[0])
  }
  /** 사람이 확인한 이름이 붙은 상자 */
  const isNamed = (x: Seen) => !!x.p.display_name && !x.guessed && !x.dup

  // 건너뛴 조각: 사람들이 뭉쳐 있어 누가 누구인지 가릴 수 없는 조각. 확인할 조각 수에서 빼고 다시 데려오지 않는다.
  // 이름은 아무것도 바꾸지 않는다(이름 없음·물음표 그대로). 이 브라우저에 기억해 두어 다시 열어도 남는다.
  const skipKey = `kickoff-skip:${matchId}:${team}`
  const [skipped, setSkipped] = useState<Set<string>>(new Set())
  useEffect(() => {
    try {
      const v = JSON.parse(window.localStorage.getItem(skipKey) ?? '[]')
      setSkipped(new Set(Array.isArray(v) ? v.filter((x): x is string => typeof x === 'string') : []))
    } catch { setSkipped(new Set()) }
  }, [skipKey])
  const saveSkipped = (next: Set<string>) => {
    setSkipped(next)
    try { window.localStorage.setItem(skipKey, JSON.stringify(Array.from(next))) } catch { /* 저장 못 해도 이번 화면에서는 동작 */ }
  }
  /** 이 상자를 지금 확인해야 하는가 — 확인된 이름도 아니고 건너뛰지도 않았다 */
  const needs = (x: Seen) => !isNamed(x) && !skipped.has(x.tid)

  /** 이 팀 선수가 화면에 보인 시간 중 이름 확인 / 추정(물음표) / 이름 없음 비율, 그리고 이름 없는 조각 목록(오래 보인 것부터).
   *  장면으로 세면 대부분의 장면에 이름 없는 상자가 하나쯤 있어 끝이 안 보인다 — 조각으로 세어 남은 개수를 보여 준다.
   *  3초도 안 보인 아주 짧은 조각은 빼고 센다 */
  const { progress, todo, unnamedN, guessN, skippedN } = useMemo(() => {
    let named = 0, guessed = 0, none = 0
    const frames = new Map<string, number[]>()
    const guessFrames = new Map<string, number[]>()
    const add = (m: Map<string, number[]>, tid: string, k: number) => {
      let a = m.get(tid)
      if (!a) m.set(tid, (a = []))
      a.push(k)
    }
    for (const k of Array.from(byK.keys()).sort((a, b) => a - b)) {
      for (const x of seenAt(k)) {
        if (isNamed(x)) named++
        else if (x.guessed && x.p.display_name) { guessed++; add(guessFrames, x.tid, k) }
        else { none++; add(frames, x.tid, k) }
      }
    }
    const step = overlay?.step ?? 1
    const list = (m: Map<string, number[]>, guess: boolean) => Array.from(m.entries())
      .filter(([tid, ks]) => ks.length * step >= 3 && !(guess && frames.has(tid)))
      .map(([tid, ks]) => ({ tid, k: ks[Math.floor(ks.length / 2)], secs: ks.length * step, guess }))
      .sort((a, b) => b.secs - a.secs)
    // 확인할 조각 = 이름 없는 것(오래 보인 것부터) + 물음표(추정). 사람이 이름을 넣거나 '맞음'을 누를 때마다 하나씩 준다.
    // (이름 없는 조각만 세면, 이름을 확인할 때 같은 장면의 틀린 추정이 튕겨 나와 '이름 없음'이 되어 수가 줄지 않아 보였다)
    const everyUnn = list(frames, false), everyGs = list(guessFrames, true)
    const unn = everyUnn.filter(x => !skipped.has(x.tid)), gs = everyGs.filter(x => !skipped.has(x.tid))
    const t = named + guessed + none
    return {
      progress: t ? { named: Math.round((100 * named) / t), guessed: Math.round((100 * guessed) / t), none: Math.round((100 * none) / t) } : null,
      todo: [...unn, ...gs],
      unnamedN: unn.length,
      guessN: gs.length,
      skippedN: everyUnn.length + everyGs.length - unn.length - gs.length,
    }
    // eslint-disable-next-line react-hooks/exhaustive-deps
  }, [byK, head, skipped])

  /** from~to 사이에서 (점수가 가장 높은) 장면 — 주전 선수가 많이, 이름 없는 선수가 많이 보일수록 높다.
   *  이름 없는 장면을 찾을 때는 3초도 안 보인 아주 짧은 조각은 세지 않는다 */
  const bestFrame = (from: number, to: number, unnamedOnly: boolean): number | null => {
    let best: number | null = null, bestScore = 0
    for (let k = Math.max(0, from); k <= to; k++) {
      const s = seenAt(k)
      if (!s.length) continue
      let score = 0
      for (const x of s) {
        if (unnamedOnly && (isNamed(x) || (x.guessed && x.p.display_name) || x.p.stats.seconds_tracked < 3)) continue
        score += main.has(x.p.track_id) ? 1 : 0.2
      }
      if (score > bestScore + 0.01) { best = k; bestScore = score }
    }
    return best
  }

  const [k, setK] = useState<number | null>(null)
  const startK = useMemo(() => {
    if (!overlay || !byK.size) return null
    const first = Math.min(...byK.keys())
    return bestFrame(first, first + Math.round(30 / overlay.step), false) ?? first
    // eslint-disable-next-line react-hooks/exhaustive-deps
  }, [overlay, byK])

  const video = useRef<HTMLVideoElement>(null)
  const [playing, setPlaying] = useState(false)
  const [frameTick, setFrameTick] = useState(0)
  const [videoError, setVideoError] = useState(false)
  const timeOf = (kk: number) => (overlay ? overlay.start_s + kk * overlay.step : 0)
  // 경기 시간(이 분석 영상의 시작부터) — 재생 중에도 따라간다
  const off = result.meta.start_s ?? 0
  const total = Math.max(0, result.meta.duration_s ?? 0)
  const [clock, setClock] = useState<number | null>(null)
  useEffect(() => { if (k != null) setClock(timeOf(k) - off) }, [k])  // eslint-disable-line react-hooks/exhaustive-deps
  const kOf = (t: number) => (overlay ? Math.round((t - overlay.start_s) / overlay.step) : 0)

  const seekK = (kk: number) => {
    const v = video.current
    if (!v || !overlay) return
    v.pause()
    setK(kk)
    v.currentTime = Math.max(0, timeOf(kk))
  }
  // 영상 정보와 위치 데이터가 둘 다 준비되면 시작 장면으로
  const [meta, setMeta] = useState(false)
  useEffect(() => {
    if (meta && startK != null && k == null) seekK(startK)
    // eslint-disable-next-line react-hooks/exhaustive-deps
  }, [meta, startK])

  // 재생 중에는 상자를 숨기고, 멈추면 그 장면의 프레임으로 맞춘다
  const onPause = () => {
    setPlaying(false)
    const v = video.current
    if (v && overlay) {
      // 가장 가까운, 선수 위치가 기록된 프레임
      const at = kOf(v.currentTime)
      for (let d = 0; d < 10; d++) {
        if (byK.has(at - d)) { setK(at - d); break }
        if (byK.has(at + d)) { setK(at + d); break }
      }
    }
  }

  const seen = useMemo(() => (k == null ? [] : seenAt(k)),
    // eslint-disable-next-line react-hooks/exhaustive-deps
    [k, byK, head])
  const [active, setActive] = useState<string | null>(null)
  const cards = useRef(new Map<string, HTMLElement>())
  const list = useRef<HTMLUListElement>(null)
  // 상자가 안 보이는 사람: 상대 팀으로 잘못 잡혔거나 제외된 조각일 수 있다 → 숨긴 상자도 흐리게 보여 주고 우리 팀으로 옮긴다
  const [showOthers, setShowOthers] = useState(false)
  const [otherPick, setOtherPick] = useState<string | null>(null)
  // 옷 색이 우리 팀인데 상대 팀으로 잡힌 조각(또는 반대) — 상자가 안 보이는 선수의 가장 흔한 원인
  const [suspects, setSuspects] = useState<{ track_id: string; team: Team; looks_like: Team; secs: number }[]>([])
  useEffect(() => {
    api.teamSuspects(matchId).then(r => setSuspects(r.items)).catch(() => setSuspects([]))
  }, [matchId, result.players])
  // 상대 팀 상자를 다 보이면 화면이 어지럽다 → 우리 팀 색인데 상대 팀으로 잡힌 조각과 제외된 조각만 점선으로 보인다
  const suspectIds = useMemo(() => new Set(suspects.filter(x => x.looks_like === us).map(x => x.track_id)), [suspects, us])
  const others = useMemo(() => {
    if (k == null || !showOthers) return [] as { tid: string; p: PlayerRow; box: Box }[]
    const out: { tid: string; p: PlayerRow; box: Box }[] = []
    for (const [tid, box] of byK.get(k) ?? []) {
      const h = head.get(tid)
      if (!h || !(h.p.excluded || h.p.team !== us)) continue
      if (h.p.excluded || suspectIds.has(tid) || tid === otherPick) out.push({ tid, p: h.p, box })
    }
    return out
  }, [k, byK, head, showOthers, us, suspectIds, otherPick])
  // 조각마다 유력한 이름 순서(자리·옷 색·시간으로 추정) — 오른쪽 칸의 이름 단추를 이 순서로 놓는다
  const [ranks, setRanks] = useState<Record<string, string[]>>({})
  const [subConflicts, setSubConflicts] = useState<SubConflict[]>([])
  useEffect(() => {
    let live = true
    api.nameRanks(matchId, us).then(r => { if (live) { setRanks(r.ranks); setSubConflicts(r.sub_conflicts ?? []) } })
      .catch(() => { if (live) { setRanks({}); setSubConflicts([]) } })
    return () => { live = false }
  }, [matchId, us, result.players])
  const [suspectIdx, setSuspectIdx] = useState(0)
  const nextSuspect = () => {
    if (!suspects.length || !overlay) return
    const s = suspects[suspectIdx % suspects.length]
    setSuspectIdx(i => i + 1)
    const rows = overlay.tracks?.[s.track_id]
    if (!rows?.length) return
    seekK(rows[Math.floor(rows.length / 2)][0])
    if (s.team === us) {
      setTimeout(() => pickBox(s.track_id), 400)
    } else {
      setShowOthers(true)
      setOtherPick(s.track_id)
    }
  }
  const [busyOther, setBusyOther] = useState(false)
  const claimOther = async (tid: string, p: PlayerRow) => {
    setBusyOther(true)
    try {
      await api.updatePlayer(matchId, tid, p.excluded
        ? { team: us, excluded: false, ...(p.label === 'referee' ? { role: 'player' as const } : {}) }
        : { team: us })
      await onChanged()
      setOtherPick(null)
      toast.success(`${usName} 선수로 옮겼습니다. 이제 상자를 눌러 이름을 넣으세요`)
    } catch (e) {
      toast.error((e as Error).message)
    } finally {
      setBusyOther(false)
    }
  }
  // 이름 배우기(넣은 이름으로 나머지 조각의 이름을 물음표로 추정)는 '다음 장면'을 누를 때 자동으로 돈다
  const [learning, setLearning] = useState(false)

  /** auto: 사람이 누른 것이 아니라 장면이 바뀌어 저절로 고른 것 — 좁은 화면에서 페이지를 끌어내리지 않는다 */
  const pickBox = (id: string, auto = false) => {
    setActive(id)
    const go = (tries: number) => {
      const el = cards.current.get(id), ul = list.current
      if (!el || !ul) return void (tries > 0 && setTimeout(() => go(tries - 1), 150))
      if (ul.scrollHeight > ul.clientHeight + 4) {
        // 넓은 화면: 오른쪽 목록 안에서만 움직여 고른 선수 칸을 목록 맨 위에 둔다(경기 화면은 그대로 보인다)
        const top = el.getBoundingClientRect().top - ul.getBoundingClientRect().top + ul.scrollTop - 4
        ul.scrollTo({ top, behavior: 'smooth' })
      } else if (!auto) {
        el.scrollIntoView({ behavior: 'smooth', block: 'center' })
      }
      if (!auto) el.focus({ preventScroll: true })
    }
    go(4)
  }
  // 장면에 오면 확인 안 된 첫 사람(왼쪽부터)을 미리 골라 둔다 — 상자를 누르지 않고 바로 이름을 누르면 된다
  useEffect(() => {
    if (playing || k == null) return
    if (active && seen.some(x => x.tid === active)) return
    const first = seen.find(needs)
    if (first) pickBox(first.tid, true)
    // eslint-disable-next-line react-hooks/exhaustive-deps
  }, [k, playing])
  /** 한 사람의 이름을 넣거나 확인하면, 이 장면에서 아직 확인 안 된 다음 사람(오른쪽으로, 끝이면 처음부터)으로 넘어간다 */
  const advance = (doneTid: string) => {
    const i = seen.findIndex(x => x.tid === doneTid)
    const order = i < 0 ? seen : [...seen.slice(i + 1), ...seen.slice(0, i)]
    const nx = order.find(x => x.tid !== doneTid && needs(x))
    if (nx) pickBox(nx.tid)
  }
  // 단축키는 이 칸이 화면에 보이고, 글자를 넣는 중이 아닐 때만 듣는다.
  // inside: 이 칸 밖의 단추에 초점이 있으면 듣지 않는다(Enter는 그 단추를 누르는 키라서)
  const root = useRef<HTMLElement>(null)
  const keyHere = (e: KeyboardEvent, inside = false) => {
    const el = root.current, t = e.target as HTMLElement | null
    if (!el || e.ctrlKey || e.metaKey || e.altKey || e.repeat) return false
    if (t && (t.tagName === 'INPUT' || t.tagName === 'TEXTAREA' || t.tagName === 'SELECT' || t.isContentEditable)) return false
    if (inside && t && t !== document.body && !el.contains(t)) return false
    const r = el.getBoundingClientRect()
    return r.bottom > 0 && r.top < window.innerHeight
  }

  const step = (sec: number) => {
    if (k == null || !overlay) return
    const target = k + Math.round(sec / overlay.step)
    for (let d = 0; d < 30; d++) if (byK.has(target + d)) return seekK(target + d)
    seekK(target)
  }
  // 장면 단위로 정리한다: 조각을 하나씩 찾아다니지 않고, 확인 안 된 조각(이름 없음·물음표·겹침)이 가장 많이 보이는 장면으로 간다.
  // 가기 전에 지금까지 넣은 이름으로 나머지를 다시 추정해 두어(자동), 다음 장면에서는 대부분 '전부 맞음' 한 번이면 된다.
  // 보고 넘긴 조각은 한 바퀴 돌 때까지 다시 고르지 않는다
  const [visited, setVisited] = useState<Set<string>>(new Set())
  const [wantNext, setWantNext] = useState(0)
  const nextScene = async () => {
    setLearning(true)
    try {
      await api.learnNames(matchId, us, true)
      await onChanged()
    } catch (e) {
      toast.error(`이름 추정은 건너뛰었습니다: ${(e as Error).message}`)
    } finally {
      setLearning(false)
    }
    setWantNext(n => n + 1)
  }
  useEffect(() => {
    if (!wantNext || !overlay) return
    if (!todo.length) { toast.message(skippedN ? `건너뛴 ${skippedN}개 말고는 확인할 ${usName} 조각이 없습니다` : `확인할 ${usName} 조각이 없습니다`); return }
    const secs = new Map(todo.map(x => [x.tid, x.secs]))
    const every = Math.max(1, Math.round(1 / overlay.step))
    const pickScene = (skip: Set<string>) => {
      let best: number | null = null, bestScore = 0, tids: string[] = []
      for (const kk of Array.from(byK.keys())) {
        if (kk % every) continue
        let score = 0
        const here: string[] = []
        for (const x of seenAt(kk)) {
          const s = secs.get(x.tid)
          if (s == null || skip.has(x.tid) || isNamed(x)) continue
          score += Math.min(s, 120) + 10
          here.push(x.tid)
        }
        if (score > bestScore) { best = kk; bestScore = score; tids = here }
      }
      return { best, tids }
    }
    let nv = new Set(visited)
    let r = pickScene(nv)
    if (r.best == null) { nv = new Set(); r = pickScene(nv) }
    if (r.best == null) return
    r.tids.forEach(t => nv.add(t))
    setVisited(nv)
    seekK(r.best)
    toast.message(`이 장면에서 확인할 ${usName} 조각 ${r.tids.length}개`)
    // eslint-disable-next-line react-hooks/exhaustive-deps
  }, [wantNext])
  // 이 장면의 물음표(추정)를 한 번에 확정
  const sceneGuesses = seen.filter(x => x.guessed && !!x.p.display_name && !skipped.has(x.tid))
  /** 이 장면에서 아직 확인 안 된 사람들 */
  const sceneOpen = seen.filter(needs)
  /** 한 사람만 건너뛴다 — 이 장면의 다음 확인할 사람으로 */
  const skipOne = (tid: string) => {
    const next = new Set(skipped)
    next.add(tid)
    saveSkipped(next)
    const i = seen.findIndex(x => x.tid === tid)
    const order = i < 0 ? seen : [...seen.slice(i + 1), ...seen.slice(0, i)]
    const nx = order.find(x => x.tid !== tid && !isNamed(x) && !next.has(x.tid))
    if (nx) pickBox(nx.tid)
  }
  /** 이 장면의 확인 안 된 사람을 모두 건너뛰고 다음 장면으로 (이름 추정은 다시 돌리지 않아 바로 넘어간다) */
  const skipScene = () => {
    if (!sceneOpen.length) return
    const next = new Set(skipped)
    sceneOpen.forEach(x => next.add(x.tid))
    saveSkipped(next)
    toast.message(`이 장면의 ${sceneOpen.length}명을 건너뛰었습니다. 이름은 바꾸지 않았습니다`)
    setWantNext(n => n + 1)
  }
  const unskipAll = () => {
    saveSkipped(new Set())
    toast.message('건너뛴 조각을 다시 확인할 목록에 넣었습니다')
  }
  const [confirming, setConfirming] = useState(false)
  const confirmScene = async () => {
    setConfirming(true)
    try {
      const r = await api.confirmPlayers(matchId, sceneGuesses.map(x => x.tid), k != null ? timeOf(k) : undefined)
      await onChanged()
      toast.success(`이 장면의 물음표 ${r.confirmed.length}개를 확정했습니다`
        + (r.skipped.length ? ` (${r.skipped.length}개는 같은 이름의 확인된 조각과 한 장면에 겹쳐 건너뜀)` : ''))
      return true
    } catch (e) {
      toast.error((e as Error).message)
      return false
    } finally {
      setConfirming(false)
    }
  }
  /** 이 장면의 물음표를 확정하고 바로 다음 장면으로 — 장면마다 두 번 누르던 것을 한 번으로 */
  const confirmAndNext = async () => {
    if (await confirmScene()) await nextScene()
  }
  // Enter: 물음표가 있으면 '전부 맞음 + 다음 장면', 없으면 '다음 장면'
  useEffect(() => {
    const h = (e: KeyboardEvent) => {
      const skipKeyHit = e.code === 'KeyS' && keyHere(e)
      if (!skipKeyHit && (e.key !== 'Enter' || !keyHere(e, true))) return
      if (playing || k == null || learning || confirming) return
      if (skipKeyHit) {
        if (!sceneOpen.length) return
        e.preventDefault()
        skipScene()
        return
      }
      if (!todo.length) return
      e.preventDefault()
      if (sceneGuesses.length > 0) void confirmAndNext()
      else void nextScene()
    }
    window.addEventListener('keydown', h)
    return () => window.removeEventListener('keydown', h)
  })
  /** 서버가 알려 준 시각(겹침 오류 등)의 장면으로 */
  const seekTime = (t: number) => {
    if (!overlay) return
    const at = kOf(t)
    for (let d = 0; d < 30; d++) {
      if (byK.has(at + d)) return seekK(at + d)
      if (byK.has(at - d)) return seekK(at - d)
    }
  }

  if (overlay === null || videoError) {
    return <p className="note">이 분석에는 영상 위 선수 위치 데이터가 없어, 아래 카드에서 이름을 넣어 주세요.</p>
  }

  const W = overlay?.w ?? 1920, H = overlay?.h ?? 1080
  const named = seen.filter(isNamed).length
  const unnamedMain = result.players.filter(p => p.team === us && !p.excluded && main.has(p.track_id) && !p.display_name).length

  return (
    <section ref={root} className="card p-3 sm:p-4 space-y-3" aria-label="경기 화면에서 선수 이름 넣기">
      <div className="flex flex-wrap items-baseline gap-x-3 gap-y-1">
        <p className="font-semibold text-ink-100">경기 화면에서 {usName} 선수 이름 넣기</p>
        <p className="text-xs text-ink-400">
          <span className="text-ink-200">확인할 조각 <span className="num text-amber-300">{todo.length}</span>개 남음</span>
          {' '}(이름 없음 <span className="num">{unnamedN}</span> · 물음표 <span className="num">{guessN}</span>
          {skippedN > 0 && <> · 건너뜀 <span className="num">{skippedN}</span></>}) ·{' '}
          보이는 {usName} 선수 <span className="num text-ink-200">{seen.length}</span>명 중 이름 <span className="num text-ink-200">{named}</span>명
          · 주전 중 이름 없는 선수 <span className="num text-ink-200">{unnamedMain}</span>명
        </p>
      </div>
      {progress && (
        <p className="text-xs text-ink-400">
          {usName} 선수가 화면에 보인 시간 중 이름 확인 <span className="num text-volt">{progress.named}%</span>
          {' '}· 추정(물음표) <span className="num text-amber-300">{progress.guessed}%</span>
          {' '}· 이름 없음 <span className="num text-ink-200">{progress.none}%</span>
          <span className="text-ink-500"> — 이름 없는 조각에 이름을 넣으면, 자동 정리가 같은 사람으로 묶어 둔 다른 장면에도 물음표로 따라 붙습니다.</span>
        </p>
      )}
      {subConflicts.map(c => (
        <div key={`${c.out}>${c.in}`} className="note !text-amber-200 space-y-1">
          <p>
            교체 &lsquo;{c.out} → {c.in}&rsquo;(약 <span className="num">{fmtClock(c.at_s - off)}</span>)와 어긋나는 확인된 이름이 {c.pieces.length}개 있습니다
            — 교체 뒤의 {c.out}, 교체 전의 {c.in}. 자동으로 바꾸지 않으니, 눌러서 보고 틀린 쪽만 고쳐 주세요.
          </p>
          <div className="flex flex-wrap gap-1">
            {c.pieces.map(q => (
              <button key={q.track_id} type="button" className="rounded-full border border-amber-300/60 px-2 py-0.5 text-xs hover:bg-amber-300/10"
                onClick={() => { seekTime((q.name === c.out ? Math.max(q.from_s, c.at_s) : q.from_s) + 1); setTimeout(() => pickBox(q.track_id), 500) }}>
                {q.name} <span className="num">{fmtClock(q.from_s - off)}~{fmtClock(q.to_s - off)}</span> 보기
              </button>
            ))}
          </div>
        </div>
      ))}
      <ol className="text-xs text-ink-400 list-decimal pl-4 space-y-0.5">
        <li><b className="text-ink-200">이 장면에서 틀리거나 비어 있는 사람만</b> 오른쪽 칸에서 명단의 이름을 누릅니다. 확인할 첫 사람이 미리 골라져 있고, 이름을 누르면 <b className="text-ink-200">다음 확인할 사람으로 저절로 넘어갑니다</b>(다른 사람을 고치려면 상자를 누르세요). 노란 테두리 이름이 가장 유력한 순서이고, 이름은 이 장면의 그 사람에게 붙습니다. <b className="text-ink-200">한 번 넣거나 확인한 장면의 이름은 잠겨서</b>, 다른 장면을 고쳐도 바뀌지 않습니다.</li>
        <li>화면의 물음표 이름이 모두 맞으면 <b className="text-ink-200">&lsquo;전부 맞음 · 다음 장면&rsquo;</b>을 한 번 누릅니다. 물음표를 확정하고, 넣은 이름으로 나머지를 다시 추정한 뒤, 확인할 사람이 가장 많은 장면으로 갑니다.</li>
        <li>사람들이 뭉쳐 있어 누가 누구인지 가릴 수 없으면 <b className="text-ink-200">&lsquo;이 장면 건너뛰기&rsquo;</b>(한 사람만이면 그 칸의 &lsquo;건너뛰기&rsquo;)를 누릅니다. 이름은 바꾸지 않고, 확인할 조각 수에서 빠져 다시 나오지 않습니다.</li>
        <li>키보드로도 됩니다: <b className="text-ink-200">숫자 1 · 2 · 3</b>은 고른 사람의 노란 테두리 이름 첫째 · 둘째 · 셋째, <b className="text-ink-200">Enter</b>는 &lsquo;전부 맞음 · 다음 장면&rsquo;, <b className="text-ink-200">S</b>는 &lsquo;이 장면 건너뛰기&rsquo;입니다.</li>
      </ol>
      <p className="text-[11px] text-ink-500">
        이름이 서로 바뀌었으면 한쪽 칸에서 &lsquo;⇄ 이름&rsquo;을 누르면 맞바뀝니다. 빨간 &lsquo;겹침&rsquo;은 한 장면에 같은 이름이 둘인 것이라, 맞는 쪽 칸에서 &lsquo;이 사람이 맞음&rsquo;을 누르세요(다른 쪽은 겹친 구간만 이름이 빠지고, 다른 장면의 이름은 그대로입니다).
        다른 팀 선수가 {usName}(으)로 잡혀 있으면 오른쪽 칸의 &lsquo;{teamInfo(result.match, us === 'home' ? 'away' : 'home').name} 선수&rsquo;, 우리 선수인데 상자가 없으면 &lsquo;상자 없는 사람 찾기&rsquo;를 쓰세요.
      </p>

      <div className="lg:grid lg:grid-cols-[minmax(0,1fr)_340px] lg:gap-3 space-y-3 lg:space-y-0">
      <div className="space-y-3 min-w-0">
      <div className="relative w-full overflow-hidden rounded-lg bg-black" style={{ aspectRatio: `${W} / ${H}` }}>
        <video ref={video} src={src} muted playsInline preload="auto" className="absolute inset-0 w-full h-full"
          onLoadedMetadata={() => setMeta(true)}
          onSeeked={() => setFrameTick(t => t + 1)}
          onTimeUpdate={e => { if (!e.currentTarget.paused) setClock(e.currentTarget.currentTime - off) }}
          onPlay={() => setPlaying(true)} onPause={onPause}
          onError={() => setVideoError(true)} />
        {!playing && seen.map(x => {
          const { p, box } = x
          const color = teamInfo(result.match, p.team).color
          const on = active === x.tid
          const base = p.jersey_number != null && p.display_name ? `${p.jersey_number} ${p.display_name}`
            : p.display_name ?? (p.jersey_number != null ? `${p.jersey_number}번` : '?')
          const skip = skipped.has(x.tid) && !isNamed(x)
          const label = skip ? `${base === '?' ? '' : `${base} `}건너뜀` : x.guessed && p.display_name ? `${base}?` : x.dup ? `${base} 겹침` : base
          return (
            <button key={x.tid} type="button" onClick={() => pickBox(x.tid)}
              aria-label={`${playerName(p)} 이름 넣기`}
              className="absolute group"
              style={{
                left: `${(box[0] / W) * 100}%`, top: `${(box[1] / H) * 100}%`,
                width: `${((box[2] - box[0]) / W) * 100}%`, height: `${((box[3] - box[1]) / H) * 100}%`,
                minWidth: 14, minHeight: 22,
              }}>
              <span className={cn('absolute inset-0 rounded-sm', on ? 'border-2 border-volt' : 'border')}
                style={on ? undefined : { borderColor: color, boxShadow: '0 0 0 1px rgba(0,0,0,.55)' }} />
              <span className={cn('absolute left-1/2 -translate-x-1/2 bottom-full mb-0.5 whitespace-nowrap rounded px-1 text-[10px] leading-[14px] font-semibold',
                skip ? 'bg-black/60 text-ink-400' : x.dup ? 'bg-red-500 text-white' : isNamed(x) ? 'bg-black/70 text-white'
                  : x.guessed && p.display_name ? 'bg-black/70 text-amber-300 ring-1 ring-amber-300' : 'bg-amber-400 text-ink-950',
                on && '!bg-volt !text-ink-950')}>
                {label}
              </span>
            </button>
          )
        })}
        {!playing && others.map(o => (
          <button key={`o-${o.tid}`} type="button" onClick={() => setOtherPick(o.tid)}
            aria-label={`${o.p.excluded ? '제외된' : teamInfo(result.match, o.p.team).name} 상자 고르기`}
            className="absolute"
            style={{
              left: `${(o.box[0] / W) * 100}%`, top: `${(o.box[1] / H) * 100}%`,
              width: `${((o.box[2] - o.box[0]) / W) * 100}%`, height: `${((o.box[3] - o.box[1]) / H) * 100}%`,
              minWidth: 14, minHeight: 22,
            }}>
            <span className={cn('absolute inset-0 rounded-sm border border-dashed', otherPick === o.tid ? 'border-volt border-2' : 'border-white/60')} />
            <span className="absolute left-1/2 -translate-x-1/2 bottom-full mb-0.5 whitespace-nowrap rounded px-1 text-[10px] leading-[14px] bg-black/60 text-ink-300">
              {o.p.excluded ? (o.p.label === 'referee' ? '심판' : '제외') : teamInfo(result.match, o.p.team).name}
            </span>
          </button>
        ))}
        {clock != null && (
          <span className="pointer-events-none absolute left-2 top-2 rounded bg-black/70 px-2 py-0.5 text-sm font-semibold text-white num">
            경기 시간 {fmtClock(clock)}
          </span>
        )}
        {(overlay === undefined || k == null) && (
          <p className="absolute inset-0 flex items-center justify-center text-sm text-ink-300">경기 장면을 불러오는 중…</p>
        )}
      </div>
      {clock != null && total > 0 && (
        <label className="flex items-center gap-2 text-xs text-ink-400">
          <span className="num text-ink-200 w-12 text-right">{fmtClock(clock)}</span>
          <input type="range" className="flex-1 accent-volt" min={0} max={Math.round(total)} step={1} value={Math.round(clock)}
            aria-label="경기 시간 옮기기" onChange={e => seekTime(Number(e.target.value) + off)} />
          <span className="num w-12">{fmtClock(total)}</span>
        </label>
      )}
      {otherPick && (() => {
        const o = others.find(x => x.tid === otherPick)
        if (!o) return null
        return (
          <div className="flex flex-wrap items-center gap-2 rounded-lg border border-volt/50 bg-volt/5 p-2 text-xs">
            <span className="text-ink-300">이 사람은 {o.p.excluded ? (o.p.label === 'referee' ? '심판으로 빠져' : '기록에서 빠져') : `${teamInfo(result.match, o.p.team).name}(으)로 잡혀`} 있습니다.</span>
            <button type="button" className="btn-primary !py-1 !px-2 text-xs" disabled={busyOther} onClick={() => claimOther(o.tid, o.p)}>
              {usName} 선수로 옮기기
            </button>
            <button type="button" className="btn-ghost !py-1 !px-2 text-xs" onClick={() => setOtherPick(null)}>닫기</button>
          </div>
        )
      })()}

      <div className="flex flex-wrap items-center gap-2">
        <button type="button" className="btn-secondary !px-2.5 !py-1.5 text-xs" onClick={() => step(-5)} disabled={k == null}>
          <ChevronLeft className="w-4 h-4" />5초
        </button>
        <button type="button" className="btn-secondary !px-2.5 !py-1.5 text-xs" disabled={k == null}
          onClick={() => { const v = video.current; if (v) (v.paused ? v.play().catch(() => undefined) : v.pause()) }}>
          {playing ? <><Pause className="w-4 h-4" />멈추고 상자 보기</> : <><Play className="w-4 h-4" />재생</>}
        </button>
        <button type="button" className="btn-secondary !px-2.5 !py-1.5 text-xs" onClick={() => step(5)} disabled={k == null}>
          5초<ChevronRight className="w-4 h-4" />
        </button>
        {sceneGuesses.length > 0 && !playing && (
          <button type="button" className="btn-primary !px-2.5 !py-1.5 text-xs" onClick={confirmAndNext} disabled={confirming || learning}
            title="화면의 물음표 이름이 모두 맞는지 보고 누르면 한 번에 확정하고 다음 장면으로 갑니다 (Enter). 틀린 사람은 먼저 그 칸에서 다른 이름을 누르세요">
            <Check className="w-4 h-4" />{confirming ? '확정하는 중…' : learning ? '추정하는 중…' : `물음표 ${sceneGuesses.length}개 전부 맞음 · 다음 장면`}
          </button>
        )}
        {sceneGuesses.length > 0 && !playing && (
          <button type="button" className="btn-secondary !px-2.5 !py-1.5 text-xs" onClick={confirmScene} disabled={confirming || learning}
            title="물음표만 확정하고 이 장면에 그대로 있습니다">
            <Check className="w-4 h-4" />전부 맞음만
          </button>
        )}
        <button type="button" className={cn('!px-2.5 !py-1.5 text-xs', sceneGuesses.length > 0 ? 'btn-secondary' : 'btn-primary')}
          onClick={nextScene} disabled={k == null || !todo.length || learning || confirming}
          title={sceneGuesses.length > 0 ? '물음표를 확정하지 않고 다음 장면으로 갑니다'
            : '넣은 이름으로 나머지를 다시 추정한 뒤, 확인 안 된 조각이 가장 많이 보이는 장면으로 갑니다 (Enter)'}>
          <SkipForward className="w-4 h-4" />{learning && sceneGuesses.length === 0 ? '추정하는 중…' : todo.length ? `다음 장면 (확인할 조각 ${todo.length}개)` : '확인할 조각 없음'}
        </button>
        {sceneOpen.length > 0 && !playing && (
          <button type="button" className="btn-secondary !px-2.5 !py-1.5 text-xs" onClick={skipScene} disabled={k == null || learning || confirming}
            title="뭉쳐 있어 누가 누구인지 가릴 수 없는 장면입니다. 이 장면의 확인 안 된 사람을 모두 건너뛰고 다음 장면으로 갑니다. 이름은 바꾸지 않습니다 (S)">
            <SkipForward className="w-4 h-4" />이 장면 건너뛰기 ({sceneOpen.length}명)
          </button>
        )}
        {skippedN > 0 && (
          <button type="button" className="btn-ghost !px-2.5 !py-1.5 text-xs" onClick={unskipAll}
            title="건너뛴 조각을 다시 확인할 목록에 넣습니다">
            건너뛴 {skippedN}개 다시 보기
          </button>
        )}
        {suspects.length > 0 && (
          <button type="button" className="btn-secondary !px-2.5 !py-1.5 text-xs !border-amber-400/60 !text-amber-300" onClick={nextSuspect}
            title="옷 색이 자기 팀보다 반대 팀에 가까운 조각을 하나씩 보여 줍니다. 팀이 잘못 잡혔으면 옮기세요">
            팀 색이 다른 조각 {suspects.length}개 · 보기
          </button>
        )}
        <label className="flex items-center gap-1.5 text-xs text-ink-400 cursor-pointer">
          <input type="checkbox" checked={showOthers} onChange={e => { setShowOthers(e.target.checked); setOtherPick(null) }} />
          상자 없는 사람 찾기(우리 팀 색인데 상대 팀·제외로 잡힌 상자만)
        </label>
        {startK != null && k !== startK && (
          <button type="button" className="btn-ghost !px-2.5 !py-1.5 text-xs" onClick={() => seekK(startK)}>시작 장면으로</button>
        )}
      </div>

      </div>

      {!playing && seen.length > 0 && (
        <ul ref={list} className="grid grid-cols-1 sm:grid-cols-2 lg:grid-cols-1 gap-2 lg:max-h-[560px] lg:overflow-y-auto lg:pr-1 content-start" aria-label="이 장면의 선수">
          {seen.map(x => (
            <NameRow key={`${x.tid}:${x.p.track_id}:${x.p.display_name ?? ''}:${x.p.jersey_number ?? ''}:${x.guessed}:${x.dup}`}
              matchId={matchId} result={result} s={x} span={spans.get(x.tid)}
              video={video} frameTick={frameTick} W={W} H={H} roster={rosters[x.p.team]}
              lineup={lineup} ranked={ranks[x.tid]} takenHere={new Map(seen.filter(o => o.tid !== x.tid && isNamed(o)).map(o => [o.p.display_name!, o.tid]))}
              atS={k != null ? timeOf(k) : undefined} onOverlayChanged={reloadOverlay} onRetarget={setActive}
              onDone={advance} keyHere={keyHere}
              onSkip={isNamed(x) ? undefined : skipped.has(x.tid) ? () => { const n = new Set(skipped); n.delete(x.tid); saveSkipped(n) } : () => skipOne(x.tid)}
              skipped={skipped.has(x.tid) && !isNamed(x)}
              active={active === x.tid} onFocus={() => setActive(x.tid)}
              cardRef={el => { if (el) cards.current.set(x.tid, el); else cards.current.delete(x.tid) }}
              onSeekTime={seekTime} onAddName={onAddName} onChanged={onChanged} />
          ))}
        </ul>
      )}
      </div>
    </section>
  )
}

function NameRow({ matchId, result, s, span, video, frameTick, W, H, roster, lineup, ranked, takenHere, atS, onOverlayChanged, onRetarget,
  onDone, keyHere, onSkip, skipped, active, onFocus, cardRef, onSeekTime, onAddName, onChanged }: {
  /** 누가 누구인지 가릴 수 없어 건너뛴다(또는 건너뛴 것을 되돌린다). 확인된 사람이면 없음 */
  onSkip?: () => void
  skipped?: boolean
  /** 이 사람의 이름을 넣었거나 확인했다 — 다음 확인할 사람으로 넘어간다 */
  onDone: (tid: string) => void
  /** 단축키를 들어도 되는 상황인지 */
  keyHere: (e: KeyboardEvent, inside?: boolean) => boolean
  matchId: number; result: MatchResult; s: Seen; span?: [number, number]
  video: RefObject<HTMLVideoElement>; frameTick: number; W: number; H: number
  roster?: RosterEntry[]; lineup: string[]; ranked?: string[]; takenHere: Map<string, string>; active: boolean; onFocus: () => void
  /** 지금 장면의 영상 시각 — 이름을 이 장면의 구간에만 붙인다 */
  atS?: number; onOverlayChanged: () => Promise<void>; onRetarget: (tid: string) => void
  cardRef: (el: HTMLElement | null) => void; onSeekTime: (t: number) => void
  onAddName: (name: string) => Promise<void>; onChanged: () => Promise<void>
}) {
  const { p, box, tid } = s
  const canvas = useRef<HTMLCanvasElement>(null)
  // 멈춘 영상 프레임에서 이 선수 부분만 잘라 크게 보여 준다
  useEffect(() => {
    const v = video.current, cv = canvas.current
    if (!v || !cv || !v.videoWidth) return
    const sx = v.videoWidth / W, sy = v.videoHeight / H
    const bw = box[2] - box[0], bh = box[3] - box[1]
    const side = Math.max(bh * 1.35, bw * 1.6, 40)
    const cx = (box[0] + box[2]) / 2, cy = (box[1] + box[3]) / 2
    const x0 = Math.min(Math.max(cx - side / 2, 0), W - side), y0 = Math.min(Math.max(cy - side / 2, 0), H - side)
    const ctx = cv.getContext('2d')
    if (!ctx) return
    ctx.imageSmoothingQuality = 'high'
    ctx.drawImage(v, x0 * sx, y0 * sy, side * sx, side * sy, 0, 0, cv.width, cv.height)
  }, [video, frameTick, box, W, H])

  const [typing, setTyping] = useState(false)
  const [name, setName] = useState('')
  // 같은 이름이 같은 장면 다른 자리에 이미 있다는 충돌: 이 칸에서 바로 '이 사람이 맞음'으로 정하거나 그 장면을 본다
  const [clash, setClash] = useState<{ name: string; when: string; t: number | null } | null>(null)
  const [busy, setBusy] = useState(false)
  const team = teamInfo(result.match, p.team)
  const otherTeam: Team = p.team === 'home' ? 'away' : 'home'
  const other = teamInfo(result.match, otherTeam)
  const off = result.meta.start_s ?? 0
  const current = p.display_name && !s.dup ? p.display_name : null
  const all = current && !lineup.includes(current) ? [...lineup, current] : lineup
  // 유력한 이름 3개를 앞에(이 장면에 이미 확인돼 보이는 이름은 빼고), 나머지는 늘 같은 명단 순서로
  const likely = (ranked ?? []).filter(n => all.includes(n) && !takenHere.has(n) && !(n === current && !s.guessed)).slice(0, 3)
  const names = [...likely, ...all.filter(n => !likely.includes(n))]

  const call = async (body: Parameters<typeof api.updatePlayer>[2], ok: (merged?: string | null) => string) => {
    setBusy(true)
    try {
      // 이 장면의 조각(tid)에 넣는다 — 다른 선수로 묶여 있었으면 서버가 떼어 내 따로 이름을 붙인다
      const r = await api.updatePlayer(matchId, tid, body.display_name && atS != null ? { ...body, at_s: atS } : body)
      await Promise.all([r.overlay_changed ? onOverlayChanged() : Promise.resolve(), onChanged()])
      if (r.track_id && r.track_id !== tid) onRetarget(r.track_id)
      onDone(tid)
      toast.success(r.cut?.length
        ? `${body.display_name}(으)로 정했습니다. 같은 장면 다른 자리의 ${body.display_name} 상자는 겹친 구간만 이름을 뺐습니다 (다른 장면의 이름은 그대로)`
        : ok(r.merged_into))
    } catch (e) {
      const msg = (e as Error).message
      // 같은 이름이 같은 장면 다른 자리에 있다는 오류: 이 칸에 '이 사람이 맞음'·'그 장면 보기'를 띄운다
      if (e instanceof ApiError && e.status === 409 && body.display_name) {
        const m = msg.match(/(\d+):(\d{2})(?:~(\d+):(\d{2}))?/)
        setClash({ name: body.display_name, when: m ? m[0] : '', t: m ? Number(m[1]) * 60 + Number(m[2]) + off + 0.5 : null })
      } else {
        toast.error(msg)
      }
      setBusy(false)
    }
  }
  const pick = (n: string, force = false) => {
    setClash(null)
    const hit = roster?.find(r => r.name === n)
    const jersey = hit?.number ?? (p.display_name === n ? p.jersey_number : null)
    return call({ display_name: n, jersey_number: jersey ?? null, ...(force ? { force: true } : {}) },
      merged => (force ? `${n}(으)로 정하고, 같은 시간 다른 자리의 ${n} 조각은 이름을 뺐습니다`
        : merged ? `같은 이름의 선수와 합쳤습니다 (${n})` : `${n}(으)로 저장했습니다`))
  }
  /** 이 장면에 이미 그 이름이 붙은 다른 상자와 이름을 맞바꾼다 — 두 사람 이름이 서로 바뀌었을 때 */
  const swap = async (n: string, otherTid: string) => {
    setBusy(true)
    try {
      const r = await api.swapPlayers(matchId, tid, otherTid, atS)
      await Promise.all([r.overlay_changed ? onOverlayChanged() : Promise.resolve(), onChanged()])
      const a = r.a ?? tid, b = r.b ?? otherTid
      if (a !== tid) onRetarget(a)
      onDone(tid)
      toast.success(`${n}와(과) 이름을 맞바꿨습니다 (이 장면의 구간만)`, {
        duration: 12000,
        action: {
          label: '되돌리기',
          onClick: () => { api.swapPlayers(matchId, a, b, atS).then(onChanged).then(() => toast.success('되돌렸습니다'))
            .catch(e => toast.error((e as Error).message)) },
        },
      })
    } catch (e) {
      toast.error((e as Error).message)
      setBusy(false)
    }
  }
  // 고른 사람의 유력한 이름을 숫자 1·2·3으로 넣는다
  useEffect(() => {
    if (!active) return
    const h = (e: KeyboardEvent) => {
      const m = /^(?:Digit|Numpad)([1-3])$/.exec(e.code)
      if (!m || busy || !keyHere(e)) return
      const n = likely[Number(m[1]) - 1]
      if (!n) return
      e.preventDefault()
      void pick(n)
    }
    window.addEventListener('keydown', h)
    return () => window.removeEventListener('keydown', h)
  })
  const saveTyped = async () => {
    const n = name.trim()
    if (!n) return
    if (!lineup.includes(n)) await onAddName(n).catch(() => undefined)
    await pick(n)
  }

  return (
    <li ref={cardRef} tabIndex={-1} onFocus={onFocus} onClick={onFocus}
      className={cn('flex gap-2 rounded-lg border p-2 outline-none', active ? 'border-volt bg-ink-850' : 'border-ink-800')}>
      <canvas ref={canvas} width={160} height={160} className="w-20 h-20 shrink-0 rounded bg-ink-950" aria-hidden />
      <div className="flex-1 min-w-0 space-y-1.5">
        <p className="text-[11px] text-ink-400 truncate">
          <span className="inline-block w-2 h-2 rounded-full mr-1 align-middle ring-1 ring-white/20" style={{ background: team.color }} />
          {team.name}{isGk(p) && ' · GK'}
          {span && <> · 이 조각 <span className="num">{fmtClock(span[0] - off)}~{fmtClock(span[1] - off)}</span></>}
        </p>
        {s.guessed && p.display_name && (
          <div className="flex flex-wrap items-center gap-1.5">
            <span className="text-[11px] text-amber-300">추정: {p.display_name}</span>
            <button type="button" className="btn-primary !py-0.5 !px-2 text-xs" disabled={busy} onClick={() => pick(p.display_name!)}>
              맞음
            </button>
            <span className="text-[11px] text-ink-500">아니면 다른 이름을 누르세요</span>
          </div>
        )}
        {clash && (
          <div className="rounded border border-red-500/40 bg-red-500/10 p-1.5 space-y-1.5" role="alert">
            <p className="text-[11px] text-red-200">
              &lsquo;{clash.name}&rsquo; 이름이 {clash.when ? `${clash.when}에 ` : ''}같은 화면 다른 자리의 사람에게도 붙어 있습니다.
              이 사람이 {clash.name}이(가) 맞으면 아래를 누르세요. 그 다른 자리 사람은 겹친 구간만 이름이 빠지고, 다른 장면의 이름은 그대로 남습니다.
            </p>
            <div className="flex flex-wrap gap-1.5">
              <button type="button" className="btn-primary !py-0.5 !px-2 text-xs" disabled={busy} onClick={() => pick(clash.name, true)}>
                이 사람이 {clash.name} 맞음
              </button>
              {clash.t != null && (
                <button type="button" className="btn-secondary !py-0.5 !px-2 text-xs" onClick={() => onSeekTime(clash.t!)}>그 장면 보기</button>
              )}
              <button type="button" className="btn-ghost !py-0.5 !px-2 text-xs" onClick={() => setClash(null)}>취소</button>
            </div>
          </div>
        )}
        {s.dup && p.display_name && (
          <div className="rounded border border-red-500/40 bg-red-500/10 p-1.5 space-y-1.5">
            <p className="text-[11px] text-red-200">이 장면에 &lsquo;{p.display_name}&rsquo;이(가) 둘입니다. 이 사람이 맞으면 아래를, 아니면 다른 이름을 누르세요.</p>
            <button type="button" className="btn-primary !py-0.5 !px-2 text-xs" disabled={busy} onClick={() => pick(p.display_name!, true)}>
              이 사람이 {p.display_name} 맞음 (다른 쪽은 겹친 구간만 이름 빼기)
            </button>
          </div>
        )}
        <div className="flex flex-wrap gap-1" role="group" aria-label="명단에서 이름 고르기">
          {names.map(n => {
            const on = n === current && !s.guessed
            const other = on ? undefined : takenHere.get(n)
            return (
              <button key={n} type="button" disabled={busy || on}
                onClick={() => (other ? swap(n, other) : pick(n))}
                title={other ? `이 장면에 ${n} 상자가 따로 있습니다. 누르면 그 상자와 이름을 맞바꿉니다 (서로 바뀌었을 때)`
                  : on ? '지금 이름' : likely.includes(n) ? `유력한 이름 ${likely.indexOf(n) + 1}순위 — ${n}(으)로 저장` : `${n}(으)로 저장`}
                className={cn('rounded-full border px-2 py-0.5 text-xs',
                  on ? 'border-volt bg-volt/15 text-volt'
                    : other ? 'border-dashed border-ink-600 text-ink-400 hover:border-amber-300 hover:text-amber-300'
                      : likely.includes(n) ? 'border-amber-300/80 bg-amber-300/10 text-amber-100 font-semibold hover:border-volt hover:text-volt'
                        : 'border-ink-700 text-ink-200 hover:border-volt hover:text-volt')}>
                {active && likely.includes(n) && <span className="num mr-1 text-[10px] opacity-70">{likely.indexOf(n) + 1}</span>}
                {other && '⇄ '}{n}
              </button>
            )
          })}
          <button type="button" className="rounded-full border border-dashed border-ink-600 px-2 py-0.5 text-xs text-ink-400 hover:text-ink-200"
            onClick={() => setTyping(t => !t)}>{typing ? '닫기' : lineup.length ? '+ 다른 이름' : '+ 이름 넣기'}</button>
        </div>
        {typing && (
          <div className="flex gap-1.5">
            <input className="input !py-1 !px-2 text-sm" placeholder="명단에 없는 이름 (게스트 등)" autoFocus
              value={name} maxLength={100} onChange={e => setName(e.target.value)}
              onKeyDown={e => e.key === 'Enter' && saveTyped()} aria-label="이름 직접 넣기" />
            <button type="button" className="btn-primary !py-1 !px-2 text-xs shrink-0" disabled={busy || !name.trim()} onClick={saveTyped}>저장</button>
          </div>
        )}
        <div className="flex gap-1.5">
          <button type="button" className="btn-ghost !py-1 !px-2 text-xs" disabled={busy}
            title={`${other.name} 선수가 ${team.name}(으)로 잘못 잡혔으면 ${other.name} 쪽으로 옮깁니다`}
            onClick={() => call({ team: otherTeam }, () => `${other.name} 선수로 옮겼습니다`)}>
            <span className="inline-block w-2 h-2 rounded-full mr-1 ring-1 ring-white/20" style={{ background: other.color }} />
            {other.name} 선수
          </button>
          <button type="button" className="btn-ghost !py-1 !px-2 text-xs" disabled={busy}
            title="심판·관중·벤치처럼 선수가 아니면 기록에서 뺍니다"
            onClick={() => call({ excluded: true }, () => '선수가 아니어서 뺐습니다')}>선수 아님</button>
          {onSkip && (
            <button type="button" className={cn('btn-ghost !py-1 !px-2 text-xs', skipped && '!text-amber-300')} disabled={busy}
              title={skipped ? '건너뛴 것을 되돌려 다시 확인할 목록에 넣습니다' : '뭉쳐 있어 누구인지 가릴 수 없으면 건너뜁니다. 이름은 바꾸지 않습니다'}
              onClick={e => { e.stopPropagation(); onSkip() }}>{skipped ? '건너뜀 · 되돌리기' : '건너뛰기'}</button>
          )}
        </div>
      </div>
    </li>
  )
}
