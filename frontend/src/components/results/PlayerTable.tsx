'use client'
import { useMemo, useState } from 'react'
import { ArrowDown, ArrowUp } from 'lucide-react'
import { Match, MatchEvent, PlayerRow, PlayerStats, Team } from '@/lib/types'
import { cn, isGk, playerName, teamInfo } from '@/lib/utils'
import PlayerAvatar from './PlayerAvatar'

export type Col = {
  key: string
  label: string
  title?: string
  get: (s: PlayerStats) => number | null
  fmt?: (v: number, s: PlayerStats) => string
  group: '출전' | '볼' | '패스' | '슈팅' | '수비'
  /** 기본으로 보이는 열. 나머지는 '모든 항목'을 켰을 때만 보인다 */
  core?: boolean
}

export const STAT_COLS: Col[] = [
  { key: 'min', label: '출전(분)', title: '영상에서 추적된 시간', get: s => s.minutes_tracked, fmt: v => v.toFixed(0), group: '출전', core: true },
  { key: 'touches', label: '볼터치', title: '공을 잡은(점유를 시작한) 횟수', get: s => s.touches, group: '볼', core: true },
  { key: 'poss', label: '점유(초)', get: s => s.possession_s, fmt: v => v.toFixed(0), group: '볼' },
  { key: 'att', label: '패스 시도', get: s => s.passes_attempted, group: '패스', core: true },
  { key: 'cmp', label: '패스 성공', get: s => s.passes_completed, group: '패스', core: true },
  { key: 'fail', label: '패스 실패', title: '차단·아웃 등 이어지지 않은 패스 (시도 − 성공)',
    get: s => s.passes_failed ?? Math.max(0, s.passes_attempted - s.passes_completed), group: '패스', core: true },
  { key: 'acc', label: '성공률', get: s => s.pass_accuracy, fmt: v => `${v.toFixed(0)}%`, group: '패스', core: true },
  { key: 'key', label: '키패스', title: '받은 선수가 8초 안에 슈팅한 패스', get: s => s.key_passes, group: '패스', core: true },
  { key: 'fwd', label: '전진 패스', title: '전진 패스 성공', get: s => s.forward_passes, group: '패스' },
  { key: 'recv', label: '받은 패스', get: s => s.passes_received, group: '패스' },
  { key: 'shots', label: '슈팅', get: s => s.shots, group: '슈팅', core: true },
  { key: 'sot', label: '유효 슈팅', title: '골문 안으로 향한 슈팅', get: s => s.shots_on_target, group: '슈팅', core: true },
  { key: 'xg', label: 'xG', title: '기대 득점 합', get: s => s.xg, fmt: v => v.toFixed(2), group: '슈팅' },
  { key: 'int', label: '가로채기', get: s => s.interceptions, group: '수비', core: true },
  { key: 'rec', label: '볼 탈취', title: '상대 볼을 빼앗음', get: s => s.recoveries, group: '수비', core: true },
  { key: 'lost', label: '볼 뺏김', get: s => s.dispossessed, group: '수비' },
  { key: 'fouls', label: '파울', title: '호루라기 직전 공 가까이 있던 선수로 추정한 파울', get: s => s.fouls ?? 0, group: '수비' },
  // 이동 거리·최고 속도는 보여 주지 않는다 (2026-11-21): 한 카메라 영상으로는 화면 밖 시간이 빠지고 위치 떨림이
  // 더해져(아마추어가 시속 37km) 믿을 만한 수치가 안 나온다.
]

/** 휴대폰 카드의 작은 칸. 기본 4칸, '모든 항목'을 켜면 8칸 */
const CARD_CELLS: { label: string; get: (s: PlayerStats) => string; core?: boolean }[] = [
  { label: '패스 성공/시도', get: s => `${s.passes_completed}/${s.passes_attempted}`, core: true },
  { label: '성공률', get: s => s.pass_accuracy == null ? '–' : `${s.pass_accuracy.toFixed(0)}%`, core: true },
  { label: '가로채기', get: s => String(s.interceptions), core: true },
  { label: '볼 탈취', get: s => String(s.recoveries), core: true },
  { label: '볼터치', get: s => String(s.touches) },
  { label: '받은 패스', get: s => String(s.passes_received) },
  { label: '볼 뺏김', get: s => String(s.dispossessed) },
  { label: '슈팅/유효', get: s => `${s.shots}/${s.shots_on_target}` },
]

