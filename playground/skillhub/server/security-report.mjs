/*
 * Copyright (c) 2026 ByteDance Ltd. and/or its affiliates
 * SPDX-License-Identifier: MIT
 */
function asText(value, fallback = '') {
  return typeof value === 'string' ? value : fallback;
}

/**
 * 严格解析安全扫描报告结构。
 * 无法确认字段类型/一致性时返回结构错误，调用方不能据此给出「未发现风险」结论。
 */
function isValidReportDataItem(item) {
  if (typeof item !== 'string') return false;
  try {
    const parsed = JSON.parse(item);
    return parsed !== null && typeof parsed === 'object' && !Array.isArray(parsed);
  } catch {
    return false;
  }
}

export function sanitizeSecurityReport(secRes) {
  const status = asText(secRes?.Status).toLowerCase();
  const noReportStatus = ['running', 'queued', 'failed', 'creating', 'updating', 'never_scanned'].includes(status);
  const hasReportProp = Boolean(secRes) && Object.prototype.hasOwnProperty.call(secRes, 'Report');
  if (!hasReportProp || secRes.Report === undefined) {
    if (status === 'succeeded' || status === 'success') {
      return {
        report: null,
        error: { code: 'SCAN_REPORT_INVALID', message: '安全扫描报告缺失' },
      };
    }
    // 缺少 Status 的空对象/null 响应视为结构异常，不能伪装成「尚未扫描」。
    if (!status) {
      return {
        report: null,
        error: { code: 'SCAN_REPORT_INVALID', message: '安全扫描状态缺失或结构异常' },
      };
    }
    return { report: null, error: null };
  }
  if (secRes.Report === null) {
    if (noReportStatus) return { report: null, error: null };
    return {
      report: null,
      error: { code: 'SCAN_REPORT_INVALID', message: '安全扫描报告为空' },
    };
  }
  if (typeof secRes.Report !== 'object' || Array.isArray(secRes.Report)) {
    return {
      report: null,
      error: { code: 'SCAN_REPORT_INVALID', message: '安全扫描报告结构异常' },
    };
  }
  const raw = secRes.Report;
  const dataIsArray = Array.isArray(raw.Data);
  const dataInvalid = !dataIsArray || raw.Data.some((item) => !isValidReportDataItem(item));
  const totalValid = typeof raw.Total === 'number' && Number.isSafeInteger(raw.Total) && raw.Total >= 0;
  // 显式出现 ErrorCode:null 也视为结构异常；只有字段缺省才按 0 处理。
  const codeProvided = Object.prototype.hasOwnProperty.call(raw, 'ErrorCode');
  const codeValid =
    !codeProvided || (typeof raw.ErrorCode === 'number' && Number.isSafeInteger(raw.ErrorCode) && raw.ErrorCode >= 0);
  // 保留原始 Data/Total/ErrorCode，避免把非法值改写成 0/[] 后被误判为“干净报告”。
  const report = {
    ErrorCode: codeProvided ? raw.ErrorCode : 0,
    ErrMsg: asText(raw.ErrMsg),
    Data: raw.Data,
    Total: raw.Total,
  };
  const inconsistent =
    totalValid && dataIsArray && ((raw.Total === 0 && raw.Data.length > 0) || raw.Data.length > raw.Total);
  if (dataInvalid || !totalValid || !codeValid || inconsistent) {
    return {
      report,
      error: {
        code: 'SCAN_REPORT_INVALID',
        message: '安全扫描报告结构异常（Data、Total 或 ErrorCode 类型/数量不一致）',
      },
    };
  }
  if (codeProvided && raw.ErrorCode !== 0) {
    return {
      report,
      error: {
        code: 'SCAN_REPORT_ERROR',
        message: report.ErrMsg || `安全扫描引擎返回错误码 ${raw.ErrorCode}`,
      },
    };
  }
  return { report, error: null };
}
