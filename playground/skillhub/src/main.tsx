/*
 * Copyright (c) 2026 ByteDance Ltd. and/or its affiliates
 * SPDX-License-Identifier: MIT
 */
import React from 'react';
import ReactDOM from 'react-dom/client';
import './styles.css';
import App from './App';
import { initializeSession } from './api';

// 首屏并发请求前，先让浏览器接收同一枚 Mock 会话 Cookie。
async function start() {
  const root = ReactDOM.createRoot(document.getElementById('root')!);
  try {
    const mockScope = await initializeSession();
    root.render(
      <React.StrictMode>
        <App mockScope={mockScope} />
      </React.StrictMode>,
    );
  } catch {
    root.render(
      <div className="state-block error-block" role="alert">
        <h4>连接 SkillHub 失败</h4>
        <button type="button" className="btn outline" onClick={() => window.location.reload()}>
          重试
        </button>
      </div>,
    );
  }
}

void start();
