// ルールブック・シナリオ・プラグインの manifest の `credit`（B-023）。
// 選ぶ画面とセッションの画面に出す。文はデータのまま出し、翻訳しない（権利者の書いた表記のため）。
// manifest に `credit_url` があれば、その文をリンクにする（権利者の販売ページなど）。目立たせない:
// 小さい灰色のまま、ホバーで下線、末尾に小さく ↗。リンク先はサーバーが https:// だけに絞っている
import { useState } from 'react'
import { useT } from '../i18n'

function CreditLink({ text, url }: { text: string; url: string }) {
  const [hover, setHover] = useState(false)
  return (
    <a
      href={url}
      target="_blank"
      rel="noopener noreferrer"
      onMouseEnter={() => setHover(true)}
      onMouseLeave={() => setHover(false)}
      style={{ color: 'inherit', textDecoration: hover ? 'underline' : 'none' }}
    >
      {text}<span style={{ fontSize: '0.85em', marginLeft: 2 }}>↗</span>
    </a>
  )
}

// 自分のキーで、https:// の文字列だけ（`constructor` などの名前のクレジットで、元からある関数を拾わない）
function linkOf(links: Record<string, string>, credit: string): string {
  const url = Object.prototype.hasOwnProperty.call(links, credit) ? links[credit] : undefined
  return typeof url === 'string' && url.startsWith('https://') ? url : ''
}

export function TrpgCredits({ credits, links = {}, compact = false }: {
  credits: string[]; links?: Record<string, string>; compact?: boolean
}) {
  const t = useT()
  const list = credits.filter(c => c)
  if (list.length === 0) return null
  return (
    <div
      className="trpg-credits"
      style={{ fontSize: compact ? '0.72em' : '0.78em', opacity: 0.6, marginTop: compact ? 2 : 6, lineHeight: 1.5 }}
    >
      <span>{t('trpg.credits.label')}: </span>
      {list.map((c, i) => (
        <span key={i} style={{ whiteSpace: 'pre-wrap' }}>
          {i > 0 && ' / '}
          {linkOf(links, c) ? <CreditLink text={c} url={linkOf(links, c)} /> : c}
        </span>
      ))}
    </div>
  )
}

export function mergeCredits(...lists: (string[] | undefined)[]): string[] {
  const out: string[] = []
  for (const l of lists) for (const c of l ?? []) if (c && !out.includes(c)) out.push(c)
  return out
}

export function mergeCreditLinks(...maps: (Record<string, string> | undefined)[]): Record<string, string> {
  const out: Record<string, string> = {}
  for (const m of maps) {
    for (const [k, v] of Object.entries(m ?? {})) {
      if (!Object.prototype.hasOwnProperty.call(out, k)) out[k] = v
    }
  }
  return out
}
