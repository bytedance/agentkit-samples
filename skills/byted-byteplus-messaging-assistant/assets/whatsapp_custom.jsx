/* global React, arco */
import {RichText, TextTools} from "./whatsapp_text.jsx";
import {VariableTools} from "./whatsapp_variables.jsx";
const {Button, Divider, Input, Modal, Radio, Select, Upload} = arco;
const t = (...args) => window.messagingI18n.translate(...args);
export const customContent = () => ({body: {content: "", example: {bodyText: []}}});
export const variables = text => [...new Set([...((text || "").matchAll(/\{\{([1-9][0-9]*)\}\}/g))]
  .map(match => Number(match[1])))].sort((a, b) => a - b);
export const length = text => (text || "").replace(/\{\{[1-9][0-9]*\}\}/g, "x").length;
const bodyWarning = text => {
  const value = text || "";
  const count = [...value.matchAll(/\{\{[1-9][0-9]*\}\}/g)].length;
  const words = value.replace(/\{\{[1-9][0-9]*\}\}/g, "").split(/\s+/).length;
  return words < count * 3 ? "包含的变量参数过多。您必须减少变量参数或增加消息长度" : "";
};
export const types = {url: "访问网站", phone_number: "拨打电话", copy_code: "复制优惠码", quick_reply: "快速回复"};
export const groupFor = type => type === "quick_reply" ? "QUICK_REPLY" : "CALL_TO_ACTION";
export const buttonsOf = content => (content?.buttonTypeOrder || [])
  .flatMap(group => (content.buttons?.[group] || []).map((button, index) => ({group, index, button})));
export const sample = (part, key) => (part?.content || "").replace(/\{\{([1-9][0-9]*)\}\}/g,
  (match, index) => part?.example?.[key]?.[Number(index) - 1] || match);

export function validateCustom(content, channel, {card = false} = {}) {
  const errors = {};
  function text(part, key, max, limit, field) {
    const value = part?.content || "", ids = variables(value);
    const remainder = value.replace(/\{\{[1-9][0-9]*\}\}/g, "x");
    if (!value || length(value) > max || ids.length > limit ||
        (field === "header" && [...value.matchAll(/\{\{[1-9][0-9]*\}\}/g)].length > 1) ||
        ids.some((id, index) => id !== index + 1) || remainder.includes("{{") || remainder.includes("}}")) {
      errors[field] = field === "body" ? (card ? "卡片正文必填，最多 160 字符，支持连续编号的 20 个变量" :
        "正文必填，最多 1024 字符，支持连续编号的 10 个变量") :
        "页眉文本必填，最多 60 字符，支持 1 个变量";
    }
    const examples = part?.example?.[key] || [];
    if (examples.length !== ids.length || ids.some(id => !examples[id - 1])) {
      errors[field + "Examples"] = "请填写每个变量的示例，编号从 1 开始且连续";
    }
  }
  text(content?.body, "bodyText", card ? 160 : 1024, card ? 20 : 10, "body");
  if (content?.header?.type === "text") text(content.header, "headerText", 60, 1, "header");
  else if (content?.header && !content.header.example?.headerHandle) errors.header = "请上传页眉素材";
  if (content?.footer && (!content.footer.content || content.footer.content.length > 60 ||
      /\{\{|\}\}/.test(content.footer.content))) errors.footer = "页脚最多 60 字符，不支持变量";
  const all = buttonsOf(content), names = new Set(), counts = {};
  const validUrl = value => {
    try { const parsed = new URL(value); return ["https:", "http:"].includes(parsed.protocol) && parsed.hostname &&
      value.length <= 2000 && !/\{\{|\}\}/.test(value); } catch { return false; }
  };
  for (const {group, index, button} of all) {
    const field = group + "." + index;
    if (!button.buttonText || button.buttonText.length > 25 || (!card && names.has(button.buttonText))) {
      errors[field + ".buttonText"] = card ? "按钮文本必填，最多 25 个字符" :
        "按钮文本必填，最多 25 个字符，且不能重复";
    }
    names.add(button.buttonText);
    counts[button.type] = (counts[button.type] || 0) + 1;
    if (button.type === "phone_number" && !/^\+?[0-9]+$/.test(button.phoneNumber || "")) {
      errors[field + ".phoneNumber"] = "请输入数字手机号，可包含开头的加号";
    }
    if (button.type === "copy_code" && (!button.offerCode || button.offerCode.length > 15)) {
      errors[field + ".offerCode"] = "优惠码必填，最多 15 字符";
    }
    if (button.type === "copy_code" && channel === "I18N_WA_UTILITY") {
      errors.buttons = "交易相关模板不支持优惠码按钮";
    }
    if (button.type === "url") {
      if (!validUrl(button.url)) errors[field + ".url"] = "请输入有效的 HTTP 或 HTTPS 网址，最多 2000 字符";
      if (button.urlType === "dynamic" && !validUrl(button.example?.buttonHandle?.[0])) {
        errors[field + ".example"] = "请填写完整的示例网址";
      }
    }
  }
  if (card && (all.length > 2 || all.some(({button}) => !["url", "phone_number", "quick_reply"].includes(button.type)))) {
    errors.buttons = "轮播卡片最多支持两个网址、电话或快速回复按钮";
  } else if (!card && (all.length > 10 || counts.url > 2 || counts.phone_number > 1 || counts.copy_code > 1)) {
    errors.buttons = "最多 10 个按钮，其中网址 2 个、电话 1 个、优惠码 1 个";
  }
  return errors;
}

