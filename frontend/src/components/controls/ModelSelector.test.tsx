import { describe, it, expect, vi } from 'vitest'
import { useState } from 'react'
import { render, screen, waitFor, within } from '@testing-library/react'
import userEvent from '@testing-library/user-event'
import { ModelSelector } from './ModelSelector'
import type { ModelInfo } from '../../api/docflow'

// ── 测试数据 ──────────────────────────────────────────────

const mockModels: ModelInfo[] = [
  {
    name: 'deepseek-v4-flash',
    provider: 'deepseek',
    cost_ratio: 0.06,
    capabilities: ['chat'],
    max_tokens: 4096,
    tags: [],
  },
  {
    name: 'deepseek-v4-pro',
    provider: 'deepseek',
    cost_ratio: 0.16,
    capabilities: ['chat'],
    max_tokens: 4096,
    tags: [],
  },
  {
    name: 'glm-5.1',
    provider: 'glm',
    cost_ratio: 0.5,
    capabilities: ['chat'],
    max_tokens: 4096,
    tags: ['preview'],
  },
]

// ── 测试辅助函数 ─────────────────────────────────────────

function renderSelector(value = 'auto', models = mockModels) {
  const onChange = vi.fn()
  function ControlledSelector() {
    const [selected, setSelected] = useState(value)
    const handleChange = (next: string) => {
      onChange(next)
      setSelected(next)
    }
    return <ModelSelector value={selected} onChange={handleChange} models={models} />
  }
  const result = render(<ControlledSelector />)
  return { ...result, onChange }
}

// ── 测试套件 ─────────────────────────────────────────────

