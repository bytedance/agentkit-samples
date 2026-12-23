/* global React, ReactDOM, arco */
import {arcoLocale} from "./arco_locale.js";
// 群发与测试发送使用独立确认凭据；页面输入不携带认证配置。
"use strict";
(() => {
  const {useEffect, useMemo, useRef, useState} = React;
  const {Alert, Button, ConfigProvider, DatePicker, Divider, Form, Input, Modal, Radio, Select, Table, Upload} = arco;
  const i18n = window.messagingI18n, t = i18n.translate, token = location.hash.slice(1);
  const initialValues = {subAccount: "", name: "", sid: "", templateId: "", scheduled: false,
    sendTime: 0};
  const parameterNames = content => [...new Set([...content.matchAll(/\$\{([a-zA-Z0-9_]+?)\}/g)].map(m => m[1]))];
  const utcOptions = Array.from({length: 25}, (_, i) => ({value: i - 12,
    label: "UTC" + (i === 12 ? "" : (i > 12 ? "+" : "") + (i - 12))}));
  const timeOptions = {format: "HH:mm:ss"};
  // 将控件显示的墙钟时间按显式 UTC 偏移转换，不依赖浏览器时区或夏令时。
  function unixTime(text, offset) {
    if (!text) return 0;
    const match = /^(\d{4})-(\d{2})-(\d{2})[ T](\d{2}):(\d{2}):(\d{2})$/.exec(text);
    if (!match) return NaN;
    const parts = match.slice(1).map(Number);
    const date = new Date(Date.UTC(parts[0], parts[1] - 1, parts[2], parts[3], parts[4], parts[5]));
    if (date.toISOString().slice(0, 19).replace("T", " ") !== text.replace("T", " ")) return NaN;
    return date.getTime() / 1000 - offset * 3600;
  }
  // Form 只绑定 Unix 秒；时区仅控制墙钟显示，保持发送时刻不变。
  function SchedulePicker({value, onChange, offset, onOffsetChange, disabled}) {
    // 按所选时区的墙钟日期计算可选区间，精确限制到秒；提交边界仍再次校验。
    const unavailable = (start, duration) => {
      const now = Date.now() / 1000;
      return start + duration - 1 <= now || start > now + 30 * 86400;
    };
    const range = (length, blocked) => Array.from({length}, (_, index) => index).filter(blocked);
    const disabledTime = current => {
      const fallback = new Date(((value || Date.now() / 1000) + offset * 3600) * 1000);
      const date = current?.format("YYYY-MM-DD") || fallback.toISOString().slice(0, 10);
      const start = unixTime(date + " 00:00:00", offset);
      const hour = current?.hour() ?? fallback.getUTCHours();
      const minute = current?.minute() ?? fallback.getUTCMinutes();
      return {
        disabledHours: () => range(24, candidate => unavailable(start + candidate * 3600, 3600)),
        disabledMinutes: () => range(60, candidate => unavailable(start + hour * 3600 + candidate * 60, 60)),
        disabledSeconds: () => range(60, candidate => unavailable(start + hour * 3600 + minute * 60 + candidate, 1)),
      };
    };
    return <div className="batch-schedule">
      <Select id="utc-offset" value={offset} options={utcOptions} disabled={disabled}
        onChange={onOffsetChange} />
      <div id="field-sendTime"><DatePicker showTime={timeOptions}
        format="YYYY-MM-DD HH:mm:ss" utcOffset={offset * 60}
        value={Number.isSafeInteger(value) && value > 0 ? value * 1000 : ""} disabled={disabled}
        showNowBtn={false} disabledTime={disabledTime}
        disabledDate={current => unavailable(unixTime(current.format("YYYY-MM-DD") + " 00:00:00", offset), 86400)}
        onChange={text => onChange(unixTime(text, offset))} /></div>
    </div>;
  }
  async function request(path, body, signal) {
    const response = await fetch(path, {headers: {"X-Messaging-Context": token,
      ...(body === undefined ? {} : {"Content-Type": "application/json"})},
      ...(body === undefined ? {} : {method: "POST", body: JSON.stringify(body)}), signal});
    const value = await response.json();
    if (!response.ok || !value.success) {
      const error = value.error || {};
      throw new Error((error.message || t("操作失败，请检查后重试。")) +
        (error.request_id ? t(" 请求 ID：") + error.request_id : ""));
    }
    return value.result ?? value.state;
  }
  function App() {
    const [form] = Form.useForm();
    const [values, setValues] = useState(initialValues), [metadata, setMetadata] = useState(null);
    const standalone = metadata?.kind === "sms-send";
    const [locale, setLocale] = useState("en"), [account, setAccount] = useState("");
    const componentLocale = useMemo(() => arcoLocale(locale), [locale]);
    const [groups, setGroups] = useState([]), [templates, setTemplates] = useState([]);
    const [loading, setLoading] = useState({groups: true, templates: false});
    const [resourceErrors, setResourceErrors] = useState({});
    const [busy, setBusy] = useState(false), [confirming, setConfirming] = useState(false);
    const [notice, setNotice] = useState(""), [result, setResult] = useState(null);
    const [files, setFiles] = useState([]), [offset, setOffset] = useState(0);
    const [testPhone, setTestPhone] = useState(""), [variables, setVariables] = useState({});
    const [testError, setTestError] = useState(""), [testResult, setTestResult] = useState(null);
    const [log, setLog] = useState(null), [logError, setLogError] = useState(""), [logLoading, setLogLoading] = useState(false);
    const [count, setCount] = useState({status: "ready", length: 0, msg_count: 0, content: ""});
    const revisions = useRef({groups: 0, templates: 0}), timers = useRef({});
    const assigning = useRef(false);
    const modal = useRef(null), running = useRef(false), finished = useRef(false), active = useRef(true);
    const locked = busy || confirming || Boolean(result);
    const chosen = templates.find(option => option.value === values.templateId);
    const content = chosen?.content || "", params = parameterNames(content);
    const previewContent = content.replace(/\$\{([a-zA-Z0-9_]+?)\}/g, (placeholder, name) => variables[name] || placeholder);
    function invalidate() { modal.current?.close(); modal.current = null; setConfirming(false); }
    // Arco 程序化赋值也会触发 onValuesChange，必须隔离依赖字段的重置回调。
    function assign(patch) {
      assigning.current = true;
      try { form.setFieldsValue(patch); }
      finally { assigning.current = false; }
    }
    function update(patch) {
      invalidate();
      assign(patch);
      setValues(previous => ({...previous, ...patch}));
    }
    function changed(_, fields) {
      if (assigning.current) return;
      const next = {...values, ...fields};
      invalidate();
      if (next.subAccount !== values.subAccount) {
        next.templateId = "";
        assign({templateId: ""});
        setTemplates([]);
        setFiles([]);
        setVariables({});
      }
      if (next.templateId !== values.templateId) {
        setVariables({});
        setFiles([]);
      }
      setValues(next);
    }
    async function load(resource, query = "", preferred = "", group = "", initial = false) {
      const current = ++revisions.current[resource];
      setLoading(previous => ({...previous, [resource]: true}));
      setResourceErrors(previous => ({...previous, [resource]: ""}));
      try {
        const response = await request("/api/resources", {resource, search: query,
          ...(resource === "templates" ? {subAccount: group} : {})});
        if (current !== revisions.current[resource]) return;
        setAccount(response.account_id);
        if (resource === "groups") setGroups(response.options); else setTemplates(response.options);
        const selected = response.options.some(option => option.value === preferred) ? preferred :
          initial && !preferred && response.options.length === 1 ? response.options[0].value : "";
        const field = resource === "groups" ? "subAccount" : "templateId";
        if (form.getFieldValue(field) !== selected) {
          update({[field]: selected, ...(resource === "groups" ? {templateId: ""} : {})});
          setFiles([]);
          setVariables({});
        }
        setResourceErrors(previous => ({...previous, [resource]: !response.options.length ?
          (resource === "groups" ? t(response.empty_message || "没有匹配的消息组，请调整搜索条件或前往控制台查看。") :
            t(standalone ? "No approved international SMS templates are available." :
              "暂无已审核通过的国际营销短信模板")) : response.note || ""}));
      } catch (error) {
        if (current !== revisions.current[resource]) return;
        if (resource === "groups") setGroups([]); else setTemplates([]);
        update({[resource === "groups" ? "subAccount" : "templateId"]: "",
          ...(resource === "groups" ? {templateId: ""} : {})});
        setResourceErrors(previous => ({...previous, [resource]: error.message}));
      } finally {
        if (current === revisions.current[resource]) setLoading(previous => ({...previous, [resource]: false}));
      }
    }
    function search(resource, query) {
      revisions.current[resource]++;
      setLoading(previous => ({...previous, [resource]: true}));
      clearTimeout(timers.current[resource]);
      invalidate();
      timers.current[resource] = setTimeout(() => load(resource, query,
        form.getFieldValue(resource === "groups" ? "subAccount" : "templateId"),
        form.getFieldValue("subAccount")), 300);
    }
    useEffect(() => {
      let mounted = true;
      request("/api/state").then(data => {
        if (!mounted) return;
        if (!["batch-send", "sms-send"].includes(data.kind)) throw new Error("Please open the SMS form through the Skill.");
        const prefill = {...initialValues, ...Object.fromEntries(data.fields.map(field => [field.name, field.value]))};
        if (typeof prefill.sendTime === "string") prefill.sendTime = Math.floor(Date.parse(prefill.sendTime) / 1000);
        if (!prefill.scheduled) prefill.sendTime = 0;
        setMetadata(data);
        setLocale(i18n.setLocale(data.language));
        setValues(prefill);
        assign(prefill);
        if (data.kind === "sms-send") {
          setTestPhone(prefill.testPhone || "");
          setVariables(prefill.variables || {});
        }
        return load("groups", "", prefill.subAccount, "", true);
      }).catch(error => { if (mounted) { setNotice(error.message); setLoading({groups: false, templates: false}); } });
      const touch = () => { active.current = true; };
      ["pointerdown", "keydown", "input"].forEach(event => document.addEventListener(event, touch));
      const heartbeat = setInterval(() => {
        if (!finished.current) request("/api/heartbeat", {active: active.current}).catch(() => {});
        active.current = false;
      }, 10000);
      return () => {
        mounted = false;
        revisions.current.groups++; revisions.current.templates++;
        Object.values(timers.current).forEach(clearTimeout);
        clearInterval(heartbeat);
        modal.current?.close();
        ["pointerdown", "keydown", "input"].forEach(event => document.removeEventListener(event, touch));
      };
    }, []);
    useEffect(() => {
      revisions.current.templates++;
      clearTimeout(timers.current.templates);
      if (!metadata || !values.subAccount) { setTemplates([]); return; }
      load("templates", "", values.templateId, values.subAccount);
    }, [values.subAccount, metadata]);
    useEffect(() => {
      document.title = t(standalone ? "Send a test SMS" : "创建群发任务") + " | BytePlus Messaging";
      const errors = form.getFieldsError(), fields = Object.keys(errors).filter(field => errors[field]);
      if (fields.length) form.validate(fields).catch(() => {});
    }, [locale, standalone]);
    useEffect(() => {
      if (!metadata || result) return;
      let current = true, timeout;
      const controller = new AbortController();
      if (!previewContent) { setCount({status: "ready", length: 0, msg_count: 0, content: ""}); return; }
      setCount({status: "loading", content: previewContent});
      const timer = setTimeout(async () => {
        timeout = setTimeout(() => controller.abort(), 10000);
        try {
          const response = await request("/api/sms-count", {content: previewContent}, controller.signal);
          if (!Number.isSafeInteger(response.length) || response.length < 0 ||
            !Number.isSafeInteger(response.msg_count) || response.msg_count < 0) throw new Error("invalid_sms_count");
          if (current) setCount({...response, status: "ready", content: previewContent});
        } catch (_) { if (current) setCount({status: "unavailable", content: previewContent}); }
        finally { clearTimeout(timeout); }
      }, 300);
      return () => { current = false; clearTimeout(timer); clearTimeout(timeout); controller.abort(); };
    }, [previewContent, metadata, result]);
    async function perform(action, test = false) {
      if (running.current || finished.current) return;
      running.current = true; setBusy(true);
      if (test) setTestError(""); else setNotice("");
      try { await action(); }
      catch (error) { invalidate(); if (test) setTestError(error.message); else setNotice(error.message); }
      finally { running.current = false; setBusy(false); }
    }
    function finish(value) { finished.current = true; invalidate(); setResult(value); }
    function taskValues() {
      return Object.fromEntries(Object.keys(initialValues).map(key =>
        [key, key === "sendTime" && !values.scheduled ? 0 : values[key]]));
    }
    async function review() {
      if (!chosen || loading.groups || loading.templates) return;
      const fields = ["subAccount", "name", "sid", "templateId", "scheduled"];
      if (values.scheduled) fields.push("sendTime");
      try { await form.validate(fields); } catch (_) { return; }
      const recipientFile = files.find(file => file.status === "done");
      if (!recipientFile) {
        setNotice(t("请上传收件人 CSV 或 XLSX 文件")); return;
      }
      await perform(async () => {
        const snapshot = taskValues();
        const prepared = await request("/api/preview", {values: snapshot});
        if (prepared.result) { finish(prepared.result); return; }
        setConfirming(true);
        modal.current = Modal.confirm({
          title: t("确认创建群发任务"),
          content: <div><p>{t("创建群发任务，请谨慎操作")}</p>
            <p>{t("任务名称")}：{snapshot.name}</p><p>Sender ID: {snapshot.sid}</p>
            <p>{t("收件人文件")}：{recipientFile.name}</p>
            <p>{t("recipient_summary", {
            count: prepared.summary?.recipient_rows ?? "-", unique: prepared.summary?.unique_recipients ?? "-",
            duplicate: prepared.summary?.duplicate_rows ?? "-"})}</p></div>,
          okText: t("确认并提交"), cancelText: t("取消"), maskClosable: false,
          okButtonProps: {id: "confirm-submit"}, cancelButtonProps: {id: "cancel-submit"},
          onCancel: invalidate,
          onOk: () => perform(async () => finish(await request("/api/submit", {
            values: snapshot, confirmation: prepared.confirmation, confirmed: true,
          }))),
        });
      });
    }
    async function refreshLog(id = testResult?.message_id) {
      if (!id) return;
      setLogLoading(true); setLogError("");
      try { setLog(await request("/api/test-log", {MessageID: id})); }
      catch (error) { setLog(null); setLogError(error.message); }
      finally { setLogLoading(false); }
    }
    async function sent(value) {
      setTestResult(value); setLog(null); setLogError("");
      if (value.message_id) await refreshLog(value.message_id);
    }
    async function testSend() {
      if (!chosen || loading.groups || loading.templates || testResult?.status === "unknown") return;
      try { await form.validate(["subAccount", "sid", "templateId"]); } catch (_) { return; }
      if (!/^\+[1-9][0-9]{6,14}$/.test(testPhone)) { setTestError(t("请输入包含国家码的 E.164 手机号")); return; }
      if (params.some(name => !variables[name])) { setTestError(t("请填写所有测试变量")); return; }
      await perform(async () => {
        const snapshot = {subAccount: values.subAccount, templateId: values.templateId, sid: values.sid,
          testPhone, variables: Object.fromEntries(params.map(name => [name, variables[name]]))};
        const prepared = await request(standalone ? "/api/preview" : "/api/test-preview", {values: snapshot});
        if (prepared.result) {
          if (standalone) finish(prepared.result); else await sent(prepared.result);
          return;
        }
        setConfirming(true);
        modal.current = Modal.confirm({
          title: t("确认发送测试短信"), content: <div>
            <p>{t("test_sms_confirmation", {phone: testPhone, sender: values.sid})}</p>
            <div className="sms-bubble">{previewContent}</div></div>,
          okText: t("发送"), cancelText: t("取消"), maskClosable: false,
          okButtonProps: {id: "confirm-test"}, cancelButtonProps: {id: "cancel-test"},
          onCancel: invalidate,
          onOk: () => perform(async () => {
            const response = await request(standalone ? "/api/submit" : "/api/test-submit", {values: snapshot,
              confirmation: prepared.confirmation, confirmed: true});
            invalidate();
            if (standalone) finish(response); else await sent(response);
          }, true),
        });
      }, true);
    }
    async function download() {
      await perform(async () => {
        const response = await request("/api/batch-template", {subAccount: values.subAccount, templateId: values.templateId});
        const data = Uint8Array.from(atob(response.base64), char => char.charCodeAt(0));
        const url = URL.createObjectURL(new Blob([data], {type: "text/csv;charset=utf-8"}));
        const link = document.createElement("a"); link.href = url; link.download = response.filename;
        link.click(); URL.revokeObjectURL(url);
      });
    }
    async function upload(option) {
      if (running.current || finished.current) return;
      running.current = true; setBusy(true); setNotice(""); invalidate();
      try {
        const response = await fetch("/api/file", {
          method: "POST",
          headers: {
            "X-Messaging-Context": token,
            "Content-Type": option.file.name.toLowerCase().endsWith(".xlsx")
              ? "application/vnd.openxmlformats-officedocument.spreadsheetml.sheet"
              : "text/csv",
          },
          body: option.file,
        });
        const value = await response.json();
        if (!response.ok || !value.success) throw new Error(value.error?.message || t("文件上传失败"));
        option.onSuccess(value.result);
      } catch (error) { setNotice(error.message); option.onError(error); }
      finally { running.current = false; setBusy(false); }
    }
    const select = (resource, field, placeholder) => <Select id={"field-" + field}
      placeholder={t(placeholder)} showSearch filterOption={false}
      loading={loading[resource]} disabled={locked || (resource === "templates" && !values.subAccount)}
      onSearch={query => search(resource, query)} onVisibleChange={visible => {
        if (visible && resourceErrors[resource]) search(resource, "");
      }}
      options={(resource === "groups" ? groups : templates).map(option => ({value: option.value,
        label: option.label + " (" + option.identifier + ")", disabled: loading[resource]}))} />;
    const status = {1: "发送成功未回执", 2: "发送失败", 3: "发送成功"};
    return <ConfigProvider locale={componentLocale}>
      <main className="sms-page batch-page">
        <header>
          <div className="sms-header-bar"><p className="sms-brand">BytePlus Messaging</p>
            <div id="page-locale" role="group" aria-label="Language / 语言">
              <Radio.Group type="button" size="small" value={locale} disabled={locked}
                options={[{value: "zh-CN", label: "中文"}, {value: "en", label: "English"}]}
                onChange={value => setLocale(i18n.setLocale(value))} />
            </div></div>
          <h1>{t(standalone ? "Send a test SMS" : "创建群发任务")}</h1>
          <p className="sms-subtitle">{t(standalone ?
            "Choose a template, enter one mobile number and review the message before sending." :
            "设置模板、收件人和发送时间，确认后创建群发任务。")}</p>
          {account && <p className="sms-account">{t("当前账号：")}{account}</p>}
        </header>
        {result ? <><Alert type={result.status === "unknown" || result.status === "created_not_started" ? "warning" : "info"}
          content={t(result.status === "cancelled" ? "已取消，表单已结束。" :
            result.status === "unknown" ? (standalone ? "测试发送结果未知，请查询原发送记录，不要重复发送。" :
              "群发结果暂未确认，请查询原任务，避免重复创建。") :
            result.status === "created_not_started" ? "任务已创建但未启动，请查询原任务。" :
            standalone ? "The test SMS was submitted. Check its receipt before treating it as delivered." :
            "群发任务已提交，实际执行和送达状态请查询任务记录。")} />
          {standalone && result.message_id ? <p>Message ID: {result.message_id}</p> :
            <pre className="sms-result">{JSON.stringify(result, null, 2)}</pre>}</> : <>
          <div className="sms-layout"><div>
            <Form form={form} layout="vertical" disabled={locked} onValuesChange={changed}>
              <Form.Item label={t("消息组")} required><Form.Item noStyle field="subAccount"
                rules={[{required: true, message: t("请选择消息组")}]}>{select("groups", "subAccount", "按消息组名称搜索")}</Form.Item>
                {resourceErrors.groups && <p className="sms-note">{resourceErrors.groups}</p>}</Form.Item>
              {!standalone && <Form.Item field="name" label={t("任务名称")} rules={[{required: true, message: t("请输入任务名称")}]}>
                <Input id="field-name" placeholder={t("请输入任务名称")} /></Form.Item>}
              <Form.Item field="sid" label={t("Sender name (Sender ID)")} rules={[{required: true, message: t("请输入 Sender ID")}]}>
                <Input id="field-sid" placeholder={t("请输入 Sender ID")} /></Form.Item>
              <p className="sms-note">{t("This is the sender name recipients see. Use your approved Sender ID. If you do not have one, ask your assistant for registration guidance.")}</p>
              <Form.Item label={t("短信模板")} required><Form.Item field="templateId" noStyle
                rules={[{required: true, message: t("请选择短信模板")}]}>{select("templates", "templateId", "按模板名称搜索")}</Form.Item>
                {resourceErrors.templates && <p className="sms-note">{resourceErrors.templates}</p>}</Form.Item>
              {!standalone && <><Form.Item label={t("收件人文件")} required extra={
                <div id="upload-extra" className="batch-upload-extra">
                  <p>{t("1.请先下载模板，填写对应变量后上传文件。注意请勿修改表格第一行！")}</p>
                  <p>{t("2.群发任务文件最多支持上传100万条手机号")}</p>
                  <p>{t("3.请上传 .csv 或 .xlsx 格式的文件，大小在 50MB 以内。")}</p>
                </div>
              }>
                <div className="batch-upload"><Button id="download-template" disabled={locked || !chosen || loading.templates}
                  onClick={download}>{t("下载模板")}</Button>
                  <Upload accept=".csv,.xlsx" limit={1} fileList={files} disabled={locked}
                    customRequest={upload} onChange={next => { invalidate(); setFiles(next); }}
                    beforeUpload={file => {
                      if (!/\.(csv|xlsx)$/i.test(file.name) || !file.size || file.size > 50 * 1024 * 1024) {
                        setNotice(t("请上传非空 CSV 或 XLSX 文件，大小不超过 50 MB")); return false;
                      }
                      return true;
                    }}><Button id="upload-file" type="primary" disabled={locked}>{t("上传文件")}</Button></Upload></div>
                </Form.Item>
              {!!params.length && <div className="batch-sample"><p className="sms-note">{t("文件列示例")}</p>
                <Table pagination={false} size="small" scroll={{x: true}}
                  columns={["phone", ...params].map(name => ({title: name, dataIndex: name}))}
                  data={[{key: "sample", phone: "+6591234567",
                    ...Object.fromEntries(params.map(name => [name, t("变量值")]))}]} /></div>}
              <Form.Item field="scheduled" id="schedule-mode" label={t("发送时间")}
                rules={[{required: true, message: t("请选择发送时间")}]}>
                <Radio.Group id="schedule-mode" options={[{value: false, label: t("立即发送")},
                  {value: true, label: t("定时发送")}]} onChange={scheduled => {
                    if (!scheduled) update({sendTime: 0});
                  }} /></Form.Item>
              {values.scheduled && <Form.Item field="sendTime" label={t("定时日期和时间")}
                extra={t("请选择未来 30 天内的发送时间")} rules={[
                {validator: (value, callback) => callback(!Number.isSafeInteger(value) ||
                  value <= Date.now() / 1000 || value > Date.now() / 1000 + 30 * 86400 ?
                  t("请选择未来 30 天内的发送时间") : undefined)}]}>
                <SchedulePicker offset={offset} disabled={locked}
                  onOffsetChange={value => { invalidate(); setOffset(value); }} /></Form.Item>}
              </>}
            </Form>
            <Divider /><h2>{t("测试短信")}</h2>
            {params.length ? params.map(name => <Form.Item key={name} label={name} required>
              <Input id={"test-variable-" + name} disabled={locked} value={variables[name] || ""}
                onChange={value => { invalidate(); setVariables(previous => ({...previous, [name]: value})); }} />
            </Form.Item>) : <p className="sms-note">{t("当前模板无变量")}</p>}
            <Form.Item label={t("测试手机号")} required>
              <div className="batch-inline"><Input id="test-phone" disabled={locked} value={testPhone}
                placeholder={t("Mobile number with country code, for example +6591234567")}
                onChange={value => { invalidate(); setTestPhone(value); setTestError(""); }} />
                <Button id="send-test" disabled={locked || !chosen || testResult?.status === "unknown"}
                  loading={busy} onClick={testSend}>{t("发送")}</Button></div>
              {testError && <p id="test-error" className="arco-form-message">{testError}</p>}
            </Form.Item>
            {testResult && <div className="batch-logs" id="test-log">
              {testResult.status === "unknown" ? <Alert type="warning"
                content={t("测试发送结果未知，请查询原发送记录，不要重复发送。")} /> : <>
                <div className="batch-inline"><span>Message ID: {testResult.message_id}</span>
                  <Button id="refresh-log" size="mini" loading={logLoading} disabled={locked || logLoading}
                    onClick={() => refreshLog()}>{t("刷新")}</Button></div>
                {logError ? <p>{logError}</p> : log ? <dl>
                  {[["发送时间", log.SendTime ?? "-"], ["发送状态", t(status[log.Status] || "暂无返回结果")],
                    ["计费条数", log.Count ?? "-"], ["错误码", log.ErrorCode || "-"],
                    ["错误信息", log.ErrorMessage || "-"]].map(([label, value]) => <React.Fragment key={label}>
                    <dt>{t(label)}</dt><dd>{String(value)}</dd></React.Fragment>)}
                </dl> : <p>{t("暂无返回结果")}</p>}
              </>}
            </div>}
          </div><aside className="sms-preview"><h2>{t("短信内容预览")}</h2><div className="sms-phone">
            <div className="sms-contact">{t("短信")}</div>
            <div id="sms-live-preview" className="sms-bubble">{previewContent || t("暂无预览内容")}</div>
          </div><p id="content-count" className="sms-note" aria-live="polite">{
            count.content === previewContent && count.status === "ready" ?
              t("content_count", {count: count.length, messages: count.msg_count}) :
              t(count.status === "unavailable" ? "sms_count_unavailable" : "sms_count_loading")
          }</p></aside></div>
          {notice && <div className="batch-notice"><Alert content={notice} /></div>}
          <div className="sms-actions">
            {!standalone && <Button id="review" type="primary" loading={busy}
              disabled={locked || !metadata || !chosen || loading.groups || loading.templates}
              onClick={review}>{t("创建任务")}</Button>}
            <Button id="cancel" disabled={locked} onClick={() => perform(async () =>
              finish(await request("/api/cancel", {})))}>{t("取消")}</Button>
          </div>
        </>}
      </main>
    </ConfigProvider>;
  }
  ReactDOM.createRoot(document.getElementById("batch-root")).render(<App />);
})();