export function TextEditor({part, field, exampleKey, maximum, limit, label, locked, item, change,
  language, formatting = true, warning = false, allowReuse = true}) {
    const key = exampleKey;
    function changeText(value) {
    const previous = part || {};
    const ids = variables(value);
    change({...previous, content: value, example: {
      [key]: Array.from({length: Math.min(ids.at(-1) || 0, limit)},
        (_, index) => previous.example?.[key]?.[index] || ""),
    }});
  }
    const value = part?.content || "", ids = variables(value);
    function insert(text, wrap = false) {
      const input = document.getElementById("field-" + field);
      const start = input?.selectionStart ?? value.length, end = input?.selectionEnd ?? start;
      const inserted = wrap ? text + value.slice(start, end) + text : text;
      changeText(value.slice(0, start) + inserted + value.slice(end));
      requestAnimationFrame(() => {
        input?.focus();
        input?.setSelectionRange(start + (wrap ? text.length : inserted.length),
          wrap ? end + text.length : start + inserted.length);
      });
    }
    function remove(id) {
      const examples = [...(part?.example?.[key] || [])];
      examples.splice(id - 1, 1);
      const next = value.replace(/\{\{([1-9][0-9]*)\}\}/g, (match, number) =>
        Number(number) === id ? "" : Number(number) > id ? "{{" + (Number(number) - 1) + "}}" : match);
      change({...part, content: next, example: {[key]: examples}});
    }
    return <>
      {item(field, label, <Input.TextArea id={"field-" + field} value={part?.content || ""}
        autoSize={{minRows: maximum === 1024 ? 5 : 2, maxRows: 12}} disabled={locked}
        onChange={changeText} />, true, warning ? bodyWarning(part?.content) : "")}
      <div className="wa-text-tools">
        <span className="sms-note">{length(part?.content)} / {maximum}</span>
        <div className="wa-text-actions">
          {formatting && <TextTools key={language + field} field={field} locked={locked} insert={insert} />}
          <VariableTools key={"variables-" + language + field} field={field} ids={ids} limit={limit}
            locked={locked} allowReuse={allowReuse} insert={insert} remove={remove} />
        </div>
      </div>
      {variables(part?.content).slice(0, limit).map(id => <React.Fragment key={id}>{item(field + "Examples", t("变量示例") + " {{" + id + "}}",
        <Input id={"field-" + field + "-example-" + id} disabled={locked}
          value={part?.example?.[key]?.[id - 1] || ""} onChange={value => {
            const examples = [...(part?.example?.[key] || [])];
            examples[id - 1] = value;
            change({...part, example: {[key]: examples}});
          }} />, true)}</React.Fragment>)}
    </>;
}

