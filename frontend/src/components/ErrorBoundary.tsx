import { Component, type ErrorInfo, type ReactNode } from 'react'

interface ErrorBoundaryProps {
  children: ReactNode
  fallback?: ReactNode
}

interface ErrorBoundaryState {
  hasError: boolean
  error: Error | null
}

export class ErrorBoundary extends Component<ErrorBoundaryProps, ErrorBoundaryState> {
  constructor(props: ErrorBoundaryProps) {
    super(props)
    this.state = { hasError: false, error: null }
  }

  static getDerivedStateFromError(error: Error): ErrorBoundaryState {
    return { hasError: true, error }
  }

  componentDidCatch(error: Error, errorInfo: ErrorInfo): void {
    console.error('[VideoBrief ErrorBoundary] 捕获到渲染异常:', error)
    console.error('[VideoBrief ErrorBoundary] 组件栈:', errorInfo.componentStack)
  }

  handleRetry = (): void => {
    this.setState({ hasError: false, error: null })
  }

  render(): ReactNode {
    if (this.state.hasError) {
      if (this.props.fallback) {
        return this.props.fallback
      }

      return (
        <div className="flex min-h-screen items-center justify-center bg-zinc-100 p-8">
          <div className="w-full max-w-lg rounded-xl border border-red-200 bg-white p-8 shadow-lg">
            <div className="mb-4 flex items-center gap-3">
              <div className="flex size-10 items-center justify-center rounded-full bg-red-100 text-red-600">
                <svg
                  xmlns="http://www.w3.org/2000/svg"
                  width="20"
                  height="20"
                  viewBox="0 0 24 24"
                  fill="none"
                  stroke="currentColor"
                  strokeWidth="2"
                  strokeLinecap="round"
                  strokeLinejoin="round"
                >
                  <circle cx="12" cy="12" r="10" />
                  <line x1="12" y1="8" x2="12" y2="12" />
                  <line x1="12" y1="16" x2="12.01" y2="16" />
                </svg>
              </div>
              <div>
                <h1 className="text-lg font-semibold text-zinc-900">页面渲染异常</h1>
                <p className="text-sm text-zinc-500">VideoBrief 遇到了一个未预期的错误</p>
              </div>
            </div>

            <div className="mb-4 rounded-md bg-zinc-50 p-3">
              <p className="text-xs font-medium text-zinc-500">错误详情</p>
              <pre className="mt-1 max-h-32 overflow-auto text-xs text-red-700 whitespace-pre-wrap">
                {this.state.error?.message ?? '未知错误'}
              </pre>
            </div>

            <div className="flex gap-3">
              <button
                type="button"
                onClick={this.handleRetry}
                className="flex-1 rounded-md bg-zinc-950 px-4 py-2.5 text-sm font-medium text-white transition hover:bg-zinc-800"
              >
                重试
              </button>
              <button
                type="button"
                onClick={() => window.location.reload()}
                className="flex-1 rounded-md border border-zinc-200 bg-white px-4 py-2.5 text-sm font-medium text-zinc-700 transition hover:bg-zinc-50"
              >
                刷新页面
              </button>
            </div>

            <p className="mt-4 text-xs text-zinc-400">
              如果问题持续出现，请检查浏览器控制台 (F12) 的详细日志，或联系开发者。
            </p>
          </div>
        </div>
      )
    }

    return this.props.children
  }
}
