"use strict";
const assert = require("node:assert/strict");
const {readFileSync} = require("node:fs");
const {join, dirname} = require("node:path");
const {chromium} = require(process.env.OUTREACH_PLAYWRIGHT);
const {expectPreviewText} = require("./preview_checks.cjs");

const [endpoint, trialData, fixtures] = process.argv.slice(2);
const inputs = JSON.parse(readFileSync(join(fixtures, "ui-input.json"), "utf8"));
const session = new URL(readFileSync(join(trialData, "session.url"), "utf8"));
const headers = {"X-Outreach-Token": session.hash.slice(1), Origin:session.origin};
const button = (page, name) => page.getByRole("button", {name, exact:true});
const text = (page, selector, str) => page.locator(selector).getByText(str, {exact:false}).waitFor();
const action = async (route, data) => {
  const response = await fetch(session.origin + "/api/" + route,
    {method:"POST", headers:{...headers,"Content-Type":"application/json"}, body:JSON.stringify(data)});
  return [response.status, await response.json()];
};
const state = async () => (await fetch(session.origin + "/api/state", {headers})).json();

async function checkTrial(page) {
  const errors = [], outside = [];
  page.on("pageerror", error => errors.push(error.message));
  page.on("request", request => {
    if (/^https?:/.test(request.url()) && new URL(request.url()).origin !== session.origin) outside.push(request.url());
  });
  await page.locator("body[data-ready=true]").waitFor();
  assert.equal((await state()).trial, true);
  assert.equal((await state()).offline, true);
  await text(page, "#mode-mark", "离线验收 · 外发已关闭");
  assert.equal(await button(page,"内置浏览器").isVisible(),true);
  await button(page,"业务邮箱").click();
  await page.getByRole("heading",{name:"添加或检查发件邮箱",exact:true}).waitFor();
  await text(page,"#account-target","smtp.qq.com:465");
  await button(page,"报价与联系人").click();
  await button(page, "用示例体验").click();
  await text(page, "#batch-note", "示例报价");
  assert.deepEqual(await page.locator("#totals strong").allTextContents(), ["2","2","1","1","0"]);
  await page.frameLocator("#mail-preview").getByText("DEMO-SSD-2TB", {exact:true}).waitFor();
  assert.equal(await page.locator("#send-panel").isVisible(), false);
  assert.equal(await page.locator("#send-sample").isVisible(), false);

  await button(page, "报价与联系人").click();
  await text(page, "#next-title", "正在使用虚构示例");
  assert.equal(await page.locator("#quote-file").isEnabled(), false);
  assert.equal(await page.locator("#contacts-file").isEnabled(), false);
  assert.match((await action("begin-import",{kind:"quotes",name:"own.xlsx"}))[1].error,/退出示例/);
  await page.getByText("跳过名单与负责人",{exact:true}).click();
  await page.locator("#skip-file").setInputFiles({name:"skip.txt",mimeType:"text/plain",buffer:Buffer.from("ignored@customer.test\n")});
  await text(page,"#source-count","跳过 1 条");
  const initial = await state();
  await button(page, "查看和修改").click();
  await page.getByRole("row").filter({hasText:"Sam"}).getByRole("button",{name:"修改"}).click();
  await page.getByLabel("联系人姓名").fill("Sam Edited");
  await button(page, "保存联系人").click();
  await text(page, "#contacts-meta", "本机已改");
  const oldExit = await action("trial-exit-example",{contacts:initial.contact_revision,quotes:initial.book_revision,confirmed:true});
  assert.equal(oldExit[0],400);
  page.once("dialog", dialog => dialog.dismiss());
  await button(page, "退出示例，使用自己的表格").click();
  assert.equal((await state()).example_active, true);
  page.once("dialog", dialog => dialog.accept());
  await button(page, "退出示例，使用自己的表格").click();
  await text(page, "#status", "已退出示例");
  const exited = await state();
  assert.equal(exited.contact_count,0);
  assert.equal(exited.skip_count,1);
  assert.equal(exited.draft,null);

  await page.locator("#quote-file").setInputFiles(join(fixtures,"missing-offer.xlsx"));
  await text(page, "#quote-meta", "Test Quote");
  assert.equal(await page.locator("#load-quotes").isVisible(),false);
  await button(page,"批量补齐空白项").click();
  await page.locator("#fill-form").getByLabel("贸易条款").fill("EXW");
  await page.locator("#fill-form").getByLabel("交期").fill("3 business days");
  await button(page,"应用到空白项").click();
  await text(page, "#quote-count", "可用 1 / 1");

  await page.locator("#contacts-file").setInputFiles(join(fixtures,"single-contact.xlsx"));
  await text(page,"#contacts-meta","single-contact.xlsx");
  assert.equal(await page.locator("#load-contacts").isVisible(),false);

  await page.locator("#contacts-file").setInputFiles(inputs.contacts);
  await page.locator("#contact-sheets option").filter({hasText:"错填示例"}).waitFor({state:"attached"});
  assert.equal(await page.locator("#contact-sheets").inputValue(),"");
  assert.equal(await page.locator("#contact-count").textContent(),"待读取");
  await text(page,"#contacts-meta","single-contact.xlsx");
  await page.getByLabel("联系人工作表").selectOption("错填示例");
  await button(page,"读取联系人").click();
  await text(page,"#contacts-meta","错填示例");
  await text(page,"#next-title","报价和名单已读入");
  await button(page,"查看本批预览").click();
  await text(page,"#review-guide","本批未生成邮件");
  assert.equal(await page.locator("#send-panel").isVisible(),false);
  await button(page,"修改联系人").click();
  await page.locator("#contact-dialog[open]").waitFor();
  const tip = await page.locator("#person-tip").textContent();
  assert.match(tip,/需求时间一栏像是填了料号/);
  assert.doesNotMatch(tip,/demand_at|\+08:00|\.\d{3,}/);
  assert.equal(await page.locator("#person-raw").isVisible(),false);
  await page.getByText("查看原表值",{exact:true}).click();
  await text(page,"#person-raw","TEST-01");
  await page.getByLabel("实际需求时间").fill("2000-01-01T09:00");
  await button(page,"保存联系人").click();
  await text(page,"#person-error","过去 14 天");
  await page.getByLabel("实际需求时间").fill(inputs.demand.slice(0,16));
  await page.getByLabel("实际核实日期").fill(inputs.verified);
  await button(page,"保存联系人").click();
  await text(page,"#envelope","buyer@customer.test");
  assert.deepEqual(await page.locator("#totals strong").allTextContents(),["1","1","0","0","0"]);
  assert.equal(await page.locator("#send-panel").isVisible(),false);
  assert.equal(await page.locator("#review-exit-example").isVisible(),false);
  assert.equal((await state()).skip_count,1);
  for (const route of ["approve","probe","reconcile","assist","resume"]) {
    assert.equal((await action(route,{}))[0],400,route);
  }
  const draft = (await state()).draft;
  assert.equal((await action("sample",{seal:draft.seal}))[0],400);
  assert.equal((await action("schedule-sample",{seal:draft.seal}))[0],400);
  await button(page,"模拟平台").click();
  await button(page,"模拟会话过期").click();
  await text(page,"#mock-state","模拟登录已过期");
  await button(page,"模拟入口改版").click();
  await text(page,"#mock-state","已复核模拟报告");
  await page.frameLocator("#mock-frame").getByRole("link",{name:"Insights / Demand →"}).click();
  await page.frameLocator("#mock-frame").getByText("Demo Hardware",{exact:true}).waitFor();
  await button(page,"审核与预览").click();
  await text(page,"#envelope","buyer@customer.test");
  await page.screenshot({path:join(dirname(fixtures),"embedded-review.png"),fullPage:true});
  for (let attempt = 0; attempt < 3; attempt++) {
    await button(page,"打开虚构样信预览").click();
    await text(page,"#version","虚构样信 · 1 封");
    const sample = await expectPreviewText(page, "Demo enterprise SSD");
    const bounds = await sample.boundingBox();
    assert.ok(bounds?.width > 0 && bounds?.height > 0, "Sample quote cell has no rendered area");
    await button(page,"生成本批预览").click();
    await text(page,"#envelope","buyer@customer.test");
  }
  console.log("Native WebView2 sample quote: visible after all 3 switches");
  assert.deepEqual(errors,[]);
  assert.deepEqual(outside,[]);
}

(async()=>{
  const browser=await chromium.connectOverCDP(endpoint);
  const page=browser.contexts().flatMap(c=>c.pages()).find(p=>p.url().startsWith(session.origin));
  assert.ok(page,"native WebView2 workbench was not found");
  await checkTrial(page);
  console.log("Embedded trial: example, explicit exit, file isolation, single/multi-sheet, batch fill, zero reasons, edit, offline locks, mock recovery");
  process.exit(0);
})().catch(error=>{console.error(error.stack);process.exit(1);});
