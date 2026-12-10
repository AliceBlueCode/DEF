// ゲームキャラの選択肢の表示名（gameSheets.ts）。2026-12-11: 「ゲームキャラ設定」にシートの ID がそのまま出ていた。
import { describe, expect, it } from 'vitest'
import { labelOfSheet, sheetLabel, sheetOptionsOf } from './gameSheets'

describe('sheetLabel', () => {
  it('shows the callsign with the name', () => {
    expect(sheetLabel('s1', { name: 'サクラ・ミナミ', callsign: 'スター' })).toBe('スター（サクラ・ミナミ）')
  })

  it('shows one of them when only one is given or they are the same', () => {
    expect(sheetLabel('s1', { name: 'アオイ' })).toBe('アオイ')
    expect(sheetLabel('s1', { callsign: 'ブルー' })).toBe('ブルー')
    expect(sheetLabel('s1', { name: 'アオイ', callsign: 'アオイ' })).toBe('アオイ')
  })

  it('falls back to the sheet id for a sheet without a name', () => {
    expect(sheetLabel('def_original', { stats: { 思考: { current: 14, max: 14 } } })).toBe('def_original')
    expect(sheetLabel('s1', undefined)).toBe('s1')
    expect(sheetLabel('s1', 'broken')).toBe('s1')
  })

  it('ignores blank or non-text names', () => {
    expect(sheetLabel('s1', { name: '  ', callsign: 3 })).toBe('s1')
    expect(sheetLabel('s1', { name: ' アオイ ' })).toBe('アオイ')
  })
})

describe('sheetOptionsOf', () => {
  const sheets = { def_original: { stats: {} }, game_a: { name: 'サクラ', callsign: 'スター' } }

  it('keeps the sheet id as the value and the name as the label', () => {
    expect(sheetOptionsOf(sheets)).toEqual([
      { id: 'def_original', label: 'def_original' },
      { id: 'game_a', label: 'スター（サクラ）' },
    ])
  })

  it('lists only the given ids, in that order', () => {
    expect(sheetOptionsOf(sheets, ['game_a'])).toEqual([{ id: 'game_a', label: 'スター（サクラ）' }])
  })

  it('gives nothing for no sheets', () => {
    expect(sheetOptionsOf(undefined)).toEqual([])
    expect(sheetOptionsOf(null)).toEqual([])
  })
})

describe('labelOfSheet', () => {
  it('finds the label of the chosen sheet, or shows the id when it is not known yet', () => {
    const options = [{ id: 'game_a', label: 'スター（サクラ）' }]
    expect(labelOfSheet(options, 'game_a')).toBe('スター（サクラ）')
    expect(labelOfSheet(options, 'other')).toBe('other')
    expect(labelOfSheet(undefined, 'game_a')).toBe('game_a')
  })
})
