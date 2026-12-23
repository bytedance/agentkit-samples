/* global React, arco */
import {customContent, validateCustom, TextEditor, ButtonEditor, CustomPreview,
  buttonsOf, groupFor, types, sample} from "./whatsapp_custom.jsx";
import {RichText} from "./whatsapp_text.jsx";
const {Button, Divider, Modal, Radio, Select, Upload} = arco;
const t = (...args) => window.messagingI18n.translate(...args);

function newButton(type) {
  return {type, buttonText: "", ...(type === "url" ? {urlType: "static", url: ""} :
    type === "phone_number" ? {phoneNumber: ""} : {})};
}
function newCard(settings) {
  const card = {...customContent(), header: {type: settings.headerSetting.type, example: {headerHandle: []}}};
  for (const {type} of settings.buttonSettings || []) {
    const group = groupFor(type);
    card.buttons ||= {};
    card.buttonTypeOrder ||= [];
    if (!card.buttonTypeOrder.includes(group)) card.buttonTypeOrder.push(group);
    card.buttons[group] = [...(card.buttons[group] || []), newButton(type)];
  }
  return card;
}
export function carouselContent() {
  const settings = {headerSetting: {type: "image"}, buttonSettings: [], cards: []};
  settings.cards.push(newCard(settings));
  return {...customContent(), carouselSettings: settings};
}
export function validateCarousel(content) {
  const errors = validateCustom({body: content?.body}, "I18N_WA_MKT");
  const settings = content?.carouselSettings;
  if (!settings || !["image", "video"].includes(settings.headerSetting?.type) ||
      !Array.isArray(settings.cards) || settings.cards.length < 1 || settings.cards.length > 10) {
    errors.carousel = "请配置 1 到 10 张图片或视频轮播卡片";
    return errors;
  }
  const shared = settings.buttonSettings || [];
  if (!shared.length) {
    errors.buttons = "轮播模板的每张卡片至少需要一个按钮";
  } else if (shared.length > 2 || shared.some(({type}) => !["url", "phone_number", "quick_reply"].includes(type))) {
    errors.buttons = "轮播卡片最多支持两个网址、电话或快速回复按钮";
  }
  settings.cards.forEach((card, index) => {
    const prefix = "cards." + index + ".";
    for (const [key, message] of Object.entries(validateCustom(card, "I18N_WA_MKT", {card: true}))) {
      errors[prefix + key] = message;
    }
    if (card.header?.type !== settings.headerSetting.type ||
        !Array.isArray(card.header?.example?.headerHandle) ||
        card.header.example.headerHandle.length !== 1 || !card.header.example.headerHandle[0]) {
      errors[prefix + "header"] = "请上传页眉素材";
    }
    const actual = buttonsOf(card);
    if (!actual.length) {
      errors.buttons = "轮播模板的每张卡片至少需要一个按钮";
      errors[prefix + "buttons"] = errors.buttons;
    } else if (actual.length !== shared.length || actual.some(({button}, position) => button.type !== shared[position].type)) {
      errors[prefix + "buttons"] = "所有卡片必须使用相同的按钮类型和顺序";
    }
  });
  return errors;
}

