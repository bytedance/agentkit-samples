/* global React, ReactDOM, arco */
// 使用 esbuild --bundle --loader:.jsx=jsx --target=es2019 --format=iife --minify 构建分发 JS。
const { Alert, Button, Checkbox, Input, Select, Spin, Result } = arco;
const { useEffect, useRef, useState } = React;
const token = window.location.hash.slice(1);
if (token) {
  try { window.history.replaceState(null, '', window.location.pathname + window.location.search); }
  catch (_) { /* 嵌入式宿主可能限制改写历史。 */ }
}

async function api(path, body, { keepalive = false } = {}) {
  if (!token) throw new Error('请从对话中的模板申请入口重新打开页面。');
  const headers = { 'X-Template-Context': token };
  const options = { headers, keepalive };
  if (body !== undefined) {
    options.method = 'POST';
    options.body = JSON.stringify(body);
    headers['Content-Type'] = 'application/json';
  }
  const response = await fetch(path, options);
  let payload;
  try { payload = await response.json(); }
  catch (_) { throw new Error('页面响应不完整，请核对原请求，不要重复提交。'); }
  if (!response.ok || payload.success === false) {
    const error = new Error(payload.message || '当前操作未完成。');
    error.submitted = payload.submitted;
    throw error;
  }
  return payload;
}

function notifyHost(type) {
  if (window.parent !== window) window.parent.postMessage({ type }, '*');
}
const reviewLabels = { 1: '审核中', 2: '审核未通过', 3: '审核通过', 4: '已取消', 5: '免审' };

