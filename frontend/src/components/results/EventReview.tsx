'use client'
import { useMemo, useState } from 'react'
import { Check, Clock, Pencil, Play, Plus, RotateCcw, Trash2, X } from 'lucide-react'
import { toast } from 'sonner'
import { api } from '@/lib/api'
import { EventKind, EventResult, MatchEvent, MatchResult, PlayerRow, Team } from '@/lib/types'
import { cn, eventLabel, eventTone, fmtClock, KIND_LABEL, parseClock, playerName, teamInfo } from '@/lib/utils'
import Badge from '@/components/ui/Badge'

type Filter = EventKind | 'fail' | 'all' | 'edited' | 'todo'

const FILTERS: { key: Filter; label: string }[] = [
  { key: 'todo', label: '검수 전' },
  { key: 'all', label: '전체' },
  { key: 'shot', label: '슈팅' },
  { key: 'pass', label: '패스' },
  { key: 'fail', label: '패스 실패' },
  { key: 'recovery', label: '볼 탈취' },
  { key: 'set_piece', label: '세트피스' },
  { key: 'edited', label: '수정한 것' },
]

const RESULTS: Record<EventKind, { value: EventResult; label: string }[]> = {
  pass: [{ value: 'completed', label: '성공 (받은 선수)' }, { value: 'intercepted', label: '차단 (가로챈 선수)' }, { value: 'out', label: '아웃' }],
  shot: [{ value: 'on_target', label: '유효 슈팅' }, { value: 'off_target', label: '빗나감' }, { value: 'blocked', label: '블록' }],
  recovery: [],
  set_piece: [],
}

/** 사람이 아직 확인하지 않은 패스·슈팅·볼 탈취 (자막 기준 골은 고칠 수 없어 뺀다) */
const needsReview = (e: MatchEvent) =>
  e.id >= 0 && !e.edited && !e.manual && (e.kind === 'pass' || e.kind === 'shot' || e.kind === 'recovery')

function currentResult(e: MatchEvent): EventResult | undefined {
  if (e.kind === 'pass') return e.detail.reason === 'out' ? 'out' : e.success ? 'completed' : 'intercepted'
  if (e.kind === 'shot') return e.detail.outcome ?? 'off_target'
  return undefined
}

interface Props {
  matchId: number
  result: MatchResult
  players: Map<string, PlayerRow>
  /** team: 그 팀 선수 상자만 보이게 (검수 중인 팀) */
  onSeek?: (t: number, label?: string, team?: Team) => void
  getVideoTime?: () => number | null
  onChanged: () => Promise<void>
}

