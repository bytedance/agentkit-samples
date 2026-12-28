/*
 * Copyright (c) 2026 ByteDance Ltd. and/or its affiliates
 * SPDX-License-Identifier: MIT
 */
import { normalizeVersion } from '../lib/version.mjs';

export { normalizeVersion };

function invalidVersionError(message) {
  return Object.assign(new Error(message), { status: 502, code: 'UPDATE_VERSION_INVALID' });
}

// GetSkill 的 Versions 必须是字符串数组；结构异常时不能拿来做历史版本判断。
export function parseSkillHistory(skill) {
  if (!skill || typeof skill !== 'object' || Array.isArray(skill)) {
    return { ok: false, error: 'GetSkill 响应不是对象' };
  }
  const versions = [];
  if (skill.Versions !== undefined && skill.Versions !== null) {
    if (!Array.isArray(skill.Versions)) {
      return { ok: false, error: 'Versions 不是字符串数组' };
    }
    for (const item of skill.Versions) {
      const version = normalizeVersion(item);
      if (!version) return { ok: false, error: 'Versions 包含非法版本项' };
      versions.push(version);
    }
  }
  if (
    skill.LatestVersionStatus !== undefined &&
    skill.LatestVersionStatus !== null &&
    (typeof skill.LatestVersionStatus !== 'object' || Array.isArray(skill.LatestVersionStatus))
  ) {
    return { ok: false, error: 'LatestVersionStatus 结构异常' };
  }
  let latest = '';
  const latestStatus = skill.LatestVersionStatus;
  if (
    latestStatus &&
    typeof latestStatus === 'object' &&
    !Array.isArray(latestStatus) &&
    Object.prototype.hasOwnProperty.call(latestStatus, 'Version')
  ) {
    const latestRaw = latestStatus.Version;
    if (latestRaw === undefined || latestRaw === null || latestRaw === '') {
      return { ok: false, error: 'LatestVersionStatus.Version 为空或结构异常' };
    }
    latest = normalizeVersion(latestRaw);
    if (!latest) return { ok: false, error: 'LatestVersionStatus.Version 结构异常' };
  }
  return { ok: true, versions, latest, currentVersion: latest || versions[0] || '' };
}

// 只读详情用的宽松历史解析：历史列表里的坏项隔离掉，但显式 latest 非法时不能退回旧历史。
export function parseReadableSkillHistory(skill) {
  if (!skill || typeof skill !== 'object' || Array.isArray(skill)) {
    return { ok: false, error: 'GetSkill 响应不是对象' };
  }
  const rawVersions = Array.isArray(skill.Versions) ? skill.Versions : [];
  const versions = [];
  const seen = new Set();
  let firstRawVersion = '';
  for (let i = 0; i < rawVersions.length; i += 1) {
    const version = normalizeVersion(rawVersions[i]);
    if (i === 0) firstRawVersion = version;
    if (version && !seen.has(version)) {
      seen.add(version);
      versions.push(version);
    }
  }
  let latest = '';
  let latestInvalid = false;
  const latestStatus = skill.LatestVersionStatus;
  if (latestStatus !== undefined && latestStatus !== null) {
    if (typeof latestStatus !== 'object' || Array.isArray(latestStatus)) {
      latestInvalid = true;
    } else if (Object.prototype.hasOwnProperty.call(latestStatus, 'Version')) {
      const rawLatest = latestStatus.Version;
      if (rawLatest === undefined || rawLatest === null || rawLatest === '') {
        latestInvalid = true;
      } else {
        latest = normalizeVersion(rawLatest);
        if (!latest) latestInvalid = true;
      }
    }
  }
  // 省略 LatestVersionStatus 时依赖 Versions 首项；首项本身损坏时不能跳过它去用后面的旧版本。
  // 如果上游已明确给出合法的 LatestVersionStatus.Version，则它优先于坏掉的历史首项。
  const firstRawInvalid = rawVersions.length > 0 && !firstRawVersion;
  const latestUnknown = latestInvalid || (!latest && firstRawInvalid);
  return {
    ok: true,
    versions,
    latest,
    latestInvalid: latestUnknown,
    // 显式 latest 非法或历史首项损坏时无法确定最新版本，不能退回后续历史，否则默认详情/安装会误取旧版。
    currentVersion: latest || (latestUnknown ? '' : firstRawVersion || versions[0] || ''),
  };
}

