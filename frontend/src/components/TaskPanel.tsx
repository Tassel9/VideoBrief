import React, { useEffect, useState, useCallback } from 'react';
import './TaskPanel.css';
import {
  type AgentTask,
  type TaskStats,
  cancelAgentTask,
  cancelHitlRun,
  getAgentRun,
  getAgentTaskStats,
  listAgentTasks,
  pauseAgentRun,
  resumeAgentRun,
  retryAgentTask,
} from '../api/docflow';

const STATUS_LABELS: Record<string, string> = {
  queued: '排队中',
  running: '执行中',
  blocked: '等待依赖',
  waiting_human: '等待人工',
  pausing: '暂停中',
  paused: '已暂停',
  resuming: '恢复中',
  cancelling: '取消中',
  succeeded: '已完成',
  failed: '失败',
  cancelled: '已取消',
  timed_out: '超时',
  dead_letter: '死信',
};

const STATUS_COLORS: Record<string, string> = {
  queued: '#6b7280',
  running: '#3b82f6',
  blocked: '#f59e0b',
  waiting_human: '#d97706',
  pausing: '#8b5cf6',
  paused: '#7c3aed',
  resuming: '#2563eb',
  cancelling: '#e11d48',
  succeeded: '#10b981',
  failed: '#ef4444',
  cancelled: '#9ca3af',
  timed_out: '#f97316',
  dead_letter: '#dc2626',
};

function formatTime(ts: number | null): string {
  if (!ts) return '-';
  return new Date(ts * 1000).toLocaleString('zh-CN');
}

function formatDuration(start: number | null, end: number | null): string {
  if (!start || !end) return '-';
  const seconds = Math.round(end - start);
  if (seconds < 60) return `${seconds}s`;
  if (seconds < 3600) return `${Math.floor(seconds / 60)}m ${seconds % 60}s`;
  return `${Math.floor(seconds / 3600)}h ${Math.floor((seconds % 3600) / 60)}m`;
}

function errorMessage(error: unknown): string {
  return error instanceof Error ? error.message : '请求失败';
}

const TaskPanel: React.FC = () => {
  const [tasks, setTasks] = useState<AgentTask[]>([]);
  const [stats, setStats] = useState<TaskStats>({});
  const [filter, setFilter] = useState<string>('');
  const [loading, setLoading] = useState(false);
  const [error, setError] = useState<string | null>(null);

  const fetchTasks = useCallback(async () => {
    setLoading(true);
    setError(null);
    try {
      const data = await listAgentTasks({ status: filter || undefined, limit: 50 });
      setTasks(data);
    } catch (e: unknown) {
      setError(errorMessage(e));
    } finally {
      setLoading(false);
    }
  }, [filter]);

  const fetchStats = useCallback(async () => {
    try {
      setStats(await getAgentTaskStats());
    } catch {
      setStats({});
    }
  }, []);

  useEffect(() => {
    const initial = window.setTimeout(() => {
      void fetchTasks();
      void fetchStats();
    }, 0);
    const interval = setInterval(() => {
      void fetchTasks();
      void fetchStats();
    }, 5000);
    return () => {
      window.clearTimeout(initial);
      clearInterval(interval);
    };
  }, [fetchTasks, fetchStats]);

  const handleCancel = async (taskId: string) => {
    try {
      await cancelAgentTask(taskId);
      void fetchTasks();
      void fetchStats();
    } catch (e: unknown) {
      setError(errorMessage(e));
    }
  };

  const handleRetry = async (taskId: string) => {
    try {
      await retryAgentTask(taskId);
      void fetchTasks();
      void fetchStats();
    } catch (e: unknown) {
      setError(errorMessage(e));
    }
  };

  const handleRunControl = async (task: AgentTask, command: 'pause' | 'resume' | 'cancel') => {
    if (!task.run_id) return;
    try {
      const run = await getAgentRun(task.run_id);
      if (command === 'pause') await pauseAgentRun(run);
      if (command === 'resume') await resumeAgentRun(run);
      if (command === 'cancel') await cancelHitlRun(run);
      void fetchTasks();
      void fetchStats();
    } catch (e: unknown) {
      setError(errorMessage(e));
    }
  };

  return (
    <div className="task-panel">
      <div className="task-panel-header">
        <h2>📋 后台任务</h2>
        <div className="task-stats">
          {Object.entries(STATUS_LABELS).map(([status, label]) => (
            stats[status] ? (
              <span
                key={status}
                className="task-stat-badge"
                style={{ backgroundColor: STATUS_COLORS[status] }}
                onClick={() => setFilter(filter === status ? '' : status)}
                title={`筛选 ${label}`}
              >
                {label}: {stats[status]}
              </span>
            ) : null
          ))}
        </div>
      </div>

      <div className="task-panel-controls">
        <select
          value={filter}
          onChange={(e) => setFilter(e.target.value)}
          className="task-filter-select"
        >
          <option value="">全部状态</option>
          {Object.entries(STATUS_LABELS).map(([status, label]) => (
            <option key={status} value={status}>{label}</option>
          ))}
        </select>
        <button onClick={fetchTasks} className="task-refresh-btn" disabled={loading}>
          {loading ? '刷新中...' : '🔄 刷新'}
        </button>
      </div>

      {error && <div className="task-error">⚠️ {error}</div>}

      <div className="task-list">
        {tasks.length === 0 && !loading && (
          <div className="task-empty">暂无后台任务</div>
        )}
        {tasks.map((task) => (
          <div key={task.task_id} className={`task-item task-status-${task.status}`}>
            <div className="task-item-header">
              <span
                className="task-status-badge"
                style={{ backgroundColor: STATUS_COLORS[task.status] || '#6b7280' }}
              >
                {STATUS_LABELS[task.status] || task.status}
              </span>
              <span className="task-title">{task.title || task.task_id}</span>
              <span className="task-agent">[{task.agent_id}]</span>
            </div>
            {task.description && (
              <div className="task-description">{task.description}</div>
            )}
            <div className="task-meta">
              <span>创建: {formatTime(task.created_at)}</span>
              <span>耗时: {formatDuration(task.started_at, task.finished_at)}</span>
              {task.retry_count > 0 && (
                <span>重试: {task.retry_count}/{task.max_retries}</span>
              )}
            </div>
            {task.error && (
              <div className="task-error-msg">{task.error}</div>
            )}
            <div className="task-actions">
              {task.run_id && task.status === 'running' && (
                <button className="task-btn task-btn-pause" onClick={() => handleRunControl(task, 'pause')}>
                  暂停
                </button>
              )}
              {task.run_id && task.status === 'paused' && (
                <button className="task-btn task-btn-resume" onClick={() => handleRunControl(task, 'resume')}>
                  恢复
                </button>
              )}
              {task.run_id && ['queued', 'running', 'waiting_human', 'pausing', 'paused', 'resuming'].includes(task.status) && (
                <button className="task-btn task-btn-cancel" onClick={() => handleRunControl(task, 'cancel')}>
                  取消
                </button>
              )}
              {(!task.run_id && (task.status === 'queued' || task.status === 'running' || task.status === 'blocked')) && (
                <button
                  className="task-btn task-btn-cancel"
                  onClick={() => handleCancel(task.task_id)}
                >
                  取消
                </button>
              )}
              {(task.status === 'failed' || task.status === 'timed_out' || task.status === 'dead_letter') && (
                <button
                  className="task-btn task-btn-retry"
                  onClick={() => handleRetry(task.task_id)}
                >
                  重试
                </button>
              )}
            </div>
          </div>
        ))}
      </div>
    </div>
  );
};

export default TaskPanel;