export function CarouselEditor({content, locked, item, edit, upload, language}) {
  const [pending, setPending] = React.useState(null);
  const settings = content.carouselSettings;
  const disabled = locked || Boolean(pending);
  const changeSettings = transform => edit(previous => ({...previous,
    carouselSettings: transform(previous.carouselSettings)}));
  const changeCard = (index, transform) => changeSettings(previous => ({...previous,
    cards: previous.cards.map((card, position) => position === index ? transform(card) : card)}));
  function addButton(type) {
    changeSettings(previous => {
      const cards = previous.cards.map(card => {
        const group = groupFor(type);
        return {...card, buttonTypeOrder: (card.buttonTypeOrder || []).includes(group) ? card.buttonTypeOrder :
          [...(card.buttonTypeOrder || []), group],
        buttons: {...card.buttons, [group]: [...(card.buttons?.[group] || []), newButton(type)]}};
      });
      return {...previous, cards, buttonSettings: buttonsOf(cards[0]).map(({button}) => ({type: button.type}))};
    });
  }
  function applyPending() {
    changeSettings(previous => {
      if (pending.kind === "header") return {...previous, headerSetting: {type: pending.type},
        cards: previous.cards.map(card => ({...card, header: {type: pending.type, example: {headerHandle: []}}}))};
      if (pending.kind === "card") return {...previous,
        cards: previous.cards.filter((_, index) => index !== pending.index)};
      const cards = previous.cards.map(card => {
        const buttons = {...card.buttons,
          [pending.group]: card.buttons[pending.group].filter((_, index) => index !== pending.index)};
        if (!buttons[pending.group].length) delete buttons[pending.group];
        const order = card.buttonTypeOrder.filter(group => buttons[group]);
        const next = {...card};
        if (order.length) Object.assign(next, {buttons, buttonTypeOrder: order});
        else { delete next.buttons; delete next.buttonTypeOrder; }
        return next;
      });
      return {...previous, cards, buttonSettings: buttonsOf(cards[0]).map(({button}) => ({type: button.type}))};
    });
    setPending(null);
  }
  return <section id="wa-carousel-editor">
    <h2>{t("消息内容")}</h2>
    <TextEditor part={content.body} field="body" exampleKey="bodyText" maximum={1024} limit={10}
      label="正文" locked={disabled} item={item} warning language={language}
      change={body => edit(previous => ({...previous, body}))} />
    <Divider />
    <h2>{t("轮播卡片")}</h2>
    {item("carousel", "卡片素材类型", <div id="field-carousel-header"><Radio.Group
      value={settings.headerSetting.type} disabled={disabled}
      options={[{value: "image", label: t("图片")}, {value: "video", label: t("视频")}]}
      onChange={type => { if (type !== settings.headerSetting.type) setPending({kind: "header", type}); }} /></div>, true)}
    <p className="sms-note">{t("同一语言的卡片共用素材类型和按钮结构，卡片内容独立配置。")}</p>
    <div className="wa-carousel-buttons">
      <h2>{t("消息按钮")}</h2>
      {buttonsOf(settings.cards[0]).map(({group, index, button}) => <div className="wa-button-heading" key={group + index}>
        <strong>{t(types[button.type])}</strong>
        <Button id={"remove-carousel-button-" + group + "-" + index} size="small" type="text" status="danger"
          disabled={disabled} onClick={() => setPending({kind: "button", group, index})}>{t("删除")}</Button>
      </div>)}
      {item("buttons", "添加按钮", <Select id="field-add-carousel-button" value={undefined}
        placeholder={t("选择按钮类型")} disabled={disabled || (settings.buttonSettings || []).length >= 2}
        onChange={addButton} options={["url", "phone_number", "quick_reply"].map(type =>
          ({value: type, label: t(types[type])}))} />)}
      <p className="sms-note">{t("轮播模板的每张卡片至少需要一个按钮")}</p>
      <p className="sms-note">{t("轮播卡片最多支持两个网址、电话或快速回复按钮")}</p>
    </div>
    {settings.cards.map((card, index) => {
      const prefix = "cards." + index;
      const cardItem = (key, ...args) => item(key.startsWith(prefix) ? key : prefix + "." + key, ...args);
      const type = settings.headerSetting.type;
      return <div className="wa-carousel-card-editor" key={language + index}>
        <div className="wa-button-heading"><strong>{t("卡片")} {index + 1}</strong>
          <Button id={"remove-card-" + index} type="text" status="danger" size="small"
            disabled={disabled || settings.cards.length === 1}
            onClick={() => setPending({kind: "card", index})}>{t("删除")}</Button></div>
        {cardItem("header", "页眉素材", <Upload id={"field-" + prefix + "-media"} key={language + type}
          disabled={disabled} limit={1} accept={type === "image" ? ".jpg,.jpeg,.png" : ".mp4"}
          fileList={card.header.example?.headerHandle?.[0] ?
            [{uid: "header", name: t("已上传页眉素材"), status: "done"}] : []}
          customRequest={options => upload(options, language, type, card)}
          onRemove={() => { changeCard(index, previous => ({...previous,
            header: {type, example: {headerHandle: []}}})); return true; }}
          tip={t("支持 JPG、PNG、MP4，单个文件不超过 8 MB")}
        ><Button disabled={disabled}>{t("上传素材")}</Button></Upload>, true)}
        <TextEditor part={card.body} field={prefix + ".body"} exampleKey="bodyText" maximum={160} limit={20}
          label="卡片正文" locked={disabled} item={cardItem} formatting={false} language={language}
          change={body => changeCard(index, previous => ({...previous, body}))} />
        {buttonsOf(card).map(({group, index: buttonIndex, button}) => <ButtonEditor
          key={group + buttonIndex} button={button} prefix={prefix + "." + group + "." + buttonIndex}
          locked={disabled} item={cardItem} change={transform => changeCard(index, previous => ({
            ...previous, buttons: {...previous.buttons, [group]: previous.buttons[group].map((value, position) =>
              position === buttonIndex ? transform(value) : value)}}))} />)}
      </div>;
    })}
    <Button id="add-carousel-card" type="outline" long disabled={disabled || settings.cards.length >= 10}
      onClick={() => changeSettings(previous => ({...previous, cards: [...previous.cards, newCard(previous)]}))}>
      {t("添加卡片")} ({settings.cards.length}/10)</Button>
    {pending && <Modal visible title={t("确认修改轮播卡片")} maskClosable={false}
      okText={t("确认")} cancelText={t("取消")} onOk={applyPending} onCancel={() => setPending(null)}>
      {t(pending.kind === "header" ? "切换素材类型会清空所有卡片的已上传素材，正文和按钮内容将保留。" :
        pending.kind === "button" ? "删除该按钮会同步删除所有卡片中对应的按钮内容。" : "删除后，该卡片的内容和素材将被移除。")}
    </Modal>}
  </section>;
}

export function CarouselPreview({content, request, readOnly = false}) {
  const scroller = React.useRef(null);
  const cards = content?.carouselSettings?.cards || [];
  return <>
    <div><RichText text={sample(content?.body, "bodyText")} /></div>
    <div className="wa-carousel-preview" ref={scroller}>
      {cards.map((card, index) => <div className="wa-carousel-preview-card" key={index}>
        <CustomPreview content={card} request={request} readOnly={readOnly} />
      </div>)}
    </div>
    {cards.length > 1 && <div className="wa-carousel-navigation">
      <Button size="mini" type="text" aria-label={t("上一张卡片")}
        onClick={() => scroller.current?.scrollBy({left: -240, behavior: "smooth"})}>‹</Button>
      <span>{t("轮播卡片")} · {cards.length}</span>
      <Button size="mini" type="text" aria-label={t("下一张卡片")}
        onClick={() => scroller.current?.scrollBy({left: 240, behavior: "smooth"})}>›</Button>
    </div>}
  </>;
}
