'use client'
import { useEffect, useState } from 'react'
import { Plus, X } from 'lucide-react'
import { toast } from 'sonner'
import { api } from '@/lib/api'
import { Club, Formation, Match, PlayerRow, RosterEntry, Team } from '@/lib/types'
import { cn, teamInfo } from '@/lib/utils'

/** 이 경기 명단: 저장된 명단이 없으면 이 경기에 이미 넣은 이름으로 시작한다 */
export function effectiveLineup(match: Match, players: PlayerRow[], side: Team): string[] {
  const saved = match.lineup?.[side]
  if (saved) return saved
  const used: string[] = []
  for (const p of players) {
    const n = p.team === side && !p.excluded ? p.display_name?.trim() : null
    if (n && !used.includes(n)) used.push(n)
  }
  return used.sort((a, b) => a.localeCompare(b, 'ko'))
}

/**
 * 선수 정리 위쪽의 '오늘 명단'. 여기서 이 경기에 뛴 사람을 정해 두면, 경기 화면 이름 칸에서는 이름을 치지 않고 누르기만 한다.
 * 등록된 팀 명단에서 골라 넣거나, 게스트처럼 명단에 없는 이름은 직접 추가한다.
 */
export default function LineupPanel({ matchId, match, players, side, roster, onChanged }: {
  matchId: number; match: Match; players: PlayerRow[]; side: Team
  roster?: RosterEntry[]; onChanged: () => Promise<void>
}) {
  const lineup = effectiveLineup(match, players, side)
  const subs = match.subs?.[side] ?? []
  const [subOut, setSubOut] = useState('')
  const [subIn, setSubIn] = useState('')
  const saveSubs = async (next: [string, string][], ok: string) => {
    setBusy(true)
    try {
      await api.updateMatch(matchId, { subs: { [side]: next } })
      await onChanged()
      toast.success(ok)
    } catch (e) {
      toast.error((e as Error).message)
    } finally {
      setBusy(false)
    }
  }
  const [draft, setDraft] = useState('')
  const [busy, setBusy] = useState(false)
  const [open, setOpen] = useState(false)
  // 경기에 팀이 연결돼 있지 않으면, 등록된 팀 중에서 명단을 불러와 고를 수 있게 한다
  const [clubs, setClubs] = useState<Club[]>([])
  const [pickClub, setPickClub] = useState<number | null>(null)
  useEffect(() => {
    if (roster?.length || !open) return
    api.getClubs().then(cs => {
      setClubs(cs.filter(c => c.roster.length))
      const guess = cs.find(c => c.roster.length && (c.name.includes(teamInfo(match, side).name) || teamInfo(match, side).name.includes(c.name)))
      if (guess) setPickClub(guess.id)
    }).catch(() => undefined)
  }, [roster, open, match, side])
  const source = roster?.length ? roster : clubs.find(c => c.id === pickClub)?.roster ?? []
  const used = new Set(players.filter(p => p.team === side && !p.excluded && p.display_name).map(p => p.display_name!.trim()))

  const save = async (next: string[], ok: string) => {
    setBusy(true)
    try {
      await api.updateMatch(matchId, { lineup: { [side]: next } })
      await onChanged()
      toast.success(ok)
    } catch (e) {
      toast.error((e as Error).message)
    } finally {
      setBusy(false)
    }
  }
  const add = (name: string) => {
    const n = name.trim()
    if (!n || lineup.includes(n)) return
    void save([...lineup, n], `명단에 ${n}을(를) 넣었습니다`)
    setDraft('')
  }
  const remove = (name: string) => save(lineup.filter(n => n !== name), `명단에서 ${name}을(를) 뺐습니다`)

  return (
    <section className="card p-3 space-y-2" aria-label="오늘 명단">
      <div className="flex flex-wrap items-baseline gap-x-2 gap-y-1">
        <p className="font-semibold text-ink-100 text-sm">{teamInfo(match, side).name} 오늘 명단 <span className="num text-ink-400">{lineup.length}</span>명</p>
        <p className="text-xs text-ink-500">아래 경기 화면 이름 칸에서는 이 명단의 이름을 누르기만 하면 됩니다.</p>
        <button type="button" className="ml-auto btn-ghost !py-1 !px-2 text-xs" onClick={() => setOpen(o => !o)}>
          {open ? '명단 정하기 닫기' : '명단 정하기'}
        </button>
      </div>
      <div className="flex flex-wrap gap-1">
        {lineup.length === 0 && <span className="text-xs text-ink-500">아직 명단이 없습니다. &lsquo;명단 정하기&rsquo;에서 오늘 뛴 선수를 넣어 주세요.</span>}
        {lineup.map(n => (
          <span key={n} className={cn('inline-flex items-center gap-1 rounded-full px-2 py-0.5 text-xs',
            used.has(n) ? 'bg-volt/15 text-volt' : 'bg-ink-800 text-ink-300')}>
            {n}
            {open && (
              <button type="button" disabled={busy} onClick={() => remove(n)} aria-label={`${n} 명단에서 빼기`}
                className="rounded-full hover:bg-black/30"><X className="w-3 h-3" /></button>
            )}
          </span>
        ))}
      </div>
      {(subs.length > 0 || open) && (
        <div className="flex flex-wrap items-center gap-1.5 text-xs">
          <span className="text-ink-400">교체</span>
          {subs.length === 0 && <span className="text-ink-500">없음</span>}
          {subs.map(([a, b]) => (
            <span key={`${a}>${b}`} className="inline-flex items-center gap-1 rounded-full bg-ink-800 px-2 py-0.5 text-ink-200">
              {a} → {b}
              {open && (
                <button type="button" disabled={busy} aria-label={`${a} → ${b} 교체 지우기`} className="rounded-full hover:bg-black/30"
                  onClick={() => saveSubs(subs.filter(s => !(s[0] === a && s[1] === b)), '교체를 지웠습니다')}><X className="w-3 h-3" /></button>
              )}
            </span>
          ))}
          {open && (
            <span className="inline-flex items-center gap-1">
              <select className="input !py-0.5 !w-auto text-xs" value={subOut} onChange={e => setSubOut(e.target.value)} aria-label="나간 선수">
                <option value="">나간 선수</option>
                {lineup.map(n => <option key={n} value={n}>{n}</option>)}
              </select>
              →
              <select className="input !py-0.5 !w-auto text-xs" value={subIn} onChange={e => setSubIn(e.target.value)} aria-label="들어온 선수">
                <option value="">들어온 선수</option>
                {lineup.filter(n => n !== subOut).map(n => <option key={n} value={n}>{n}</option>)}
              </select>
              <button type="button" className="btn-secondary !py-0.5 !px-2 text-xs" disabled={busy || !subOut || !subIn}
                onClick={() => { void saveSubs([...subs, [subOut, subIn]], `교체 ${subOut} → ${subIn}을(를) 넣었습니다`); setSubOut(''); setSubIn('') }}>
                <Plus className="w-3 h-3" />교체 넣기
              </button>
            </span>
          )}
          <span className="text-[11px] text-ink-500">이름 추정은 들어오기 전·나간 뒤에는 그 선수 이름을 붙이지 않습니다.</span>
        </div>
      )}
      {!open && match.formation?.[side]?.lines?.length ? (
        <p className="text-xs text-ink-400">
          <span className="text-ink-300">배치 {match.formation[side]!.shape}</span>
          {' · '}{match.formation[side]!.lines.map(ln => ln.filter(Boolean).join(' ')).join(' / ')}
          {match.formation[side]!.gk && <> · GK {match.formation[side]!.gk}</>}
        </p>
      ) : null}
      {open && (
        <FormationEditor key={JSON.stringify(match.formation?.[side] ?? null)} matchId={matchId} side={side} lineup={lineup}
          saved={match.formation?.[side] ?? null} onChanged={onChanged} />
      )}
      {open && (
        <div className="space-y-2 border-t border-ink-800 pt-2">
          {!roster?.length && clubs.length > 0 && (
            <label className="flex items-center gap-2 text-xs text-ink-400">
              팀 명단 불러오기
              <select className="input !py-1 !w-auto text-xs" value={pickClub ?? ''} onChange={e => setPickClub(e.target.value ? Number(e.target.value) : null)}>
                <option value="">팀 고르기</option>
                {clubs.map(c => <option key={c.id} value={c.id}>{c.name} ({c.roster.length}명)</option>)}
              </select>
            </label>
          )}
          {source.length > 0 && (
            <div className="flex flex-wrap gap-1">
              {source.filter(r => !lineup.includes(r.name)).map(r => (
                <button key={r.name} type="button" disabled={busy} onClick={() => add(r.name)}
                  className="inline-flex items-center gap-0.5 rounded-full border border-ink-700 px-2 py-0.5 text-xs text-ink-300 hover:border-volt hover:text-volt">
                  <Plus className="w-3 h-3" />{r.number != null && `${r.number} `}{r.name}
                </button>
              ))}
            </div>
          )}
          <div className="flex gap-1.5">
            <input className="input !py-1 !px-2 text-sm" placeholder="명단에 없는 이름 (게스트 등)" value={draft} maxLength={100}
              onChange={e => setDraft(e.target.value)} onKeyDown={e => e.key === 'Enter' && add(draft)} aria-label="명단에 이름 추가" />
            <button type="button" className="btn-secondary !py-1 !px-2 text-xs shrink-0" disabled={busy || !draft.trim()} onClick={() => add(draft)}>
              <Plus className="w-3.5 h-3.5" />추가
            </button>
          </div>
          <p className="text-[11px] text-ink-500">초록색은 이 경기에서 이미 이름을 넣은 선수입니다. 명단에서 빼도 이미 넣은 이름은 그대로 남습니다.</p>
        </div>
      )}
    </section>
  )
}