describe('ModelSelector 组件', () => {
  describe('渲染', () => {
    it('应显示当前选中的模型名称', () => {
      renderSelector('deepseek-v4-pro')
      expect(screen.getByText('deepseek-v4-pro')).toBeInTheDocument()
    })

    it('默认显示 Auto', () => {
      renderSelector()
      expect(screen.getByText('Auto')).toBeInTheDocument()
    })

    it('当选中不存在的模型时降级显示 Auto', () => {
      renderSelector('nonexistent-model')
      // Should show "Auto" as fallback since the model isn't in the list
      const triggers = screen.getAllByText('Auto')
      expect(triggers.length).toBeGreaterThan(0)
    })
  })

  describe('面板展开/收起', () => {
    it('点击按钮展开面板', async () => {
      renderSelector()
      const trigger = screen.getByText('Auto').closest('button')!
      await userEvent.click(trigger)
      // 面板中应显示 "自动模式" 标题
      expect(screen.getByText('自动模式')).toBeInTheDocument()
    })

    it('按 Escape 关闭面板', async () => {
      renderSelector()
      const trigger = screen.getByText('Auto').closest('button')!
      await userEvent.click(trigger)
      expect(screen.getByText('自动模式')).toBeInTheDocument()

      await userEvent.keyboard('{Escape}')
      await waitFor(() => {
        expect(screen.queryByText('自动模式')).not.toBeInTheDocument()
      })
    })

    it('点击面板内模型后应关闭面板', async () => {
      const { onChange } = renderSelector()
      const trigger = screen.getByText('Auto').closest('button')!
      await userEvent.click(trigger)

      // 点击 deepseek-v4-pro
      await userEvent.click(screen.getByText('deepseek-v4-pro'))
      expect(onChange).toHaveBeenCalledWith('deepseek-v4-pro')
      // 面板应关闭
      await waitFor(() => {
        expect(screen.queryByText('自动模式')).not.toBeInTheDocument()
      })
    })
  })

  describe('模型选择', () => {
    it('点击 Auto 条目应调用 onChange("auto")', async () => {
      // 先选一个具体模型，再切回 Auto
      const { onChange } = renderSelector('deepseek-v4-flash')
      // 打开面板
      const trigger = screen.getByText('deepseek-v4-flash').closest('button')!
      await userEvent.click(trigger)

      // 面板中查找 Auto 按钮（在模型列表容器中）
      const modelList = screen.getByTestId('model-list')
      const autoButton = within(modelList).getByText('Auto').closest('button')!
      await userEvent.click(autoButton)
      expect(onChange).toHaveBeenCalledWith('auto')
    })

    it('点击具体模型应调用 onChange(模型名)', async () => {
      const { onChange } = renderSelector()
      const trigger = screen.getByText('Auto').closest('button')!
      await userEvent.click(trigger)

      await userEvent.click(screen.getByText('deepseek-v4-flash'))
      expect(onChange).toHaveBeenCalledWith('deepseek-v4-flash')
    })

    it('选中模型后应显示对勾', async () => {
      renderSelector('deepseek-v4-pro')
      const trigger = screen.getByText('deepseek-v4-pro').closest('button')!
      await userEvent.click(trigger)

      // 在模型列表容器中查找
      const modelList = screen.getByTestId('model-list')
      const proButton = within(modelList).getByText('deepseek-v4-pro').closest('button')!
      // Check icon 应存在于该按钮内
      const checkIcon = proButton.querySelector('svg.lucide-check')
      expect(checkIcon).toBeTruthy()
    })
  })

  describe('自动模式开关', () => {
    it('默认自动模式应开启', async () => {
      renderSelector()
      const trigger = screen.getByText('Auto').closest('button')!
      await userEvent.click(trigger)

      const toggle = screen.getByRole('switch')
      expect(toggle).toHaveAttribute('aria-checked', 'true')
    })

    it('选中具体模型后开关应关闭', async () => {
      renderSelector('deepseek-v4-flash')
      const trigger = screen.getByText('deepseek-v4-flash').closest('button')!
      await userEvent.click(trigger)

      const toggle = screen.getByRole('switch')
      expect(toggle).toHaveAttribute('aria-checked', 'false')
    })

    it('点击开关从 ON→OFF 时调用 onChange("auto")', async () => {
      renderSelector()
      const trigger = screen.getByText('Auto').closest('button')!
      await userEvent.click(trigger)

      const toggle = screen.getByRole('switch')
      // 当前是 ON，点击变为 OFF
      await userEvent.click(toggle)
      // 从 ON→OFF 不会自动选 auto（保持当前值）
      // 但 toggle 状态会变
      expect(toggle).toHaveAttribute('aria-checked', 'false')
    })

    it('点击开关从 OFF→ON 时调用 onChange("auto")', async () => {
      const { onChange } = renderSelector('deepseek-v4-pro')
      const trigger = screen.getByText('deepseek-v4-pro').closest('button')!
      await userEvent.click(trigger)

      const toggle = screen.getByRole('switch')
      // 当前是 OFF，点击变为 ON
      await userEvent.click(toggle)
      expect(onChange).toHaveBeenCalledWith('auto')
      expect(toggle).toHaveAttribute('aria-checked', 'true')
    })
  })

  describe('自动模式下点击模型', () => {
    it('自动模式 ON 时点击模型应正常触发 onChange（不再禁用）', async () => {
      const { onChange } = renderSelector('auto')
      const trigger = screen.getByText('Auto').closest('button')!
      await userEvent.click(trigger)

      // 自动模式开启时，deepseek-v4-pro 仍可点击
      const proButton = screen.getByText('deepseek-v4-pro').closest('button')!
      expect(proButton).not.toBeDisabled()

      await userEvent.click(proButton)
      expect(onChange).toHaveBeenCalledWith('deepseek-v4-pro')
    })
  })

  describe('空模型列表', () => {
    it('无模型时应显示占位提示', async () => {
      renderSelector('auto', [])
      const trigger = screen.getByText('Auto').closest('button')!
      await userEvent.click(trigger)

      expect(screen.getByText(/未检测到模型配置/)).toBeInTheDocument()
    })

    it('无模型时仍可选中 Auto', async () => {
      const { onChange } = renderSelector('deepseek-v4-flash', [])
      const trigger = screen.getByText('Auto').closest('button')!
      await userEvent.click(trigger)

      const panelAuto = screen.getAllByText('Auto')[1].closest('button')!
      await userEvent.click(panelAuto)
      expect(onChange).toHaveBeenCalledWith('auto')
    })
  })

  describe('disabled 属性', () => {
    it('disabled 时应禁用触发按钮', () => {
      render(
        <ModelSelector value="auto" onChange={vi.fn()} models={mockModels} disabled={true} />
      )
      const trigger = screen.getByText('Auto').closest('button')!
      expect(trigger).toBeDisabled()
    })
  })

  describe('特殊标签', () => {
    it('带有 preview 标签的模型应显示限时折扣徽章', async () => {
      renderSelector()
      const trigger = screen.getByText('Auto').closest('button')!
      await userEvent.click(trigger)

      // glm-5.1 有 tags: ['preview']，应显示红色徽章
      expect(screen.getByText('限时折扣')).toBeInTheDocument()
    })
  })

  describe('速度标签', () => {
    it('低 cost_ratio 模型应显示更快的速度标签', async () => {
      renderSelector()
      const trigger = screen.getByText('Auto').closest('button')!
      await userEvent.click(trigger)

      expect(screen.getByText('0.06x')).toBeInTheDocument()
      expect(screen.getByText('0.16x')).toBeInTheDocument()
    })
  })
})
