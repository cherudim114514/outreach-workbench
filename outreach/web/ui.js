"use strict";

const $ = id => document.getElementById(id);
const token = location.hash.slice(1) || sessionStorage.getItem("outreach-token");
if (token) sessionStorage.setItem("outreach-token", token);
if (location.hash) history.replaceState(null, "", location.pathname);

const standard = {
  subject: "Supply Offer: {parts}",
  intro: "I’m {sender} with {organization}. We supply server and IT hardware. Please see our indicative pricing below.",
  closing: "Pricing and availability are subject to confirmation.\n\nPlease let me know the part number, quantity and condition you need.\n\nBest regards,\n{sender}\n{channels}",
};
let current;
let active = "intake";
let refreshSequence = 0;
let appliedRefresh = 0;
let reviewControlsRevision = 0;
let savedReviewControlsRevision = 0;
let previewRevision = 0;
let previewTask = Promise.resolve();
let previewBusy = false;
const sourceControls = {
  quotes: {form: "quotes-form", file: "quote-file", feedback: "quote-feedback", pending: "quote-pending",
    meta: "quote-meta", cancel: "cancel-quote-import", submit: "load-quotes", label: "报价"},
  contacts: {form: "contacts-form", file: "contacts-file", feedback: "contacts-feedback", pending: "contacts-pending",
    meta: "contacts-meta", cancel: "cancel-contacts-import", submit: "load-contacts", label: "联系人"}
};
const workspaceEvents = typeof BroadcastChannel === "function" ? new BroadcastChannel("outreach-workspace") : null;
const pendingError = "有新文件或导入设置尚未成功读取。请到「报价与联系人」完成读取，或放弃变动并沿用已导入的数据。";

function pendingSource(kind) {
  const source = sourceControls[kind];
  return current?.pending_imports[kind] || source.opening || source.unregistered;
}

function hasPendingSources() {
  return Object.keys(sourceControls).some(pendingSource);
}

function renderSourceStatus() {
  for (const [kind, source] of Object.entries(sourceControls)) {
    const pending = pendingSource(kind);
    const selected = $(source.file).files[0];
    $(source.cancel).hidden = !pending;
    const localTicket = source.ticket && source.ticket === current?.pending_imports[kind]?.ticket;
    const name = pending?.name || selected?.name;
    $(source.pending).textContent = !pending ? "" :
      (name ? name + " 待读取。 " : source.label + "有待处理的导入变动。 ") +
      (localTicket && selected ? "完成读取后可继续审核。" : "请重新选择文件并读取，或放弃变动。");
  }
}

function make(type, content) {
  const element = document.createElement(type);
  if (content !== undefined) element.textContent = content;
  return element;
}

function form(id) {
  return Object.fromEntries(new FormData($(id)));
}

function fill(id, fields) {
  for (const [key, value] of Object.entries(fields)) {
    if ($(id).elements[key]) $(id).elements[key].value = Array.isArray(value) ? value.join(", ") : value ?? "";
  }
}

function message(text, bad = false) {
  feedback("status", text, bad);
}

function feedback(id, text, bad = false) {
  $(id).textContent = text;
  $(id).classList.toggle("bad", bad);
}

async function api(command, data) {
  const options = {headers: {"X-Outreach-Token": token || ""}};
  if (data !== undefined) {
    options.method = "POST";
    options.keepalive = command === "begin-import";
    options.headers["Content-Type"] = "application/json";
    options.body = JSON.stringify(data);
  }
  let response;
  try { response = await fetch("/api/" + command, options); }
  catch { throw new Error("工作台连接已中断，请重新打开程序。若刚提交过发送，请先到「发送与回信」核对结果。"); }
  const result = await response.json();
  if (!response.ok) throw new Error(result.error || "操作失败");
  return result;
}

function act(button, callback, output = "status") {
  return async event => {
    if (event) event.preventDefault();
    const source = typeof button === "string" ? $(button) : button;
    if (source) source.disabled = true;
    feedback(output, "");
    try { await callback(event); }
    catch (error) { feedback(output, error.message, true); }
    finally {
      if (source) {
        if (source.id === "send-sample" && current) updateSampleButton();
        else source.disabled = false;
      }
    }
  };
}

