import { useEffect, useMemo, useState } from 'react'

export interface ChartThemePalette {
  themeClass: string
  isLight: boolean
  isDark: boolean
  axis: string
  grid: string
  border: string
  text: string
  tooltipBg: string
  tooltipBorder: string
  tooltipText: string
  heatmapLabel: string
}

export function useChartTheme(): ChartThemePalette {
  const [cls, setCls] = useState(() => document.documentElement.className)

  useEffect(() => {
    const root = document.documentElement
    const obs = new MutationObserver(() => setCls(root.className))
    obs.observe(root, { attributes: true, attributeFilter: ['class'] })
    return () => obs.disconnect()
  }, [])

  return useMemo(() => {
    const isLight = cls.includes('day') || cls.includes('night')
    const cs = getComputedStyle(document.documentElement)
    return {
      themeClass: cls,
      isLight,
      isDark: !isLight,
      axis: cs.getPropertyValue('--color-slate-400').trim() || (isLight ? '#4f5e72' : '#94a3b8'),
      grid: isLight ? '#e2e8f0' : '#33415555',
      border: cs.getPropertyValue('--color-slate-600').trim() || (isLight ? '#cbd5e1' : '#475569'),
      text: cs.getPropertyValue('--color-slate-200').trim() || (isLight ? '#1a2636' : '#e2e8f0'),
      tooltipBg: isLight ? '#ffffff' : '#0f172a',
      tooltipBorder: isLight ? '#cbd5e1' : '#334155',
      tooltipText: isLight ? '#0f172a' : '#e2e8f0',
      heatmapLabel: isLight ? '#0f172a' : '#f8fafc',
    }
  }, [cls])
}
