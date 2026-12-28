/*
 * Copyright (c) 2026 ByteDance Ltd. and/or its affiliates
 * SPDX-License-Identifier: MIT
 */
const VERSION_PATTERN = /^[A-Za-z0-9][A-Za-z0-9._-]{0,127}$/;

// 版本号必须是单行字符串；过滤对象/数组、空白串以及由字符串误取下标产生的单字符 "v"。
export function normalizeVersion(value) {
  if (typeof value !== 'string') return '';
  const version = value.trim();
  if (!version || !VERSION_PATTERN.test(version)) return '';
  if (version === 'v') return '';
  return version;
}