interface Props {
  matchId: number
  match: Match
  players: PlayerRow[]
  /** 있으면 선수마다 사람이 검수한 기록 수를 보여 준다 */
  events?: MatchEvent[]
  onSelect: (p: PlayerRow) => void
}

/** 선수가 찬·받은(가로챈) 패스·슈팅·볼 탈취 중 사람이 확인하거나 고친 것의 수 */
function reviewCounts(events: MatchEvent[] | undefined) {
  const m = new Map<string, { done: number; all: number }>()
  for (const e of events ?? []) {
    if (e.kind !== 'pass' && e.kind !== 'shot' && e.kind !== 'recovery') continue
    for (const id of new Set([e.player, e.target].filter((x): x is string => !!x))) {
      const c = m.get(id) ?? { done: 0, all: 0 }
      c.all++
      if ((e.edited || e.manual) && !e.detail.recheck) c.done++
      m.set(id, c)
    }
  }
  return m
}

function ReviewTag({ c }: { c?: { done: number; all: number } }) {
  if (!c || c.all === 0) return null
  const full = c.done === c.all
  return (
    <span className={cn('ml-1 whitespace-nowrap', full ? 'text-emerald-400' : 'text-amber-400/90')}
      title={full ? '이 선수의 패스·슈팅·볼 탈취 기록을 모두 사람이 확인했습니다'
        : `이 선수의 패스·슈팅·볼 탈취 기록 ${c.all}개 중 ${c.done}개만 사람이 확인했습니다. 나머지는 자동 분석이라 틀릴 수 있습니다 (이벤트 검수에서 확인)`}>
      · {full ? '검수 완료' : `검수 ${c.done}/${c.all}`}
    </span>
  )
}

