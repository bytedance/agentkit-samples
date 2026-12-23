/* global React, ReactDOM, arco */
"use strict";
import {customContent, validateCustom, CustomEditor} from "./whatsapp_custom.jsx";
import {carouselContent, validateCarousel, CarouselEditor} from "./whatsapp_carousel.jsx";
import {TemplatePreview} from "./whatsapp_preview.jsx";
import {arcoLocale} from "./arco_locale.js";
import {TemplateResult} from "./template_result.jsx";
(() => {
  const {useEffect, useRef, useState} = React;
  const {Alert, Button, Checkbox, ConfigProvider, Divider, Form, Input, InputNumber,
    Modal, Radio, Select, Tabs, Tag} = arco;
  const i18n = window.messagingI18n, t = i18n.translate;
  const token = location.hash.slice(1);
  const fixedContent = () => ({
    body: {addSecurityRecommendation: true},
    buttonTypeOrder: ["OTP"],
    buttons: {OTP: [{type: "otp", otpType: "copy_code", buttonText: "Copy Code"}]},
  });
  const clone = value => JSON.parse(JSON.stringify(value));
  const emptyContent = type => type === 1 ? fixedContent() : type === 3 ? carouselContent() : customContent();
  const initialValues = {
    subAccount: "", templateName: "", channelType: "I18N_WA_AUTH", languages: ["en"],
    whatsapp: {wabaId: "", templateType: 1, templateContent: {en: fixedContent()}},
  };
  async function request(path, body) {
    const response = await fetch(path, {
      headers: {"X-Messaging-Context": token,
        ...(body === undefined ? {} : {"Content-Type": "application/json"})},
      ...(body === undefined ? {} : {method: "POST", body: JSON.stringify(body)}),
    });
    const data = await response.json();
    if (!response.ok || !data.success) {
      const info = data.error || {};
      throw new Error((info.message || t("操作失败，请检查后重试。")) +
        (info.code ? " (" + info.code + ")" : "") +
        (info.request_id ? t(" 请求 ID：") + info.request_id : ""));
    }
    return data.result ?? data.state;
  }
  function validate(values) {
    const errors = {};
    if (!values.subAccount) errors.subAccount = "请选择消息组";
    if (!values.whatsapp.wabaId) errors.wabaId = "请选择 WABA";
    if (!/^[a-z0-9_]{1,256}$/.test(values.templateName)) {
      errors.templateName = "模板名称仅支持小写字母、数字和下划线，最多 256 个字符";
    }
    if (!values.languages.length) errors.languages = "请至少选择一种模板语言";
    for (const code of values.languages) {
      const content = values.whatsapp.templateContent[code];
      if ([2, 3].includes(values.whatsapp.templateType)) {
        const messages = values.whatsapp.templateType === 3 ? validateCarousel(content) :
          validateCustom(content, values.channelType);
        for (const [field, message] of Object.entries(messages)) {
          errors[code + "." + field] = message;
        }
        continue;
      }
      const text = content?.buttons?.OTP?.[0]?.buttonText;
      if (typeof text !== "string" || !text || text.length > 25) {
        errors[code + ".buttonText"] = "按钮文本必填，最多 25 个字符";
      }
      if (content?.footer && (!Number.isInteger(content.footer.codeExpirationMinutes) ||
          content.footer.codeExpirationMinutes < 1 || content.footer.codeExpirationMinutes > 90)) {
        errors[code + ".minutes"] = "有效期请输入 1 到 90 的整数分钟";
      }
    }
    return errors;
  }
  function App() {
    const [values, setValues] = useState(clone(initialValues));
    const [metadata, setMetadata] = useState(null);
    const [locale, setLocale] = useState("en");
    const [groups, setGroups] = useState([]);
    const [wabas, setWabas] = useState([]);
    const [languages, setLanguages] = useState([]);
    const [loading, setLoading] = useState({groups: true, wabas: false, languages: true});
    const [resourceErrors, setResourceErrors] = useState({});
    const [account, setAccount] = useState("");
    const [activeTab, setActiveTab] = useState("en");
    const [errors, setErrors] = useState({});
    const [nameStatus, setNameStatus] = useState("");
    const [notice, setNotice] = useState("");
    const [busy, setBusy] = useState(false);
    const [confirmation, setConfirmation] = useState(null);
    const [removing, setRemoving] = useState("");
    const [category, setCategory] = useState("");
    const [changingType, setChangingType] = useState(null);
    const [result, setResult] = useState(null);
    const state = useRef(values), running = useRef(false), finished = useRef(false);
    const mounted = useRef(true), activity = useRef(true), revisions = useRef({groups: 0, wabas: 0, languages: 0, name: 0});
    const searchTimer = useRef(null), touched = useRef(false);
    const editMode = useRef(false);
    const editing = metadata?.kind === "whatsapp-template-edit";
    const locked = busy || Boolean(confirmation) || Boolean(removing) || Boolean(category) ||
      Boolean(changingType) || Boolean(result);
    const ready = metadata && !Object.values(loading).some(Boolean) &&
      !Object.values(resourceErrors).some(Boolean);
    const status = (resource, pending, error = "") => {
      setLoading(previous => ({...previous, [resource]: pending}));
      setResourceErrors(previous => ({...previous, [resource]: error}));
    };
    function update(next) {
      state.current = next;
      setValues(next);
      setConfirmation(null);
      if (touched.current) setErrors(validate(next));
    }
    function invalidateName() {
      revisions.current.name++;
      setNameStatus("");
    }
    async function loadWabas(group, preferred = "") {
      const revision = ++revisions.current.wabas;
      setWabas([]);
      if (!group) { status("wabas", false); return; }
      status("wabas", true);
      try {
        const response = await request("/api/resources", {resource: "wabas", subAccount: group});
        if (!mounted.current || revision !== revisions.current.wabas) return;
        setWabas(response.options);
        if (editMode.current) {
          status("wabas", false, response.options.some(option => option.value === preferred) ?
            "" : "当前消息组没有可用的 WABA");
          return;
        }
        const chosen = response.options.some(option => option.value === preferred) ? preferred :
          !preferred && response.options.length === 1 ? response.options[0].value : "";
        update({...state.current, whatsapp: {...state.current.whatsapp, wabaId: chosen}});
        status("wabas", false, response.options.length ? "" : "当前消息组没有可用的 WABA");
      } catch (error) {
        if (mounted.current && revision === revisions.current.wabas) status("wabas", false, error.message);
      }
    }
    async function loadGroups(search = "", preferred = "", initial = false) {
      const revision = ++revisions.current.groups;
      status("groups", true);
      try {
        const response = await request("/api/resources", {resource: "groups", search});
        if (!mounted.current || revision !== revisions.current.groups) return;
        setGroups(response.options);
        setAccount(response.account_id);
        if (editMode.current) {
          status("groups", false, response.options.some(option => option.value === preferred) ?
            "" : "原模板消息组已不可用，请返回控制台查看。");
          loadWabas(state.current.subAccount, state.current.whatsapp.wabaId);
          return;
        }
        const chosen = response.options.some(option => option.value === preferred) ? preferred :
          initial && !preferred && response.options.length === 1 ? response.options[0].value : "";
        const previous = state.current;
        if (chosen !== previous.subAccount || initial) {
          invalidateName();
          update({...previous, subAccount: chosen, whatsapp: {...previous.whatsapp,
            wabaId: initial && chosen === previous.subAccount ? previous.whatsapp.wabaId : ""}});
          loadWabas(chosen, initial && chosen === previous.subAccount ? previous.whatsapp.wabaId : "");
        }
        status("groups", false, response.options.length ? "" : response.empty_message || "没有匹配的消息组，请调整搜索条件或前往控制台查看。");
      } catch (error) {
        if (!mounted.current || revision !== revisions.current.groups) return;
        setGroups([]);
        status("groups", false, error.message);
      }
    }
    async function loadLanguages() {
      const revision = ++revisions.current.languages;
      status("languages", true);
      try {
        const response = await request("/api/resources", {resource: "languages"});
        if (!mounted.current || revision !== revisions.current.languages) return;
        setLanguages(response.options);
        status("languages", false, response.options.length ? "" : "模板语言列表暂不可用，请重试");
      } catch (error) {
        if (mounted.current && revision === revisions.current.languages) status("languages", false, error.message);
      }
    }
    function searchGroups(search) {
      if (locked || editMode.current) return;
      clearTimeout(searchTimer.current);
      revisions.current.groups++;
      status("groups", true);
      searchTimer.current = setTimeout(() => loadGroups(search, state.current.subAccount), 300);
    }
    useEffect(() => {
      mounted.current = true;
      request("/api/state").then(data => {
        if (!mounted.current) return;
        if (!["whatsapp-template-create", "whatsapp-template-edit"].includes(data.kind)) {
          throw new Error(t("请通过 WhatsApp 模板创建或编辑入口打开此页面"));
        }
        editMode.current = data.kind === "whatsapp-template-edit";
        const prefill = Object.fromEntries(data.fields.map(field => [field.name, field.value]));
        if (!({I18N_WA_AUTH: [1], I18N_WA_MKT: [2, 3], I18N_WA_UTILITY: [2]}[prefill.channelType] || [])
          .includes(prefill.whatsapp?.templateType)) {
          throw new Error(t("当前支持身份验证固定模板、营销和交易相关自定义模板，以及营销轮播模板"));
        }
        const next = {...clone(initialValues), ...prefill};
        next.whatsapp = {...next.whatsapp, templateContent: {...next.whatsapp.templateContent}};
        for (const code of next.languages) {
          if (editMode.current && !next.whatsapp.templateContent[code]) {
            throw new Error(t("模板详情缺少语言内容，请重新打开模板。"));
          }
          next.whatsapp.templateContent[code] ||= emptyContent(next.whatsapp.templateType);
        }
        update(next);
        setActiveTab(next.languages[0] || "");
        setMetadata(data);
        setLocale(i18n.setLocale(data.language));
        loadGroups("", next.subAccount, true);
        loadLanguages();
      }).catch(error => { if (mounted.current) setNotice(error.message); });
      const touch = () => { activity.current = true; };
      const events = ["pointerdown", "keydown", "input"];
      events.forEach(event => document.addEventListener(event, touch));
      const timer = setInterval(() => {
        if (!finished.current) request("/api/heartbeat", {active: activity.current}).catch(() => {});
        activity.current = false;
      }, 10000);
      return () => {
        mounted.current = false;
        for (const key of Object.keys(revisions.current)) revisions.current[key]++;
        clearTimeout(searchTimer.current);
        clearInterval(timer);
        events.forEach(event => document.removeEventListener(event, touch));
      };
    }, []);
    useEffect(() => {
      document.title = t(editing ? "编辑 WhatsApp 模板" : "创建 WhatsApp 模板") + " | BytePlus Messaging";
    }, [locale, editing]);
    async function checkName() {
      const snapshot = state.current;
      if (locked || editMode.current || validate(snapshot).templateName ||
          !snapshot.subAccount || !snapshot.whatsapp.wabaId) return;
      const revision = ++revisions.current.name;
      setNameStatus("checking");
      try {
        await request("/api/whatsapp-name-check", {subAccount: snapshot.subAccount,
          wabaId: snapshot.whatsapp.wabaId, templateName: snapshot.templateName});
        if (mounted.current && revision === revisions.current.name) setNameStatus("available");
      } catch (error) {
        if (mounted.current && revision === revisions.current.name) setNameStatus(error.message);
      }
    }
    function changeGroup(group) {
      invalidateName();
      update({...state.current, subAccount: group || "", whatsapp: {...state.current.whatsapp, wabaId: ""}});
      loadWabas(group);
    }
    function changeLanguages(codes) {
      const contents = {...state.current.whatsapp.templateContent};
      for (const code of codes) contents[code] ||=
        emptyContent(state.current.whatsapp.templateType);
      update({...state.current, languages: codes, whatsapp: {...state.current.whatsapp, templateContent: contents}});
      setActiveTab(codes.at(-1) || "");
    }
    function removeLanguage(code) {
      const contents = {...state.current.whatsapp.templateContent};
      delete contents[code];
      const codes = state.current.languages.filter(item => item !== code);
      update({...state.current, languages: codes, whatsapp: {...state.current.whatsapp, templateContent: contents}});
      if (activeTab === code) setActiveTab(codes[0] || "");
      setRemoving("");
    }
    function editContent(transform) {
      const previous = state.current;
      update({...previous, whatsapp: {...previous.whatsapp, templateContent: {
        ...previous.whatsapp.templateContent,
        [activeTab]: transform(previous.whatsapp.templateContent[activeTab]),
      }}});
    }
    function changeCategory(channel, confirmed = false) {
      const previous = state.current;
      const type = channel === "I18N_WA_AUTH" ? 1 :
        channel === "I18N_WA_MKT" && previous.whatsapp.templateType === 3 ? 3 : 2;
      const removesCoupons = channel === "I18N_WA_UTILITY" &&
        Object.values(previous.whatsapp.templateContent).some(content =>
          Object.values(content.buttons || {}).some(items => items.some(button => button.type === "copy_code")));
      if (!confirmed && (type !== previous.whatsapp.templateType || removesCoupons)) {
        setCategory(channel);
        return;
      }
      setCategory("");
      const contents = {};
      for (const code of previous.languages) {
        const content = type === previous.whatsapp.templateType ?
          clone(previous.whatsapp.templateContent[code]) : emptyContent(type);
        if (channel === "I18N_WA_UTILITY" && content.buttons) {
          const buttons = {};
          for (const [group, items] of Object.entries(content.buttons)) {
            const kept = items.filter(button => button.type !== "copy_code");
            if (kept.length) buttons[group] = kept;
          }
          content.buttons = buttons;
          content.buttonTypeOrder = content.buttonTypeOrder.filter(group => buttons[group]);
          if (!content.buttonTypeOrder.length) { delete content.buttons; delete content.buttonTypeOrder; }
        }
        contents[code] = content;
      }
      update({...previous, channelType: channel, whatsapp: {...previous.whatsapp,
        templateType: type, templateContent: contents}});
    }
    function changeTemplateType(type) {
      const previous = state.current;
      setChangingType(null);
      update({...previous, whatsapp: {...previous.whatsapp, templateType: type,
        templateContent: Object.fromEntries(previous.languages.map(code => [code, emptyContent(type)]))}});
    }
    async function uploadMedia(options, language, headerType, targetCard) {
      if (running.current || locked) { options.onError?.(new Error(t("操作失败，请检查后重试。"))); return; }
      await perform(async () => {
        try {
          const file = options.file;
          const extension = file.name.split(".").at(-1).toLowerCase();
          const suffix = extension === "jpeg" ? "jpg" : extension;
          const supported = {image: ["jpg", "png"], video: ["mp4"], document: ["pdf"]};
          if (!supported[headerType]?.includes(suffix) || !file.size || file.size > 8 * 1024 * 1024) {
            throw new Error(t("支持 JPG、PNG、MP4 或 PDF，单个文件不超过 8 MB"));
          }
          const response = await fetch("/api/whatsapp-media", {
            method: "POST",
            body: file,
            headers: {
              "X-Messaging-Context": token,
              "X-Messaging-Media-Type": suffix,
              "Content-Type": {jpg: "image/jpeg", png: "image/png", mp4: "video/mp4", pdf: "application/pdf"}[suffix],
            },
          });
          const data = await response.json();
          if (!response.ok || !data.success) throw new Error((data.error?.message || t("上传失败")) +
            (data.error?.code ? " (" + data.error.code + ")" : "") +
            (data.error?.request_id ? t(" 请求 ID：") + data.error.request_id : ""));
          if (!mounted.current || finished.current) return;
          const previous = state.current;
          const languageContent = previous.whatsapp.templateContent[language];
          if (targetCard && previous.whatsapp.templateType === 3 &&
              languageContent?.carouselSettings?.headerSetting.type === headerType &&
              languageContent.carouselSettings.cards.includes(targetCard)) {
            // 仅原始卡片仍存在时写回，防止删除或重建后把上传结果绑定到另一个卡片。
            update({...previous, whatsapp: {...previous.whatsapp, templateContent: {
              ...previous.whatsapp.templateContent, [language]: {...languageContent,
                carouselSettings: {...languageContent.carouselSettings,
                  cards: languageContent.carouselSettings.cards.map(card => card === targetCard ?
                    {...card, header: {type: headerType, example: {headerHandle: [data.result.file]}}} : card)}}}}});
          } else if (!targetCard && previous.whatsapp.templateType === 2 &&
              languageContent?.header?.type === headerType) {
            update({...previous, whatsapp: {...previous.whatsapp, templateContent: {
              ...previous.whatsapp.templateContent, [language]: {...previous.whatsapp.templateContent[language],
                header: {type: headerType, example: {headerHandle: data.result.file}}}}}});
          }
          options.onSuccess?.({file: data.result.file});
        } catch (error) { options.onError?.(error); throw error; }
      });
    }
    async function perform(action) {
      if (running.current || finished.current) return;
      running.current = true;
      setBusy(true);
      setNotice("");
      try { await action(); }
      catch (error) { setConfirmation(null); setNotice(error.message); }
      finally { running.current = false; setBusy(false); }
    }
    function finish(value) {
      finished.current = true;
      setConfirmation(null);
      setResult(value);
    }
    async function review() {
      if (!ready || locked) return;
      touched.current = true;
      const nextErrors = validate(state.current);
      const available = new Set(languages.map(item => item.value));
      if (values.languages.some(code => !available.has(code))) nextErrors.languages = "所选模板语言已不可用，请移除后重新选择";
      if (!wabas.some(item => item.value === values.whatsapp.wabaId)) nextErrors.wabaId = "请选择 WABA";
      if (!groups.some(item => item.value === values.subAccount)) nextErrors.subAccount = "请选择消息组";
      setErrors(nextErrors);
      if (Object.keys(nextErrors).length) {
        const code = values.languages.find(item => Object.keys(nextErrors).some(key => key.startsWith(item + ".")));
        if (code) setActiveTab(code);
        return;
      }
      // 只采集当前选中的语言，界面语言不参与请求指纹和确认。
      const current = clone(state.current);
      current.whatsapp.templateContent = Object.fromEntries(current.languages.map(
        code => [code, current.whatsapp.templateContent[code]]));
      await perform(async () => {
        const response = await request("/api/preview", {values: current});
        if (response.result) { finish(response.result); return; }
        setConfirmation({values: current, token: response.confirmation});
      });
    }
    const item = (key, label, children, required = false, warning = "") => (
      <Form.Item label={t(label)} required={required}
        validateStatus={errors[key] ? "error" : warning ? "warning" : undefined}
        help={errors[key] ? t(errors[key]) : warning ? t(warning) : undefined}>{children}</Form.Item>
    );
    const languageLabel = code => {
      const option = languages.find(option => option.value === code);
      return option ? (locale === "zh-CN" ? option.chinese_label || option.label : option.label) : code;
    };
    const content = values.whatsapp.templateContent[activeTab];
    const custom = values.whatsapp.templateType === 2;
    const carousel = values.whatsapp.templateType === 3;
    const text = content?.buttons?.OTP?.[0]?.buttonText ?? "";
    const advice = content?.body?.addSecurityRecommendation;
    const expiry = content?.footer;
    const resourceNotice = resource => resourceErrors[resource] && (
      <Alert type="error" content={t(resourceErrors[resource])} action={<Button size="small" onClick={() => {
        if (resource === "groups") loadGroups("", state.current.subAccount);
        if (resource === "wabas") loadWabas(state.current.subAccount, state.current.whatsapp.wabaId);
        if (resource === "languages") loadLanguages();
      }} disabled={locked}>{t("重试")}</Button>} />
    );
    return <ConfigProvider locale={{...arcoLocale(locale),
      Empty: {noData: t("No data")}, Select: {placeholder: t("请选择")},
      Modal: {okText: t("确认并提交"), cancelText: t("取消")}}}>
      <main className="sms-page wa-page">
        <header>
          <div className="sms-header-bar">
            <p className="sms-brand">BytePlus Messaging</p>
            <div id="page-locale" role="group" aria-label="Language / 语言">
              <Radio.Group value={locale} type="button" size="small" disabled={busy}
                options={[{value: "zh-CN", label: "中文"}, {value: "en", label: "English"}]}
                onChange={value => setLocale(i18n.setLocale(value))} />
            </div>
          </div>
          <h1>{t(editing ? "编辑 WhatsApp 模板" : "创建 WhatsApp 模板")}</h1>
          <p className="sms-subtitle">{t("配置模板内容，预览并确认后提交审核。")}</p>
          {editing && <p className="sms-note">{t("基础配置保持不变，可修改模板语言和内容。")} · {values.templateId}</p>}
          {account && <p className="sms-account">{t("当前账号：")}{account}</p>}
        </header>
        {notice && <Alert id="wa-notice" type="error" content={notice} />}
        {result ? <TemplateResult result={result} values={values} editing={editing}
          group={groups.find(group => group.value === values.subAccount)}
          languageLabel={languageLabel} /> : <>
          <Form layout="vertical" disabled={locked}>
            <div className="wa-base">
              <div>{item("subAccount", "消息组", <Select id="field-subAccount" value={values.subAccount || undefined}
                placeholder={t("按消息组名称搜索")} loading={loading.groups} disabled={locked || editing} showSearch
                filterOption={false} onSearch={searchGroups} onChange={changeGroup}
                onVisibleChange={visible => { if (visible && resourceErrors.groups) searchGroups(""); }}
                options={groups.map(option => ({value: option.value,
                  label: option.label + " (" + option.identifier + ")", disabled: loading.groups}))} />, true)}
                {resourceNotice("groups")}
              </div>
              <div>{item("wabaId", "WABA 名称", <Select id="field-wabaId" value={values.whatsapp.wabaId || undefined}
                placeholder={t("请选择 WABA")} showSearch loading={loading.wabas}
                disabled={locked || editing || !values.subAccount || loading.groups || loading.wabas}
                onChange={value => { invalidateName(); update({...state.current,
                  whatsapp: {...state.current.whatsapp, wabaId: value || ""}}); }}
                options={wabas.map(option => ({value: option.value,
                  label: option.label + " (" + option.identifier + ")"}))} />, true)}
                {resourceNotice("wabas")}
              </div>
            </div>
            {item("templateName", "模板名称", <Input id="field-templateName" value={values.templateName} maxLength={256}
              showWordLimit disabled={locked || editing} placeholder={t("请输入模板名称")} onBlur={checkName}
              onChange={value => { invalidateName(); update({...state.current, templateName: value}); }} />, true)}
            {nameStatus && <p id="wa-name-status" className="sms-note">{nameStatus === "checking" ?
              t("正在检查模板名称…") : nameStatus === "available" ? t("模板名称可用") : nameStatus}</p>}
            {item("channelType", "模板类别", <div id="field-channelType"><Radio.Group value={values.channelType}
              disabled={locked || editing} options={[{value: "I18N_WA_AUTH", label: t("身份验证")},
                {value: "I18N_WA_MKT", label: t("营销")}, {value: "I18N_WA_UTILITY", label: t("交易相关")}]}
              onChange={value => changeCategory(value)} /></div>)}
            {values.channelType === "I18N_WA_MKT" ? item("templateType", "模板类型",
              <div id="field-templateType"><Radio.Group value={values.whatsapp.templateType} disabled={locked || editing}
                options={[{value: 2, label: t("自定义模板")}, {value: 3, label: t("轮播模板")}]}
                onChange={type => { if (type !== values.whatsapp.templateType) setChangingType(type); }} /></div>) :
              <div className="wa-kind"><Tag color="arcoblue">{t(custom ? "自定义模板" : "固定模板")}</Tag></div>}
            <p className="wa-type-description">{t(carousel ?
              "配置消息正文及图片或视频卡片。每种语言独立配置，最多 10 张卡片。" :
              custom ? "配置页眉、正文、页脚与按钮。切换模板分类会重置不适用的内容，交易相关类别会移除优惠码按钮。" :
              "身份验证模板由 Meta 统一制定，适用于登录验证、账号找回等一次性验证码场景。")}</p>
            <Divider />
            <section className="wa-languages">
              {item("languages", "模板语言", <Select id="field-languages" mode="multiple"
                value={values.languages} showSearch allowClear={false} removeIcon={null}
                disabled={locked || loading.languages} loading={loading.languages} onChange={changeLanguages}
                placeholder={t("请选择模板语言")} options={languages.map(option => ({
                  value: option.value, label: languageLabel(option.value), disabled: values.languages.includes(option.value),
                }))} />, true)}
              <p className="sms-note">{t("各语言独立配置。页面语言切换不会翻译或修改模板内容。")}</p>
              {resourceNotice("languages")}
              {values.languages.length > 0 ? <div className="wa-editor-layout">
                <div className="wa-editor">
                  <Tabs activeTab={activeTab} editable={!locked} showAddButton={false}
                    onChange={setActiveTab} onDeleteTab={setRemoving}>
                    {values.languages.map(code => <Tabs.TabPane key={code} title={
                      <span className={Object.keys(errors).some(key => key.startsWith(code + ".")) ? "wa-tab-error" : ""}>
                        {languageLabel(code)}
                      </span>} />)}
                  </Tabs>
                  {content && (carousel ? <CarouselEditor key={activeTab} content={content} language={activeTab}
                    locked={locked} edit={editContent} upload={uploadMedia}
                    item={(key, ...args) => item(activeTab + "." + key, ...args)} /> :
                    custom ? <CustomEditor content={content} channel={values.channelType}
                    language={activeTab} locked={locked} edit={editContent} upload={uploadMedia}
                    item={(key, ...args) => item(activeTab + "." + key, ...args)} /> : <section id="wa-editor">
                    <Alert type="info" content={t("身份验证正文由 Meta 决定，不能自定义正文、页眉或页脚。")} />
                    <h2>{t("消息内容")}</h2>
                    <Checkbox id="field-security" checked={Boolean(advice)} disabled={locked}
                      onChange={checked => editContent(previous => ({...previous,
                        body: {addSecurityRecommendation: checked}}))}>{t("添加安全建议")}</Checkbox>
                    <div className="wa-code-expiry">
                      <Checkbox id="field-expiry" checked={Boolean(expiry)} disabled={locked}
                        onChange={checked => editContent(previous => {
                          const next = {...previous};
                          if (checked) next.footer = {codeExpirationMinutes: 1};
                          else delete next.footer;
                          return next;
                        })}>{t("添加验证码有效期")}</Checkbox>
                      {expiry && item(activeTab + ".minutes", "有效期", <InputNumber id="field-minutes"
                        value={expiry.codeExpirationMinutes} disabled={locked} suffix={t("分钟")}
                        onChange={minutes => editContent(previous => ({...previous,
                          footer: {codeExpirationMinutes: minutes}}))} />, true)}
                    </div>
                    <Divider />
                    <h2>{t("消息按钮")}</h2>
                    <Radio.Group id="field-button-type" value="copy_code" disabled={locked}
                      options={[{value: "copy_code", label: t("复制验证码")}]} />
                    <p className="sms-note">{t("客户复制验证码后，将其粘贴到你的应用中完成验证。")}</p>
                    {item(activeTab + ".buttonText", "按钮文本", <Input id="field-buttonText" value={text}
                      disabled={locked} maxLength={25} showWordLimit
                      placeholder={t("请输入按钮文本")} onChange={value => editContent(previous => ({...previous,
                        buttons: {OTP: [{type: "otp", otpType: "copy_code", buttonText: value}]}}))} />, true)}
                  </section>)}
                </div>
                <aside className="wa-preview">
                  <h2>{t("模板预览")} · {languageLabel(activeTab)}</h2>
                  <div className="wa-phone" dir={/^(ar|he|fa|ur)(_|$)/.test(activeTab) ? "rtl" : "ltr"}>
                    <div className="wa-contact">WhatsApp Business</div>
                    <div className="wa-bubble" id="wa-live-preview">
                      <TemplatePreview key={activeTab} type={values.whatsapp.templateType}
                        content={content} request={request} />
                    </div>
                  </div>
                  <p className="sms-note">{t(custom || carousel ? "预览使用变量示例，最终呈现以 WhatsApp 客户端为准。" :
                    "验证码为预览示例。固定文案仅作示意，实际内容由 Meta 根据模板语言生成。")}</p>
                </aside>
              </div> : <div className="wa-empty">{t("请先选择模板语言，再配置内容。")}</div>}
            </section>
          </Form>
          <div className="sms-actions">
            <Button id="review" type="primary" loading={busy} disabled={!ready || locked} onClick={review}>{t("提交")}</Button>
            <Button id="cancel-form" disabled={locked} onClick={() => perform(async () =>
              finish(await request("/api/cancel", {})))}>{t("取消")}</Button>
          </div>
          {confirmation && <Modal visible title={t(editing ? "确认模板修改" : "确认模板申请")} maskClosable={false}
            closable={false} footer={<>
              <Button id="cancel-submit" disabled={busy} onClick={() => setConfirmation(null)}>{t("取消")}</Button>
              <Button id="confirm-submit" type="primary" loading={busy} disabled={busy}
                onClick={() => perform(async () => {
                  if (!confirmation) return;
                  finish(await request("/api/submit", {values: confirmation.values,
                    confirmation: confirmation.token, confirmed: true}));
                })}>{t("确认并提交")}</Button>
            </>}>
            <p>{t("确认提交吗？")}</p>
            <div className="wa-modal-fields">
              {editing && <div>{t("模板 ID")}：{confirmation?.values.templateId}</div>}
              <div>{t("模板名称")}：{confirmation?.values.templateName}</div>
              <div>{t("WABA 名称")}：{wabas.find(option => option.value === confirmation?.values.whatsapp.wabaId)?.label}</div>
              <div>{t("模板语言")}：{confirmation?.values.languages.map(languageLabel).join(" / ")}</div>
            </div>
          </Modal>}
          {removing && <Modal visible title={t("删除模板语言")} maskClosable={false}
            okText={t("删除")} cancelText={t("取消")} onCancel={() => setRemoving("")}
            onOk={() => removeLanguage(removing)}>
            {t("此操作将删除当前语言的模板配置，确认删除吗？")} {languageLabel(removing)}
          </Modal>}
          {changingType && <Modal visible title={t("切换模板类型")} maskClosable={false}
            okText={t("确认")} cancelText={t("取消")} onCancel={() => setChangingType(null)}
            onOk={() => changeTemplateType(changingType)}>
            {t("切换模板类型会清空所有语言的消息内容，是否继续？")}
          </Modal>}
          {category && <Modal visible title={t("切换模板类别")} maskClosable={false}
            okText={t("确认")} cancelText={t("取消")} onCancel={() => setCategory("")}
            onOk={() => changeCategory(category, true)}>
            {t(category === "I18N_WA_UTILITY" && values.whatsapp.templateType === 2 ?
              "切换到交易相关模板将删除所有语言的优惠码按钮，确认切换吗？" :
              "切换模板类别将清空所有语言的消息内容，确认切换吗？")}
          </Modal>}
        </>}
      </main>
    </ConfigProvider>;
  }
  ReactDOM.createRoot(document.getElementById("whatsapp-root")).render(<App />);
})();
