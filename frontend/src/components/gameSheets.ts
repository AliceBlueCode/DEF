// ゲームキャラ（キャラクターの game_rules_sheets）の選択肢。値はシートの ID、見せるのはシートのキャラクター名
// （2026-12-11 ユーザー指摘: 「ゲームキャラ設定」の選択肢にシートの ID がそのまま出ていた）。
// 名前は、シートに callsign（呼び名）と name（名前）があれば「呼び名（名前）」、片方だけならそれ、
// どちらも無ければ（能力値だけのシートなど）ID のまま。ルールブックごとの中身には立ち入らない。
export type SheetOption = { id: string; label: string }

export function sheetLabel(id: string, sheet: unknown): string {
  const s = sheet && typeof sheet === 'object' ? (sheet as Record<string, unknown>) : {}
  const name = typeof s.name === 'string' ? s.name.trim() : ''
  const callsign = typeof s.callsign === 'string' ? s.callsign.trim() : ''
  if (name && callsign && name !== callsign) return `${callsign}（${name}）`
  return callsign || name || id
}

export function sheetOptionsOf(sheets: Record<string, unknown> | null | undefined, ids?: string[]): SheetOption[] {
  return (ids ?? Object.keys(sheets ?? {})).map(id => ({ id, label: sheetLabel(id, sheets?.[id]) }))
}

export function labelOfSheet(options: SheetOption[] | undefined, id: string): string {
  return options?.find(o => o.id === id)?.label ?? id
}
