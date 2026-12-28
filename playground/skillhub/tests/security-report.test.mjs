/*
 * Copyright (c) 2026 ByteDance Ltd. and/or its affiliates
 * SPDX-License-Identifier: MIT
 */
import test from 'node:test';
import assert from 'node:assert/strict';
import { sanitizeSecurityReport } from '../server/security-report.mjs';

test('sanitizeSecurityReport accepts a valid clean report', () => {
  const out = sanitizeSecurityReport({ Report: { ErrorCode: 0, ErrMsg: '', Data: [], Total: 0 } });
  assert.equal(out.error, null);
  assert.deepEqual(out.report, { ErrorCode: 0, ErrMsg: '', Data: [], Total: 0 });
});

test('sanitizeSecurityReport rejects malformed Total values', () => {
  for (const badTotal of [-1, '', false, [], 0.5, '0', null, undefined]) {
    const out = sanitizeSecurityReport({ Report: { ErrorCode: 0, Data: [], Total: badTotal } });
    assert.equal(out.error?.code, 'SCAN_REPORT_INVALID', `Total=${JSON.stringify(badTotal)} should be invalid`);
  }
});

test('sanitizeSecurityReport rejects malformed Data instead of dropping entries', () => {
  for (const badData of [null, undefined, '[]', [{ risk: true }], [123], ['ok', { risk: true }]]) {
    const out = sanitizeSecurityReport({ Report: { ErrorCode: 0, Data: badData, Total: 0 } });
    assert.equal(out.error?.code, 'SCAN_REPORT_INVALID', `Data=${JSON.stringify(badData)} should be invalid`);
  }
});

test('sanitizeSecurityReport rejects zero Total with non-empty Data and malformed ErrorCode', () => {
  const inconsistent = sanitizeSecurityReport({
    Report: { ErrorCode: 0, Data: ['{"vul_type":"x"}'], Total: 0 },
  });
  assert.equal(inconsistent.error?.code, 'SCAN_REPORT_INVALID');

  for (const badCode of [-1, 0.5, '', false, []]) {
    const out = sanitizeSecurityReport({ Report: { ErrorCode: badCode, Data: [], Total: 0 } });
    assert.equal(out.error?.code, 'SCAN_REPORT_INVALID', `ErrorCode=${JSON.stringify(badCode)} should be invalid`);
  }
});

test('sanitizeSecurityReport keeps non-zero ErrorCode as scan error', () => {
  const out = sanitizeSecurityReport({
    Report: { ErrorCode: 500, ErrMsg: 'engine failed', Data: [], Total: 0 },
  });
  assert.equal(out.error?.code, 'SCAN_REPORT_ERROR');
});

test('sanitizeSecurityReport rejects explicit null ErrorCode and Data longer than Total (P2)', () => {
  const nullCode = sanitizeSecurityReport({ Report: { ErrorCode: null, Data: [], Total: 0 } });
  assert.equal(nullCode.error?.code, 'SCAN_REPORT_INVALID');

  const tooMany = sanitizeSecurityReport({
    Report: { ErrorCode: 0, Data: ['{"a":1}', '{"b":2}'], Total: 1 },
  });
  assert.equal(tooMany.error?.code, 'SCAN_REPORT_INVALID');
});

test('sanitizeSecurityReport preserves raw invalid values instead of rewriting them as clean zeros (P1)', () => {
  const nullCode = sanitizeSecurityReport({ Report: { Data: [], Total: 0, ErrorCode: null } });
  assert.equal(nullCode.error?.code, 'SCAN_REPORT_INVALID');
  assert.equal(nullCode.report.ErrorCode, null);
  assert.deepEqual(nullCode.report.Data, []);
  assert.equal(nullCode.report.Total, 0);

  const badData = sanitizeSecurityReport({ Report: { ErrorCode: 0, Data: [{ risk: true }, 'ok'], Total: 2 } });
  assert.equal(badData.error?.code, 'SCAN_REPORT_INVALID');
  assert.equal(badData.report.Data.length, 2);
  assert.deepEqual(badData.report.Data[0], { risk: true });

  const missingTotal = sanitizeSecurityReport({ Report: { ErrorCode: 0, Data: [] } });
  assert.equal(missingTotal.error?.code, 'SCAN_REPORT_INVALID');
  assert.equal(missingTotal.report.Total, undefined);
});

test('sanitizeSecurityReport rejects null report, unsafe integers and invalid JSON details (P3)', () => {
  const nullReport = sanitizeSecurityReport({ Report: null });
  assert.equal(nullReport.error?.code, 'SCAN_REPORT_INVALID');
  assert.equal(nullReport.report, null);

  const hugeTotal = sanitizeSecurityReport({ Report: { ErrorCode: 0, Data: [], Total: 1e20 } });
  assert.equal(hugeTotal.error?.code, 'SCAN_REPORT_INVALID');
  assert.equal(hugeTotal.report.Total, 1e20);

  const stringCode = sanitizeSecurityReport({ Report: { ErrorCode: '0', Data: [], Total: 0 } });
  assert.equal(stringCode.error?.code, 'SCAN_REPORT_INVALID');
  assert.equal(stringCode.report.ErrorCode, '0');

  const badJson = sanitizeSecurityReport({ Report: { ErrorCode: 0, Data: ['not-json'], Total: 1 } });
  assert.equal(badJson.error?.code, 'SCAN_REPORT_INVALID');
  assert.deepEqual(badJson.report.Data, ['not-json']);
});

test('sanitizeSecurityReport rejects a succeeded task without Report (P3)', () => {
  const missing = sanitizeSecurityReport({ Status: 'succeeded' });
  assert.equal(missing.report, null);
  assert.equal(missing.error?.code, 'SCAN_REPORT_INVALID');
  const running = sanitizeSecurityReport({ Status: 'running' });
  assert.equal(running.error, null);
});

test('sanitizeSecurityReport distinguishes explicit null report by task status (P3)', () => {
  for (const status of ['running', 'queued', 'failed']) {
    const out = sanitizeSecurityReport({ Status: status, Report: null });
    assert.equal(out.report, null);
    assert.equal(out.error, null, `${status} null report should not be a read error`);
  }
  const succeeded = sanitizeSecurityReport({ Status: 'succeeded', Report: null });
  assert.equal(succeeded.error?.code, 'SCAN_REPORT_INVALID');
});

test('sanitizeSecurityReport treats never_scanned null report as no report and rejects empty responses (P1)', () => {
  const never = sanitizeSecurityReport({ Status: 'never_scanned', Report: null });
  assert.equal(never.report, null);
  assert.equal(never.error, null);
  const neverNoProp = sanitizeSecurityReport({ Status: 'never_scanned' });
  assert.equal(neverNoProp.error, null);
  for (const malformed of [null, undefined, {}]) {
    const out = sanitizeSecurityReport(malformed);
    assert.equal(out.error?.code, 'SCAN_REPORT_INVALID', `${JSON.stringify(malformed)} should be invalid`);
  }
});