function options(id, choices, fallback = "") {
  const node = $(id);
  const selected = node.value;
  node.replaceChildren(...choices.map(([value, label]) => new Option(label, value)));
  node.value = choices.some(([value]) => value === selected) ? selected : fallback;
}

function changeView(view) {
  if (active === "mailbox" && view !== active) clearAccountFeedback(true);
  active = view;
  window.scrollTo(0, 0);
  document.querySelectorAll("main > section").forEach(section => section.hidden = section.id !== view);
  document.querySelectorAll("nav button").forEach(button => {
    const selected = button.dataset.view === view;
    button.classList.toggle("selected", selected);
    if (selected) $("heading").textContent = button.textContent;
  });
}

function table(labels, rows) {
  if (!rows.length) return make("p", "暂无记录");
  const wrap = make("div");
  wrap.className = "scroll";
  const node = make("table");
  const header = node.createTHead().insertRow();
  labels.forEach(label => header.append(make("th", label)));
  const body = node.createTBody();
  for (const cells of rows) {
    const row = body.insertRow();
    for (const value of cells) {
      const cell = row.insertCell();
      if (value instanceof Node) cell.append(value);
      else cell.textContent = value ?? "";
    }
  }
  wrap.append(node);
  return wrap;
}

function quoteList() {
  const book = current.quote_book;
  $("quote-meta").textContent = book ? "当前已导入报价：" + [book.file, book.sheet, book.quoted_on, book.rows.length + " 行"].filter(Boolean).join(" · ") : "尚未导入报价";
  const contacts = current.contact_file;
  const count = current.contact_count + " 条";
  $("contacts-meta").textContent = contacts?.name ?
    "当前已导入联系人：" + [contacts.name, contacts.sheet, count, contacts.edited ? "本机已改" : ""].filter(Boolean).join(" · ") :
    current.contact_count ? "旧版已导入，来源文件未记录 · " + count : "尚未导入联系人";
  renderSourceStatus();
  $("source-count").textContent = "联系人 " + current.contact_count + " 条 · 跳过 " + current.skip_count + " 条 · 负责人 " + current.owner_count + " 条";
  const issues = new Map((current.quote_issues || []).map(row => [row.row, row.reason]));
  const rows = [...(book?.rows || [])].filter(r => !issuesOnly || issues.has(r.row)).sort((a, b) => Number(issues.has(b.row)) - Number(issues.has(a.row)));
  $("quote-list").replaceChildren(table(["源行", "完整料号", "参考单价", "成色", "审核状态", ""], rows.map(row => {
    const button = make("button", row.blocked ? "查看原行" : "核对");
    button.className = "quiet";
    button.dataset.quoteRow = row.row;
    button.onclick = () => {
      $("quote-problem").textContent = issues.get(row.row) || "";
      $("row-form").reset();
      fill("row-form", {...row, source_version: current.quote_versions[row.row]});
      $("row-evidence").textContent = Object.entries(row.evidence).map(([field, item]) => book.sheet + "!" + item.cell + " " + field + " · " + item.raw).join("\n");
      $("row-model").textContent = "";
      feedback("row-feedback", "");
      $("row-form").querySelector('button[type="submit"],button:not([type])').disabled = !!row.blocked;
      $("ask-quote").disabled = !!row.blocked;
      $("row-dialog").showModal();
    };
    return [row.row, row.part, [row.currency, row.price].filter(Boolean).join(" "), row.condition, issues.get(row.row) || "可用", button];
  })));
}

function showMail() {
  const snapshot = current.draft?.snapshot;
  const selected = snapshot?.mails[Number($("mail-select").value)];
  $("envelope").textContent = selected ? [
    "From  " + selected.from_name + " <" + selected.from_address + ">",
    "To  " + selected.to.join(", "),
    selected.cc.length ? "Cc  " + selected.cc.join(", ") : "",
    selected.bcc.length ? "Bcc  " + selected.bcc.join(", ") : "",
    "Subject  " + selected.subject
  ].filter(Boolean).join("\n") : "请先生成预览";
  $("mail-preview").srcdoc = selected
    ? '<!doctype html><meta charset="utf-8"><style>body{font:14px Segoe UI,sans-serif;padding:10px;color:#192720}</style>' + selected.html
    : "";
  $("mail-text").textContent = selected?.text || "";
  $("mail-evidence").replaceChildren(table(["料号", "来源"], (selected?.quotes || []).map(q => [q.part,
    snapshot.book.file + " · " + snapshot.book.sheet + " · " +
      Object.values(q.evidence).map(item => item.cell + " " + item.raw).join(" / ")])));
  updateSampleButton();
}

