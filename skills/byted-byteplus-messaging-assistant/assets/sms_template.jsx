/* global React, ReactDOM, arco */
// 构建：skills/tests/node_modules/.bin/esbuild sms_template.jsx --bundle --format=iife --minify --target=es2019
"use strict";
import {TemplateResult} from "./template_result.jsx";
(() => {
  const {useEffect, useRef, useState} = React;
  const {Alert, Button, ConfigProvider, Divider, Form, Input, Modal, Radio, Select} = arco;
  const i18n = window.messagingI18n, t = i18n.translate;
  const token = location.hash.slice(1);
  const defaults = {
    belong: "DEFAULT", isEnabled: "0", isNeedClickDetails: "0",
    expiration: "0", longUrlType: "0", uaCheckStrategy: 0,
  };
  const categories = [
    {value: "I18N_MKT", label: "国际营销短信"},
    {value: "I18N_OTP", label: "国际验证码短信"},
  ];
  async function request(path, body, signal) {
    const response = await fetch(path, {
      headers: {"X-Messaging-Context": token, ...(body === undefined ? {} : {"Content-Type": "application/json"})},
      ...(body === undefined ? {} : {method: "POST", body: JSON.stringify(body)}),
      signal,
    });
    const value = await response.json();
    if (!response.ok || !value.success) {
      const error = value.error || {};
      throw new Error((error.message || t("操作失败，请检查后重试。")) +
        (error.request_id ? t(" 请求 ID：") + error.request_id : ""));
    }
    return value.result ?? value.state;
  }
  function contentError(value) {
    if (!value) return t("请输入短信模板内容");
    if (value.includes("${volc_sms_url_token}")) return t('不能使用变量名 "volc_sms_url_token"，请修改变量名');
    // 逐个检查变量，避免合法变量掩盖同一内容中的非法变量。
    if ([...value.matchAll(/\$\{(.*?)\}/g)].some(match => !/^[a-zA-Z0-9_]+$/.test(match[1]))) {
      return t("变量名称只支持英文、数字及下划线");
    }
  }
  function App() {
    const [form] = Form.useForm();
    const [values, setValues] = useState({});
    const [metadata, setMetadata] = useState(null);
    const [locale, setLocale] = useState("en");
    const [groups, setGroups] = useState([]);
    const [account, setAccount] = useState("");
    const [loading, setLoading] = useState(true);
    const [resourceError, setResourceError] = useState("");
    const [notice, setNotice] = useState("");
    const [busy, setBusy] = useState(false);
    const [confirming, setConfirming] = useState(false);
    const [result, setResult] = useState(null);
    const [touched, setTouched] = useState(false);
    const [count, setCount] = useState({content: "", status: "ready", length: 0, msg_count: 0});
    const revision = useRef(0), active = useRef(true), finished = useRef(false), running = useRef(false);
    const searchTimer = useRef(null);
    const confirmationModal = useRef(null);
    const locked = busy || confirming || Boolean(result);
    const marketing = values.channelType === "I18N_MKT";
    const shortUrl = values.shortUrlConfig || defaults;
    const enabled = marketing && shortUrl.isEnabled === "1";
    const content = values.content || "";
    useEffect(() => {
      if (!metadata || result) return;
      if (!content) {
        setCount({content, status: "ready", length: 0, msg_count: 0});
        return;
      }
      let current = true, timeout;
      const controller = new AbortController();
      setCount({content, status: "loading"});
      // 正文停止输入后查询；修改或退出时取消请求，并废弃已经返回的旧结果。
      const timer = setTimeout(async () => {
        timeout = setTimeout(() => controller.abort(), 10000);
        try {
          const response = await request("/api/sms-count", {content}, controller.signal);
          if (!Number.isSafeInteger(response.length) || response.length < 0 ||
              !Number.isSafeInteger(response.msg_count) || response.msg_count < 0) {
            throw new Error("invalid_sms_count");
          }
          if (current) setCount({content, status: "ready", ...response});
        } catch (_) {
          if (current) setCount({content, status: "unavailable"});
        } finally {
          clearTimeout(timeout);
        }
      }, 300);
      return () => {
        current = false;
        clearTimeout(timer);
        clearTimeout(timeout);
        controller.abort();
      };
    }, [content, metadata, result]);
    function invalidate() {
      confirmationModal.current?.close();
      confirmationModal.current = null;
      setConfirming(false);
    }
    async function loadGroups(query, preferred, initial = false) {
      const current = ++revision.current;
      setLoading(true);
      setResourceError("");
      invalidate();
      try {
        const response = await request("/api/resources", {resource: "groups", search: query});
        if (current !== revision.current) return;
        setGroups(response.options);
        setAccount(response.account_id);
        const group = response.options.some(option => option.value === preferred) ? preferred :
          initial && !preferred && response.options.length === 1 ? response.options[0].value : "";
        form.setFieldValue("subAccount", group);
        setValues(previous => ({...previous, subAccount: group}));
        if (!response.options.length) setResourceError(response.empty_message || "没有匹配的消息组，请调整搜索条件或前往控制台查看。");
        else if (!query && preferred && !group) setResourceError("之前选择的消息组已不可用，请重新选择。");
      } catch (error) {
        if (current !== revision.current) return;
        setGroups([]);
        form.setFieldValue("subAccount", "");
        setValues(previous => ({...previous, subAccount: ""}));
        setResourceError(error.message);
      } finally {
        if (current === revision.current) setLoading(false);
      }
    }
    function searchGroups(query) {
      if (finished.current || running.current) return;
      clearTimeout(searchTimer.current);
      // 输入新查询时立即废弃旧响应；下拉框保持可输入，旧选项在加载期间不可选。
      revision.current++;
      setLoading(true);
      invalidate();
      searchTimer.current = setTimeout(
        () => loadGroups(query, form.getFieldValue("subAccount")), 300);
    }
    useEffect(() => {
      let mounted = true;
      request("/api/state").then(data => {
        if (!mounted) return;
        if (data.kind !== "sms-template-create") throw new Error("请通过短信模板创建入口打开此页面。");
        setMetadata(data);
        setLocale(i18n.setLocale(data.language));
        const initial = Object.fromEntries(data.fields.map(field => [field.name, field.value]));
        initial.shortUrlConfig = {...defaults, ...initial.shortUrlConfig};
        form.setFieldsValue(initial);
        setValues(initial);
        return loadGroups("", initial.subAccount, true);
      }).catch(error => { if (mounted) { setLoading(false); setNotice(error.message); } });
      const touch = () => { active.current = true; };
      const events = ["pointerdown", "keydown", "input"];
      events.forEach(event => document.addEventListener(event, touch));
      const timer = setInterval(() => {
        if (!finished.current) request("/api/heartbeat", {active: active.current}).catch(() => {});
        active.current = false;
      }, 10000);
      return () => {
        mounted = false;
        revision.current++;
        clearTimeout(searchTimer.current);
        confirmationModal.current?.close();
        clearInterval(timer);
        events.forEach(event => document.removeEventListener(event, touch));
      };
    }, []);
    useEffect(() => {
      document.title = t("创建短信模板") + " | BytePlus Messaging";
      // 使用当前语言重新校验已有错误，避免焦点切换留下旧语言提示；不修改输入或确认凭据。
      const errors = form.getFieldsError();
      const fields = Object.keys(errors).filter(field => errors[field]);
      if (touched && !fields.includes("content")) fields.push("content");
      if (fields.length) form.validate(fields).catch(() => {});
    }, [locale]);
    function changed(_, next) {
      setValues(next);
      invalidate();
      if (touched) {
        const error = contentError(next.content);
        form.setFields({content: {error: error ? {message: error} : null}});
      }
    }
    async function perform(action) {
      if (running.current || finished.current) return;
      running.current = true;
      setBusy(true);
      setNotice("");
      try { await action(); }
      catch (error) { invalidate(); setNotice(error.message); }
      finally { running.current = false; setBusy(false); }
    }
    function finish(value) {
      finished.current = true;
      invalidate();
      setResult(value);
    }
    async function review() {
      if (!metadata || loading || !groups.some(group => group.value === values.subAccount)) return;
      setTouched(true);
      let current;
      try { current = await form.validate(); } catch (_) { return; }
      await perform(async () => {
        invalidate();
        const response = await request("/api/preview", {values: current});
        if (response.result) { finish(response.result); return; }
        // 服务端仍先绑定本次输入和账号；只有二次确认后才提交，页面不展示额外确认明细。
        setConfirming(true);
        confirmationModal.current = Modal.confirm({
          title: t("确认模板申请"),
          content: t("确认提交吗？"),
          okText: t("确认并提交"),
          cancelText: t("取消"),
          okButtonProps: {id: "confirm-submit"},
          cancelButtonProps: {id: "cancel-submit"},
          maskClosable: false,
          onOk: () => perform(async () => finish(await request("/api/submit", {
            values: current, confirmation: response.confirmation, confirmed: true,
          }))),
          onCancel: () => {
            confirmationModal.current = null;
            setConfirming(false);
          },
        });
      });
    }
    const shortRadio = (field, label, options) => (
      <Form.Item field={"shortUrlConfig." + field} label={label}>
        <Radio.Group options={options} />
      </Form.Item>
    );
    const chosenGroup = groups.find(group => group.value === values.subAccount);
    const countStatus = count.content === content ? count.status : "loading";
    const translatedCategories = categories.map(category => ({...category, label: t(category.label)}));
    return (
      <ConfigProvider locale={{locale: locale === "en" ? "en-US" : "zh-CN",
        Empty: {noData: t("No data")}}}>
        <main className="sms-page">
          <header>
            <div className="sms-header-bar">
              <p className="sms-brand">BytePlus Messaging</p>
              <div id="page-locale" role="group" aria-label="Language / 语言">
                <Radio.Group value={locale} type="button" size="small" disabled={busy || confirming}
                  options={[{value: "zh-CN", label: "中文"}, {value: "en", label: "English"}]}
                  onChange={value => setLocale(i18n.setLocale(value))} />
              </div>
            </div>
            <h1>{t("创建短信模板")}</h1>
            <p className="sms-subtitle">{t("设置模板信息并预览，确认后提交审核。")}</p>
            {account && <p className="sms-account">{t("当前账号：")}{account}</p>}
          </header>
          {result ? <TemplateResult result={result} values={values} group={chosenGroup} /> : <>
            <div className="sms-layout">
              <div>
                <Form form={form} layout="vertical" disabled={locked} onValuesChange={changed}>
                  <Form.Item label={t("消息组")} required>
                    <Form.Item field="subAccount" noStyle rules={[{required: true, message: t("请选择消息组")}]}>
                      <Select id="field-subAccount" placeholder={t("按消息组名称搜索")} loading={loading}
                        disabled={locked} showSearch filterOption={false} onSearch={searchGroups}
                        onVisibleChange={visible => {
                          if (visible && resourceError) searchGroups("");
                        }}
                        options={groups.map(group => ({
                          value: group.value, label: group.label + " (" + group.identifier + ")",
                          disabled: loading,
                        }))} />
                    </Form.Item>
                    {resourceError && <p id="hint-subAccount" className="sms-note">{t(resourceError)}</p>}
                  </Form.Item>
                  <Form.Item field="templateName" label={t("模板名称")} rules={[
                    {required: true, message: t("请输入模板名称")},
                    {maxLength: 50, message: t("模板名称最多输入 50 字")},
                    {validator: (value, callback) => callback(
                      value && new TextEncoder().encode(value).length > 100 ?
                        t("模板名称超过接口的 100 字节限制，请缩短名称") : undefined)},
                  ]}>
                    <Input id="field-templateName" placeholder={t("请输入模板名称")} maxLength={50} showWordLimit />
                  </Form.Item>
                  <Form.Item field="channelType" label={t("模板类型")} rules={[{required: true, message: t("请选择模板类型")}]}>
                    <Select id="field-channelType" placeholder={t("请选择模板类型")} options={translatedCategories} />
                  </Form.Item>
                  {marketing && <div id="short-url-enabled">{shortRadio("isEnabled", t("使用平台生成短链"), [
                    {value: "1", label: t("是")}, {value: "0", label: t("否")},
                  ])}</div>}
                  {enabled && <div id="short-url-details">
                    {shortRadio("isNeedClickDetails", t("个性化点击情况统计"), [
                      {value: "0", label: t("否")}, {value: "1", label: t("是")},
                    ])}
                    {shortRadio("uaCheckStrategy", t("短链接访问设备"), [
                      {value: 0, label: t("仅移动设备可访问")}, {value: 1, label: t("所有设备可访问")},
                    ])}
                  </div>}
                  <Form.Item field="desc" label={t("模板用途")} rules={[{maxLength: 300, message: t("模板用途最多输入 300 字")}]}>
                    <Input.TextArea id="field-desc" placeholder={t("请输入模板用途")} autoSize={{minRows: 2, maxRows: 4}}
                      maxLength={300} showWordLimit />
                  </Form.Item>
                  <Form.Item field="content" label={t("模板内容")} rules={[
                    {required: true, message: t("请输入短信模板内容")},
                    {validator: (value, callback) => callback(contentError(value))},
                  ]}>
                    <Input.TextArea id="field-content" placeholder={t("请输入短信模板内容")}
                      autoSize={{minRows: 5, maxRows: 12}} onBlur={() => {
                        setTouched(true);
                        form.validate(["content"]).catch(() => {});
                      }} />
                  </Form.Item>
                  {content && (/^\s/.test(content) || /\s$/.test(content)) && <Alert type="warning"
                    content={t("检测到内容开头或结尾有空格、制表符或换行符，请检查后再提交。原始内容会完整保留。")} />}
                  <p id="content-count" className="sms-note" aria-live="polite">{
                    countStatus === "ready" ? t("content_count", {count: count.length, messages: count.msg_count}) :
                    countStatus === "loading" ? t("sms_count_loading") : t("sms_count_unavailable")
                  }</p>
                  <p className="sms-note">{t("variable_format")}</p>
                </Form>
                <Divider />
                <ul id="sms-tips" className="sms-tips">
                  {marketing && <li>{t("推广短信模板中，不支持向非会员用户发送营销内容。")}</li>}
                  {enabled && <>
                    <li>{t("短链由域名、斜杠及 token 构成，预期总长度在 20 位以内，具体短信长度请以实际下发计费为准。")}</li>
                    <li>{t("个性化点击统计选择“否”时，所有用户看到同一个短链；选择“是”时，为每位用户生成不同短链。")}</li>
                    <li>{t("所有设备可访问支持 PC 等平台，但点击统计数据可能失真；无 PC 访问需求时，建议选择仅移动设备可访问。")}</li>
                  </>}
                  <li>{t("GSM-7 编码短信最多包含 160 个字符（含空格）；超长短信拆分后，每条最多包含 153 个字符。")}</li>
                  <li>{t("variable_tip")}</li>
                </ul>
              </div>
              <aside className="sms-preview">
                <h2>{t("短信内容预览")}</h2><div className="sms-phone">
                  <div className="sms-contact">{t("短信")}</div>
                  <div id="sms-live-preview" className="sms-bubble">{content || t("暂无预览内容")}</div>
                </div>
              </aside>
            </div>
            {notice && <Alert type="error" content={t(notice)} />}
            <div className="sms-actions">
              <Button id="review" type="primary" loading={busy} disabled={!metadata || loading || locked || !chosenGroup}
                onClick={review}>{t("提交")}</Button>
              <Button id="cancel" disabled={locked}
                onClick={() => perform(async () => finish(await request("/api/cancel", {})))}>{t("取消")}</Button>
            </div>
          </>}
        </main>
      </ConfigProvider>
    );
  }
  ReactDOM.createRoot(document.getElementById("sms-root")).render(<App />);
})();
