import { Component, type ErrorInfo, type ReactNode } from 'react'

interface Props {
  resetKey?: string
  children: ReactNode
}

interface State {
  error: Error | null
}

export default class ErrorBoundary extends Component<Props, State> {
  state: State = { error: null }

  static getDerivedStateFromError(error: Error): State {
    return { error }
  }

  componentDidUpdate(prevProps: Props) {
    if (this.state.error && prevProps.resetKey !== this.props.resetKey) {
      this.setState({ error: null })
    }
  }

  componentDidCatch(error: Error, info: ErrorInfo) {
    console.error('[ErrorBoundary]', error, info.componentStack)
  }

  render() {
    if (this.state.error) {
      return (
        <div className="bg-red-900/30 border border-red-800 rounded-xl p-6 max-w-2xl mx-auto my-8 space-y-3">
          <div className="text-red-300 font-semibold text-base">页面渲染发生异常</div>
          <div className="text-xs font-mono text-red-300/90 bg-slate-900/50 rounded p-3 overflow-x-auto">
            {this.state.error.message || '未知渲染错误'}
          </div>
          <div className="flex items-center gap-2 pt-1">
            <button
              type="button"
              onClick={() => this.setState({ error: null })}
              className="px-3.5 py-1.5 rounded-lg text-xs font-medium bg-blue-600 hover:bg-blue-500 text-white"
            >
              重试渲染
            </button>
            <button
              type="button"
              onClick={() => window.location.reload()}
              className="px-3.5 py-1.5 rounded-lg text-xs border border-slate-600 text-slate-300 hover:text-white"
            >
              刷新页面
            </button>
          </div>
        </div>
      )
    }
    return this.props.children
  }
}