function updateSampleButton() {
  const snapshot = current.draft?.snapshot;
  $("send-sample").disabled = previewBusy || current.example_active || current.preview_stale || controlsChanged() ||
    !$("mail-select").value || !snapshot?.account.sample_to || (!snapshot.demo && hasPendingSources()) ||
    (!current.offline && !!current.mail_setup);
}

function showReview() {
  const draft = current.draft;
  const snapshot = draft?.snapshot;
  const held = [...(snapshot?.issues || []), ...(snapshot?.held || [])];
  $("held").replaceChildren(table(["料号", "记录", "待核原因", "处理"], held.map(row => {
    const record = row.ownership?.length
      ? row.ownership.map(owner => [owner.company, owner.owner, owner.date, owner.active ? "正在跟进" : "未在跟进"].join(" · ")).join("\n")
      : [row.source_row ? [row.source_sheet || "联系人 CSV", "第 " + row.source_row + " 行"].join(" · ")
        : row.row ? "报价表第 " + row.row + " 行" : "", row.company, row.email].filter(Boolean).join(" · ");
    return [row.part, record, contactReason(row), issueAction(row, pendingSource("quotes") || pendingSource("contacts"))];
  })));
  const changes = draft?.changes || [];
  const container = $("changes");
  container.replaceChildren();
  if (!changes.length) container.append(make("p", "当前没有可显示的版本差异"));
  for (const row of changes) {
    const item = make("details");
    item.append(make("summary", [row.change, row.recipient, row.subject].join(" · ")));
    if (row.prices?.length) item.append(table(["料号", "原价", "新价"], row.prices.map(([part, before, after]) => [part, before?.join(" "), after?.join(" ")])));
    if (row.body?.length) item.append(make("pre", row.body.join("\n")));
    container.append(item);
  }
  const msgs = snapshot?.mails || [];
  const pending = hasPendingSources();
  const guide = pending ? pendingError + (snapshot?.demo ? " 当前虚构样信可继续使用。" : "")
    : !snapshot ? "导入本批报价和联系人后，点「生成本批预览」。只想自测时，可直接点「打开虚构样信预览」。"
    : !msgs.length ? "本批未生成邮件。请核对报价、联系人及下方待核原因。"
    : !snapshot.account.sample_to && !current.example_active ? "要发送样信，请先在「业务邮箱」保存本人样信测试邮箱，再重新生成预览。" : "";
  feedback("review-guide", guide, pending || (!!snapshot && !msgs.length));
  $("version").textContent = snapshot ? [snapshot.demo ? "虚构样信" : "待确认版本 " + draft.seal.slice(0, 12),
    msgs.length + " 封", msgs.filter(m => m.parts.length > 1).length + " 封多料号",
    "发送间隔 " + snapshot.settings.interval + " 秒"].join(" · ") : "";
  options("mail-select", msgs.map((m, index) => [String(index), (index + 1) + " · " + m.subject + " · " + m.key]));
  if (msgs.length && $("mail-select").selectedIndex < 0) $("mail-select").selectedIndex = 0;
  $("approve-form").parentElement.hidden = previewBusy || !msgs.length || snapshot.demo || pending || current.example_active ||
    snapshot.preview_only || current.preview_stale || controlsChanged() || (!current.offline && !!current.mail_setup);
  $("approve-form").dataset.seal = draft?.seal || "";
  $("schedule-sample").hidden = previewBusy || current.example_active || !!current.preview_stale || !snapshot?.demo || !snapshot.account.sample_to ||
    (!current.offline && !!current.mail_setup);
  $("sample-zone").textContent = snapshot?.demo ? "样信时区 " + snapshot.settings.zone : "";
  $("schedule-zone").textContent = snapshot ? "当前批次时区 " + snapshot.settings.zone + " · 当前时间 " + current.batch_time.replace("T", " ") : "";
  showMail();
  guideReview(snapshot, held, pending);
}