const SHAPES = ['4-4-2', '4-3-3', '4-2-3-1', '4-1-3-2', '4-1-4-1', '3-5-2', '3-4-3', '5-3-2', '3-3-1', '2-3-1']
const parseShape = (shape: string) => (/^\d(-\d){1,5}$/.test(shape.trim()) ? shape.trim().split('-').map(Number).filter(n => n > 0 && n <= 6) : null)

/**
 * 포지션 배치: 줄마다(수비 → 공격) 왼쪽부터 오른쪽으로 이름을 고른다. 이름 추정이 '그 자리에 서는 사람'으로 이름을 가린다 —
 * 이름을 하나도 넣기 전에도 유력한 이름이 앞에 나오고, 수비수에게 공격수 이름이 붙는 엉뚱한 추정이 준다.
 */
function FormationEditor({ matchId, side, lineup, saved, onChanged }: {
  matchId: number; side: Team; lineup: string[]; saved: Formation | null; onChanged: () => Promise<void>
}) {
  const [shape, setShape] = useState(saved?.shape ?? '')
  const [gk, setGk] = useState(saved?.gk ?? '')
  const [lines, setLines] = useState<string[][]>(saved?.lines ?? [])
  const [busy, setBusy] = useState(false)
  const applyShape = (v: string) => {
    setShape(v)
    const counts = parseShape(v)
    if (!counts) return
    // 줄 수·인원이 바뀌어도 이미 고른 이름은 같은 자리에 남긴다
    setLines(counts.map((n, i) => Array.from({ length: n }, (_, j) => lines[i]?.[j] ?? '')))
  }
  const setSlot = (i: number, j: number, name: string) =>
    setLines(ls => ls.map((ln, a) => ln.map((cur, b) => (a === i && b === j ? name : name && cur === name ? '' : cur))))
  const used = new Set([gk, ...lines.flat()].filter(Boolean))
  const label = (i: number) => (i === 0 ? '수비' : i === lines.length - 1 ? '공격' : lines.length === 3 ? '미드' : `미드 ${i}`)
  const save = async (next: Formation | null, ok: string) => {
    setBusy(true)
    try {
      await api.updateMatch(matchId, { formation: { [side]: next } })
      await onChanged()
      toast.success(ok)
    } catch (e) {
      toast.error((e as Error).message)
    } finally {
      setBusy(false)
    }
  }
  const options = (cur: string) => lineup.filter(n => n === cur || !used.has(n))
  return (
    <div className="space-y-2 border-t border-ink-800 pt-2" aria-label="포지션 배치">
      <div className="flex flex-wrap items-center gap-2 text-xs">
        <span className="font-semibold text-ink-200">포지션 배치</span>
        <input className="input !py-0.5 !w-24 text-xs" list={`shapes-${side}`} placeholder="예: 4-1-3-2" value={shape}
          onChange={e => applyShape(e.target.value)} aria-label="배치 (예: 4-1-3-2)" />
        <datalist id={`shapes-${side}`}>{SHAPES.map(s => <option key={s} value={s} />)}</datalist>
        <label className="inline-flex items-center gap-1 text-ink-400">골키퍼
          <select className="input !py-0.5 !w-auto text-xs" value={gk} onChange={e => setGk(e.target.value)}>
            <option value="">고르기</option>
            {options(gk).map(n => <option key={n} value={n}>{n}</option>)}
          </select>
        </label>
        <span className="text-[11px] text-ink-500">정해 두면 이름 추정이 그 자리에 서는 선수 이름부터 보여 줍니다.</span>
      </div>
      {lines.length > 0 && (
        <div className="space-y-1">
          {lines.map((_, r) => {
            const i = lines.length - 1 - r      // 화면 위쪽이 공격
            return (
              <div key={i} className="flex flex-wrap items-center gap-1 text-xs">
                <span className="w-12 shrink-0 text-ink-400">{label(i)}</span>
                {lines[i].map((cur, j) => (
                  <select key={j} className="input !py-0.5 !w-auto text-xs" value={cur} onChange={e => setSlot(i, j, e.target.value)}
                    aria-label={`${label(i)} 줄 왼쪽에서 ${j + 1}번째`}>
                    <option value="">{lines[i].length === 1 ? '가운데' : j === 0 ? '왼쪽' : j === lines[i].length - 1 ? '오른쪽' : '가운데'}</option>
                    {options(cur).map(n => <option key={n} value={n}>{n}</option>)}
                  </select>
                ))}
              </div>
            )
          })}
          <p className="text-[11px] text-ink-500">
            줄마다 왼쪽 → 오른쪽 순서입니다. 왼쪽은 선수가 공격 방향을 보고 섰을 때의 왼쪽입니다(우리 골키퍼가 화면 왼쪽이면 화면에서 먼 쪽).
            교체로 들어온 선수는 나간 선수의 자리를 이어받으니 여기에 넣지 않아도 됩니다.
          </p>
        </div>
      )}
      <div className="flex gap-1.5">
        <button type="button" className="btn-secondary !py-0.5 !px-2 text-xs" disabled={busy || !parseShape(shape) || !lines.flat().some(Boolean)}
          onClick={() => save({ shape: shape.trim(), gk: gk || null, lines }, '포지션 배치를 저장했습니다')}>배치 저장</button>
        {saved && (
          <button type="button" className="btn-ghost !py-0.5 !px-2 text-xs" disabled={busy} onClick={() => save(null, '포지션 배치를 지웠습니다')}>배치 지우기</button>
        )}
      </div>
    </div>
  )
}
