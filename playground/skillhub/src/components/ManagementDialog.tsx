/*
 * Copyright (c) 2026 ByteDance Ltd. and/or its affiliates
 * SPDX-License-Identifier: MIT
 */
import { useEffect, useRef, useState, type FormEvent } from 'react';
import { Loader2, X } from 'lucide-react';
import { api } from '../api';
import type { AppMode, SkillSpace, SkillSummary, SpaceMember } from '../types';
import { isWritableMode } from '../utils';
import { useFocusTrap } from '../useFocusTrap';

export type ManagementAction =
  | { type: 'createSpace' }
  | { type: 'deleteSkill'; skill: SkillSummary }
  | { type: 'deleteSpace'; space: SkillSpace }
  | { type: 'removeMember'; space: SkillSpace; member: SpaceMember };

interface Props {
  action: ManagementAction;
  mode: AppMode;
  onClose: () => void;
  onSuccess: (newSpaceId?: string) => void;
}

const titles = {
  createSpace: '新建技能空间',
  deleteSkill: '删除私有技能',
  deleteSpace: '删除技能空间',
  removeMember: '从空间移除技能',
};

function impact(action: ManagementAction) {
  switch (action.type) {
    case 'deleteSkill':
      return (
        <>
          将删除 <strong>{action.skill.name}</strong> 的全部版本，并从所有技能空间移除。此操作无法撤销。
        </>
      );
    case 'deleteSpace':
      return (
        <>
          将删除空间 <strong>{action.space.name}</strong> 及其全部发布关系。技能仍保留在原技能库中。
        </>
      );
    case 'removeMember':
      return (
        <>
          将从 <strong>{action.space.name}</strong> 移除{' '}
          <strong>
            {action.member.skillName || action.member.skillId}（{action.member.version}）
          </strong>
          。其他空间仍可使用该技能。
        </>
      );
  }
}

export function ManagementDialog({ action, mode, onClose, onSuccess }: Props) {
  const ref = useRef<HTMLFormElement>(null);
  const [busy, setBusy] = useState(false);
  const [error, setError] = useState('');
  const creating = action.type === 'createSpace';
  const targetId = action.type === 'deleteSkill' ? action.skill.id : !creating ? action.space.id : '';
  const writable = isWritableMode(mode);
  useFocusTrap(true, ref);
  useEffect(() => {
    function escape(event: KeyboardEvent) {
      if (event.key === 'Escape' && !busy) onClose();
    }
    window.addEventListener('keydown', escape);
    return () => window.removeEventListener('keydown', escape);
  }, [busy, onClose]);

  async function submit(event: FormEvent<HTMLFormElement>) {
    event.preventDefault();
    if (busy || !writable) return;
    const data = new FormData(event.currentTarget);
    setBusy(true);
    setError('');
    try {
      switch (action.type) {
        case 'createSpace': {
          const result = await api.createSpace({
            name: String(data.get('name')).trim(),
            description: String(data.get('description')).trim(),
            projectName: String(data.get('projectName')).trim(),
          });
          onSuccess(result.id);
          return;
        }
        case 'deleteSkill':
          await api.deleteSkill(action.skill.id);
          break;
        case 'deleteSpace':
          await api.deleteSpace(action.space.id);
          break;
        case 'removeMember':
          await api.removeMember(action.space.id, action.member.skillId, action.member.version);
          break;
      }
      onSuccess();
    } catch (err) {
      setError(err instanceof Error ? err.message : '操作失败，请刷新后重试');
      setBusy(false);
    }
  }

  return (
    <div className="modal-layer">
      <div className="modal-scrim" onClick={busy ? undefined : onClose} />
      <form
        ref={ref}
        role="dialog"
        aria-modal="true"
        aria-labelledby="management-title"
        className="modal-card management-dialog"
        onSubmit={submit}
      >
        <header className="modal-head">
          <h2 id="management-title">{titles[action.type]}</h2>
          <button type="button" className="icon-btn" aria-label="关闭" disabled={busy} onClick={onClose}>
            <X size={18} />
          </button>
        </header>
        <div className="modal-body">
          {creating ? (
            <>
              <label className="field">
                <span className="field-label">
                  空间名称 <i>*</i>
                </span>
                <input
                  data-autofocus
                  type="text"
                  name="name"
                  required
                  maxLength={64}
                  placeholder="例如 product-team"
                  disabled={busy}
                />
                <span className="field-hint">
                  以英文字母开头，最多 64 位，可使用英文字母、数字、点、下划线和连字符。
                </span>
              </label>
              <label className="field">
                <span className="field-label">空间描述</span>
                <textarea rows={3} name="description" placeholder="介绍空间用途，最多 255 个字符" disabled={busy} />
              </label>
              <label className="field">
                <span className="field-label">所属项目</span>
                <input type="text" name="projectName" placeholder="default" disabled={busy} />
              </label>
            </>
          ) : (
            <>
              <p>{impact(action)}</p>
              <code>{targetId}</code>
            </>
          )}
          {(error || !writable) && (
            <div className="form-error" role="alert">
              {error || '当前模式已禁用写入'}
            </div>
          )}
        </div>
        <footer className="modal-foot">
          <div className="modal-foot-actions">
            <button
              type="button"
              data-autofocus={!creating || undefined}
              className="btn outline"
              disabled={busy}
              onClick={onClose}
            >
              取消
            </button>
            <button type="submit" className={creating ? 'btn primary' : 'btn danger'} disabled={busy || !writable}>
              {busy && <Loader2 size={15} className="spin" />}
              {creating ? '创建空间' : action.type === 'removeMember' ? '确认移除' : '确认删除'}
            </button>
          </div>
        </footer>
      </form>
    </div>
  );
}
