/* global window */
import chinese from "./locales/zh-CN.json";
import english from "./locales/en.json";

// 仅页面文案使用此查找函数，业务内容、资源名称和服务端原始诊断不能经过翻译。
let locale = "en";
const bindings = new Map();
const aliases = new Map();
for (const catalog of [chinese, english]) {
  for (const [key, value] of Object.entries(catalog)) {
    if (!aliases.has(value)) aliases.set(value, key);
  }
}
function translate(key, parameters = {}) {
  const canonical = Object.hasOwn(chinese, key) ? key : aliases.get(key) || key;
  const text = (locale === "en" ? english[canonical] : chinese[canonical]) ?? chinese[canonical] ?? key;
  return text.replace(/\{([a-z_]+)\}/g, (match, name) =>
    Object.hasOwn(parameters, name) ? String(parameters[name]) : match);
}
function bind(node, key, parameters = {}, attribute) {
  const render = () => {
    const value = translate(key, typeof parameters === "function" ? parameters() : parameters);
    if (attribute) node.setAttribute(attribute, value);
    else node.textContent = value;
  };
  let entries = bindings.get(node);
  if (!entries) bindings.set(node, entries = new Map());
  entries.set(attribute || "text", render);
  render();
}
function setLocale(value = "en") {
  locale = value === "en" ? "en" : "zh-CN";
  document.documentElement.lang = locale;
  for (const [node, entries] of bindings) {
    if (!node.isConnected) { bindings.delete(node); continue; }
    for (const render of entries.values()) render();
  }
  return locale;
}
window.messagingI18n = {translate, bind, setLocale, unbind: node => bindings.delete(node),
  getLocale: () => locale};