const stateLabels = {active:"等待或发送中", paused:"暂停", missed:"错过时段", complete:"完成", cancelled:"已取消",
  queued:"待提交", review:"需复核", sent:"已发送副本核实", bounced:"已关联退信", submitting:"提交中",
  accepted:"服务器已接收", append_started:"已发送副本待核", unknown:"结果待核"};
const stateLabel = status => stateLabels[status] || status;

function showQueue() {
  $("diagnose").disabled = !current.diagnostic;
  const batches = $("batches");
  batches.replaceChildren();
  for (const batch of current.order.batches) {
    const item = make("details");
    item.open = ["active", "paused", "missed"].includes(batch.status);
    item.append(make("summary", [batch.account, batch.id.slice(0, 8), stateLabel(batch.status),
      "发送间隔 " + batch.interval + " 秒", batch.reason].filter(Boolean).join(" · ")));
    item.append(table(["收件人", "状态", "说明", "Message-ID"], batch.messages.map(m => [m.recipient, stateLabel(m.status), m.reason, m.mid])));
    const actions = make("div");
    actions.className = "toolbar";
    const allowed = {active: [["pause", "暂停"]], paused: [["resume", "按原时段续发"], ["cancel", "取消剩余未提交"]], missed: [["cancel", "取消剩余未提交"]]};
    for (const [command, title] of allowed[batch.status] || []) {
      const button = make("button", title);
      button.className = "quiet";
      button.onclick = act(button, async () => {
        if (command !== "pause" && !confirm(title + "？")) return;
        await api(command, {id: batch.id});
        await refresh();
      });
      actions.append(button);
    }
    item.append(actions);
    batches.append(item);
  }
  if (!batches.children.length) batches.append(make("p", "暂无正式批次"));
  $("samples").replaceChildren(table(["样信投递地址", "状态", "说明", "Message-ID", ""],
    current.order.samples.map(row => {
      let action = "";
      if (row.starts && row.status === "queued") {
        action = make("button", "取消定时样信");
        action.className = "quiet";
        action.onclick = act(action, async () => {
          await api("cancel-sample", {mid: row.mid});
          await refresh();
        }, "mail-feedback");
      }
      const window = row.starts ? [row.starts, row.ends].map(value => formatTime(value)).join(" 至 ") : "";
      return [row.recipient, stateLabel(row.status), [window, row.reason].filter(Boolean).join(" · "), row.mid, action];
    })));
  $("reply-log").replaceChildren(table(["类型", "联系人", "原信 Message-ID", "核对时间"],
    current.order.replies.slice().reverse().map(row => [(row.sample ? "样信" : "") +
      (row.kind === "bounce" ? "退信" : "回信") + (row.evidence === "sample-subject" ? " · 按测试地址和主题匹配" :
        row.evidence === "sample-eml" ? " · 来自导入的 EML" : ""),
      row.email, row.mid, row.at])));
}

function formatTime(value) {
  return new Date(value).toLocaleString("zh-CN", {timeZone: current.preferences.zone, hour12: false});
}

function showSettings() {
  showAccount();
  fill("preferences-form", current.preferences);
  fill("model-form", {model: current.model, key: ""});
}