export function CustomEditor({content, channel, locked, item, edit, upload, language}) {
  const headerType = content.header?.type || "none";
  const all = buttonsOf(content);
  const changePart = (field, value) => edit(previous => {
    const next = {...previous};
    if (value === undefined) delete next[field];
    else next[field] = value;
    return next;
  });
  const textEditor = (field, key, maximum, limit, label) => <TextEditor part={content[field]}
    field={field} exampleKey={key} maximum={maximum} limit={limit} label={label} locked={locked}
    item={item} change={value => changePart(field, value)} language={language}
    warning={field === "body"} allowReuse={field === "body"} />;
  function changeButton(group, index, transform) {
    edit(previous => ({...previous, buttons: {...previous.buttons,
      [group]: previous.buttons[group].map((button, position) => position === index ? transform(button) : button)}}));
  }
  function removeButton(group, index) {
    edit(previous => {
      const buttons = {...previous.buttons, [group]: previous.buttons[group].filter((_, position) => position !== index)};
      if (!buttons[group].length) delete buttons[group];
      const order = previous.buttonTypeOrder.filter(key => buttons[key]);
      const next = {...previous, buttons, buttonTypeOrder: order};
      if (!order.length) { delete next.buttons; delete next.buttonTypeOrder; }
      return next;
    });
  }
  function addButton(type) {
    const group = groupFor(type);
    const button = {type, buttonText: type === "copy_code" ? t("复制优惠码") : ""};
    if (type === "url") Object.assign(button, {urlType: "static", url: ""});
    if (type === "phone_number") button.phoneNumber = "";
    if (type === "copy_code") button.offerCode = "";
    edit(previous => ({...previous,
      buttonTypeOrder: (previous.buttonTypeOrder || []).includes(group) ? previous.buttonTypeOrder :
        [...(previous.buttonTypeOrder || []), group],
      buttons: {...previous.buttons, [group]: [...(previous.buttons?.[group] || []), button]}}));
  }
  return <section id="wa-custom-editor">
    <h2>{t("消息内容")}</h2>
    {item("headerType", "页眉类型", <Select id="field-headerType" value={headerType} disabled={locked}
      options={[["none", "无"], ["text", "文字"], ["image", "图片"], ["video", "视频"], ["document", "文档"]]
        .map(([value, label]) => ({value, label: t(label)}))}
      onChange={type => changePart("header", type === "none" ? undefined :
        type === "text" ? {type, content: "", example: {headerText: []}} : {type, example: {headerHandle: ""}})} />)}
    {headerType === "text" && textEditor("header", "headerText", 60, 1, "页眉文本")}
    {["image", "video", "document"].includes(headerType) && item("header", "页眉素材",
      <Upload key={language + headerType} id="field-media" disabled={locked} limit={1}
        accept={{image: ".jpg,.jpeg,.png", video: ".mp4", document: ".pdf"}[headerType]}
        fileList={content.header.example?.headerHandle ? [{uid: "header", name: t("已上传页眉素材"), status: "done"}] : []}
        customRequest={options => upload(options, language, headerType)}
        onRemove={() => { changePart("header", {type: headerType, example: {headerHandle: ""}}); return true; }}
        tip={t("支持 JPG、PNG、MP4 或 PDF，单个文件不超过 8 MB")}
      ><Button disabled={locked}>{t("上传素材")}</Button></Upload>, true)}
    {textEditor("body", "bodyText", 1024, 10, "正文")}
    {item("footer", "页脚", <Input id="field-footer" value={content.footer?.content || ""}
      maxLength={60} showWordLimit disabled={locked}
      onChange={value => changePart("footer", value ? {content: value} : undefined)} />)}
    <Divider />
    <h2>{t("消息按钮")}</h2>
    {all.map(({group, index, button}) => <ButtonEditor key={group + index} button={button}
      prefix={group + "." + index} locked={locked} item={item}
      change={transform => changeButton(group, index, transform)} remove={() => removeButton(group, index)} />)}
    {item("buttons", "添加按钮", <Select id="field-add-button" value={undefined} disabled={locked || all.length >= 10}
      placeholder={t("选择按钮类型")} onChange={addButton} options={Object.entries(types)
        .filter(([type]) => type !== "copy_code" || channel === "I18N_WA_MKT").map(([type, label]) => ({
          value: type, label: t(label), disabled: all.filter(item => item.button.type === type).length >=
            ({url: 2, phone_number: 1, copy_code: 1}[type] || 10),
        }))} />)}
    <p className="sms-note">{t("最多 10 个按钮，其中网址 2 个、电话 1 个、优惠码 1 个")}</p>
  </section>;
}

