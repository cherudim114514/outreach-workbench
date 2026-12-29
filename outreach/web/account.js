"use strict";

const accountFields = $("account-form").elements;
const accountServers = $("account-server-inputs");
const providerNames = {qq:"个人 QQ 邮箱", aliyun:"阿里企业邮箱（含 Bluelite）", custom:"自定义加密服务器"};
const serverKeys = ["smtp_host","smtp_port","smtp_mode","imap_host","imap_port"];
const targetKeys = ["address","provider","username","sent_folder",...serverKeys];
let accountRevision = 0;
let accountBusy = false;

function clearAccountFeedback(clearSecret = false) {
  accountRevision++;
  if (clearSecret) accountFields.password.value = "";
  $("account-results").replaceChildren();
  $("account-results").hidden = true;
  feedback("account-feedback","");
}

function applyProvider(provider) {
  accountFields.provider.value = provider;
  fill("account-form", current.mail_presets[provider] || {
    smtp_host:"",smtp_port:"465",smtp_mode:"tls",imap_host:"",imap_port:"993"
  });
}

function showAccountTarget() {
  const provider = accountFields.provider.value;
  const custom = provider === "custom";
  for (const field of accountServers.querySelectorAll("input,select")) field.disabled = !custom;
  const host = key => accountFields[key].value.trim() || "待填";
  $("account-target").textContent = providerNames[provider] + " · SMTP " +
    host("smtp_host") + ":" + host("smtp_port") + " (" + host("smtp_mode").toUpperCase() +
    ") · IMAP " + host("imap_host") + ":" + host("imap_port") + " (TLS)";
  $("account-provider-note").textContent = provider === "qq"
    ? "QQ 邮箱请启用 IMAP/SMTP，并填写本人客户端授权码。"
    : provider === "aliyun" ? "请使用本人获准的阿里企业邮箱。三方客户端安全密码及访问权限按企业设置。"
    : "请核对服务商提供的加密服务器。修改目标后需重新填写授权码。";
}

function populateAccount(account) {
  $("account-form").reset();
  clearAccountFeedback(true);
  if (account) {
    applyProvider(account.provider || "custom");
    fill("account-form", account);
    $("server-fields").open = accountFields.provider.value === "custom";
  } else {
    applyProvider(current.default_mail_provider);
    $("server-fields").open = false;
  }
  showAccountTarget();
  if (account && current.legacy_mail_targets.includes(account.address))
    feedback("account-feedback","此身份来自旧版。请为当前服务器重新输入授权码并保存身份。");
}

function showAccount() {
  options("account-select", [["", "新建身份"], ...Object.values(current.accounts).map(a=>[a.address,a.address])],
    current.account_selected || "");
  $("account-select").value = current.account_selected || "";
  populateAccount(current.accounts[current.account_selected]);
}

function providerChanged(provider) {
  const hadPassword = !!accountFields.password.value;
  clearAccountFeedback(true);
  applyProvider(provider);
  accountFields.username.value = accountFields.sent_folder.value = "";
  showAccountTarget();
  if (hadPassword) feedback("account-feedback","服务器已更改，已清空口令，请重新输入。");
}

$("account-form").addEventListener("input", event => {
  const key = event.target.name;
  if (key === "provider") return providerChanged(event.target.value);
  if (targetKeys.includes(key)) {
    const clearSecret = key !== "sent_folder";
    const hadPassword = clearSecret && !!accountFields.password.value;
    clearAccountFeedback(clearSecret);
    if (clearSecret) accountFields.sent_folder.value = "";
    if (hadPassword) feedback("account-feedback","账号或连接目标已更改，已清空口令，请重新输入。");
  }
  if (key === "password") clearAccountFeedback();
  showAccountTarget();
});

$("aliyun").onclick = () => providerChanged("aliyun");

on("account-select","change", async () => {
  const address = $("account-select").value;
  clearAccountFeedback(true);
  if (!address) {populateAccount(null);return;}
  await api("select-account",{address});
  workspaceEvents?.postMessage("identity");
  await refresh(true);
  feedback("account-feedback","已切换发件身份。请重新核对本批预览。");
}, "account-feedback");

async function performAccountCheck(event) {
  event.preventDefault();
  if (accountBusy || !accountFields.address.reportValidity()) return;
  clearAccountFeedback();
  const revision = accountRevision;
  const fields = form("account-form");
  accountBusy = $("probe").disabled = $("save-account").disabled = true;
  feedback("account-feedback","正在检查 SMTP、IMAP 和目录…");
  try {
    const pending = api("probe",fields);
    delete fields.password;
    const result = await pending;
    if (revision !== accountRevision) return;
    const labels = {smtp:"SMTP 登录",imap:"IMAP 登录",inbox:"收件箱（只读）",sent:"已发送目录（只读）"};
    const list = $("account-results");
    const passed = Object.keys(labels).every(key=>result[key].status === "ok");
    for (const [key,label] of Object.entries(labels)) {
      const entry = result[key];
      const status = {ok:"通过",failed:"未通过",skipped:"未检查"}[entry.status];
      list.append(make("li",label+"："+status+(entry.message ? "。"+entry.message : "")));
    }
    if (result.sent_folder && !accountFields.sent_folder.value) accountFields.sent_folder.value = result.sent_folder;
    list.hidden = false;
    feedback("account-feedback",passed ? "本次检查通过，连接已关闭。可完善发件姓名和公司后保存身份。" :
      "检查结束，连接已关闭。请查看各项结果。",!passed);
  } catch (error) {
    if (revision === accountRevision) feedback("account-feedback",error.message,true);
  } finally {
    accountBusy = $("probe").disabled = $("save-account").disabled = false;
  }
}
$("probe").onclick = performAccountCheck;

$("account-form").addEventListener("invalid", () =>
  feedback("account-feedback","请填写有效的发件邮箱。保存身份还需要发件姓名和公司。",true), true);
$("account-form").addEventListener("submit",async event=>{
  event.preventDefault();
  if (accountBusy) return;
  const fields = form("account-form");
  accountBusy = $("probe").disabled = $("save-account").disabled = true;
  try {
    const pending = api("account",fields);
    delete fields.password;
    await pending;
    workspaceEvents?.postMessage("identity");
    await refresh(true);
    feedback("account-feedback","已保存身份。可以检查邮箱连接。");
  } catch (error) {
    feedback("account-feedback",error.message,true);
  } finally {
    accountBusy = $("probe").disabled = $("save-account").disabled = false;
  }
});
window.addEventListener("pagehide",()=>clearAccountFeedback(true));
