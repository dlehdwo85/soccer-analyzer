'use client'
import { useMemo, useState } from 'react'
import { Clapperboard, Film, Play } from 'lucide-react'
import { MatchEvent, MatchResult, PlayerRow, Team } from '@/lib/types'
import { cn, eventLabel, fmtClock, playerName, teamInfo } from '@/lib/utils'
import { Clip } from './VideoDock'

type Item = { t: number; title: string; sub: string; team: Team; tags: string[]; xg?: number; player: string; pre?: number; post?: number }

/** 슈팅(과 그 슈팅을 만든 키패스)을 모아 장면 목록으로 — 연속 재생 */
function buildItems(result: MatchResult, players: Map<string, PlayerRow>): Item[] {
  const ev = [...result.events].sort((a, b) => a.t - b.t)
  const items: Item[] = []
  let lastPass: MatchEvent | null = null
  for (const e of ev) {
    if (e.kind === 'pass') { lastPass = e.success && e.target ? e : null; continue }
    if (e.kind === 'recovery') { lastPass = null; continue }
    if (e.kind !== 'shot') continue
    const assisted = lastPass && lastPass.target === e.player && e.t - (lastPass.t_end ?? lastPass.t) >= -1 && e.t - (lastPass.t_end ?? lastPass.t) <= 8 ? lastPass : null
    lastPass = null   // 서버 기준과 같게: 슈팅 뒤에는 그 패스로 다시 키패스를 세지 않는다
    const tags: string[] = e.detail.outcome === 'on_target' ? ['유효 슈팅'] : []
    if (assisted) tags.push('키패스')
    if ((e.detail.xg ?? 0) >= 0.3) tags.push('결정적 기회')
    items.push({
      t: assisted ? assisted.t : e.t,
      team: e.team,
      title: `${playerName(players.get(e.player))} ${eventLabel(e)}`,
      sub: assisted ? `${playerName(players.get(assisted.player))}의 패스에서` : '',
      tags,
      xg: e.detail.xg,
      player: e.player,
    })
    lastPass = null
  }
  // 골: 그 팀의 직전 슈팅 장면이 있으면 '골' 표시를 붙이고, 슈팅으로 잡히지 않은 골은 점수가 바뀌기 전 15초를 장면으로 넣는다
  const board = result.meta.scoreboard
  for (const g of (board?.found ? board.goals ?? [] : [])) {
    const shot = items.find(i => i.team === g.team && i.player === g.player && Math.abs(i.t - g.t) <= 10)
      ?? items.find(i => i.team === g.team && g.t - i.t >= -2 && g.t - i.t <= 12)
    if (shot) { shot.tags.unshift('골'); continue }
    items.push({
      t: g.t_board, team: g.team, title: `${teamInfo(result.match, g.team).name} 골`,
      sub: g.video_confirmed ? '슈팅 장면은 잡지 못해 점수가 바뀌기 전 15초를 보여 줍니다' : '점수 자막이 바뀌기 전 15초 (킥오프 재개 미확인)',
      tags: ['골'], player: g.player ?? '', pre: 15, post: 3,
    })
  }
  items.sort((a, b) => a.t - b.t)
  return items
}

export default function Highlights({ result, players, onPlay, canPlay, onExport }: {
  result: MatchResult; players: Map<string, PlayerRow>; onPlay: (clips: Clip[]) => void; canPlay: boolean
  onExport?: (clips: Clip[], title: string) => void
}) {
  const [team, setTeam] = useState<Team | 'all'>('all')
  const [onlyBig, setOnlyBig] = useState(false)
  const all = useMemo(() => buildItems(result, players), [result, players])
  const list = all.filter(i => (team === 'all' || i.team === team)
    && (!onlyBig || i.tags.includes('골') || i.tags.includes('유효 슈팅') || i.tags.includes('결정적 기회')))
  const clipOf = (i: Item): Clip => ({ t: i.t, label: i.title, player: i.player || undefined, pre: i.pre, post: i.post })
  const clips = list.map(clipOf)

  return (
    <section className="space-y-3">
      <div className="card p-4 flex flex-wrap items-center gap-2">
        {(['all', 'home', 'away'] as const).map(t => (
          <button key={t} onClick={() => setTeam(t)} className={cn('chip', team === t && 'chip-on')}>
            {t === 'all' ? '양 팀' : teamInfo(result.match, t).name}
          </button>
        ))}
        <label className="flex items-center gap-1.5 text-xs text-ink-300 ml-1 cursor-pointer">
          <input type="checkbox" checked={onlyBig} onChange={e => setOnlyBig(e.target.checked)} />골·유효 슈팅·결정적 기회만
        </label>
        <button className="btn-primary ml-auto" disabled={!canPlay || !clips.length} onClick={() => onPlay(clips)}>
          <Clapperboard className="w-4 h-4" />하이라이트 {clips.length}개 이어보기
        </button>
        {onExport && canPlay && clips.length > 0 && (
          <button className="btn-secondary" onClick={() => onExport(clips, `${teamInfo(result.match, 'home').name} vs ${teamInfo(result.match, 'away').name} 하이라이트`)}>
            <Film className="w-4 h-4" />영상으로 저장
          </button>
        )}
      </div>
      {!canPlay && <p className="text-xs text-ink-500 px-1">영상이 연결된 경기에서 장면을 재생할 수 있습니다.</p>}
      {list.length === 0 ? (
        <div className="card p-10 text-center text-ink-500 text-sm">골·슈팅 장면이 없습니다</div>
      ) : (
        <div className="grid sm:grid-cols-2 lg:grid-cols-3 gap-3">
          {list.map((i, idx) => {
            const t = teamInfo(result.match, i.team)
            return (
              <button key={idx} disabled={!canPlay} onClick={() => onPlay([clipOf(i)])}
                className="card-hover p-4 text-left group disabled:cursor-default">
                <div className="flex items-center gap-2 mb-2">
                  <span className="num text-xs font-bold text-ink-950 bg-volt rounded-md px-1.5 py-0.5">{fmtClock(Math.max(0, i.t - (i.pre ?? 0)))}</span>
                  <span className="w-2.5 h-2.5 rounded-full" style={{ background: t.color }} />
                  <span className="text-xs text-ink-400 truncate">{t.name}</span>
                  {canPlay && <Play className="w-4 h-4 ml-auto text-ink-600 group-hover:text-volt" />}
                </div>
                <p className="font-bold text-ink-100">{i.title}</p>
                {i.sub && <p className="text-xs text-ink-400 mt-0.5">{i.sub}</p>}
                <div className="flex flex-wrap gap-1 mt-2.5">
                  {i.tags.map(tag => (
                    <span key={tag} className={cn('text-[10px] font-bold px-1.5 py-0.5 rounded',
                      tag === '골' ? 'bg-volt text-ink-950' : tag === '유효 슈팅' ? 'bg-volt-soft text-volt' : tag === '결정적 기회' ? 'bg-amber-500/15 text-amber-300' : 'bg-ink-800 text-ink-300')}>
                      {tag}
                    </span>
                  ))}
                  {i.xg != null && <span className="text-[10px] font-bold px-1.5 py-0.5 rounded bg-ink-800 text-ink-300 num">xG {i.xg.toFixed(2)}</span>}
                </div>
              </button>
            )
          })}
        </div>
      )}
    </section>
  )
}