export function ButtonEditor({button, prefix, locked, item, change, remove}) {
      const control = (field, label, maximum) => item(prefix + "." + field, label,
        <Input id={"field-" + prefix + "." + field} disabled={locked}
          value={button[field] || ""} maxLength={maximum} showWordLimit
          onChange={value => change(previous => ({...previous, [field]: value}))} />, true);
      return <div className="wa-button-editor">
        <div className="wa-button-heading"><strong>{t(types[button.type])}</strong>
          {remove && <Button size="small" status="danger" type="text" disabled={locked}
            onClick={remove}>{t("删除")}</Button>}</div>
        {button.type === "copy_code" ? <p>{t("复制优惠码")} · {button.buttonText}</p> :
          control("buttonText", "按钮文本", 25)}
        {button.type === "phone_number" && control("phoneNumber", "电话号码", undefined)}
        {button.type === "copy_code" && control("offerCode", "优惠码", 15)}
        {button.type === "url" && <>
          {item(prefix + ".urlType", "网址类型", <div id={"field-" + prefix + ".urlType"}><Radio.Group
            value={button.urlType} disabled={locked} options={[{value: "static", label: t("静态")},
              {value: "dynamic", label: t("动态")}]} onChange={value => change(previous => {
                const next = {...previous, urlType: value};
                if (value === "dynamic") next.example = {buttonHandle: [""]};
                else delete next.example;
                return next;
              })} /></div>)}
          {item(prefix + ".url", "网址", <Input id={"field-" + prefix + ".url"} value={button.url || ""}
            disabled={locked} maxLength={2000} showWordLimit suffix={button.urlType === "dynamic" ? "{{1}}" : undefined}
            onChange={value => change(previous => ({...previous, url: value}))} />, true)}
          {button.urlType === "dynamic" && item(prefix + ".example", "示例网址",
            <Input id={"field-" + prefix + ".example"} value={button.example?.buttonHandle?.[0] || ""}
              disabled={locked} maxLength={2000} onChange={value => change(
                previous => ({...previous, example: {buttonHandle: [value]}}))} />, true)}
        </>}
      </div>;
}

export function CustomPreview({content, request, readOnly = false}) {
  const header = content?.header;
  const rawHandle = header?.example?.headerHandle;
  const handle = Array.isArray(rawHandle) ? rawHandle[0] : rawHandle;
  const [media, setMedia] = React.useState(null);
  const [showButtons, setShowButtons] = React.useState(false);
  React.useEffect(() => {
    let active = true;
    setMedia(null);
    if (handle) request("/api/whatsapp-media-preview", {fileName: handle}).then(result => {
      if (active) setMedia({handle, url: result.url});
    }).catch(() => { if (active) setMedia({handle, failed: true}); });
    return () => { active = false; };
  }, [handle]);
  const url = media?.handle === handle ? media?.url : "";
  const buttons = buttonsOf(content);
  const previewButton = ({group, index, button}) =>
    <div className="wa-copy-button" key={group + index}>{button.buttonText || t(types[button.type])}</div>;
  return <>
    {header?.type === "text" && <strong><RichText text={sample(header, "headerText")} /></strong>}
    {header && header.type !== "text" && <div className="wa-media-preview">
      {t({image: "图片", video: "视频", document: "文档"}[header.type])} ·
      {t(handle ? "已上传页眉素材" : readOnly ? "viewer_media_missing" : "请上传页眉素材")}
      {url && header.type === "image" && <img src={url} alt={t("页眉素材")} referrerPolicy="no-referrer"
        onError={() => setMedia({handle, failed: true})} />}
      {url && header.type === "video" && <video src={url} controls preload="metadata"
        onError={() => setMedia({handle, failed: true})} />}
      {url && header.type === "document" && <a href={url} target="_blank" rel="noreferrer">{t("查看文档")}</a>}
      {media?.handle === handle && media?.failed &&
        <p>{t(readOnly ? "viewer_media_unavailable" : "素材预览暂不可用，不影响模板提交")}</p>}
    </div>}
    <div><RichText text={sample(content?.body, "bodyText")} /></div>
    {content?.footer && <div className="wa-footer">{content.footer.content}</div>}
    {buttons.slice(0, 2).map(previewButton)}
    {buttons.length > 2 && <div className="wa-copy-button">
      <Button id="preview-all-buttons" className="wa-all-options-button" type="text"
        onClick={() => setShowButtons(true)}>See all options</Button>
    </div>}
    {showButtons && <Modal visible title={t("查看所有选项")} footer={null}
      onCancel={() => setShowButtons(false)}>{buttons.map(previewButton)}</Modal>}
  </>;
}
