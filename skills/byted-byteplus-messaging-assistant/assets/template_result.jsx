/* global React, arco */
const t = (...args) => window.messagingI18n.translate(...args);
const identifier = value => ((typeof value === "string" && value.length > 0) ||
  Number.isSafeInteger(value)) ? String(value) : "";

// 仅用回查列表中精确对应申请的唯一记录展示审核结果，不能以名称或提交响应推断。
export function reviewLabel(result, values, editing) {
  const verification = result.verification;
  if (editing || result.status !== "accepted" || verification?.status !== "queried" ||
      verification.action !== "GetChannelTemplateList" || !verification.request_id ||
      !Array.isArray(verification.result?.list)) return "result_review_unavailable";
  const applyId = identifier(result.result?.applyId);
  if (!applyId) return "result_review_unavailable";
  const matches = verification.result.list.filter(row => row && typeof row === "object" &&
    identifier(row.applyId) === applyId);
  if (matches.length !== 1) return "result_review_unavailable";
  const row = matches[0];
  if (["subAccount", "category"].some(key => row[key] !== undefined &&
      row[key] !== (key === "category" ? values.whatsapp ? "WA" : "SMS" : values[key])) ||
      row.name !== undefined && row.name !== values.templateName) return "result_review_unavailable";
  // 复用已核验的列表状态语义；其他数值仍保留为未获取，不猜测审核阶段。
  return row.status === 2 ? "viewer_rejected" :
    row.status === 3 ? "viewer_approved" : "result_review_unavailable";
}

// TemplateResult 将终态展示与已结束的本地表单生命周期分离，不再发起业务请求。
export function TemplateResult({result, values, group, editing = false, languageLabel}) {
  const {Button} = arco;
  const [copyStatus, setCopyStatus] = React.useState("");
  const [completed, setCompleted] = React.useState(false);
  const cancelled = result.status === "cancelled";
  const accepted = result.status === "accepted";
  const unknown = !accepted && !cancelled;
  const rows = [
    ["模板名称", values.templateName],
    ["消息组", group?.label || values.subAccount],
    ...(values.whatsapp ? [
      ["模板类型", t(values.whatsapp.templateType === 3 ? "轮播模板" :
        values.whatsapp.templateType === 2 ? "自定义模板" : "viewer_fixed")],
      ["模板语言", (values.languages || []).map(languageLabel).join(
        window.messagingI18n.getLocale() === "en" ? ", " : "、")],
    ] : []),
  ];
  const details = [
    ["result_application_id", identifier(result.result?.applyId)],
    ["viewer_template_id", identifier(values.templateId)],
    ["result_request_id", identifier(result.request_id || result.error?.request_id)],
    ["result_confirmation_id", identifier(result.confirmation)],
    ["result_error_code", identifier(result.error?.code)],
  ].filter(([, value]) => value);
  async function copy() {
    try {
      await navigator.clipboard.writeText(details.map(([label, value]) => t(label) + ": " + value).join("\n"));
      setCopyStatus("result_copied");
    } catch (_) {
      setCopyStatus("result_copy_failed");
    }
  }
  return <section className={"sms-result template-result" + (unknown ? " is-unknown" : "")}
    aria-labelledby="template-result-title">
    <div className="template-result-heading" role="status">
      <span className="template-result-icon" aria-hidden="true">{unknown ? "!" : cancelled ? "–" : "✓"}</span>
      <div>
        <h2 id="template-result-title">{t(cancelled ? "result_cancelled" : unknown ?
          "result_unknown" : editing ? "result_edit_submitted" : "result_submitted")}</h2>
        <p>{t(cancelled ? "已取消，表单已结束。" : unknown ? editing ?
          "提交结果暂未确认，请先查询原模板状态，避免重复提交。" :
          "提交结果暂未确认，请先查询原申请状态，避免重复提交。" : "result_submission_note")}</p>
      </div>
    </div>
    {!cancelled && <>
      <dl className="template-result-fields">
        {rows.filter(([, value]) => value).map(([label, value]) =>
          <div key={label}><dt>{t(label)}</dt><dd>{value}</dd></div>)}
        {accepted && <div><dt>{t("result_review_status")}</dt>
          <dd><span className="template-result-status">{t(reviewLabel(result, values, editing))}</span></dd></div>}
      </dl>
      <div className="template-result-next">
        <strong>{t("result_next_step")}</strong>
        <p>{t(unknown ? "result_unknown_next" : "result_query_next")}</p>
      </div>
      {details.length > 0 && <details className="template-result-details">
        <summary>{t("result_technical_details")}</summary>
        <dl>{details.map(([label, value]) =>
          <div key={label}><dt>{t(label)}</dt><dd>{value}</dd></div>)}</dl>
        <Button size="small" onClick={copy}>{t("result_copy_details")}</Button>
        <span className="template-result-copy" role="status">{copyStatus && t(copyStatus)}</span>
      </details>}
    </>}
    <div className="template-result-footer">
      <Button id="result-done" type="primary" disabled={completed} onClick={() => {
        setCompleted(true);
        window.close();
      }}>{t("result_done")}</Button>
      <span role="status">{t(completed ? "result_close_page" : "result_return_to_chat")}</span>
    </div>
  </section>;
}
