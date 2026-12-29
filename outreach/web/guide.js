"use strict";
let issuesOnly = false;
let personRevision, editingIndex, people, fillRevision, personTime;
const blankLabels = {currency:"币种", terms:"贸易条款", lead:"交期", valid_through:"有效截止日"};
const usable = () => current.usable_parts || [];
function missingFields() {
  const rows = (current.quote_book?.rows || []).filter(r => !r.blocked && r.decision !== "skipped");
  return Object.keys(blankLabels).filter(key => rows.some(r => !r[key] && !r.evidence[key]?.raw));
}
function locate(id) {
  const target = $(id);
  target.scrollIntoView({block:"center"});
  target.classList.remove("point");
  void target.offsetWidth;
  target.classList.add("point");
}
function openQuote(row) {
  issuesOnly = false;
  quoteList();
  const btn = document.querySelector(`[data-quote-row="${Number(row)}"]`);
  if (btn && !hasPendingSources()) btn.click();
  else message("报价已变化，请回到报价页核对新表。", true);
}
function guideIntake() {
  const book = current.quote_book, count = current.contact_count, ready = usable().length;
  const gaps = missingFields();
  const pending = Object.keys(sourceControls).find(pendingSource);
  const stage = pending === "quotes" || !ready ? 0 : pending || !count ? 1 : 2;
  Array.from(document.querySelectorAll(".steps span")).forEach((node,i) => node.className = i === stage ? "now" : i < stage ? "done" : "");
  $("quote-section").hidden = !book;
  $("quote-count").textContent = pendingSource("quotes") ? "待读取" : book ? `可用 ${ready} / ${book.rows.length} 行` : "未选择";
  $("contact-count").textContent = pendingSource("contacts") ? "待读取" : count ? `${count} 条记录` : "未选择";
  $("contact-list").hidden = !count;
  $("contact-new").disabled = !ready || !!pending;
  $("contact-list").disabled = !!pending;
  $("contact-new").title = !ready ? "请先准备可用报价" : "";
  $("mode-mark").textContent = current.offline ? "离线验收 · 外发已关闭" : current.trial ? "全功能试用 · 可真实发信" : current.mail_setup ? "可预览 · 邮箱待设置" : "已设置发件邮箱";
  $("try-example").hidden = !current.trial || !!book || !!count || !!pending;
  $("trial-exit-example").hidden = !current.example_active;
  $("review-exit-example").hidden = !current.example_active;
  for (const source of Object.values(sourceControls)) $(source.file).disabled = current.example_active || !!source.busy;
  $("fill-open").hidden = !gaps.length || !!pendingSource("quotes");
  $("missing-fields").textContent = !$("fill-open").hidden ? "可统一补充  " + gaps.map(k=>blankLabels[k]).join("、") : "";
  $("issue-only").hidden = !current.quote_issues?.length;
  if (issuesOnly && $("issue-only").hidden) {issuesOnly = false; quoteList();}
  $("issue-only").textContent = issuesOnly ? "查看全部" : "只看待核";
  $("load-quotes").hidden = !pendingSource("quotes");
  if ($("contact-excel").hidden === false) $("load-contacts").hidden = !pendingSource("contacts");
  $("mailbox-config").hidden = false;
  $("trial-queue-note").hidden = !current.trial || current.offline;
  let title, detail, label, action;
  if (current.example_active) {
    title = "正在使用虚构示例";
    detail = "当前报价和名单均为示例。想导入自己的表格，请先退出示例。";
    label = "查看示例预览"; action = () => enterReview(true);
  } else if (pending) {
    const source = sourceControls[pending];
    title = `${source.label}还没读完，原数据已暂停使用`;
    detail = $(source.file).files.length ? "请在下方检查文件、工作表和提示。选错文件可以放弃本次变动。" : "请重新选择文件，或放弃变动并恢复之前的数据。";
    label = "查看导入状态"; action = () => locate(pending === "quotes" ? "quote-card" : "contact-card");
  } else if (!book) {
    title = "先选一份报价表";
    detail = current.trial ? "没有表格也可以用示例体验。邮件预览无需登录邮箱，报价和名单保存在本机。" : "单张工作表会自动读取。没有发件邮箱也可以先看邮件效果。";
    label = "选择报价表"; action = () => $("quote-file").click();
  } else if (!ready) {
    title = "还没有可用报价";
    const reasons = [...new Set(current.quote_issues.map(row=>row.reason))];
    detail = reasons.slice(0,2).join(" · ") || "请查看下方的报价明细。";
    label = gaps.length ? "补齐空白项" : "查看报价明细";
    action = () => gaps.length ? $("fill-open").click() : locate("quote-section");
  } else if (!count) {
    title = `已准备 ${ready} 条报价，接下来选择客户`;
    detail = "可导入已核实的名单，也可以手动添加一位客户。只有匹配有效料号的记录才会进入预览。";
    label = "选择联系人表"; action = () => $("contacts-file").click();
  } else {
    title = "报价和名单已读入";
    detail = `${ready} 条可用报价 · ${count} 条联系人记录。下一步自动匹配料号、检查重复并合并邮件。`;
    label = "查看本批预览"; action = () => enterReview(true);
  }
  $("next-title").textContent=title; $("next-detail").textContent=detail;
  $("next-step").textContent=label; $("next-step").disabled=false;
  $("next-step").onclick=act("next-step", action);
}
function recipientCount(snapshot) {
  return new Set(snapshot.mails.flatMap(mail => mail.targets.map(t=>t.email))).size;
}
function controlsChanged() {
  const snapshot = current?.draft?.snapshot;
  if (!snapshot) return false;
  if (snapshot.template_name !== $("template-select").value) return true;
  return !snapshot.demo && Object.entries(form("overrides-form")).some(([key,value])=> String(snapshot.overrides?.[key] ?? "") !== value);
}
function guideReview(snapshot, held, pending) {
  const mails = snapshot?.mails || [], demo = snapshot?.demo, dirty = controlsChanged(), stale = current.preview_stale;
  $("summary").hidden = !snapshot;
  $("final-mail").hidden = !mails.length;
  $("diff-panel").hidden = !current.draft?.changes.length || demo;
  $("issue-panel").hidden = !!snapshot && !held.length && !pending && !dirty && !stale && !!mails.length;
  $("to-mail").hidden = !mails.length;
  $("to-issues").hidden = !held.length && !pending;
  $("to-account").hidden = current.offline || !current.mail_setup;
  $("held").hidden = !held.length;
  $("send-sample").hidden = current.example_active || !!snapshot?.preview_only;
  if (!snapshot) {
    if (!pending) feedback("review-guide", !current.quote_book ? "先到「报价与联系人」选择报价表。也可以直接打开虚构样信预览。" : !current.contact_count ? "请先选择联系人表，或手动添加客户。" : "点击「生成本批预览」查看邮件。");
    return;
  }
  $("totals").replaceChildren();
  const totals = [[mails.length,"封预览邮件"],[recipientCount(snapshot),"位收件人"],[mails.filter(m=>m.parts.length>1).length,"封合并料号"],[snapshot.held.length,"条联系人暂缓"],[snapshot.issues.length,"行报价未纳入"]];
  for (const [i,[n,caption]] of totals.entries()) {
    const cell = make("div"); if (n && i>2) cell.className="attention";
    cell.append(make("strong",n),make("span",caption)); $("totals").append(cell);
  }
  const note = pending ? "文件变动尚未处理，当前显示旧预览。" :
    dirty || stale ? "当前显示旧预览。请重新核对本批。" :
    demo ? "虚构样信预览" : snapshot.book.file + " · " + snapshot.book.sheet + "　/　" + (current.contact_file?.name || "已导入的名单");
  const msg = current.example_active ? "练习示例只供预览。" : snapshot.preview_only ? "当前为演示发件人。设置真实邮箱后需重新预览。" : current.mail_setup || `发件邮箱 ${snapshot.account.address}`;
  $("batch-note").textContent = note + "　" + msg;
  $("sample-help").textContent = current.example_active ? "请退出练习示例后再验证真实发信。" : !snapshot.account.sample_to ? "如需先发给自己，请到「业务邮箱」填写本人样信测试邮箱并重新预览。" : "样信只会发到 " + snapshot.account.sample_to;
  if ((dirty || stale) && !pending) feedback("review-guide", "报价、联系人或设置已变化，请点击「生成本批预览」重新核对。",true);
  else if (!pending && mails.length && held.length) feedback("review-guide", "以下记录未纳入本批，核实后可直接修改。正常记录已生成预览。");
  else if (!pending && !mails.length) feedback("review-guide", "本批未生成邮件。" + (held.length ? "请按下方原因修改，保存后会重新核对。" : "请先添加联系人。"), true);
  const seconds = Math.max(0,mails.length-1)*snapshot.settings.interval;
  $("send-info").textContent = `共 ${mails.length} 封，最少需要 ${Math.ceil(seconds/60)} 分钟。核对时段后再确认。`;
  if (current.trial && !current.offline) $("send-info").textContent += " 试用需保持窗口打开。关窗会暂停尚未提交的批次，重开后需手动确认续发。";
  if (!$("starts").value && !$("send-panel").hidden) {
    const start = new Date(current.batch_time+":00Z");
    const end = new Date(start.getTime()+(Math.ceil(seconds/60)+15)*60000);
    $("starts").value=current.batch_time;
    if (end.toISOString().slice(0,10)===current.batch_time.slice(0,10)) $("approve-form").elements.ends.value=end.toISOString().slice(0,16);
    else $("send-info").textContent += " 今日剩余时间较短，请在同一天内选择足够长的时段。";
  }
}
function contactReason(row, person = row) {
  const reason = row.reason || "";
  const demand = String(person.demand_at || "").trim().toUpperCase();
  if (reason.startsWith("需求时间")) {
    if (/^[A-Z0-9][A-Z0-9._/+ -]{2,99}$/.test(demand) && /[A-Z]/.test(demand) && /\d/.test(demand) &&
        (demand === person.part || usable().includes(demand) || !/^\d{4}-\d{2}-\d{2}T/.test(demand))) {
      return "需求时间一栏像是填了料号。请在主推料号中选正确型号，再填写客户实际提出需求的日期和时间。";
    }
    if (reason.includes("近 14 天")) return "该需求超过 14 天或时间晚于现在。请查原始记录，只修正填错的时间。";
    if (reason.includes("夏令时")) return "原需求时间处于夏令时切换时段。请按原始记录确认准确时间和时区。";
    return "请填写客户实际提出需求的日期和时间，并核对时间所属时区。";
  }
  if (reason.startsWith("核实日期")) {
    return person.verified === false ? "这位联系人尚未核实。请核实邮箱后重新导入名单。" :
      "请核对实际确认邮箱的日期，须在近 14 天内。";
  }
  if (reason.startsWith("完整料号（part）")) return "料号未匹配有效报价。请选择正确的主推料号，或检查该料号的报价。";
  if (reason.startsWith("邮箱（email）")) return "请填写联系人经核实的完整邮箱。";
  return reason;
}
function issueAction(row, pending) {
  if (pending) return "先处理导入";
  if (row.row) {
    const b=make("button", "核对报价");b.className="quiet"; b.onclick=()=>openQuote(row.row);return b;
  }
  if (!row.source_row) return "请核对名单";
  const b=make("button", "修改联系人");b.className="quiet";
  b.onclick=act(b,async()=>{
    await loadPeople();
    const index=people.findIndex(x=>x.source_sheet===row.source_sheet && x.source_row===row.source_row);
    if(index<0) throw new Error("名单已变化，请重新预览。");
    personDialog(index,contactReason(row,people[index]));
  });return b;
}
async function enterReview(force=false) {
  changeView("review");
  await queuePreview(async isLatest => {
    await refresh();
    if (isLatest() && active === "review" && !hasPendingSources() && current.quote_book && current.contact_count &&
        (force || current.preview_stale || !current.draft || current.draft.snapshot.demo)) {
      await commitPreview({template:$("template-select").value,demo:false,overrides:form("overrides-form")},
        reviewControlsRevision,isLatest);
    }
  });
}
async function inputsUpdated(msg) {
  workspaceEvents?.postMessage("import");
  if (active === "review") await enterReview(true);
  else await refresh();
  message(msg + "。原文件未改动。");
}
on("try-example","click",async()=>{
  await api("trial-example",{});
  workspaceEvents?.postMessage("example");
  await enterReview(true);
});
async function exitExample() {
  if(!confirm("退出后会清除示例报价、联系人和对示例的本机修改。跳过名单、负责人和个人模板会保留。")) return;
  const result = await api("trial-exit-example",{quotes:current.book_revision,contacts:current.contact_revision,confirmed:true});
  workspaceEvents?.postMessage("example");
  changeView("intake");
  await refresh();
  message(result.message);
}
on("trial-exit-example","click",exitExample);
on("review-exit-example","click",exitExample);
$("issue-only").onclick=()=>{issuesOnly=!issuesOnly;quoteList();guideIntake();};
$("to-intake").onclick=()=>{changeView("intake");refreshWorkspace();};
$("to-mail").onclick=()=>locate("final-mail");
$("to-issues").onclick=()=>hasPendingSources()?$("to-intake").click():locate("issue-panel");
$("to-account").onclick=()=>changeView("mailbox");

