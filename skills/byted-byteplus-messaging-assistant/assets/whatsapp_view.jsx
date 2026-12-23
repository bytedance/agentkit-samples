/* global React, ReactDOM, arco */
import {TemplatePreview} from "./whatsapp_preview.jsx";
import {arcoLocale} from "./arco_locale.js";

(() => {
  const {useEffect, useRef, useState} = React;
  const {Alert, Button, ConfigProvider, Descriptions, Radio, Tabs} = arco;
  const i18n = window.messagingI18n, t = i18n.translate;
  const token = location.hash.slice(1);
  async function request(path, body) {
    const response = await fetch(path, {
      headers: {"X-Messaging-Context": token,
        ...(body === undefined ? {} : {"Content-Type": "application/json"})},
      ...(body === undefined ? {} : {method: "POST", body: JSON.stringify(body)}),
    });
    const data = await response.json();
    if (!response.ok || !data.success) {
      const info = data.error || {};
      throw new Error((info.message || t("viewer_load_failed")) +
        (info.code ? " (" + info.code + ")" : "") +
        (info.request_id ? " Request ID: " + info.request_id : ""));
    }
    return data.result ?? data.state;
  }
  function App() {
    const [values, setValues] = useState(null);
    const [locale, setLocale] = useState("en"), [language, setLanguage] = useState("");
    const [notice, setNotice] = useState(""), [busy, setBusy] = useState(false);
    const [closed, setClosed] = useState(false);
    const finished = useRef(false), active = useRef(true);
    useEffect(() => {
      let mounted = true;
      request("/api/state").then(data => {
        if (!mounted) return;
        if (data.kind !== "whatsapp-template-view" || data.read_only !== true) {
          throw new Error(t("viewer_entry_required"));
        }
        const original = Object.fromEntries(data.fields.map(field => [field.name, field.value]));
        setLocale(i18n.setLocale(data.language));
        setValues(original);
        setLanguage(original.languages[0]);
      }).catch(error => { if (mounted) setNotice(error.message); });
      const activity = () => { active.current = true; };
      document.addEventListener("pointerdown", activity);
      document.addEventListener("keydown", activity);
      const timer = setInterval(() => {
        if (finished.current) return;
        request("/api/heartbeat", {active: active.current}).catch(() => {});
        active.current = false;
      }, 15000);
      return () => {
        mounted = false;
        clearInterval(timer);
        document.removeEventListener("pointerdown", activity);
        document.removeEventListener("keydown", activity);
      };
    }, []);
    async function close() {
      if (busy || finished.current) return;
      setBusy(true);
      try {
        await request("/api/cancel", {});
        finished.current = true;
        setClosed(true);
      } catch (error) { setNotice(error.message); }
      finally { setBusy(false); }
    }
    const type = values?.whatsapp.templateType;
    const category = {I18N_WA_AUTH: "viewer_auth", I18N_WA_MKT: "viewer_marketing",
      I18N_WA_UTILITY: "viewer_utility"}[values?.channelType];
    return <ConfigProvider locale={arcoLocale(locale)}>
      <main className="sms-page wa-page wa-view-page">
        <header className="sms-header-bar">
          <div><h1>{t("viewer_title")}</h1><p>{t("viewer_read_only")}</p></div>
          <div id="page-locale" role="group" aria-label="Language">
            <Radio.Group value={locale} type="button"
              onChange={next => setLocale(i18n.setLocale(next))}
              options={[{label: "English", value: "en"}, {label: "中文", value: "zh-CN"}]} />
          </div>
        </header>
        {notice && <Alert id="wa-notice" type="error" content={notice} />}
        {closed ? <Alert id="viewer-closed" type="success" content={t("viewer_closed")} /> :
          values && <section>
            <Descriptions column={2} data={[
              {label: t("viewer_name"), value: values.templateName ?? "—"},
              {label: t("viewer_record_id"), value: String(values.id)},
              {label: t("viewer_template_id"), value: values.templateId ?? "—"},
              {label: t("viewer_group"), value: values.subAccount},
              {label: "WABA ID", value: values.whatsapp.wabaId ?? "—"},
              {label: t("viewer_category"), value: t(category)},
              {label: t("viewer_type"), value: t({1: "viewer_fixed", 2: "viewer_custom",
                3: "viewer_carousel"}[type])},
            ]} />
            <Tabs id="viewer-languages" activeTab={language} onChange={setLanguage}>
              {values.languages.map(code => <Tabs.TabPane key={code} title={code} />)}
            </Tabs>
            <aside className="wa-preview wa-view-preview">
              <h2>{t("viewer_preview")} · {language}</h2>
              <div className="wa-phone" dir={/^(ar|he|fa|ur)(_|$)/.test(language) ? "rtl" : "ltr"}>
                <div className="wa-contact">WhatsApp Business</div>
                <div className="wa-bubble" id="wa-live-preview">
                  <TemplatePreview key={language} type={type}
                    content={values.whatsapp.templateContent[language]} request={request} readOnly />
                </div>
              </div>
              <p className="sms-note">{t(type === 1 ? "viewer_fixed_note" : "viewer_example_note")}</p>
            </aside>
          </section>}
        {!closed && <div className="sms-actions">
          <Button id="close-viewer" loading={busy} onClick={close}>{t("viewer_close")}</Button>
        </div>}
      </main>
    </ConfigProvider>;
  }
  ReactDOM.createRoot(document.getElementById("whatsapp-root")).render(<App />);
})();
