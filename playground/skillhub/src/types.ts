/*
 * Copyright (c) 2026 ByteDance Ltd. and/or its affiliates
 * SPDX-License-Identifier: MIT
 */
export type AppMode = 'preview' | 'readonly' | 'admin' | 'mock' | 'unknown';

export interface SkillSummary {
  id: string;
  name: string;
  description: string;
  status: string;
  versions: string[];
  latestVersion: string;
  latestVersionInvalid?: boolean;
  bindingInvalid?: boolean;
  bindingError?: string;
  latestStatus: string;
  updatedAt: number;
  createdAt: number;
  source: string;
  repoUrl: string;
  license: string;
  icon: string;
  isPublic: boolean;
  project: string;
  digest: string;
  versionCount: number;
  slug?: string;
  sourceType?: string;
  keywords?: string;
  downloads?: number;
  displayDescription?: string;
}

export interface SkillSpace {
  id: string;
  name: string;
  description: string;
  status: string;
  createdAt: number;
  updatedAt: number;
  project: string;
  skillCount: number;
  members: SpaceMember[];
  bindingInvalid?: boolean;
  bindingError?: string;
}

export interface SpaceMember {
  skillId: string;
  skillName: string;
  version: string;
  versionInvalid?: boolean;
  description: string;
  status: string;
  isPublic: boolean;
  icon?: string;
}

export interface QualityRule {
  name: string;
  priority: string;
  group: string;
  passed: boolean;
  description: string;
  suggestion: string;
  diagnostics: Array<{ filename: string; range: { start: number | null; end: number | null } | null }>;
}

export interface SecurityResult {
  status: string;
  schedulerId: string;
  lastScanTriggeredAt: string;
  report: { ErrorCode?: unknown; ErrMsg?: string; Data?: unknown; Total?: unknown } | null;
  canRetry: boolean;
  blocked: boolean;
  neverScanned: boolean;
  error: { code?: string; message?: string } | null;
  unavailable?: boolean;
}

export interface VersionHistoryItem {
  version: string;
  status: string;
  createdAt: number;
  updatedAt: number;
  description: string;
  errorMessage: string;
  spaces: Array<{ spaceId: string; spaceName: string; version: string }>;
}

export interface SkillDetail extends SkillSummary {
  detailSource: 'square' | 'private';
  versionsInfo: VersionHistoryItem[];
  versionsTruncated?: boolean;
  versionsListError?: { code?: string; message?: string } | null;
  spacesTruncated?: boolean;
  spacesListError?: { code?: string; message?: string } | null;
  version: {
    version: string;
    status: string;
    skillMd: string;
    digest: string;
    tosPath: string;
    bucket: string;
    createdAt: number;
    updatedAt: number;
    description: string;
    errorMessage: string;
  };
  spaces: Array<{ spaceId: string; spaceName: string; spaceDescription: string; version: string }>;
  quality: { ruleResults: QualityRule[]; error: { code?: string; message?: string } | null; unavailable?: boolean };
  security: SecurityResult;
  filesCount?: number;
}

export interface Meta {
  mode: AppMode;
  role: string;
  accountId: string;
  credentialMode: string;
  region: string;
  service: string;
  stats: { square: number; private: number; spaces: number };
  squareFallback?: boolean;
  fetchedAt: number;
}

export interface FavoriteItem {
  skill: SkillSummary;
  source: 'square' | 'private';
  savedAt: number;
}

export type PageKey = 'square' | 'private' | 'spaces' | 'favorites';
