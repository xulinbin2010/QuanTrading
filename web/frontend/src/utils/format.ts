/**
 * 全站共享数值与货币格式化工具（所有输入经 Number.isFinite 保护，避免 null/NaN 崩溃）。
 */
import type { LabMarket } from '../api/client'

export function fmtMoney(
  v: number | null | undefined,
  market: LabMarket = 'us',
  digits = 0,
): string {
  if (typeof v !== 'number' || !Number.isFinite(v)) return '—'
  const sym = market === 'cn' ? '¥' : '$'
  const abs = Math.abs(v).toLocaleString('en-US', {
    minimumFractionDigits: digits,
    maximumFractionDigits: digits,
  })
  return v < 0 ? `-${sym}${abs}` : `${sym}${abs}`
}

export function fmtSignedMoney(
  v: number | null | undefined,
  market: LabMarket = 'us',
  digits = 0,
): string {
  if (typeof v !== 'number' || !Number.isFinite(v)) return '—'
  const sym = market === 'cn' ? '¥' : '$'
  const abs = Math.abs(v).toLocaleString('en-US', {
    minimumFractionDigits: digits,
    maximumFractionDigits: digits,
  })
  return `${v >= 0 ? '+' : '-'}${sym}${abs}`
}

export function fmtPct(v: number | null | undefined, digits = 2): string {
  if (typeof v !== 'number' || !Number.isFinite(v)) return '—'
  return `${v >= 0 ? '+' : ''}${(v * 100).toFixed(digits)}%`
}

export function fmtRawPct(v: number | null | undefined, digits = 2): string {
  if (typeof v !== 'number' || !Number.isFinite(v)) return '—'
  return `${(v * 100).toFixed(digits)}%`
}

export function fmtNum(
  v: number | null | undefined,
  digits = 2,
  suffix = '',
): string {
  if (typeof v !== 'number' || !Number.isFinite(v)) return '—'
  return `${v.toFixed(digits)}${suffix}`
}