export default function EventReview({ matchId, result, players, onSeek, getVideoTime, onChanged }: Props) {
  const [filter, setFilter] = useState<Filter>(() => result.events.some(needsReview) ? 'todo' : 'shot')
  const [team, setTeam] = useState<Team | 'all'>('all')
  const [who, setWho] = useState('')
  const [editing, setEditing] = useState<number | null>(null)
  const [adding, setAdding] = useState(false)
  const [busy, setBusy] = useState(false)

  const roster = useMemo(() => [...players.values()].filter(p => !p.excluded)
    .sort((a, b) => a.team.localeCompare(b.team) || Number(a.minor) - Number(b.minor) || playerName(a).localeCompare(playerName(b), 'ko')),
  [players])

  const list = useMemo(() => result.events.filter(e => {
    if (team !== 'all' && e.team !== team) return false
    // 패스 실패 검수에서는 그 선수가 찬 패스만 (가로챈 상대 패스는 빼서 버튼이 엉뚱한 줄에 붙지 않게)
    if (who && e.player !== who && (filter === 'fail' || e.target !== who)) return false
    if (filter === 'all') return true
    if (filter === 'edited') return e.edited || e.manual
    if (filter === 'todo') return needsReview(e)
    if (filter === 'fail') return e.kind === 'pass' && !e.success
    return e.kind === filter
  }), [result.events, filter, team, who])

  const dur = result.meta.duration_s || Math.max(1, ...result.events.map(e => e.t))
  const run = async (fn: () => Promise<unknown>, ok: string) => {
    setBusy(true)
    try {
      await fn()
      await onChanged()
      toast.success(ok)
      return true
    } catch (e) {
      toast.error((e as Error).message)
      return false
    } finally {
      setBusy(false)
    }
  }

  /** 검수 전 목록에서 한 줄을 처리하면 다음 줄 장면을 바로 튼다 */
  const reviewAndNext = async (e: MatchEvent, body: Parameters<typeof api.updateEvent>[2], ok: string) => {
    const i = list.findIndex(x => x.id === e.id)
    const next = list.slice(i + 1).find(x => x.id !== e.id) ?? list.slice(0, i).find(x => x.id !== e.id)
    if (await run(() => api.updateEvent(matchId, e.id, body), ok) && next) onSeek?.(next.t, eventLabel(next), next.team)
  }
  const todoAll = result.events.filter(needsReview).length
  const reviewable = result.events.filter(e => e.id >= 0 && (e.kind === 'pass' || e.kind === 'shot' || e.kind === 'recovery')).length

  return (
    <section className="card overflow-hidden">
      <div className="p-4 border-b border-ink-800 space-y-3">
        <div className="flex flex-wrap items-center gap-1.5">
          {FILTERS.map(f => (
            <button key={f.key} onClick={() => setFilter(f.key)} className={cn('chip', filter === f.key && 'chip-on')}>{f.label}</button>
          ))}
          <div className="ml-auto flex gap-1.5">
            <button className="btn-secondary !py-1.5 !px-3 text-xs" disabled={busy}
              onClick={() => confirm('직접 추가한 이벤트를 지우고, 지운 이벤트를 되살릴까요? (선수·결과 수정은 유지)') &&
                run(() => api.resetEvents(matchId), '이벤트를 되돌렸습니다')}>
              <RotateCcw className="w-3.5 h-3.5" />되돌리기
            </button>
            <button className="btn-primary !py-1.5 !px-3 text-xs" onClick={() => { setAdding(a => !a); setEditing(null) }}>
              <Plus className="w-3.5 h-3.5" />이벤트 추가
            </button>
          </div>
        </div>
        <div className="flex flex-wrap gap-2">
          <select className="input !w-auto !py-1.5 text-xs" value={team} onChange={e => setTeam(e.target.value as Team | 'all')} aria-label="팀">
            <option value="all">양 팀</option>
            <option value="home">{result.match.home_team_name}</option>
            <option value="away">{result.match.away_team_name}</option>
          </select>
          <PlayerSelect className="!w-auto max-w-[220px]" result={result} roster={roster} value={who} onChange={setWho} placeholder="모든 선수" />
          <span className="text-xs text-ink-500 self-center ml-auto num">{list.length}개</span>
        </div>
        {/* 경기 시간축 위 이벤트 분포 */}
        <div className="relative h-7 bg-ink-950 rounded-lg border border-ink-800">
          {result.meta.halftime_rel_s != null && result.meta.halftime_rel_s > 0 && (
            <span className="absolute top-0 bottom-0 w-px bg-ink-500" style={{ left: `${(result.meta.halftime_rel_s / dur) * 100}%` }} title="후반 시작" />
          )}
          {list.map(e => (
            <button key={e.id} onClick={() => onSeek?.(e.t, eventLabel(e), e.team)} title={`${fmtClock(e.t)} ${eventLabel(e)}`}
              className="absolute top-1.5 bottom-1.5 w-[3px] -ml-px rounded-sm"
              style={{ left: `${(e.t / dur) * 100}%`, background: teamInfo(result.match, e.team).color }} />
          ))}
        </div>
        {adding && (
          <EventForm result={result} roster={roster} busy={busy} getVideoTime={getVideoTime}
            onCancel={() => setAdding(false)}
            onSubmit={async v => { if (await run(() => api.createEvent(matchId, v), '이벤트를 추가했습니다')) setAdding(false) }} />
        )}
      </div>

      <div className="max-h-[620px] overflow-y-auto divide-y divide-ink-800">
        {filter === 'fail' && list.length > 0 && (
          <div className="px-4 py-3 bg-ink-900 text-xs text-ink-400 leading-relaxed">
            자동 분석은 공이 도착한 순간 가장 가까운 선수를 &lsquo;받은 선수&rsquo;로 정해서, 우리 선수와 상대가 함께 달려든 장면을 실패로 세기도 합니다.
            줄을 눌러 장면을 보고 <b className="text-ink-200">성공</b>·<b className="text-ink-200">실패 맞음</b>·<b className="text-ink-200">패스 아님</b> 중 하나를 누르세요.
            확인한 기록은 다시 분석해도 바뀌지 않습니다.
            <span className="num ml-1 text-ink-300">확인 {list.filter(e => e.edited || e.manual).length} / {list.length}</span>
          </div>
        )}
        {filter === 'todo' && (
          <div className="px-4 py-3 bg-ink-900 text-xs text-ink-400 leading-relaxed">
            사람이 아직 확인하지 않은 패스·슈팅·볼 탈취입니다. 줄을 눌러 장면을 보고
            {' '}<b className="text-ink-200">맞음</b>(그대로 확정), <b className="text-ink-200">고치기</b>(선수·결과 바꾸기),
            {' '}<b className="text-ink-200">기록 아님</b>(지우기) 중 하나를 누르세요. 누르면 다음 장면이 바로 재생됩니다.
            위에서 선수를 고르면 그 선수가 차거나 받은 기록만 봅니다. 확인한 기록은 다시 분석해도 바뀌지 않습니다.
            <span className="block mt-1 num text-ink-300">경기 전체 검수 {reviewable - todoAll} / {reviewable} · 이 목록 남은 것 {list.length}개</span>
          </div>
        )}
        {list.length === 0 && <p className="text-sm text-ink-500 text-center py-12">{filter === 'todo' ? '검수할 기록이 없습니다 — 모두 확인했습니다' : '조건에 맞는 이벤트가 없습니다'}</p>}
        {list.map(e => {
          const t = teamInfo(result.match, e.team)
          if (editing === e.id) {
            return (
              <div key={e.id} className="p-4 bg-ink-850">
                <EventForm initial={e} result={result} roster={roster} busy={busy}
                  onCancel={() => setEditing(null)}
                  onDelete={async () => { if (await run(() => api.updateEvent(matchId, e.id, { deleted: true }), '이벤트를 지웠습니다')) setEditing(null) }}
                  onSubmit={async v => {
                    const ok = await run(() => api.updateEvent(matchId, e.id, { player: v.player, target: v.target ?? null, result: v.result, t: v.t }),
                      '수정했습니다')
                    if (ok) setEditing(null)
                  }} />
              </div>
            )
          }
          const quick = (filter === 'fail' || filter === 'todo') && e.kind === 'pass' && !e.success && e.id >= 0
          const quickTodo = filter === 'todo' && !quick
          return (
            <div key={e.id} className={cn((quick || quickTodo) && 'pb-2.5')}>
            <div className="flex items-center gap-3 px-4 py-2.5 hover:bg-ink-850 group">
              <button onClick={() => onSeek?.(e.t, eventLabel(e), e.team)} disabled={!onSeek}
                className="flex items-center gap-3 flex-1 min-w-0 text-left disabled:cursor-default">
                <span className="num text-xs text-ink-500 w-12 shrink-0">{fmtClock(e.t)}</span>
                <span className="w-2.5 h-2.5 rounded-full shrink-0" style={{ background: t.color }} />
                <span className="flex-1 min-w-0 text-sm truncate">
                  <span className="font-semibold text-ink-100">{playerName(players.get(e.player))}</span>{' '}
                  <span className={eventTone(e)}>{eventLabel(e)}</span>
                  {e.target && (e.kind !== 'shot' || e.detail.outcome === 'blocked') && (
                    <span className="text-ink-400">
                      {e.kind === 'pass' ? (e.success ? ' → ' : ' · 가로챈 선수 ') : e.kind === 'recovery' ? ' ← ' : ' · 블록 '}
                      {who_(players.get(e.target), result)}
                    </span>
                  )}
                  {e.kind === 'shot' && e.detail.xg != null && <span className="text-xs text-ink-500"> · xG {e.detail.xg.toFixed(2)}</span>}
                </span>
                {(e.manual || e.edited) && <Badge className="border-sky-500/30 text-sky-300 bg-sky-500/10">{e.manual ? '추가' : '수정'}</Badge>}
                {onSeek && <Play className="w-3.5 h-3.5 text-ink-600 group-hover:text-volt shrink-0" />}
              </button>
              {e.id < 0 ? (
                <span className="text-[11px] text-ink-500 shrink-0" title="점수 자막이 바뀌기 직전 그 팀이 마지막으로 공을 잡은 장면을 골 슈팅으로 잡았습니다. 틀렸으면 '이벤트 추가'로 슈팅을 넣으면 이 표시는 사라집니다.">
                  자막 기준
                </span>
              ) : (
                <button onClick={() => { setEditing(e.id); setAdding(false) }} className="btn-ghost !p-1.5" aria-label="이벤트 고치기">
                  <Pencil className="w-3.5 h-3.5" />
                </button>
              )}
            </div>
            {quick && (filter === 'todo' ? (
              <QuickPassReview e={e} result={result} roster={roster} busy={busy}
                onSuccess={tgt => reviewAndNext(e, { target: tgt, result: 'completed' }, '성공으로 고쳤습니다')}
                onConfirm={() => reviewAndNext(e, {}, '실패로 확인했습니다')}
                onNotPass={() => reviewAndNext(e, { deleted: true }, '패스 기록에서 뺐습니다')} />
            ) : (
              <QuickPassReview e={e} result={result} roster={roster} busy={busy}
                onSuccess={tgt => run(() => api.updateEvent(matchId, e.id, { target: tgt, result: 'completed' }), '성공으로 고쳤습니다')}
                onConfirm={() => run(() => api.updateEvent(matchId, e.id, {}), '실패로 확인했습니다')}
                onNotPass={() => run(() => api.updateEvent(matchId, e.id, { deleted: true }), '패스 기록에서 뺐습니다')} />
            ))}
            {quickTodo && (
              <div className="flex flex-wrap items-center gap-1.5 pl-[4.25rem] pr-4">
                <button className="btn-primary !py-1 !px-2.5 text-xs" disabled={busy}
                  onClick={() => reviewAndNext(e, {}, '맞음으로 확인했습니다')}>
                  <Check className="w-3.5 h-3.5" />맞음
                </button>
                <button className="btn-secondary !py-1 !px-2.5 text-xs" disabled={busy}
                  onClick={() => { setEditing(e.id); setAdding(false) }}>
                  <Pencil className="w-3.5 h-3.5" />고치기
                </button>
                <button className="btn-ghost !py-1 !px-2.5 text-xs" disabled={busy}
                  onClick={() => reviewAndNext(e, { deleted: true }, '기록에서 뺐습니다')}>
                  <Trash2 className="w-3.5 h-3.5" />기록 아님
                </button>
              </div>
            )}
            </div>
          )
        })}
      </div>
    </section>
  )
}

