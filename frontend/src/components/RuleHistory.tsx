// ルールシステムの物語の履歴（visibility の口の history_view。差し込み口 6、基本設計書 11.4）を、DEF の舞台の
// 吹き出しとして描く。描き方の種類は DEF が決めた4つだけ（scene / narration / speech / note）で、
// ルールシステムの用語は持たない。文字はすべて文字として描く（HTML として扱わない）。
import { useCallback, useEffect, useRef, useState, type CSSProperties } from 'react'
import { useT } from '../i18n'

type Entry =
  | { seq: number; kind: 'scene'; text: string }
  | { seq: number; kind: 'narration'; text: string; speaker?: string }
  | { seq: number; kind: 'speech'; text: string; speaker: string; action?: string }
  | { seq: number; kind: 'note'; text: string }

// 話し手ごとの色相（名前から決める。同じ名前はいつも同じ色）。明るさはテーマごとに CSS が決める
// （--speaker-h。暗いテーマは明るめ、明るいテーマは暗め）
function speakerHue(name: string): number {
  let h = 0
  for (const ch of name) h = (h * 31 + ch.codePointAt(0)!) % 360
  return h
}

export function RuleHistory({ sessionId, token, refreshKey }: { sessionId: string; token: string; refreshKey: number }) {
  const t = useT()
  const [entries, setEntries] = useState<Entry[]>([])
  const endRef = useRef<HTMLDivElement>(null)
  const lastSeq = useRef<number | null>(null)

  const load = useCallback(async () => {
    try {
      const res = await fetch(`/api/session/${sessionId}/rule_history`,
                              { headers: token ? { Authorization: `Bearer ${token}` } : {} })
      const data = await res.json()
      if (!res.ok || !Array.isArray(data.entries)) return
      setEntries(data.entries as Entry[])
    } catch { /* 次の更新で取り直す */ }
  }, [sessionId, token])

  useEffect(() => { void load() }, [load, refreshKey])

  // 新しい行が来たら一番下へ
  useEffect(() => {
    const last = entries.length ? entries[entries.length - 1].seq : null
    if (last !== null && last !== lastSeq.current) endRef.current?.scrollIntoView({ behavior: 'smooth' })
    lastSeq.current = last
  }, [entries])

  return (
    <>
      {entries.map(e => {
        switch (e.kind) {
          case 'scene':
            return <div key={e.seq} className="rule-story-scene"><span>{e.text}</span></div>
          case 'narration':
            return (
              <div key={e.seq} className="rule-story-narration">
                <div className="session-msg-name rule-story-gm">{e.speaker || t('trpg.ruleHistory.gm')}</div>
                <div className="session-msg-text">{e.text}</div>
              </div>
            )
          case 'speech': {
            const hue = { '--speaker-h': speakerHue(e.speaker) } as CSSProperties
            return (
              <div key={e.seq} className="session-msg rule-story-speech" style={hue}>
                <span className="avatar avatar-system rule-story-avatar">{Array.from(e.speaker)[0]}</span>
                <div className="session-msg-body rule-story-speech-body">
                  <div className="session-msg-header">
                    <span className="session-msg-name rule-story-speaker">{e.speaker}</span>
                  </div>
                  {e.action && <div className="rule-story-action">{e.action}</div>}
                  {e.text && <div className="session-msg-text">{e.text}</div>}
                </div>
              </div>
            )
          }
          case 'note':
            return <div key={e.seq} className="rule-story-note">{e.text}</div>
          default:
            return null
        }
      })}
      <div ref={endRef} />
    </>
  )
}