async function refresh(all = false) {
  const sequence = ++refreshSequence;
  const state = await api("state");
  if (sequence < appliedRefresh) {
    if (all) showSettings();
    return;
  }
  appliedRefresh = sequence;
  const previousSeal = current?.draft?.seal;
  const previousAccount = current?.account_selected;
  current = state;
  for (const [kind, source] of Object.entries(sourceControls)) {
    if (!source.opening && source.ticket && source.ticket !== current.pending_imports[kind]?.ticket) {
      source.ticket = null;
      if ($(source.file).files[0]) {
        $(source.file).value = "";
        feedback(source.feedback, "导入状态已在其他窗口变化。要导入这份数据，请重新选择文件。", true);
      }
    }
  }
  if (previousSeal !== current.draft?.seal) {
    $("approve-form").reset();
    $("sample-schedule-form").reset();
  }
  $("identity").textContent = current.account_selected || "未连接发件邮箱";
  $("app-version").textContent = current.version;
  $("open-website").disabled = false;
  document.querySelector('nav button[data-view="browser"]').hidden = !current.show_mock;
  $("notice-text").textContent = current.notice || "";
  $("notice").hidden = !current.notice;
  const choices = [["", "默认供货模板"], ...Object.keys(current.templates).map(name => [name, name])];
  options("template-select", choices);
  options("template-load", choices);
  $("mock-state").textContent = current.mock?.message || "请运行模拟登录";
  if (all || previousAccount !== current.account_selected) showSettings();
  if (previousSeal !== current.draft?.seal && current.draft && !current.draft.snapshot.demo &&
      reviewControlsRevision === savedReviewControlsRevision) {
    $("template-select").value = current.draft.snapshot.template_name || "";
    $("overrides-form").reset();
    fill("overrides-form", current.draft.snapshot.overrides || {});
  }
  quoteList();
  guideIntake();
  showReview();
  showQueue();
  document.body.dataset.ready = "true";
}

async function upload(file) {
  if (!file || file.size > 10 * 1024 * 1024) throw new Error("请选择小于 10 MB 的文件");
  const data = await new Promise((resolve, reject) => {
    const reader = new FileReader();
    reader.onload = () => resolve(reader.result);
    reader.onerror = reject;
    reader.readAsDataURL(file);
  });
  return {name: file.name, file: data.split(",")[1]};
}

function on(id, type, callback, output) {
  const element = $(id);
  const trigger = type === "click" ? element : type === "submit" ? element.querySelector("button:not([type]), button[type=submit]") : null;
  element.addEventListener(type, act(trigger, callback, output));
}

function refreshWorkspace() {
  return refresh().catch(error => message(error.message, true));
}

document.querySelectorAll("nav button[data-view]").forEach(button => button.onclick = () => {
  changeView(button.dataset.view);
  if (active === "review") enterReview().catch(error => message(error.message, true));
  else if (active === "intake") refreshWorkspace();
});
$("open-website").onclick = () => {
  if (!window.chrome?.webview) {
    message("请在开发信工作台的 Windows 窗口使用内置浏览器。", true);
    return;
  }
  clearAccountFeedback(true);
  window.chrome.webview.postMessage("open-website");
};
if (workspaceEvents) workspaceEvents.onmessage = refreshWorkspace;
window.addEventListener("focus", refreshWorkspace);
on("refresh", "click", () => refresh());
on("clear-notice", "click", async () => { await api("clear-notice", {}); await refresh(); });
function renderImportChange() {
  renderSourceStatus();
  if (current) { guideIntake(); showReview(); }
}

function beginImport(kind, name) {
  const source = sourceControls[kind];
  if (source.opening) return source.opening;
  source.unregistered = true;
  source.opening = (async () => {
    try {
      const entry = await api("begin-import", {kind, name});
      source.ticket = entry.ticket;
      source.unregistered = false;
      workspaceEvents?.postMessage("import");
      await refresh();
      return entry.ticket;
    } finally {
      source.opening = null;
      renderImportChange();
    }
  })();
  renderImportChange();
  return source.opening;
}

async function readImport(kind, data, ticket) {
  const source = sourceControls[kind];
  const result = await api(kind, {...data, ticket});
  if (kind === "quotes") issuesOnly = false;
  source.ticket = null;
  source.unregistered = false;
  workspaceEvents?.postMessage("import");
  await refresh();
  feedback(source.feedback, kind === "contacts" ? "已导入 " + result.count + " 条联系人。" : "报价已导入。");
}

async function withImportControls(source, callback) {
  const controls = Array.from($(source.form).elements);
  const previous = controls.map(element => element.disabled);
  source.busy = true;
  controls.forEach(element => element.disabled = true);
  try { await callback(); }
  finally {
    source.busy = false;
    controls.forEach((element, index) => element.disabled = previous[index]);
    if (current) guideIntake();
  }
}