function App() {
  const [state, setState] = useState(null);
  const [fields, setFields] = useState({ name: '', channelType: '', desc: '', content: '' });
  const [preview, setPreview] = useState(null);
  const [agreed, setAgreed] = useState(false);
  const [busy, setBusy] = useState(false);
  const [error, setError] = useState('');
  const [result, setResult] = useState(null);
  const [review, setReview] = useState(null);
  const [ended, setEnded] = useState(false);
  const working = useRef(false);
  const finished = useRef(false);
  const writeAttempted = useRef(false);

  useEffect(() => {
    let disposed = false;
    api('/api/state').then(payload => {
      if (disposed) return;
      setState(payload.state);
      setFields(current => ({ ...current, ...payload.state.prefill }));
      return api('/api/heartbeat', { active: true });
    }).then(payload => {
      if (!disposed && payload) notifyHost('template:wizard-ready');
    }).catch(cause => { if (!disposed) setError(cause.message); });
    const timer = window.setInterval(() => {
      if (!finished.current) api('/api/heartbeat', { active: document.visibilityState === 'visible' }).catch(() => {});
    }, 15000);
    const detach = () => {
      if (!finished.current) api('/api/detach', {}, { keepalive: true }).catch(() => {});
    };
    window.addEventListener('pagehide', detach);
    return () => {
      disposed = true;
      window.clearInterval(timer);
      window.removeEventListener('pagehide', detach);
    };
  }, []);

  function change(key, value) {
    if (working.current || writeAttempted.current) return;
    setFields(current => ({ ...current, [key]: value }));
    setPreview(null);
    setAgreed(false);
    setError('');
  }
  function validate() {
    if (!fields.name.trim() || !fields.content.trim() || !fields.channelType) return '请填写模板名称、类型和正文。';
    if (Array.from(fields.name).length > 50 || new TextEncoder().encode(fields.name).length > 100) return '模板名称最多50个字符，UTF-8编码不超过100字节。';
    if (Array.from(fields.desc).length > 300) return '模板用途最多300个字符。';
    for (const match of fields.content.matchAll(/\$\{([^}]*)\}/g)) {
      if (!/^[A-Za-z0-9_]+$/.test(match[1])) return '变量名称只支持英文、数字和下划线。';
      if (match[1] === 'volc_sms_url_token') return '不能使用保留变量 volc_sms_url_token。';
    }
    return '';
  }
  async function check() {
    if (working.current || writeAttempted.current) return;
    setPreview(null);
    setAgreed(false);
    const invalid = validate();
    if (invalid) { setError(invalid); return; }
    working.current = true;
    setBusy(true);
    setError('');
    try { setPreview((await api('/api/preview', fields)).preview); }
    catch (cause) { setError(cause.message); }
    finally { working.current = false; setBusy(false); }
  }
  async function queryReview() {
    setError('');
    try { setReview((await api('/api/review', {})).review); }
    catch (cause) { setError(cause.message); }
  }
  async function refreshReview() {
    if (working.current || finished.current) return;
    working.current = true;
    setBusy(true);
    try { await queryReview(); }
    finally { working.current = false; setBusy(false); }
  }
  async function submit() {
    if (!preview || !agreed || working.current || writeAttempted.current) return;
    working.current = true;
    writeAttempted.current = true;
    setBusy(true);
    setError('');
    try {
      const payload = await api('/api/submit', { params: fields, revision: preview.revision, confirmed: true });
      setResult(payload.result);
      if (payload.result.templateId) await queryReview();
    } catch (cause) {
      if (cause.submitted === false) {
        // 本机明确校验失败且未写入时，废弃旧确认，允许重新核对。
        writeAttempted.current = false;
        setPreview(null);
        setAgreed(false);
      } else {
        // 响应丢失不能判定未提交，锁住写入并只允许查询原申请。
        setResult({ outcomeUnknown: true, display: { status: 'warning', title: '申请结果待核实', description: cause.message } });
      }
      setError(cause.message);
    } finally { working.current = false; setBusy(false); }
  }
  async function close() {
    if (working.current || finished.current) return;
    working.current = true;
    setBusy(true);
    try {
      await api('/api/close', {});
      finished.current = true;
      setEnded(true);
      notifyHost('template:wizard-finished');
    } catch (cause) { setError(cause.message); }
    finally { working.current = false; setBusy(false); }
  }

  if (ended) return <main className="template-page"><Result status="info" title="模板申请页面已结束" /></main>;
  if (!state) return <main className="template-page"><div className="template-loading">
    {error ? <Alert type="error" content={error} /> : <Spin dot />}
  </div></main>;
  const disabled = busy || writeAttempted.current;
  const whitespace = /^\s|\s$/.test(fields.content);
  return <main className="template-page">
    <header className="template-header">
      <span className="template-brand">火山引擎短信</span>
      <h1>创建国际及港澳台短信模板</h1>
      <p>填写模板信息并核对原文，确认后提交审核。</p>
    </header>
    <div className="template-group">当前消息组：<strong>{state.group.subAccountName}</strong>（{state.group.subAccountId}）</div>
    <div className="template-grid">
      <section className="template-form" aria-label="模板信息">
        <label htmlFor="template-name">模板名称 <span className="template-required">*</span></label>
        <Input id="template-name" value={fields.name} disabled={disabled} placeholder="例如：登录验证码"
          onChange={value => change('name', value)} />
        <p className="template-hint">最多50个字符，UTF-8编码不超过100字节。</p>
        <label htmlFor="template-type">模板类型 <span className="template-required">*</span></label>
        <Select id="template-type" value={fields.channelType || undefined} disabled={disabled} placeholder="请选择模板类型"
          options={state.channels} onChange={value => change('channelType', value)} />
        <label htmlFor="template-description">模板用途</label>
        <Input.TextArea id="template-description" value={fields.desc} disabled={disabled} placeholder="例如：用于用户登录验证"
          autoSize={{ minRows: 2, maxRows: 4 }} onChange={value => change('desc', value)} />
        <p className="template-hint">选填，最多300个字符。</p>
        <label htmlFor="template-content">模板正文 <span className="template-required">*</span></label>
        <Input.TextArea id="template-content" value={fields.content} disabled={disabled} placeholder="例如：Your verification code is ${code}."
          autoSize={{ minRows: 5, maxRows: 12 }} onChange={value => change('content', value)} />
        <p className="template-hint">变量格式：{'${name}'}，名称只支持英文、数字和下划线。</p>
        {whitespace && <Alert type="warning" content="检测到正文开头或结尾有空白，请核对后再提交；页面不会自动删除。" />}
      </section>
      <aside className="template-preview" aria-label="短信实时预览">
        <h2>短信预览</h2>
        <p className="template-hint">仅预览模板原文，具体以实际发送内容为准。</p>
        <div className="template-phone"><div className="template-phone-header">短信</div>
          <div className="template-bubble">{fields.content || '填写模板正文后将在此展示。'}</div>
        </div>
        <p className="template-hint">无需申请国内签名或资质。变量保留占位符，实际值由业务发送时提供。</p>
        <p className="template-hint">国际验证码/通知类与营销类使用不同通道，请按用途选择。</p>
      </aside>
    </div>
    {preview && !result && <section className="template-confirmation">
      <h2>核对国际模板申请</h2>
      <dl><dt>模板名称</dt><dd>{preview.request.name}</dd><dt>模板类型</dt><dd>{preview.channelTypeName}</dd>
        <dt>模板用途</dt><dd>{preview.request.desc || '未填写'}</dd><dt>变量</dt><dd>{preview.variables.join('、') || '无变量'}</dd></dl>
      <div className="template-original">{preview.request.content}</div>
      <Checkbox checked={agreed} disabled={busy} onChange={setAgreed}>我已核对上述原文和消息组，确认提交模板申请。</Checkbox>
      <p className="template-hint">修改任一字段后需重新核对；提交受理不代表审核通过。</p>
    </section>}
    {result && <section className="template-result">
      <Alert type={result.display.status} title={result.display.title} content={result.display.description || result.message} />
      <dl><dt>模板编号</dt><dd>{result.templateId || '尚未取得'}</dd>
        <dt>请求编号</dt><dd>{result.requestId || '尚未取得'}</dd></dl>
      {result.outcomeUnknown && <p>申请结果未知，提交已锁定。请查询原请求，不要重新申请。</p>}
      {review && <div className="template-review">
        <h2>{review.exact ? '原模板审核状态' : '同名记录核对'}</h2>
        {!review.exact && <p className="template-hint">同名记录不一定属于本次申请，不据此确认本次申请成功。</p>}
        {!review.records.length && <p>暂未查到对应记录，请稍后查询。</p>}
        {review.records.map((row, index) => <div className="template-review-row" key={index}>
          <strong>{row.templateId || row.name || '模板记录'}</strong>
          <span>{reviewLabels[row.status] || '状态待核实'}</span>
          <span>{row.isOrder === true ? '申请记录' : row.isOrder === false ? '正式模板' : '记录类型待核实'}</span>
          {row.reason && <p>{row.reason}</p>}
        </div>)}
      </div>}
    </section>}
    {error && <div className="template-error" role="alert">{error}</div>}
    <footer className="template-actions">
      <Button disabled={busy} onClick={close}>{result ? '完成并关闭' : '取消'}</Button>
      {result ? <Button disabled={busy} onClick={refreshReview}>{result.templateId ? '查询审核状态' : '查询同名记录'}</Button>
        : preview ? <Button type="primary" loading={busy} disabled={!agreed || busy} onClick={submit}>确认提交模板</Button>
        : <Button type="primary" loading={busy} disabled={busy} onClick={check}>核对模板申请</Button>}
    </footer>
  </main>;
}
ReactDOM.render(<App />, document.getElementById('template-root'));