export default function PlayerTable({ matchId, match, players, events, onSelect }: Props) {
  const review = useMemo(() => reviewCounts(events), [events])
  const [team, setTeam] = useState<Team | 'all'>('all')
  // 기본은 팀마다 가장 오래 뛴 11명만. 나머지 짧은 조각은 켜야 보인다
  const [showRest, setShowRest] = useState(false)
  const core = useMemo(() => {
    const ids = new Set<string>()
    for (const t of ['home', 'away'] as Team[]) {
      players.filter(p => p.team === t && !p.excluded && !p.minor)
        .sort((a, b) => b.stats.seconds_tracked - a.stats.seconds_tracked).slice(0, 11).forEach(p => ids.add(p.track_id))
    }
    return ids
  }, [players])
  const [showAll, setShowAll] = useState(false)
  const [sort, setSort] = useState<{ key: string; desc: boolean }>({ key: 'touches', desc: true })

  const cols = useMemo(() => STAT_COLS.filter(c => showAll || c.core), [showAll])
  const sortCol = cols.find(c => c.key === sort.key) ?? cols.find(c => c.key === 'touches') ?? cols[0]

  const rows = useMemo(() => players
    .filter(p => !p.excluded && (showRest || core.has(p.track_id)) && (team === 'all' || p.team === team))
    .sort((a, b) => {
      const av = sortCol.get(a.stats) ?? -1, bv = sortCol.get(b.stats) ?? -1
      return sort.desc ? bv - av : av - bv
    }), [players, team, showRest, core, sort.desc, sortCol])
  const restCount = players.filter(p => !p.excluded && !core.has(p.track_id)).length
  const best = useMemo(() => Object.fromEntries(cols.map(c => [c.key, Math.max(...rows.map(r => c.get(r.stats) ?? -Infinity))])), [cols, rows])

  const isGroupStart = (i: number) => i > 0 && cols[i - 1].group !== cols[i].group

  return (
    <section className="card overflow-hidden" aria-label="선수별 기록">
      <div className="flex flex-wrap items-center gap-x-4 gap-y-2 px-4 py-3 border-b border-ink-800">
        <div className="flex items-center gap-1.5" role="group" aria-label="팀 선택">
          {(['all', 'home', 'away'] as const).map(t => (
            <button key={t} type="button" onClick={() => setTeam(t)} className={cn('chip', team === t && 'chip-on')} aria-pressed={team === t}>
              {t !== 'all' && <span className="w-2 h-2 rounded-sm" style={{ background: teamInfo(match, t).color }} aria-hidden />}
              {t === 'all' ? '전체' : teamInfo(match, t).name}
            </button>
          ))}
        </div>
        <label className="sm:ml-auto flex items-center gap-1.5 text-xs text-ink-400 cursor-pointer">
          <input type="checkbox" checked={showAll} onChange={e => setShowAll(e.target.checked)} />
          모든 항목
        </label>
        {restCount > 0 && (
          <label className="flex items-center gap-1.5 text-xs text-ink-400 cursor-pointer"
            title="팀마다 가장 오래 뛴 11명 밖의 짧은 조각입니다. 선수 정리에서 합치거나 제외할 수 있습니다">
            <input type="checkbox" checked={showRest} onChange={e => setShowRest(e.target.checked)} />
            11명 밖 조각 <span className="num">{restCount}</span>개 포함
          </label>
        )}
      </div>
      {/* 휴대폰: 옆으로 미는 표 대신 선수 카드 목록. 정렬 기준 값을 오른쪽에 크게 보여 준다 */}
      <div className="sm:hidden">
        <div className="flex items-center gap-2 px-4 py-2 border-b border-ink-800">
          <label htmlFor="player-sort" className="text-xs text-ink-400 shrink-0">정렬</label>
          <select id="player-sort" className="input !w-auto flex-1 !py-1.5" value={sortCol.key}
            onChange={e => setSort({ key: e.target.value, desc: true })}>
            {cols.map(c => <option key={c.key} value={c.key}>{c.label}</option>)}
          </select>
          <button type="button" className="btn-secondary !px-2.5 !py-1.5" onClick={() => setSort(s => ({ ...s, desc: !s.desc }))}
            aria-label={sort.desc ? '높은 순으로 정렬 중 · 낮은 순으로 바꾸기' : '낮은 순으로 정렬 중 · 높은 순으로 바꾸기'}>
            {sort.desc ? <ArrowDown className="w-4 h-4" aria-hidden /> : <ArrowUp className="w-4 h-4" aria-hidden />}
          </button>
        </div>
        <ul className="divide-y divide-ink-800">
          {rows.map((p, i) => {
            const v = sortCol.get(p.stats)
            const top = v !== null && v > 0 && v === best[sortCol.key]
            return (
              <li key={p.track_id}>
                <button type="button" onClick={() => onSelect(p)} className="w-full text-left px-4 py-3 active:bg-ink-850">
                  <span className="flex items-center gap-3">
                    <span className="w-4 text-xs text-ink-500 num text-right shrink-0" aria-hidden>{i + 1}</span>
                    <PlayerAvatar matchId={matchId} player={p} match={match} size={40} />
                    <span className="min-w-0 flex-1">
                      <span className="block font-medium text-ink-100 truncate">{playerName(p)}</span>
                      <span className="block text-xs text-ink-500 truncate">
                        {teamInfo(match, p.team).name}{isGk(p) && ' · GK'} · 출전 <span className="num">{p.stats.minutes_tracked.toFixed(0)}</span>분
                        {events && <ReviewTag c={review.get(p.track_id)} />}
                      </span>
                    </span>
                    <span className="text-right shrink-0">
                      <span className={cn('block text-xl leading-none font-semibold num', top ? 'text-volt' : 'text-ink-100')}>
                        {v === null ? '–' : sortCol.fmt ? sortCol.fmt(v, p.stats) : v}
                      </span>
                      <span className="block text-[11px] text-ink-400 mt-1">{sortCol.label}</span>
                    </span>
                  </span>
                  <span className="grid grid-cols-4 gap-x-2 gap-y-2 mt-2.5 pl-7">
                    {CARD_CELLS.filter(c => showAll || c.core).map(c => (
                      <span key={c.label} className="min-w-0">
                        <span className="block text-[11px] text-ink-500 truncate">{c.label}</span>
                        <span className="block text-sm num text-ink-200">{c.get(p.stats)}</span>
                      </span>
                    ))}
                  </span>
                </button>
              </li>
            )
          })}
          {rows.length === 0 && <li className="text-center text-sm text-ink-500 py-10">표시할 선수가 없습니다</li>}
        </ul>
      </div>
      <div className="hidden sm:block overflow-x-auto">
        <table className="w-full text-sm num">
          <thead>
            <tr className="text-[11px] text-ink-400">
              <th scope="col" className="text-left font-medium px-4 py-2 sticky left-0 bg-ink-900 min-w-[160px] z-10">선수</th>
              {cols.map((c, i) => {
                const active = sortCol.key === c.key
                return (
                  <th key={c.key} scope="col" title={c.title}
                    aria-sort={active ? (sort.desc ? 'descending' : 'ascending') : 'none'}
                    className={cn('font-medium px-2 py-2 text-right whitespace-nowrap', isGroupStart(i) && 'border-l border-ink-800')}>
                    <button type="button" className={cn('inline-flex items-center gap-0.5 hover:text-ink-100', active && 'text-ink-100')}
                      onClick={() => setSort(s => ({ key: c.key, desc: s.key === c.key ? !s.desc : true }))}>
                      {c.label}
                      {active && (sort.desc ? <ArrowDown className="w-3 h-3" aria-hidden /> : <ArrowUp className="w-3 h-3" aria-hidden />)}
                    </button>
                  </th>
                )
              })}
            </tr>
          </thead>
          <tbody>
            {rows.map(p => (
              <tr key={p.track_id} onClick={() => onSelect(p)}
                className="border-t border-ink-800 hover:bg-ink-850 cursor-pointer group">
                <td className="px-4 py-1.5 sticky left-0 bg-ink-900 group-hover:bg-ink-850 z-10">
                  <div className="flex items-center gap-2.5">
                    <PlayerAvatar matchId={matchId} player={p} match={match} size={28} />
                    <div className="min-w-0">
                      <p className="font-medium text-ink-100 truncate max-w-[130px]">{playerName(p)}</p>
                      <p className="text-[11px] text-ink-500 truncate max-w-[180px]">
                        {teamInfo(match, p.team).name}{isGk(p) && ' · GK'}
                        {events && <ReviewTag c={review.get(p.track_id)} />}
                      </p>
                    </div>
                  </div>
                </td>
                {cols.map((c, i) => {
                  const v = c.get(p.stats)
                  const top = v !== null && v > 0 && v === best[c.key]
                  return (
                    <td key={c.key} className={cn('px-2 py-1.5 text-right whitespace-nowrap',
                      top ? 'text-volt font-semibold' : v ? 'text-ink-200' : 'text-ink-600',
                      isGroupStart(i) && 'border-l border-ink-800')}>
                      {v === null ? '–' : c.fmt ? c.fmt(v, p.stats) : v}
                    </td>
                  )
                })}
              </tr>
            ))}
            {rows.length === 0 && (
              <tr><td colSpan={cols.length + 1} className="text-center text-ink-500 py-10">표시할 선수가 없습니다</td></tr>
            )}
          </tbody>
        </table>
      </div>
      <p className="px-4 py-2 border-t border-ink-800 text-[11px] text-ink-500">
        <span className="sm:hidden">선수를 누르면 패스·슈팅 위치를 볼 수 있습니다. 녹색 숫자는 해당 항목 최고 기록입니다.</span>
        <span className="hidden sm:inline">줄을 누르면 선수별 패스·슈팅 위치를 볼 수 있습니다. 열 제목을 누르면 정렬됩니다. 녹색 숫자는 해당 항목 최고 기록입니다.</span>
        {events && <span className="block mt-1">‘검수 n/m’은 그 선수의 패스·슈팅·볼 탈취 기록 m개 중 사람이 확인하거나 고친 수입니다. 검수 안 된 기록은 자동 분석이라 틀릴 수 있습니다.</span>}
      </p>
    </section>
  )
}