for (const [kind, source] of Object.entries(sourceControls)) {
  on(source.file, "change", async () => {
    const file = $(source.file).files[0];
    if (!file) return;
    if (kind === "contacts" && current.contact_file?.edited && !confirm("导入新文件将替换本机修改的联系人。继续吗？")) {
      $(source.file).value = "";
      return;
    }
    await withImportControls(source, async () => {
      const isQuote = kind === "quotes";
      if (isQuote) {
        options("sheets", [["", "请选择工作表"]]);
        $("quote-controls").hidden = true;
        for (const field of ["currency", "terms", "lead", "valid_through"]) $(source.form).elements[field].value = "";
      }
      else {
        $("contact-excel").hidden = $(source.submit).hidden = true;
        $(source.form).elements.zone.value = "";
      }
      feedback(source.feedback, "正在读取 " + file.name + "…");
      const ticket = await beginImport(kind, file.name);
      const data = await upload(file);
      if (!isQuote && !/\.xlsx$/i.test(file.name)) {
        await readImport(kind, data, ticket);
        return;
      }
      const {sheets} = await api(isQuote ? "sheets" : "contact-sheets", {...data, ticket});
      if (!sheets.length) throw new Error("工作簿里没有可用的工作表，请检查文件。");
      const choices = [["", "请选择工作表"], ...sheets.map(name => [name, name])];
      const choice = sheets.length === 1 ? sheets[0] : "";
      if (isQuote) {
        options("sheets", choices);
        $("sheets").value = choice;
        $("quote-controls").hidden = false;
      }
      else {
        options("contact-sheets", choices);
        $("contact-sheets").value = choice;
        $("contact-excel").hidden = $(source.submit).hidden = false;
      }
      if (sheets.length === 1) {
        await readImport(kind, {...data, sheet:sheets[0], ...(isQuote ? {defaults:{}} : {zone:""})}, ticket);
      } else {
        feedback(source.feedback, `共 ${sheets.length} 张工作表。请选好后点击「读取${source.label}」。`);
      }
    });
  }, source.feedback);

  const fields = (kind === "quotes" ? ["sheet", "currency", "terms", "valid_through", "lead"] : ["sheet", "zone"])
    .map(name => $(source.form).elements[name]);
  for (const field of fields) field.addEventListener(field.tagName === "SELECT" ? "change" : "input", () => {
    const file = $(source.file).files[0];
    const previous = kind === "quotes" ? current?.quote_book?.file : current?.contact_file?.name;
    if (!file && !previous && !(kind === "contacts" && current?.contact_count)) return;
    if (!source.ticket || source.opening) {
      beginImport(kind, file?.name || previous || "").catch(error => feedback(source.feedback, error.message, true));
    }
    feedback(source.feedback, "导入设置已修改，请" + (file ? "" : "重新选择文件并") + "读取" + source.label + "。");
  });

  on(source.form, "submit", async () => {
    const file = $(source.file).files[0];
    const {sheet, ...settings} = form(source.form);
    if (!file) throw new Error("请重新选择文件。");
    if (!sheet) throw new Error("请选择要读取的工作表。");
    if (kind === "contacts" && current.contact_file?.edited && !confirm("重新读取会替换本机修改的联系人，继续吗？")) return;
    await withImportControls(source, async () => {
      const ticket = source.opening ? await source.opening : source.ticket || await beginImport(kind, file.name);
      await readImport(kind, {...await upload(file), sheet, ...(kind === "quotes" ? {defaults: settings} : settings)}, ticket);
    });
  }, source.feedback);

  on(source.cancel, "click", async () => {
    const ticket = source.opening ? await source.opening : current?.pending_imports[kind]?.ticket;
    const saved = $(source.meta).textContent;
    if (!confirm("放弃" + source.label + "导入变动？\n" + saved)) return;
    if (ticket) await api("cancel-import", {kind, ticket});
    $(source.form).reset();
    source.ticket = null;
    source.unregistered = false;
    if (kind === "quotes") { options("sheets", [["", "请选择工作表"]]); $("quote-controls").hidden = true; }
    else $("contact-excel").hidden = $(source.submit).hidden = true;
    workspaceEvents?.postMessage("import");
    await refresh();
    feedback(source.feedback, "已放弃导入变动。" + $(source.meta).textContent);
  }, source.feedback);
}
for (const command of ["skip", "owners"]) on(command + "-file", "change", async () => {
  await api(command, await upload($(command + "-file").files[0]));
  await inputsUpdated(command === "skip" ? "跳过名单已更新" : "负责人已更新");
});
on("row-form", "submit", async () => {
  await api("quote-row", form("row-form"));
  $("row-dialog").close();
  await inputsUpdated("报价已更新");
}, "row-feedback");
$("close-row").onclick = () => $("row-dialog").close();
on("ask-quote", "click", async () => {
  if (!confirm("向已配置的 DeepSeek 提交当前自有报价行的商务字段？")) return;
  const fields = form("row-form");
  const result = await api("assist", {kind: "quote", confirmed: true, fields: Object.fromEntries(
    ["part","brand","description","condition","currency","price","terms","lead"].map(k => [k,fields[k]]))});
  $("row-model").replaceChildren(make("pre", result.notes.join("\n")));
}, "row-feedback");
on("preferences-form", "submit", async () => {
  await api("preferences", form("preferences-form"));
  workspaceEvents?.postMessage("settings");
  await refresh(true);
  message("默认发信设置已保存。");
});
on("model-form", "submit", async () => {
  await api("model", form("model-form"));
  await refresh(true);
  feedback("model-feedback", "模型设置已保存，可以检查连接。");
}, "model-feedback");
on("test-model", "click", async () => {
  const fields = current.test_diagnostic;
  if (!confirm("提交以下虚构诊断给 DeepSeek？\n程序版本 " + fields.version + "\n失败步骤 " + fields.step + "\n错误类型 " + fields.error_type)) return;
  feedback("model-feedback", "正在检查已保存的 DeepSeek 连接…");
  const result = await api("assist", {kind:"diagnostic", confirmed:true, test:true, fields});
  $("model-feedback").replaceChildren(make("p", "DeepSeek 连接通过。"), make("pre", result.notes.join("\n")));
}, "model-feedback");
on("template-form", "submit", async () => {
  await api("template", form("template-form"));
  workspaceEvents?.postMessage("template");
  await refresh();
  message("模板已保存。返回审核与预览查看更新后的邮件。");
});
$("template-load").onchange = () => {
  const name = $("template-load").value;
  fill("template-form", {name, ...(current.templates[name] || standard)});
};
fill("template-form", standard);
on("model-draft", "click", async () => {
  if (!confirm("向已配置的 DeepSeek 提交通用模板的开头和结尾？请先移除客户、订单及其他专属信息。")) return;
  const {intro, closing} = form("template-form");
  fill("template-form", await api("assist", {kind:"draft", confirmed:true, fields:{intro, closing}}));
  message("建议已填入编辑区，检查后可保存。");
});
function queuePreview(work) {
  const revision = ++previewRevision;
  previewBusy = true;
  feedback("preview-progress", "正在更新预览…");
  if (current) showReview();
  const task = previewTask.then(async () => {
    if (revision === previewRevision) await work(() => revision === previewRevision);
  }).finally(() => {
    if (revision !== previewRevision) return;
    previewBusy = false;
    feedback("preview-progress", "");
    if (current) showReview();
  });
  previewTask = task.catch(()=>{});
  return task;
}