function compareDigitStrings(a, b) {
  const left = a.replace(/^0+(?=\d)/, '');
  const right = b.replace(/^0+(?=\d)/, '');
  if (left.length !== right.length) return left.length > right.length ? 1 : -1;
  if (left === right) return 0;
  return left > right ? 1 : -1;
}

// 非标准标签（如 release-2 / release-1 / release-2.1）按数字段做自然比较；
// 只有前缀段一致、数字段可比时才返回结果，无法比较时返回 null，不能仅凭字符串不相等就当成升级。
function compareNatural(candidate, base) {
  const left = candidate.match(/\d+|\D+/g) || [];
  const right = base.match(/\d+|\D+/g) || [];
  const length = Math.min(left.length, right.length);
  for (let i = 0; i < length; i += 1) {
    const lNum = /^\d+$/.test(left[i]);
    const rNum = /^\d+$/.test(right[i]);
    if (lNum !== rNum) return null;
    if (lNum) {
      const relation = compareDigitStrings(left[i], right[i]);
      if (relation !== 0) return relation;
    } else if (left[i].toLowerCase() !== right[i].toLowerCase()) {
      return null;
    }
  }
  if (left.length === right.length) return 0;
  const longer = left.length > right.length ? left : right;
  // 1.2.0-rc1 这类带连字符后缀的版本低于 1.2.0。
  if (longer[length].startsWith('-')) return left.length > right.length ? -1 : 1;
  return left.length < right.length ? -1 : 1;
}

// 更新技能后确认新版本号：UpdateSkill 可能不直接返回 Version，读回也可能仍是旧版本。
// 只有确认到「不属于更新前已知版本历史、且读回没有多个新版本歧义」的版本号后才允许继续发布到空间，
// 避免上游返回历史版本或并发更新时把另一位作者的版本发到空间。
function resolveCall(callOrClient) {
  if (typeof callOrClient === 'function') return callOrClient;
  if (callOrClient && typeof callOrClient.call === 'function') {
    return (action, params) => callOrClient.call(action, params);
  }
  throw new TypeError('confirmUpdatedVersion 需要可调用函数或带 call 方法的客户端');
}

