import {
  type ReactNode,
  useCallback,
  useEffect,
  useLayoutEffect,
  useRef,
  useState,
} from 'react'
import { createPortal } from 'react-dom'

export interface HoverTipProps {
  title?: string
  body?: ReactNode
  items?: string[]
  children: ReactNode
  placement?: 'top' | 'bottom'
  align?: 'left' | 'center' | 'right'
  widthClass?: string
  className?: string
  disabled?: boolean
}

/**
 * 全局共享悬停解释浮窗（Portal + 视口自动翻转/防溢出定位）。
 * 彻底避免在表格滚动容器或屏幕边缘被裁切，自动适配 dark / day / night 三主题。
 */
export function HoverTip({
  title,
  body,
  items,
  children,
  placement = 'bottom',
  align = 'left',
  widthClass = 'w-72 sm:w-80',
  className = '',
  disabled = false,
}: HoverTipProps) {
  const anchorRef = useRef<HTMLSpanElement | null>(null)
  const tipRef = useRef<HTMLDivElement | null>(null)
  const [open, setOpen] = useState(false)
  const [coords, setCoords] = useState<{ top: number; left: number; ready: boolean }>({
    top: -9999,
    left: -9999,
    ready: false,
  })

  const updatePos = useCallback(() => {
    const anchor = anchorRef.current
    const tip = tipRef.current
    if (!anchor || !tip) return

    const a = anchor.getBoundingClientRect()
    const t = tip.getBoundingClientRect()
    const vw = window.innerWidth
    const vh = window.innerHeight
    const margin = 12
    const gap = 8

    let top: number
    if (placement === 'top') {
      top = a.top - t.height - gap
      if (top < margin && a.bottom + gap + t.height <= vh - margin) {
        top = a.bottom + gap
      }
    } else {
      top = a.bottom + gap
      if (top + t.height > vh - margin && a.top - gap - t.height >= margin) {
        top = a.top - t.height - gap
      }
    }
    top = Math.max(margin, Math.min(vh - t.height - margin, top))

    let left: number
    if (align === 'right') {
      left = a.right - t.width
    } else if (align === 'center') {
      left = a.left + a.width / 2 - t.width / 2
    } else {
      left = a.left
    }
    left = Math.max(margin, Math.min(vw - t.width - margin, left))

    setCoords({ top, left, ready: true })
  }, [align, placement])

  useLayoutEffect(() => {
    if (!open) {
      setCoords(prev => (prev.ready ? { top: -9999, left: -9999, ready: false } : prev))
      return
    }
    updatePos()
  }, [open, updatePos])

  useEffect(() => {
    if (!open) return
    const handleClose = () => setOpen(false)
    const handlePointerDown = (e: PointerEvent) => {
      const target = e.target as Node | null
      if (!target) return
      if (anchorRef.current?.contains(target) || tipRef.current?.contains(target)) return
      setOpen(false)
    }
    const handleKey = (e: KeyboardEvent) => {
      if (e.key === 'Escape') setOpen(false)
    }
    window.addEventListener('scroll', handleClose, true)
    window.addEventListener('resize', updatePos)
    window.addEventListener('keydown', handleKey)
    document.addEventListener('pointerdown', handlePointerDown, true)
    return () => {
      window.removeEventListener('scroll', handleClose, true)
      window.removeEventListener('resize', updatePos)
      window.removeEventListener('keydown', handleKey)
      document.removeEventListener('pointerdown', handlePointerDown, true)
    }
  }, [open, updatePos])

  if (disabled) {
    return <>{children}</>
  }

  return (
    <span
      ref={anchorRef}
      className={`inline-flex items-center ${className}`}
      onMouseEnter={() => setOpen(true)}
      onMouseLeave={() => setOpen(false)}
      onFocus={() => setOpen(true)}
      onBlur={() => setOpen(false)}
      onClick={e => {
        // 仅在触摸或非原生交互控件上支持点按切换，避免阻断内部按钮/链接操作
        const target = e.target as HTMLElement | null
        if (target?.closest('a,button,input,select,textarea')) return
        setOpen(prev => !prev)
      }}
    >
      {children}
      {open &&
        typeof document !== 'undefined' &&
        createPortal(
          <div
            ref={tipRef}
            role="tooltip"
            style={{
              position: 'fixed',
              top: coords.top,
              left: coords.left,
              zIndex: 9999,
              opacity: coords.ready ? 1 : 0,
            }}
            className={`hover-tip-popover pointer-events-none ${widthClass} max-w-[calc(100vw-24px)] rounded-lg border border-slate-600 bg-slate-800 ring-1 ring-black/10 px-3 py-2.5 text-left text-xs leading-relaxed text-slate-200 shadow-2xl`}
          >
            {title && <div className="font-semibold text-slate-100 mb-1">{title}</div>}
            {body && <div className="text-slate-300 font-normal whitespace-normal">{body}</div>}
            {items && items.length > 0 && (
              <ul className="space-y-1 text-slate-300 font-normal whitespace-normal list-disc pl-3.5">
                {items.map((item, idx) => (
                  <li key={idx}>{item}</li>
                ))}
              </ul>
            )}
          </div>,
          document.body,
        )}
    </span>
  )
}

/** 淡色小问号图标：用于参数标签、复选框与专业量化表头。 */
export function TipHintIcon() {
  return (
    <span
      aria-hidden="true"
      className="ml-1 inline-flex h-3.5 w-3.5 shrink-0 items-center justify-center rounded-full border border-slate-500 text-[10px] font-normal leading-none text-slate-400"
    >
      ?
    </span>
  )
}

/**
 * 页面标题旁的轻量「ⓘ 规则」悬停浮窗，用于承接原页面底部的整页级制度与边界说明。
 */
export function PageRuleTip({
  title = '页面规则与边界',
  items,
  label = '规则',
  align = 'left',
}: {
  title?: string
  items: string[]
  label?: string
  align?: 'left' | 'center' | 'right'
}) {
  return (
    <HoverTip
      title={title}
      items={items}
      placement="bottom"
      align={align}
      widthClass="w-80 sm:w-96"
    >
      <span
        tabIndex={0}
        className="inline-flex items-center gap-1 rounded-full border border-slate-600/80 bg-slate-900/40 px-2 py-0.5 text-xs font-normal text-slate-400 hover:border-slate-500 hover:text-slate-200 cursor-help transition-colors select-none"
      >
        <span aria-hidden="true" className="text-[11px] leading-none">ⓘ</span>
        <span>{label}</span>
      </span>
    </HoverTip>
  )
}

export default HoverTip
