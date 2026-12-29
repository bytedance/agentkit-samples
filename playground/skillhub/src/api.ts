/*
 * Copyright (c) 2026 ByteDance Ltd. and/or its affiliates
 * SPDX-License-Identifier: MIT
 */
import type { Meta, SkillDetail, SkillSpace, SkillSummary } from './types';

export class ApiError extends Error {
  status: number;
  code: string;
  constructor(message: string, status: number, code: string) {
    super(message);
    this.status = status;
    this.code = code;
  }
}

let mockScope: string | undefined;

export async function initializeSession() {
  const health = await request<{ mode: string; scope?: string }>('/api/health?session=1', {
    signal: AbortSignal.timeout(10000),
  });
  if (health.mode === 'mock') {
    if (!health.scope) throw new Error('Mock 会话初始化失败');
    mockScope = health.scope;
  }
  return mockScope;
}

async function request<T>(input: string, init?: RequestInit): Promise<T> {
  let response: Response;
  try {
    response = await fetch(input, {
      ...init,
      headers: {
        accept: 'application/json',
        ...(mockScope && { 'x-skillhub-mock-scope': mockScope }),
        ...init?.headers,
      },
    });
  } catch {
    throw new ApiError('无法连接到服务，请检查网络后重试。', 0, 'NETWORK_ERROR');
  }
  let payload: unknown = null;
  try {
    payload = await response.json();
  } catch {
    payload = null;
  }
  if (!response.ok) {
    const error = (payload as { error?: { code?: string; message?: string } } | null)?.error;
    throw new ApiError(
      error?.message || `请求失败（HTTP ${response.status}）`,
      response.status,
      error?.code || 'HTTP_ERROR',
    );
  }
  return payload as T;
}

export const api = {
  meta: () => request<Meta>('/api/meta'),
  square: (q = '', page = 1, pageSize = 24, refresh = false) =>
    request<{
      items: SkillSummary[];
      total: number;
      allTotal: number;
      page: number;
      pageSize: number;
      hasMore?: boolean;
      totalKnown?: boolean;
      rawCount?: number;
      fallback?: boolean;
      fetchedAt: number;
    }>(`/api/square?q=${encodeURIComponent(q)}&page=${page}&pageSize=${pageSize}${refresh ? '&refresh=1' : ''}`),
  skills: (q = '', refresh = false) =>
    request<{ items: SkillSummary[]; total: number; allTotal: number; fetchedAt: number }>(
      `/api/skills?q=${encodeURIComponent(q)}${refresh ? '&refresh=1' : ''}`,
    ),
  skillDetail: (id: string, version?: string, source: 'square' | 'private' = 'private') =>
    request<SkillDetail>(
      source === 'square'
        ? `/api/square/${encodeURIComponent(id)}`
        : `/api/skills/${encodeURIComponent(id)}${version ? `?version=${encodeURIComponent(version)}` : ''}`,
    ),
  squareDetail: (id: string) => request<SkillDetail>(`/api/square/${encodeURIComponent(id)}`),
  spaces: (q = '', refresh = false) =>
    request<{ items: SkillSpace[]; total: number; allTotal: number; fetchedAt: number }>(
      `/api/spaces?q=${encodeURIComponent(q)}${refresh ? '&refresh=1' : ''}`,
    ),
  spaceDetail: (id: string) => request<SkillSpace>(`/api/spaces/${encodeURIComponent(id)}`),
  createSpace: (payload: { name: string; description: string; projectName: string }) =>
    request<{ id: string }>('/api/spaces', {
      method: 'POST',
      headers: { 'content-type': 'application/json' },
      body: JSON.stringify(payload),
    }),
  deleteSkill: (id: string) => request<void>(`/api/skills/${encodeURIComponent(id)}`, { method: 'DELETE' }),
  deleteSpace: (id: string) => request<void>(`/api/spaces/${encodeURIComponent(id)}`, { method: 'DELETE' }),
  removeMember: (spaceId: string, skillId: string, version: string) =>
    request<void>(
      `/api/spaces/${encodeURIComponent(spaceId)}/skills/${encodeURIComponent(skillId)}?expected_version=${encodeURIComponent(version)}`,
      { method: 'DELETE' },
    ),
  publish: (pairs: Array<{ skillId: string; version: string; spaceId: string; expectedVersion: string | null }>) =>
    request<{
      receipts: Array<{ spaceId: string; skillId: string; version: string; status: string; message?: string }>;
    }>('/api/publish', {
      method: 'POST',
      headers: { 'content-type': 'application/json' },
      body: JSON.stringify({ pairs }),
    }),
  createSkill: (payload: {
    name: string;
    description: string;
    source?: 'write' | 'zip' | 'tos';
    skillMd?: string;
    zipBase64?: string;
    tosUrl?: string;
    skillSpaces: string[];
    projectName?: string;
  }) =>
    request<{ id?: string; Id?: string; name?: string; description?: string }>('/api/skills', {
      method: 'POST',
      headers: { 'content-type': 'application/json' },
      body: JSON.stringify(payload),
    }),
  importSquareSkill: (squareId: string, skillSpaces: string[] = []) =>
    request<{ id?: string; Id?: string; name?: string; description?: string }>('/api/skills', {
      method: 'POST',
      headers: { 'content-type': 'application/json' },
      body: JSON.stringify({ squareId, skillSpaces }),
    }),
  updateSkill: (
    id: string,
    payload: {
      description?: string;
      source: 'write' | 'zip' | 'tos';
      skillMd?: string;
      zipBase64?: string;
      tosUrl?: string;
      baseVersion?: string;
      skillSpaces?: string[];
      expectedSpaceVersions?: Record<string, string | null>;
    },
  ) =>
    request<{ id: string; version: string; unchanged: boolean; publishedTo: string[]; publishError?: string }>(
      `/api/skills/${encodeURIComponent(id)}/versions`,
      {
        method: 'POST',
        headers: { 'content-type': 'application/json' },
        body: JSON.stringify(payload),
      },
    ),
  retrySecurity: (id: string, version: string) =>
    request<unknown>(`/api/skills/${encodeURIComponent(id)}/security/retry`, {
      method: 'POST',
      headers: { 'content-type': 'application/json' },
      body: JSON.stringify({ version }),
    }),
};
