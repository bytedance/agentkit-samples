"use strict";
const token = location.hash.slice(1);
let metadata, confirmation, terminal = false, busy = false, active = true;
let prefilledSchedule;
const resources = new Map();
const $ = id => document.getElementById(id);
const fieldInput = field => $("field-" + field.name);
const i18n = window.messagingI18n, t = i18n.translate, bind = i18n.bind;
// 仅绑定静态页面文本；动态业务输入、资源名称和预览正文由各自边界原样展示。
const staticText = document.createTreeWalker(document.querySelector("main"), NodeFilter.SHOW_TEXT);
const staticNodes = [];
while (staticText.nextNode()) staticNodes.push(staticText.currentNode);
for (const node of staticNodes) {
  const key = node.textContent.trim();
  if (key && !["BytePlus Messaging", "Language / 语言", "中文", "English"].includes(key)) bind(node, key);
}
function fieldLabel(field) { return t(field.label); }
function changeLocale(value) {
  $("page-locale").value = i18n.setLocale(value);
  if (!metadata) return;
  document.title = t(metadata.title) + " | BytePlus Messaging";
  updateControls();
}
$("page-locale").addEventListener("change", event => changeLocale(event.target.value));
async function request(path, body, contentType = "application/json") {
  const options = {headers: {"X-Messaging-Context": token}};
  if (body !== undefined) {
    options.method = "POST";
    options.headers["Content-Type"] = contentType;
    options.body = contentType === "application/json" ? JSON.stringify(body) : body;
  }
  const response = await fetch(path, options);
  const value = await response.json();
  if (!response.ok || !value.success) {
    const detail = value.error || {};
    throw new Error((detail.message || t("The operation failed.")) +
      (detail.request_id ? t(" Request ID: ") + detail.request_id : ""));
  }
  return value.result ?? value.state;
}
function values() {
  return Object.fromEntries(metadata.fields.map(field => {
    const input = fieldInput(field);
    if (field.type === "datetime-local") return [field.name, $("field-scheduled").checked ? selectedSendTime().toISOString() : 0];
    return [field.name, ["checkbox", "radio"].includes(field.type) ? input.checked : input.value];
  }));
}
function localDateTime(date) {
  return new Date(date.getTime() - date.getTimezoneOffset() * 60000).toISOString().slice(0, 19);
}
function selectedSendTime() {
  const value = $("field-sendTime").value;
  if (!value) throw new Error(t("Choose a date and time."));
  // Retain the exact prefilled instant, including the later occurrence of a repeated DST hour.
  const date = new Date(prefilledSchedule?.value === value ? prefilledSchedule.instant : value);
  if (!Number.isFinite(date.getTime())) throw new Error(t("Choose a valid date and time."));
  if (date.getTime() - date.getTimezoneOffset() * 60000 !== Date.parse(value + "Z")) {
    throw new Error(t("This time does not exist in your time zone. Choose another time."));
  }
  if (date.getMilliseconds() !== 0) throw new Error(t("Choose a valid time using whole seconds."));
  const now = Date.now();
  if (date.getTime() <= now || date.getTime() > now + 30 * 86400000) {
    throw new Error(t("Choose a future date and time within 30 days."));
  }
  return date;
}
function updateSchedule() {
  if (metadata.kind !== "batch-send") return true;
  const scheduled = $("field-scheduled").checked, input = $("field-sendTime");
  $("row-sendTime").hidden = !scheduled;
  $("send-immediately").disabled = busy || terminal;
  input.disabled = busy || terminal || !scheduled;
  input.required = scheduled;
  $("schedule-error").textContent = "";
  if (!scheduled) return true;
  const now = Date.now();
  // Calendar limits use local days; exact instants are checked separately across DST transitions.
  input.min = localDateTime(new Date(now)).slice(0, 10) + "T00:00";
  input.max = localDateTime(new Date(now + 30 * 86400000)).slice(0, 10) + "T23:59:59";
  const zone = Intl.DateTimeFormat().resolvedOptions().timeZone;
  bind($("schedule-timezone"), "schedule_timezone", {zone});
  try {
    const selected = selectedSendTime();
    const offset = new Intl.DateTimeFormat("en", {timeZoneName: "longOffset"}).formatToParts(selected)
      .find(part => part.type === "timeZoneName").value;
    bind($("schedule-timezone"), "schedule_timezone", {zone: zone + " (" + offset + ")"});
    return true;
  } catch (error) {
    $("schedule-error").textContent = error.message;
    return false;
  }
}
function invalidate() {
  confirmation = null;
  $("preview-section").hidden = true;
  $("confirmed").checked = false;
  $("submit").disabled = true;
}
function updateControls() {
  if (!metadata) return;
  let ready = true;
  const groupsLoading = resources.get("subAccount")?.loading;
  for (const field of metadata.fields) {
    const input = fieldInput(field), state = resources.get(field.name);
    input.disabled = busy || terminal || Boolean(field.readonly && field.type === "select") ||
      Boolean(state && (state.loading || !state.options.length || (field.name !== "subAccount" && groupsLoading)));
    if (state && (state.loading || !state.options.some(option => option.value === input.value))) ready = false;
    const search = $("search-" + field.name), refresh = $("refresh-" + field.name);
    if (search) search.disabled = busy || terminal;
    if (refresh) refresh.disabled = busy || terminal || state.loading;
  }
  ready = updateSchedule() && ready;
  $("recipients").disabled = busy || terminal;
  $("choose-file").disabled = busy || terminal;
  $("confirmed").disabled = busy || terminal;
  $("review").disabled = busy || terminal || !ready;
  $("cancel").disabled = busy || terminal;
  $("submit").disabled = busy || terminal || !ready || !confirmation || !$("confirmed").checked;
}
function finish(result) {
  terminal = true;
  $("editor").hidden = true;
  $("preview-section").hidden = true;
  $("result").hidden = false;
  $("result").textContent = JSON.stringify(result, null, 2);
  bind($("status"), "The local form has finished. Use the returned resource or task ID to check its actual state.");
}
async function perform(action) {
  if (busy || terminal) return;
  busy = true;
  bind($("status"), "Working...");
  updateControls();
  try { await action(); }
  catch (error) { invalidate(); bind($("status"), error.message); }
  finally { busy = false; updateControls(); }
}
function setOptions(field, preferred) {
  const input = fieldInput(field), state = resources.get(field.name);
  const placeholder = new Option("", "");
  input.replaceChildren(placeholder);
  bind(placeholder, "choose_resource", () => ({label: fieldLabel(field).toLowerCase()}));
  const counts = new Map();
  state.options.forEach(option => counts.set(option.label, (counts.get(option.label) || 0) + 1));
  for (const option of state.options) {
    const text = counts.get(option.label) > 1 ? option.label + " (" + option.identifier + ")" : option.label;
    const item = new Option(text, option.value);
    item.title = option.identifier;
    input.append(item);
  }
  if (state.options.some(option => option.value === String(preferred))) input.value = String(preferred);
  else if (!preferred && state.options.length === 1 && !field.readonly) input.value = state.options[0].value;
  else input.value = "";
}
function clearResource(field, message) {
  const state = resources.get(field.name);
  state.revision++;
  state.loading = false;
  state.options = [];
  setOptions(field, "");
  bind($("hint-" + field.name), message);
}
async function loadResource(field, preferred = "") {
  const state = resources.get(field.name), revision = ++state.revision;
  const group = $("field-subAccount").value;
  if (field.resource === "templates" && !group) {
    clearResource(field, "Choose a message group first.");
    updateControls();
    return;
  }
  state.loading = true;
  bind($("hint-" + field.name), "loading_resource", () => ({label: fieldLabel(field).toLowerCase()}));
  updateControls();
  const query = {resource: field.resource};
  if (field.resource === "templates") query.subAccount = group;
  if (field.searchable) query.search = $("search-" + field.name).value;
  try {
    const result = await request("/api/resources", query);
    if (revision !== state.revision || (query.subAccount && group !== $("field-subAccount").value)) return;
    state.options = result.options;
    setOptions(field, preferred);
    $("account").replaceChildren(document.createTextNode(""), document.createTextNode(result.account_id));
    bind($("account").firstChild, "Account: ");
    bind($("hint-" + field.name), !result.options.length ? result.empty_message || "" :
      preferred && !fieldInput(field).value ? "The previous selection is unavailable. Choose another resource." : result.note || "");
  } catch (error) {
    if (revision !== state.revision) return;
    state.options = [];
    setOptions(field, "");
    const hint = $("hint-" + field.name);
    i18n.unbind(hint);
    hint.replaceChildren(document.createTextNode(error.message), document.createTextNode(""));
    bind(hint.lastChild, " Select Refresh to try again.");
  } finally {
    if (revision === state.revision) state.loading = false;
    updateControls();
  }
}
async function groupChanged(initial = false) {
  invalidate();
  const dependent = metadata.fields.filter(field => field.resource === "templates");
  for (const field of dependent) {
    clearResource(field, "Choose a message group first.");
    if (!initial && field.searchable) $("search-" + field.name).value = "";
  }
  await Promise.all(dependent.map(field => loadResource(field, initial ? field.value : "")));
  updateControls();
}
async function refreshResource(field) {
  invalidate();
  const preferred = fieldInput(field).value;
  await loadResource(field, preferred);
  if (fieldInput(field).value !== preferred) {
    if (field.name === "subAccount") await groupChanged();
  }
}
function renderField(field) {
  const container = document.createElement("div");
  container.className = "field";
  container.id = "row-" + field.name;
  const label = document.createElement("label");
  label.htmlFor = "field-" + field.name;
  bind(label, field.label);
  const input = document.createElement(field.type === "textarea" ? "textarea" : field.type === "select" ? "select" : "input");
  input.id = label.htmlFor;
  input.readOnly = Boolean(field.readonly);
  if (!["textarea", "select"].includes(field.type)) input.type = field.type;
  if (field.type === "select") {
    const placeholder = new Option("", "");
    bind(placeholder, "Choose an option");
    input.append(placeholder);
    for (const [value, text] of field.options || []) input.append(new Option(text, value, false, String(field.value) === value));
  } else if (["checkbox", "radio"].includes(field.type)) input.checked = field.value === true;
  else if (field.type === "datetime-local") {
    input.step = "1";
    if (field.value !== "" && field.value !== 0) {
      const date = new Date(field.value * 1000);
      input.value = localDateTime(date);
      prefilledSchedule = {value: input.value, instant: date.getTime()};
    }
  }
  else input.value = field.value ?? "";
  container.append(label);
  if (field.resource) {
    const controls = document.createElement("div");
    controls.className = "resource-tools";
    if (field.searchable) {
      const search = document.createElement("input");
      search.type = "search";
      search.id = "search-" + field.name;
      bind(search, "Search by name", {}, "placeholder");
      bind(search, "search_resource", () => ({label: fieldLabel(field).toLowerCase()}), "aria-label");
      search.addEventListener("keydown", event => {
        if (event.key === "Enter") { event.preventDefault(); refreshResource(field); }
      });
      controls.append(search);
    }
    const refresh = document.createElement("button");
    refresh.id = "refresh-" + field.name;
    refresh.type = "button";
    refresh.className = "secondary";
    bind(refresh, "Refresh");
    bind(refresh, "refresh_resource", () => ({label: fieldLabel(field).toLowerCase()}), "aria-label");
    refresh.addEventListener("click", () => refreshResource(field));
    controls.append(refresh);
    container.append(controls);
  }
  if (field.type === "radio") {
    const modes = document.createElement("div");
    modes.className = "send-modes";
    modes.setAttribute("role", "radiogroup");
    bind(modes, field.label, {}, "aria-label");
    const immediate = document.createElement("input");
    immediate.type = "radio";
    immediate.id = "send-immediately";
    immediate.name = input.name = "schedule-mode";
    immediate.checked = !input.checked;
    for (const [radio, text] of [[immediate, "Send now"], [input, "Schedule for later"]]) {
      const option = document.createElement("label");
      const caption = document.createTextNode("");
      bind(caption, text);
      option.append(radio, caption);
      modes.append(option);
    }
    immediate.addEventListener("change", () => { invalidate(); updateControls(); });
    container.append(modes);
  } else container.append(input);
  if (field.type === "datetime-local") {
    const hint = document.createElement("p"), error = document.createElement("p");
    hint.id = "schedule-timezone";
    hint.className = "field-hint";
    error.id = "schedule-error";
    error.className = "field-error";
    error.setAttribute("role", "status");
    input.setAttribute("aria-describedby", hint.id + " " + error.id);
    container.append(hint, error);
    input.addEventListener("input", () => { invalidate(); updateControls(); });
  }
  if (field.resource) {
    resources.set(field.name, {options: [], revision: 0, loading: false});
    const hint = document.createElement("p");
    hint.id = "hint-" + field.name;
    hint.className = "field-hint";
    hint.setAttribute("role", "status");
    input.setAttribute("aria-describedby", hint.id);
    container.append(hint);
  }
  input.addEventListener("change", () => {
    invalidate();
    if (field.name === "subAccount") groupChanged();
    updateControls();
  });
  $("fields").append(container);
}
$("editor").addEventListener("submit", event => {
  event.preventDefault();
  updateControls();
  if ($("review").disabled) return;
  perform(async () => {
    invalidate();
    const file = $("recipients").files[0];
    if (metadata.recipients) {
      if (!file || !file.name.toLowerCase().endsWith(".csv") || file.size > metadata.max_file_bytes) {
        throw new Error(t("Choose a UTF-8 CSV file no larger than 50 MB."));
      }
      await request("/api/file", file, "text/csv");
    }
    const preview = await request("/api/preview", {values: values()});
    if (preview.result) { finish(preview.result); return; }
    confirmation = preview.confirmation;
    const documentPreview = new DOMParser().parseFromString(preview.document, "text/html");
    $("preview").replaceChildren(...[...documentPreview.body.querySelectorAll("h1,h2,p,pre")].map(node => {
      const safe = document.createElement(node.tagName.toLowerCase());
      // 标题和固定说明属于页面文案，pre 中的业务内容不可翻译。
      if (node.tagName === "PRE") safe.textContent = node.textContent;
      else bind(safe, node.textContent);
      if (node.tagName === "PRE" && node.previousElementSibling?.textContent === "Send time (UTC)" &&
          node.textContent === "Immediately after confirmation") bind(safe, node.textContent);
      return safe;
    }));
    $("preview-section").hidden = false;
    bind($("status"), "Review the preview, then confirm or cancel. Nothing has been submitted.");
  });
});
$("editor").addEventListener("input", invalidate);
$("choose-file").addEventListener("click", () => $("recipients").click());
$("recipients").addEventListener("change", () => {
  invalidate();
  const caption = document.createTextNode("");
  $("file-name").replaceChildren(caption);
  if ($("recipients").files[0]) caption.textContent = $("recipients").files[0].name;
  else bind(caption, "No file selected");
});
for (const name of ["pointerdown", "keydown", "input"]) document.addEventListener(name, () => { active = true; });
$("confirmed").addEventListener("change", updateControls);
$("submit").addEventListener("click", () => perform(async () => {
  finish(await request("/api/submit", {values: values(), confirmation, confirmed: $("confirmed").checked}));
}));
$("cancel").addEventListener("click", () => perform(async () => finish(await request("/api/cancel", {}))));
(async () => {
  try {
    metadata = await request("/api/state");
    i18n.setLocale(metadata.language);
    $("page-locale").value = i18n.getLocale();
    bind($("title"), metadata.title);
    document.title = t(metadata.title) + " | BytePlus Messaging";
    metadata.fields.forEach(renderField);
    $("file-section").hidden = !metadata.recipients;
    bind($("status"), "Choose resources and prepare the form, then select Review.");
    setInterval(() => {
      if (!terminal) request("/api/heartbeat", {active}).catch(() => {});
      active = false;
    }, 10000);
    const initial = metadata.fields.filter(field => field.resource === "groups");
    await Promise.all(initial.map(field => loadResource(field, field.value)));
    await groupChanged(true);
  } catch (error) { bind($("status"), error.message); }
})();