function preview(demo) {
  const controlsRevision = reviewControlsRevision;
  const fields = {template: $("template-select").value, demo, overrides: demo ? {} : form("overrides-form")};
  return queuePreview(isLatest => commitPreview(fields, controlsRevision, isLatest));
}

async function commitPreview(fields, controlsRevision, isLatest) {
  if (!fields.demo && hasPendingSources()) throw new Error(pendingError);
  await api("preview", fields);
  if (!isLatest()) return;
  if (!fields.demo) savedReviewControlsRevision = Math.max(savedReviewControlsRevision, controlsRevision);
  workspaceEvents?.postMessage("preview");
  await refresh();
}
on("make-preview", "click", () => preview(false));
on("demo-preview", "click", () => preview(true));
$("mail-select").onchange = showMail;
on("send-sample", "click", async () => {
  if (previewBusy || !current.draft) throw new Error("请等待本次预览更新完成。");
  if (!current.draft.snapshot.demo && hasPendingSources()) throw new Error(pendingError);
  const to = current.draft.snapshot.account.sample_to;
  const confirmed = prompt("仅投递一封样信。请重输已配置的测试邮箱 " + to);
  if (!confirmed) return;
  const result = await api("sample", {seal: current.draft.seal, index: Number($("mail-select").value), to, confirmed});
  await refresh();
  message("样信 " + stateLabel(result.status) + " · " + result.mid + " " + result.reason);
});
on("sample-schedule-form", "submit", async () => {
  if (previewBusy || !current.draft?.snapshot.demo) throw new Error("请等待本次虚构样信预览更新完成。");
  const {seal, snapshot} = current.draft;
  const to = snapshot.account.sample_to;
  const confirmed = prompt("只在指定时段投递一封虚构样信。请重输测试邮箱 " + to);
  if (!confirmed) return;
  const result = await api("schedule-sample", {...form("sample-schedule-form"), seal, index: 0, to, confirmed});
  await refresh();
  changeView("queue");
  feedback("mail-feedback", result.reason);
});
on("approve-form", "submit", async () => {
  if (previewBusy) throw new Error("请等待本次预览更新完成。");
  if (hasPendingSources()) throw new Error(pendingError);
  const reviewedSeal = $("approve-form").dataset.seal;
  const snap = current.draft?.snapshot;
  if (!snap || current.preview_stale || controlsChanged() || !reviewedSeal || current.example_active || snap.preview_only)
    throw new Error("请重新生成预览并检查发件邮箱。");
  const values = form("approve-form");
  const trialNote = current.trial ? "\n请保持试用窗口打开，关闭后暂停尚未提交的邮件。" : "";
  if (!confirm(`确认按当前预览真实发送？\n发件人 ${snap.account.address}\n${recipientCount(snap)} 位收件人，共 ${snap.mails.length} 封，间隔 ${snap.settings.interval} 秒\n${values.starts.replace("T"," ")} 至 ${values.ends.replace("T"," ")}（${snap.settings.zone}）\n${snap.held.length} 条联系人记录暂缓，${snap.issues.length} 行报价未纳入。${trialNote}`)) return;
  await api("approve", {...values, confirmation:"确认发送", seal: reviewedSeal});
  workspaceEvents?.postMessage("approved");
  $("approve-form").reset();
  await refresh();
  changeView("queue");
}, "approve-feedback");
on("reconcile", "click", async () => {
  feedback("mail-feedback", "正在核对 IMAP 已发送、回信与退信…");
  const result = await api("reconcile", {});
  await refresh();
  feedback("mail-feedback", result.message);
}, "mail-feedback");
on("sample-eml", "change", async () => {
  const input = $("sample-eml");
  const file = input.files[0];
  input.value = "";
  if (!file) return;
  const result = await api("sample-eml", await upload(file));
  await refresh();
  feedback("mail-feedback", result.message);
}, "mail-feedback");
on("diagnose", "click", async () => {
  const fields = current.diagnostic;
  if (!confirm("提交给已配置的 DeepSeek？\n程序版本 " + fields.version + "\n失败步骤 " + fields.step + "\n错误类型 " + fields.error_type)) return;
  const result = await api("assist", {kind:"diagnostic", confirmed:true, fields});
  $("diagnostic-result").replaceChildren(make("pre", result.notes.join("\n")));
}, "mail-feedback");
for (const button of document.querySelectorAll("[data-mock]")) button.onclick = act(button, async () => {
  const mode = button.dataset.mock;
  const result = await api("mock", {mode});
  $("mock-frame").src = "/mock/" + mode;
  $("mock-state").textContent = result.message;
});
on("mock-model", "click", async () => {
  if (!confirm("只提交本地模拟平台的入口候选？")) return;
  const result = await api("mock", {mode: "changed", suggest: true});
  $("mock-frame").src = "/mock/changed";
  $("mock-state").textContent = result.message;
});

window.addEventListener("DOMContentLoaded", () => act(null, () => refresh(true))());
setInterval(() => { if (active === "queue") refresh().catch(error => message(error.message, true)); }, 12000);

