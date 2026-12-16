import { useEffect, useMemo, useState } from 'react'

export interface ChartThemePalette {
  themeClass: string
  accentKey: string
  isLight: boolean
  isDark: boolean
  accent: string
  accentAreaTop: string
  accentAreaBottom: string
  axis: string
  grid: string
  border: string
  text: string
  tooltipBg: string
  tooltipBorder: string
  tooltipText: string
  heatmapLabel: string
}

function hexToRgba(hex: string, alpha: number, fallback: string): string {
  const clean = hex.trim().replace(/^#/, '')
  if (!/^[0-9a-fA-F]{6}$/.test(clean)) return fallback
  const r = parseInt(clean.slice(0, 2), 16)
  const g = parseInt(clean.slice(2, 4), 16)
  const b = parseInt(clean.slice(4, 6), 16)
  return `rgba(${r}, ${g}, ${b}, ${alpha})`
}

export function useChartTheme(): ChartThemePalette {
  const [snap, setSnap] = useState(() => ({
    cls: document.documentElement.className,
    accentKey: document.documentElement.dataset.accent || 'orange',
  }))

  useEffect(() => {
    const root = document.documentElement
    const obs = new MutationObserver(() => {
      setSnap({
        cls: root.className,
        accentKey: root.dataset.accent || 'orange',
      })
    })
    obs.observe(root, { attributes: true, attributeFilter: ['class', 'data-accent'] })
    return () => obs.disconnect()
  }, [])

  return useMemo(() => {
    const { cls, accentKey } = snap
    const isLight = cls.includes('day') || cls.includes('night')
    const cs = getComputedStyle(document.documentElement)
    const accent =
      cs.getPropertyValue(isLight ? '--color-blue-600' : '--color-blue-500').trim()
      || (isLight ? '#ea580c' : '#f97316')
    return {
      themeClass: cls,
      accentKey,
      isLight,
      isDark: !isLight,
      accent,
      accentAreaTop: hexToRgba(accent, 0.22, 'rgba(249, 115, 22, 0.22)'),
      accentAreaBottom: hexToRgba(accent, 0.01, 'rgba(249, 115, 22, 0.01)'),
      axis: cs.getPropertyValue('--color-slate-400').trim() || (isLight ? '#4f5e72' : '#94a3b8'),
      grid: isLight ? '#e2e8f0' : '#33415555',
      border: cs.getPropertyValue('--color-slate-600').trim() || (isLight ? '#cbd5e1' : '#475569'),
      text: cs.getPropertyValue('--color-slate-200').trim() || (isLight ? '#1a2636' : '#e2e8f0'),
      tooltipBg: isLight ? '#ffffff' : '#0f172a',
      tooltipBorder: isLight ? '#cbd5e1' : '#334155',
      tooltipText: isLight ? '#0f172a' : '#e2e8f0',
      heatmapLabel: isLight ? '#0f172a' : '#f8fafc',
    }
  }, [snap])
}