/** 패스가 끝난 뒤 4초 안에 공을 잡은 같은 팀 선수 (성공으로 고칠 때 받은 선수 기본값) */
function suggestReceiver(e: MatchEvent, result: MatchResult): string {
  const end = e.t_end ?? e.t
  const p = result.possessions.find(q => q[0] >= end - 0.05 && q[0] <= end + 4 && q[2] === e.team && q[3] !== e.player)
  return p ? p[3] : ''
}

function QuickPassReview({ e, result, roster, busy, onSuccess, onConfirm, onNotPass }: {
  e: MatchEvent; result: MatchResult; roster: PlayerRow[]; busy: boolean
  onSuccess: (target: string) => void; onConfirm: () => void; onNotPass: () => void
}) {
  const [tgt, setTgt] = useState(() => suggestReceiver(e, result))
  const reviewed = e.edited || e.manual
  return (
    <div className="flex flex-wrap items-center gap-1.5 pl-[4.25rem] pr-4">
      <PlayerSelect className="!w-auto max-w-[180px]" result={result} roster={roster.filter(p => p.track_id !== e.player)}
        value={tgt} onChange={setTgt} placeholder="받은 우리 선수" only={e.team} />
      <button className="btn-primary !py-1 !px-2.5 text-xs" disabled={busy}
        onClick={() => tgt ? onSuccess(tgt) : toast.error('공을 받은 우리 선수를 고르세요')}>
        <Check className="w-3.5 h-3.5" />성공
      </button>
      <button className={cn('btn-secondary !py-1 !px-2.5 text-xs', reviewed && 'opacity-60')} disabled={busy || reviewed} onClick={onConfirm}>
        <X className="w-3.5 h-3.5" />{reviewed ? '확인함' : '실패 맞음'}
      </button>
      <button className="btn-ghost !py-1 !px-2.5 text-xs" disabled={busy} onClick={onNotPass}>패스 아님</button>
    </div>
  )
}

