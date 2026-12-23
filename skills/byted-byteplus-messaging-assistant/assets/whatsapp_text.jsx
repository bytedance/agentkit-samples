/* global React, arco */
import {Marked} from "marked";
import EmojiPicker from "emoji-picker-react";
import {EditorIcon} from "./whatsapp_icons.jsx";
const {Button, Modal, Tooltip} = arco;
const t = (...args) => window.messagingI18n.translate(...args);
const emojiCategories = [
  ["suggested", "最近使用"], ["smileys_people", "表情与人物"], ["animals_nature", "动物与自然"],
  ["food_drink", "食物与饮料"], ["travel_places", "旅行与地点"], ["activities", "活动"],
  ["objects", "物品"], ["symbols", "符号"], ["flags", "旗帜"],
];
const parser = new Marked({gfm: true, breaks: true});
// 使用成熟解析器的扩展点识别 WhatsApp 的单字符格式，原始文本不参与 HTML 注入。
for (const [name, marker, tag] of [["bold", "*", "strong"], ["italic", "_", "em"], ["strike", "~", "del"]]) {
  parser.use({extensions: [{
    name, level: "inline", start: source => source.indexOf(marker),
    tokenizer(source) {
      const escaped = "\\" + marker;
      const match = new RegExp("^" + escaped + "([^\\n" + escaped + "]+)" + escaped).exec(source);
      if (match) return {type: name, raw: match[0], tag, tokens: this.lexer.inlineTokens(match[1])};
    },
  }]});
}
function nodes(tokens) {
  return tokens.map((token, index) => {
    const children = token.tokens ? nodes(token.tokens) : token.text ?? token.raw;
    if (token.tag) return React.createElement(token.tag, {key: index}, children);
    if (token.type === "strong") return <strong key={index}>{children}</strong>;
    if (token.type === "em") return <em key={index}>{children}</em>;
    if (token.type === "del") return <del key={index}>{children}</del>;
    if (token.type === "codespan" || token.type === "code") return <code key={index}>{token.text}</code>;
    if (token.type === "br") return <br key={index} />;
    // 链接、图片和原始 HTML 只展示输入文本，预览不执行客户内容。
    if (["html", "image", "link"].includes(token.type)) return <React.Fragment key={index}>{token.raw}</React.Fragment>;
    return <React.Fragment key={index}>{children}</React.Fragment>;
  });
}
export function RichText({text}) {
  return <span className="wa-rich-text">{nodes(parser.lexer(text || ""))}</span>;
}
export function TextTools({field, locked, insert}) {
  const [emojiOpen, setEmojiOpen] = React.useState(false);
  return <>
    {field === "body" && <>
      <Tooltip content={t("表情")}>
        <Button id="insert-emoji" className="wa-format-button" type="text" size="small" disabled={locked}
          aria-label={t("表情")} icon={<EditorIcon name="face" />}
          onMouseDown={event => event.preventDefault()} onClick={() => setEmojiOpen(true)} />
      </Tooltip>
      {[["bold", "*", "加粗"], ["italic", "_", "斜体"], ["strike", "~", "删除线"],
        ["code", "```", "等宽字体"]].map(([name, marker, label]) =>
        <Tooltip key={name} content={t(label)}>
          <Button id={"format-" + name} className="wa-format-button" type="text" size="small" disabled={locked}
            aria-label={t(label)} icon={<EditorIcon name={name} />}
            onMouseDown={event => event.preventDefault()} onClick={() => insert(marker, true)} />
        </Tooltip>)}
      {emojiOpen && <Modal visible title={t("表情")} footer={null} style={{width: 348}}
        onCancel={() => setEmojiOpen(false)}>
        <EmojiPicker emojiStyle="native" lazyLoadEmojis width={300} height={360}
          categories={emojiCategories.map(([category, name]) => ({category, name: t(name)}))}
          skinTonesDisabled previewConfig={{showPreview: false}} searchPlaceHolder={t("搜索表情")}
          onEmojiClick={data => { insert(data.emoji); setEmojiOpen(false); }} />
      </Modal>}
    </>}
  </>;
}
