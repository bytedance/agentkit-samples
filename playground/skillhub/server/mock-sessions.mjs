/*
 * Copyright (c) 2026 ByteDance Ltd. and/or its affiliates
 * SPDX-License-Identifier: MIT
 */
import { randomUUID } from 'node:crypto';
import { createMockStore } from './mock.mjs';

const MOCK_STORE_NAME = 'skillhub_mock';
const IDLE_MS = 30 * 60 * 1000;
const MAX_SESSIONS = 128;

// 会话只在当前进程有效。仅接受服务端已签发且仍在使用的随机标识。
export function createMockSessions({ idleMs = IDLE_MS, capacity = MAX_SESSIONS } = {}) {
  const sessions = new Map();
  return function getSession(req, res) {
    const now = Date.now();
    const cookie = req.headers.cookie
      ?.split(';')
      .map((part) => part.trim())
      .find((part) => part.startsWith(MOCK_STORE_NAME + '='));
    let id = cookie?.slice(MOCK_STORE_NAME.length + 1);
    // Map 按最近访问时间排序，清除过期会话并在达到上限时淘汰最久未使用的一项。
    for (const [key, session] of sessions) {
      if (now - session.lastUsed < idleMs) break;
      sessions.delete(key);
    }
    let session = sessions.get(id);
    if (session) {
      sessions.delete(id);
    } else {
      id = randomUUID();
      const secure = req.socket.encrypted || req.headers['x-forwarded-proto'] === 'https';
      res.setHeader(
        'Set-Cookie',
        MOCK_STORE_NAME + '=' + id + '; Path=/api; HttpOnly; SameSite=Lax' + (secure ? '; Secure' : ''),
      );
      session = { store: createMockStore(), scope: randomUUID() };
      if (sessions.size >= capacity) sessions.delete(sessions.keys().next().value);
    }
    session.lastUsed = now;
    sessions.set(id, session);
    return session;
  };
}