$("template-select").onchange=act(null,async()=>{
  reviewControlsRevision++;
  showReview();
  if(!hasPendingSources() && current.draft) await preview(current.draft.snapshot.demo);
});
$("overrides-form").oninput=()=>{
  reviewControlsRevision++;
  showReview();
};
for (const [label,id] of [["drop-quote","quote-file"],["drop-contact","contacts-file"]]) {
  const zone=$(label);
  for(const name of ["dragover","dragleave","drop"]) zone.addEventListener(name,e=>{
    e.preventDefault();zone.classList.toggle("drag",name==="dragover");
    if(name!=="drop") return;
    if(current?.example_active) return message("请先退出示例，再导入自己的表格。",true);
    if($(id).disabled) return;
    if(e.dataTransfer.files.length!==1) return message("请一次放入一个文件。",true);
    $(id).files=e.dataTransfer.files;$(id).dispatchEvent(new Event("change",{bubbles:true}));
  });
}
$("fill-open").onclick=()=>{
  fillRevision=current.book_revision;$("fill-form").reset();feedback("fill-error","");
  for(const key of Object.keys(blankLabels)) $("fill-form").elements[key].closest("label").hidden=!missingFields().includes(key);
  $("fill-dialog").showModal();
};
$("fill-close").onclick=()=>$("fill-dialog").close();
on("fill-form","submit",async()=>{
  const {count}=await api("fill-missing",{...form("fill-form"),revision:fillRevision});
  $("fill-dialog").close();await inputsUpdated(`已补充 ${count} 个空白项`);
},"fill-error");
async function loadPeople() {
  const data = await api("contact-list",{});
  if (data.revision !== current.contact_revision) {await refresh();throw new Error("名单已变动，请重新查看。");}
  personRevision = data.revision;people=data.rows;
}
function showPeople() {
  const keyword=$("person-search").value.trim().toLowerCase();
  const results=[];
  for (const [i,row] of people.entries()) {
    if (![row.company,row.name,row.email,row.part].join(" ").toLowerCase().includes(keyword)) continue;
    const b=make("button","修改"); b.className="quiet";
    b.onclick=()=>{$("people-dialog").close();personDialog(i);};
    results.push([row.company,row.name,row.email,row.part,b]);
  }
  $("people").replaceChildren(table(["公司","联系人","邮箱","料号",""],results));
}
function personDialog(index,reason="") {
  editingIndex=index;
  const person=index===null?{}:people[index], f=$("person-form");f.reset();
  const zone=current.preferences.zone;
  const choices=usable().map(p=>[p,p]);
  if(!choices.some(([p])=>p===person.part) && person.part) choices.unshift([person.part,person.part+"（未匹配）"]);
  {
    const select=f.elements.part;
    select.replaceChildren(new Option("请选择有效料号",""), ...choices.map(([p,t])=>new Option(t,p)));
    select.value=person.part || (index===null && usable().length===1 ? usable()[0] : "");
  }
  const values={...person,zone,purpose:person.purpose||"initial"};
  // Explicit offsets are preserved as instants. Ambiguous dates are never guessed.
  if (person.demand_at) {
    const raw=person.demand_at;
    const date=new Date(raw);
    if (/^\d{4}-\d\d-\d\d[T ]\d\d:\d\d.*(Z|[+-]\d\d:\d\d)$/.test(raw) && Number.isFinite(date.getTime())) {
      const parts=Object.fromEntries(new Intl.DateTimeFormat("en-CA",{timeZone:zone,year:"numeric",month:"2-digit",day:"2-digit",hour:"2-digit",minute:"2-digit",second:"2-digit",hourCycle:"h23"}).formatToParts(date).map(p=>[p.type,p.value]));
      values.demand_at=`${parts.year}-${parts.month}-${parts.day}T${parts.hour}:${parts.minute}:${parts.second}`;
    } else values.demand_at=/^\d{4}-\d\d-\d\d[T ]\d\d:\d\d(:\d\d)?$/.test(raw) ? raw.replace(" ","T") : "";
  }
  if (!/^\d{4}-\d\d-\d\d$/.test(values.verified_on || "")) values.verified_on="";
  fill("person-form",values);
  personTime = {display: f.elements.demand_at.value, raw: person.demand_at, zone};
  $("person-remove").hidden=index===null;
  $("person-title").textContent=index===null?"添加联系人":"修改本批联系人";
  $("person-tip").textContent = reason || (person.demand_at && !values.demand_at ?
    "请核对原表，填写客户实际提出需求的日期和时间。" : "");
  $("person-source").hidden = index === null;
  $("person-source").open = false;
  $("person-raw").textContent = [
    person.source_row ? [(person.source_sheet || "联系人表"), `第 ${person.source_row} 行`].join(" · ") : "",
    "需求时间  " + (person.demand_at || "空白"),
    "核实日期  " + (person.verified_on || "空白")
  ].filter(Boolean).join("\n");
  feedback("person-error","");$("contact-dialog").showModal();
  if (!f.elements.demand_at.value) f.elements.demand_at.focus();
}
$("person-close").onclick=()=>$("contact-dialog").close();
$("people-close").onclick=()=>$("people-dialog").close();
$("person-search").oninput=showPeople;
on("contact-new","click",async()=>{await loadPeople();personDialog(null);});
on("contact-list","click",async()=>{await loadPeople();$("person-search").value="";showPeople();$("people-dialog").showModal();});
async function savePerson(remove) {
  const fields=form("person-form");
  if (remove && !confirm("将该联系人从本批名单移除？原始表格保持不变。"))return;
  if (!remove && !usable().includes(fields.part)) throw new Error("请从报价表中选择可用的主推料号。");
  if (personTime.display && fields.demand_at === personTime.display && fields.zone === personTime.zone &&
      /(?:Z|[+-]\d\d:\d\d)$/.test(personTime.raw || "")) fields.demand_at = personTime.raw;
  await api("contact-row",{...fields,index:editingIndex,revision:personRevision,remove});
  $("contact-dialog").close();
  try {await inputsUpdated(remove?"已移出本批":"联系人已保存");}
  catch(error){message(error.message,true);}
}
on("person-form","submit",()=>savePerson(false),"person-error");
on("person-remove","click",()=>savePerson(true),"person-error");

$("status").onclick=()=>message("");
