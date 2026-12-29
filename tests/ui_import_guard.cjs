"use strict";
const assert = require("node:assert/strict");
const {spawn} = require("node:child_process");
const {readFileSync} = require("node:fs");
const {join} = require("node:path");
const {launchEdge, expectPreviewText} = require("./preview_checks.cjs");

const [workspace, install, offers] = process.argv.slice(2);
const session = join(workspace, "session.url");
const buyer = "legacy-buyer@customer.test";
const testAddress = "self@example.test";

async function testImports(browser, url) {
  const origin = new URL(url);
  const headers = {"X-Outreach-Token": origin.hash.slice(1)};
  const errors = [];
  const context = await browser.newContext();
  async function open() {
    const tab = await context.newPage();
    tab.on("pageerror", error => errors.push(error.message));
    await tab.goto(url);
    await tab.locator("body[data-ready=true]").waitFor();
    assert.equal(await tab.locator("#app-version").textContent(), "0.1.12");
    return tab;
  }
  const button = (tab, name) => tab.getByRole("button", {name, exact: true});
  const intake = tab => button(tab, "报价与联系人").click();
  const review = tab => button(tab, "审核与预览").click();
  const preview = tab => button(tab, "生成本批预览").click();
  const submit = tab => button(tab, "核对并确认发送");
  const sample = tab => button(tab, "确认发送一封样信");
  async function state() {
    const response = await context.request.get(origin.origin + "/api/state", {headers});
    assert.ok(response.ok());
    return response.json();
  }
  async function verifyServerBlocked(label, seal = null) {
    seal ||= (await state()).draft.seal;
    const actions = {preview: {}, approve: {seal}, sample: {seal, index: 0, to: testAddress, confirmed: testAddress}};
    for (const [name, data] of Object.entries(actions)) {
      const response = await context.request.post(origin.origin + "/api/" + name, {headers, data});
      assert.equal(response.status(), 400);
      assert.match((await response.json()).error, new RegExp(label + "有待处理"));
    }
  }
  async function guarded(tab) {
    await review(tab);
    await tab.locator("#review-guide").getByText("有新文件或导入设置尚未成功读取", {exact: false}).waitFor();
    assert.equal(await submit(tab).isVisible(), false);
    await sample(tab).waitFor();
    assert.equal(await sample(tab).isEnabled(), false);
    await preview(tab);
    await tab.locator("#status").getByText("有新文件或导入设置尚未成功读取", {exact: false}).waitFor();
  }
  async function choose(tab, sheet) {
    await tab.locator("#quote-file").setInputFiles(offers);
    await tab.locator("#sheets option").filter({hasText: sheet}).waitFor({state: "attached"});
    await tab.locator("#sheets").selectOption(sheet);
  }
  async function confirmDiscard(tab, kind, includes) {
    assert.match(await confirmAction(tab, button(tab, "放弃变动，沿用已导入的" + kind)), includes);
  }
  async function confirmAction(tab, control, value) {
    await tab.bringToFront();
    const accepted = tab.waitForEvent("dialog").then(async dialog => {
      const content = dialog.message();
      await dialog.accept(value);
      return content;
    });
    const [content] = await Promise.all([accepted, control.click()]);
    return content;
  }

  let tab = await open();
  await tab.locator("#contacts-meta").getByText("旧版已导入，来源文件未记录 · 1 条", {exact: true}).waitFor();
  await review(tab);
  await tab.locator("#envelope").getByText(buyer, {exact: false}).waitFor();
  assert.match(await tab.locator("#envelope").textContent(), /Legacy template/);
  await tab.locator("#template-select").selectOption("Legacy");
  await preview(tab);
  await tab.locator("#envelope").getByText("Legacy template", {exact: false}).waitFor();
  await intake(tab);
  await choose(tab, "Offer A");
  await button(tab, "读取报价").click();
  await tab.locator("#quote-meta").getByText("Offer A", {exact: false}).waitFor();
  await review(tab);
  await tab.locator("#overrides-form").locator("..").getByText("调整本批发信设置", {exact: true}).click();
  await tab.locator("#overrides-form input[name=interval]").fill("12");
  await preview(tab);
  await tab.locator("#version").getByText("发送间隔 12 秒", {exact: false}).waitFor();
  await expectPreviewText(tab, "USD 100 per unit");
  const other = await open();
  await review(other);
  await expectPreviewText(other, "USD 100 per unit");

  await intake(tab);
  await tab.locator("#sheets").selectOption("Offer B");
  assert.equal(await tab.locator("#quote-count").textContent(), "待读取");
  assert.match(await tab.locator("#quote-meta").textContent(), /Offer A/);
  await guarded(tab);
  await guarded(other);
  await verifyServerBlocked("报价");
  await tab.reload();
  await guarded(tab);
  await tab.close();
  tab = await open();
  await guarded(tab);

  await intake(tab);
  await confirmDiscard(tab, "报价", /Offer A/);
  await tab.locator("#quote-feedback").getByText("已放弃导入变动", {exact: false}).waitFor();
  await review(tab);
  await submit(tab).waitFor();
  await expectPreviewText(tab, "USD 100 per unit");
  await intake(tab);
  await choose(tab, "Offer B");
  await button(tab, "读取报价").click();
  await tab.locator("#quote-meta").getByText("Offer B", {exact: false}).waitFor();
  await review(tab);
  await preview(tab);
  await expectPreviewText(tab, "USD 280 per unit");
  assert.equal(await tab.frameLocator("#mail-preview").getByText("USD 100 per unit", {exact: true}).count(), 0);
  await tab.getByText("纯文本与报价依据", {exact: true}).click();
  await tab.locator("#mail-text").getByText("USD 280 per unit", {exact: false}).waitFor();
  await tab.locator("#mail-evidence").getByText("Offer B ·", {exact: false}).waitFor();
  assert.match(await tab.locator("#mail-evidence").textContent(), /B2 280/);
  await confirmAction(tab, sample(tab), testAddress);
  await tab.locator("#status").getByText("离线验收实例已关闭外发", {exact: true}).waitFor();

  await intake(tab);
  if (await tab.locator("#default-fields").getAttribute("open") === null)
    await tab.locator("#default-fields summary").click();
  await tab.getByLabel("缺省交期").fill("4 business days");
  await tab.reload();
  await guarded(tab);
  await verifyServerBlocked("报价");
  await intake(tab);
  await confirmDiscard(tab, "报价", /Offer B/);
  await tab.locator("#quote-feedback").getByText("已放弃导入变动", {exact: false}).waitFor();
  await review(tab);
  await submit(tab).waitFor();

  await intake(tab);
  await tab.locator("#contacts-file").setInputFiles({
    name: "broken-contacts.xlsx", mimeType: "application/vnd.openxmlformats-officedocument.spreadsheetml.sheet",
    buffer: Buffer.from("corrupt xlsx")
  });
  await tab.locator("#contacts-feedback").getByText("无法读取 Excel 文件", {exact: false}).waitFor();
  assert.equal(await tab.locator("#contact-count").textContent(), "待读取");
  await guarded(other);
  await tab.reload();
  await guarded(tab);
  await verifyServerBlocked("联系人");
  await button(tab, "打开虚构样信预览").click();
  await expectPreviewText(tab, "Demo enterprise SSD");
  assert.equal(await sample(tab).isEnabled(), true);
  await confirmAction(tab, sample(tab), testAddress);
  await tab.locator("#status").getByText("离线验收实例已关闭外发", {exact: true}).waitFor();

  await intake(tab);
  await confirmDiscard(tab, "联系人", /来源文件未记录 · 1 条/);
  await tab.locator("#contacts-feedback").getByText("已放弃导入变动", {exact: false}).waitFor();
  await review(tab);
  await preview(tab);
  await tab.locator("#envelope").getByText(buyer, {exact: false}).waitFor();
  assert.deepEqual((await state()).pending_imports, {});
  await submit(tab).waitFor();

  await button(tab, "业务邮箱").click();
  const priorAddress = await tab.locator("#account-select").inputValue();
  const secondAddress = "second@sample.test";
  await tab.locator("#account-select").selectOption("");
  await tab.getByLabel("发件姓名").fill("Second Sender");
  await tab.getByLabel("公司", {exact:true}).fill("Example Hardware");
  await tab.getByLabel("发件邮箱", {exact:true}).fill(secondAddress);
  await button(tab, "保存身份").click();
  await tab.locator("#identity").getByText(secondAddress, {exact:true}).waitFor();
  await review(tab);
  await tab.locator("#envelope").getByText(secondAddress, {exact:false}).waitFor();
  await button(tab, "业务邮箱").click();
  await tab.locator("#account-select").selectOption(priorAddress);
  await tab.locator("#account-feedback").getByText("已切换发件身份", {exact:false}).waitFor();
  await review(tab);
  await tab.locator("#envelope").getByText(priorAddress, {exact:false}).waitFor();
  await tab.locator("#approve-form input[name=starts]").fill("2030-01-01T10:00");
  await tab.locator("#approve-form input[name=ends]").fill("2030-01-01T10:20");
  const confirmText = await confirmAction(tab, submit(tab));
  assert.match(confirmText, new RegExp("发件人 " + priorAddress.replace(".", "\\.")));
  await tab.locator("#approve-feedback").getByText("离线验收实例禁止批准发送", {exact:true}).waitFor();
  assert.deepEqual(errors, []);
  await context.close();
}

(async () => {
  const service = spawn(join(install, "runtime", "python.exe"), ["-I", "-B", join(install, "start.py"),
    "--verify-only", "--no-open", "--data", workspace], {windowsHide: true, stdio: "ignore"});
  let browser;
  try {
    let url;
    for (let attempt = 0; attempt < 100 && !url; attempt++) {
      try { url = readFileSync(session, "utf8"); }
      catch (error) {
        if (error.code !== "ENOENT") throw error;
        await new Promise(resolve => setTimeout(resolve, 100));
      }
    }
    assert.ok(url, "No local workbench session started");
    browser = await launchEdge();
    await testImports(browser, url);
    console.log("0.1.12 package: 0.1.5 profile, quote switch, defaults, damaged XLSX, refresh, reopened and parallel windows, and both sample routes passed");
  } finally {
    if (browser) await browser.close();
    service.kill();
  }
})().catch(error => {console.error(error.stack); process.exitCode = 1;});