export async function confirmUpdatedVersion(
  callOrClient,
  { id, result, currentVersion, knownVersions = [], retries = 4, delayMs = 150 },
) {
  const call = resolveCall(callOrClient);
  if (!result || typeof result !== 'object' || Array.isArray(result)) {
    throw invalidVersionError('UpdateSkill 响应结构异常，未执行空间发布');
  }
  if (result.Unchanged !== undefined && typeof result.Unchanged !== 'boolean') {
    throw invalidVersionError('UpdateSkill 的 Unchanged 字段结构异常，未执行空间发布');
  }
  const unchanged = Boolean(result.Unchanged);

  let base = '';
  if (currentVersion !== undefined && currentVersion !== null && currentVersion !== '') {
    base = normalizeVersion(currentVersion);
    if (!base) throw invalidVersionError('更新前版本号结构异常，未执行空间发布');
  }
  const known = new Set();
  if (knownVersions !== undefined && knownVersions !== null) {
    if (!Array.isArray(knownVersions)) {
      throw invalidVersionError('历史版本列表结构异常，未执行空间发布');
    }
    for (const item of knownVersions) {
      const version = normalizeVersion(item);
      if (!version) throw invalidVersionError('历史版本列表包含非法版本项，未执行空间发布');
      known.add(version);
    }
  }
  if (base) known.add(base);

  let reported = '';
  if (result.Version !== undefined && result.Version !== null && result.Version !== '') {
    reported = normalizeVersion(result.Version);
    if (!reported) throw invalidVersionError('UpdateSkill 返回的版本号结构异常，未执行空间发布');
  }
  if (unchanged) {
    return { version: reported || base, unchanged: true };
  }

  const baseMatch = base ? /^v(\d+)$/i.exec(base) : null;
  const standardBase = !base || Boolean(baseMatch);
  // 标准版本号的下一个版本是确定的；非标准版本号无法仅凭读回推断归属，必须有 UpdateSkill 返回的凭据。
  const isNew = (candidate) => {
    if (!candidate || known.has(candidate)) return false;
    if (baseMatch) {
      const candidateMatch = /^v(\d+)$/i.exec(candidate);
      // 标准版本号只接受严格大于更新前版本的 vN；非 vN 标签不可能是标准链上的新版本。
      // 用任意长度数字串比较，避免超出 Number.MAX_SAFE_INTEGER 的 vN 精度丢失。
      if (!candidateMatch || compareDigitStrings(candidateMatch[1], baseMatch[1]) <= 0) return false;
    }
    return true;
  };
  let credential = '';
  if (isNew(reported)) {
    if (standardBase) return { version: reported, unchanged: false };
    const relation = compareNatural(reported, base);
    if (relation === null) {
      throw Object.assign(
        new Error(`UpdateSkill 返回的版本 ${reported} 无法确认高于当前版本 ${base}，疑似不可比或降级，未执行空间发布`),
        { status: 502, code: 'UPDATE_VERSION_UNCONFIRMED' },
      );
    }
    if (relation <= 0) {
      throw Object.assign(
        new Error(`UpdateSkill 返回的版本 ${reported} 低于当前版本 ${base}，疑似历史版本降级，未执行空间发布`),
        { status: 502, code: 'UPDATE_VERSION_UNCONFIRMED' },
      );
    }
    // 非标准标签的 UpdateSkill 直接回包也需要读回 latest 一致性确认。
    credential = reported;
  }
  if (!credential) {
    const reason = !standardBase
      ? `非标准版本号 ${base} 需要 UpdateSkill 返回本次版本号确认`
      : `UpdateSkill 未返回高于当前版本 ${base || '无'} 的新版本号${reported ? `（返回 ${reported}）` : ''}，无法确认本次更新归属`;
    throw Object.assign(new Error(`更新已提交，但未能确认新版本号（${reason}，未执行空间发布；请稍后刷新确认）`), {
      status: 502,
      code: 'UPDATE_VERSION_UNCONFIRMED',
    });
  }

  let lastSeen = '';
  let lastReadError = '';
  let confirmations = 0;
  const requiredConfirmations = retries >= 4 ? 3 : retries >= 1 ? 2 : 1;
  for (let attempt = 0; attempt <= retries; attempt += 1) {
    if (attempt > 0 && delayMs > 0) {
      await new Promise((resolve) => setTimeout(resolve, delayMs));
    }
    let refreshed;
    try {
      refreshed = await call('GetSkill', { Id: id });
    } catch (error) {
      // UpdateSkill 已受理但读回暂时失败时继续重试，最终也要返回「已提交但未确认」的提交状态。
      // 读回失败必须打断连续确认计数，不能把错误两侧各一次命中拼成「稳定」。
      lastReadError = error?.message || String(error);
      confirmations = 0;
      continue;
    }
    const history = parseSkillHistory(refreshed);
    if (!history.ok) {
      throw invalidVersionError(`读回版本信息结构异常（${history.error}），未执行空间发布`);
    }
    const top = history.latest || history.versions[0] || '';
    // 记录最近一次成功读回的版本，即使它已经等于本次凭据但尚未达到连续确认次数。
    if (top) lastSeen = top;
    if (top === credential) {
      confirmations += 1;
      if (confirmations >= requiredConfirmations) {
        return { version: credential, unchanged: false };
      }
      continue;
    }
    if (top && isNew(top) && top !== credential) {
      throw Object.assign(
        new Error(`更新后读回版本 ${top} 与本次更新版本 ${credential} 不一致，无法确认归属，未执行空间发布`),
        { status: 502, code: 'UPDATE_VERSION_AMBIGUOUS' },
      );
    }
    confirmations = 0;
  }

  const details = [];
  if (!standardBase && credential) details.push(`本次回包为 ${credential}`);
  if (lastSeen) details.push(`最近读回为 ${lastSeen}（未达到连续确认次数，不能据此认定已生效）`);
  if (!standardBase && base) details.push(`非标准版本号 ${base} 需要 UpdateSkill 返回本次版本号确认`);
  if (lastReadError) details.push(`读回失败：${lastReadError}`);
  throw Object.assign(
    new Error(
      `更新已提交，但未能确认新版本号（本次更新未确认到新的版本标识${details.length ? `，${details.join('；')}` : ''}），未执行空间发布；请稍后刷新确认`,
    ),
    { status: 502, code: 'UPDATE_VERSION_UNCONFIRMED' },
  );
}