/** 이름이 없는 선수는 P번호 대신 '팀 이름 선수'로 */
function who_(p: PlayerRow | undefined, result: MatchResult): string {
  if (!p) return '알 수 없음'
  if (p.display_name || p.jersey_number != null) return playerName(p)
  return `${teamInfo(result.match, p.team).name} 선수`
}

function PlayerSelect({ result, roster, value, onChange, placeholder, className, only }: {
  result: MatchResult; roster: PlayerRow[]; value: string; onChange: (v: string) => void
  placeholder: string; className?: string; only?: Team
}) {
  return (
    <select className={cn('input !py-1.5 text-xs', className)} value={value} onChange={e => onChange(e.target.value)} aria-label={placeholder}>
      <option value="">{placeholder}</option>
      {(['home', 'away'] as Team[]).filter(t => !only || t === only).map(t => (
        <optgroup key={t} label={teamInfo(result.match, t).name}>
          {roster.filter(p => p.team === t).map(p => (
            <option key={p.track_id} value={p.track_id}>{playerName(p)}{p.minor ? ' (짧은 트랙)' : ''}</option>
          ))}
        </optgroup>
      ))}
    </select>
  )
}

type FormValue = { kind: EventKind; t: number; player: string; target?: string | null; result?: EventResult }

function EventForm({ initial, result, roster, busy, onSubmit, onCancel, onDelete, getVideoTime }: {
  initial?: MatchEvent; result: MatchResult; roster: PlayerRow[]; busy: boolean
  onSubmit: (v: FormValue) => void; onCancel: () => void; onDelete?: () => void; getVideoTime?: () => number | null
}) {
  const [kind, setKind] = useState<EventKind>(initial?.kind ?? 'shot')
  const [time, setTime] = useState(fmtClock(initial?.t ?? getVideoTime?.() ?? 0))
  const [player, setPlayer] = useState(initial?.player ?? '')
  const [res, setRes] = useState<EventResult | undefined>(initial ? currentResult(initial) : 'on_target')
  const [target, setTarget] = useState(initial?.target ?? '')
  const pTeam = roster.find(p => p.track_id === player)?.team
  const other: Team | undefined = pTeam ? (pTeam === 'home' ? 'away' : 'home') : undefined
  const needsTarget = (kind === 'pass' && res !== 'out') || kind === 'recovery'
  const targetTeam = kind === 'pass' ? (res === 'completed' ? pTeam : other) : kind === 'recovery' ? other : other
  const targetLabel = kind === 'pass' ? (res === 'completed' ? '받은 선수' : '가로챈 선수') : kind === 'recovery' ? '뺏긴 선수' : '막은 선수'

  const submit = () => {
    const t = parseClock(time)
    if (t === null) return toast.error('시간은 분:초 형식으로 입력하세요 (예: 12:34)')
    if (!player) return toast.error('선수를 고르세요')
    if (kind === 'pass' && res !== 'out' && !target) return toast.error(`${targetLabel}를 고르세요`)
    onSubmit({ kind, t, player, target: target || null, result: kind === 'recovery' ? undefined : res })
  }

  return (
    <div className="rounded-xl border border-ink-700 bg-ink-900 p-3 space-y-2.5">
      <div className="flex flex-wrap items-center gap-2">
        {!initial ? (
          (['shot', 'pass', 'recovery'] as EventKind[]).map(k => (
            <button key={k} type="button" className={cn('chip', kind === k && 'chip-on')}
              onClick={() => { setKind(k); setRes(k === 'pass' ? 'completed' : k === 'shot' ? 'on_target' : undefined); setTarget('') }}>
              {KIND_LABEL[k]}
            </button>
          ))
        ) : <span className="label">{KIND_LABEL[kind]} 고치기</span>}
        <div className="flex items-center gap-1 ml-auto">
          <input className="input !w-24 !py-1.5 text-xs num" value={time} onChange={e => setTime(e.target.value)} aria-label="시간" />
          {getVideoTime && (
            <button type="button" className="btn-ghost !p-1.5" title="영상 현재 위치" aria-label="영상 현재 위치"
              onClick={() => { const t = getVideoTime(); if (t === null) toast.info('먼저 이벤트를 눌러 영상을 여세요'); else setTime(fmtClock(t)) }}>
              <Clock className="w-4 h-4" />
            </button>
          )}
        </div>
      </div>
      <div className="grid sm:grid-cols-3 gap-2">
        <PlayerSelect result={result} roster={roster} value={player} onChange={setPlayer}
          placeholder={kind === 'recovery' ? '뺏은 선수' : kind === 'pass' ? '패스한 선수' : '슈팅한 선수'} />
        {RESULTS[kind].length > 0 && (
          <select className="input !py-1.5 text-xs" value={res} onChange={e => setRes(e.target.value as EventResult)} aria-label="결과">
            {RESULTS[kind].map(r => <option key={r.value} value={r.value}>{r.label}</option>)}
          </select>
        )}
        {(needsTarget || (kind === 'shot' && res === 'blocked')) && (
          <PlayerSelect result={result} roster={roster} value={target} onChange={setTarget} placeholder={targetLabel} only={targetTeam} />
        )}
      </div>
      <div className="flex gap-2">
        {onDelete && <button type="button" className="btn-danger !py-1.5 text-xs" disabled={busy} onClick={onDelete}><Trash2 className="w-3.5 h-3.5" />잘못 잡힌 이벤트 지우기</button>}
        <button type="button" className="btn-ghost !py-1.5 text-xs ml-auto" onClick={onCancel}>취소</button>
        <button type="button" className="btn-primary !py-1.5 text-xs" disabled={busy} onClick={submit}>{initial ? '저장' : '추가'}</button>
      </div>
    </div>
  )
}
