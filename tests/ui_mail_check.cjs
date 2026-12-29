"use strict";
const assert = require("node:assert/strict");
const {readFileSync} = require("node:fs");
const {join} = require("node:path");
const {chromium} = require(process.env.OUTREACH_PLAYWRIGHT);
const [endpoint, workspace, fixture, screenshot, stage, offers] = process.argv.slice(2);
const session = new URL(readFileSync(join(workspace,"session.url"),"utf8"));
const ports = JSON.parse(readFileSync(join(fixture,"ready.json"),"utf8"));
const password = "Fixture-Only-Authentication-47";
const delay = ms => new Promise(resolve => setTimeout(resolve,ms));
const deliveries = () => readFileSync(join(fixture,"deliveries.jsonl"),"utf8").split(/\r?\n/).filter(Boolean).map(line=>JSON.parse(line));
const trace = () => readFileSync(join(fixture,"verbs.txt"),"utf8");
let browser;

async function until(condition, label, duration=12000) {
  const end = Date.now()+duration;
  while (Date.now()<end) {
    if (await condition()) return;
    await delay(150);
  }
  throw new Error("Timed out: "+label);
}

async function api(name, fields) {
  const headers = {"X-Outreach-Token":session.hash.slice(1)};
  if (fields !== undefined) {
    headers.Origin = session.origin;
    headers["Content-Type"] = "application/json";
  }
  const response = await fetch(session.origin+"/api/"+name,
    {headers,method:fields === undefined ? "GET":"POST",body:JSON.stringify(fields)});
  return {status:response.status,body:await response.json()};
}
async function state() { return (await api("state")).body; }
const time = minutes => new Date(Date.now()+minutes*60000).toISOString().slice(0,16);

(async()=>{
  browser = await chromium.connectOverCDP(endpoint);
  let page;
  await until(()=>{page=browser.contexts().flatMap(c=>c.pages()).find(p=>p.url().startsWith(session.origin+"/"));return !!page;},
    "embedded workbench");
  await page.locator("body[data-ready=true]").waitFor();
  const button = name => page.getByRole("button",{name,exact:true});
  const nav = name => button(name).click();
  const text = (selector, value) => page.locator(selector).getByText(value,{exact:false}).waitFor();
  async function accept(control, value, expected) {
    const confirmation = page.waitForEvent("dialog").then(async dialog=>{
      const message=dialog.message();
      await dialog.accept(value);
      if (expected) assert.match(message,expected);
    });
    await Promise.all([confirmation,control.click()]);
  }
  const form = page.locator("#account-form");
  const field = name => form.locator('[name="'+name+'"]');

  await text("#mode-mark","全功能试用 · 可真实发信");
  await nav("业务邮箱");
  if(stage==="reopen") {
    assert.equal(await field("address").inputValue(),"operator@qq.com");
    assert.equal(await field("provider").inputValue(),"custom");
    assert.equal(await field("smtp_port").inputValue(),String(ports.smtp));
    assert.equal(await field("password").inputValue(),"");
    await nav("登录邮箱并检查连接");
    await text("#account-feedback","本次检查通过");
    await nav("发送与回信");
    assert.equal(deliveries().length,1);
    assert.equal((await state()).order.batches[0].status,"paused");
    assert.equal((await state()).order.samples.filter(x=>x.starts)[0].status,"review");
    await delay(1200);
    assert.equal(deliveries().length,1);
    await accept(button("按原时段续发"));
    await until(()=>deliveries().length===2,"approved and manually resumed SMTP submission",85000);
    await until(async()=> (await state()).order.batches[0].status==="complete","batch verification",25000);
    assert.deepEqual(deliveries().map(d=>d.recipients),[["receiver@example.test"],["customer@qq.com"]]);
    console.log("Restart: custom settings and encrypted authorization restored; no automatic delivery; explicit resume submitted exactly one own-data test email.");
    return;
  }

  assert.equal(deliveries().length,0);
  assert.equal(trace(),"");
  assert.equal(await field("provider").inputValue(),"qq");
  await text("#account-target","smtp.qq.com:465");
  if (screenshot) await page.screenshot({path:screenshot,fullPage:true});
  await page.locator("#server-fields summary").click();
  await field("provider").selectOption("aliyun");
  await text("#account-target","smtp.qiye.aliyun.com:465");
  await field("provider").selectOption("custom");
  for(const [key,value] of Object.entries({smtp_host:"127.0.0.1",smtp_port:String(ports.smtp),
    imap_host:"127.0.0.1",imap_port:String(ports.imap)})) await field(key).fill(value);
  await field("address").fill("operator@qq.com");
  await field("password").fill(password);
  await field("smtp_mode").selectOption("starttls");
  await text("#account-feedback","已清空口令");
  assert.equal(await field("password").inputValue(),"");
  await field("smtp_mode").selectOption("tls");
  await field("password").fill(password);
  assert.equal(await field("name").inputValue(),"");
  assert.equal(await field("organization").inputValue(),"");
  await nav("登录邮箱并检查连接");
  await text("#account-feedback","本次检查通过");
  assert.equal(await field("sent_folder").inputValue(),"Sent Items");
  assert.equal(deliveries().length,0);
  assert.doesNotMatch(trace(),/(smtp DATA|imap UID|imap APPEND)/);
  await field("name").fill("Fixture Operator");
  await field("organization").fill("Fixture Team");
  await page.locator("#account-optional summary").click();
  await field("sample_to").fill("receiver@example.test");
  await nav("保存身份");
  await text("#account-feedback","已保存身份");
  assert.equal(await field("password").inputValue(),"");
  assert.deepEqual((await state()).accounts["operator@qq.com"].internal_domains,[]);
  await field("smtp_port").fill(String(ports.starttls));
  await nav("登录邮箱并检查连接");
  await text("#account-feedback","请输入服务商支持的邮箱密码或客户端授权码");
  await page.reload();
  await page.locator("body[data-ready=true]").waitFor();
  await nav("报价与联系人");
  await nav("用示例体验");
  await text("#batch-note","示例报价");
  const example = (await state()).draft;
  assert.equal(example.snapshot.example,true);
  assert.equal(await page.locator("#send-panel").isVisible(),false);
  assert.equal((await api("approve",{confirmation:"确认发送",seal:example.seal})).status,400);
  assert.equal((await api("sample",{seal:example.seal,index:0,to:"receiver@example.test",confirmed:"receiver@example.test"})).status,400);
  assert.equal(deliveries().length,0);
  await accept(page.locator("#review-exit-example"));
  await api("preferences",{zone:"UTC",interval:1});
  await page.locator("#quote-file").setInputFiles(join(offers,"test-quote-017.xlsx"));
  await text("#quote-meta","Test Quote");
  const seen = new Date(Date.now()-3600000);
  const csv = "company,name,email,part,demand_at,verified_on,source\nFixture Buyer,Example Buyer,customer@qq.com,TEST-01,"+
    seen.toISOString()+","+seen.toISOString().slice(0,10)+",local fixture\n";
  await page.locator("#contacts-file").setInputFiles({name:"fictional.csv",mimeType:"text/csv",buffer:Buffer.from(csv)});
  await text("#contacts-meta","fictional.csv");
  await nav("查看本批预览");
  await text("#envelope","customer@qq.com");
  await text("#send-info","试用需保持窗口打开");
  const cancelledDialog = page.waitForEvent("dialog").then(dialog=>dialog.dismiss());
  await Promise.all([cancelledDialog,button("核对并确认发送").click()]);
  assert.equal((await state()).order.batches.length,0);
  assert.equal(deliveries().length,0);
  console.log("Cancelling the real-send confirmation created no batch and submitted no message.");
  const old = (await state()).draft;
  const approval = {confirmation:"确认发送",starts:time(0),ends:time(15)};
  await page.getByRole("button",{name:"报价与联系人",exact:true}).click();
  await page.locator("#quote-file").setInputFiles(join(offers,"regression-offers-017.xlsx"));
  await page.locator("#sheets option").filter({hasText:"Offer B"}).waitFor({state:"attached"});
  const blocked = await api("approve",{...approval,seal:old.seal});
  assert.match(blocked.body.error,/待处理/);
  await page.locator("#sheets").selectOption("Offer B");
  await nav("读取报价");
  await text("#quote-meta","Offer B");
  await nav("审核与预览");
  await text("#envelope","customer@qq.com");
  assert.equal((await api("approve",{...approval,seal:old.seal})).status,400);
  assert.equal(deliveries().length,0);

  await nav("打开虚构样信预览");
  await text("#version","虚构样信");
  await accept(button("确认发送一封样信"),"receiver@example.test",/仅投递一封样信/);
  await until(()=>deliveries().length===1,"local sample");
  await text("#status","已发送副本核实");
  assert.deepEqual(deliveries()[0].recipients,["receiver@example.test"]);
  await nav("发送与回信");
  await nav("连接邮箱核对");
  await text("#mail-feedback","新增 1 条");
  await text("#reply-log","receiver@example.test");
  const priorDemo = (await state()).draft.seal;
  const requests = [];
  const observePreview = req => {
    if (req.url() === session.origin+"/api/preview") requests.push(req.postDataJSON().demo);
  };
  page.on("request",observePreview);
  await page.route("**/api/state",async route=>{await delay(700);await route.continue();},{times:1});
  await page.evaluate(()=>{
    document.querySelector('nav [data-view="review"]').click();
    document.querySelector('#demo-preview').click();
    if (!document.querySelector('#send-sample').disabled || !document.querySelector('#send-panel').hidden ||
        !document.querySelector('#schedule-sample').hidden) throw Error("Old preview controls were active while switching");
  });
  await page.locator("#schedule-sample").waitFor();
  const demo = (await state()).draft;
  assert.ok(demo.snapshot.demo && demo.seal !== priorDemo,"Explicit demo selection must finish with a fresh draft");
  assert.deepEqual(requests,[true],"Delayed entry refresh must not submit a formal preview after explicit demo selection");
  page.off("request",observePreview);
  assert.equal((await api("schedule-sample",{seal:priorDemo,index:0,to:"receiver@example.test",confirmed:"receiver@example.test",
    starts:time(3),ends:time(15)})).status,400);
  await page.locator("#schedule-sample summary").click();
  await page.locator("#sample-schedule-form [name=starts]").fill(time(3));
  await page.locator("#sample-schedule-form [name=ends]").fill(time(15));
  await accept(button("确认定时样信"),"receiver@example.test",/定时|指定时段/);
  await text("#samples","待提交");
  await nav("审核与预览");
  await nav("生成本批预览");
  await text("#envelope","customer@qq.com");
  await page.locator("#starts").fill(time(1));
  await page.locator('#approve-form [name="ends"]').fill(time(15));
  const firstPreview = (await state()).draft;
  assert.equal(deliveries().length,1);
  await accept(button("核对并确认发送"),undefined,/关闭后暂停/);
  await text("#trial-queue-note","关闭试用窗口");
  const order = (await state()).order;
  assert.equal(order.batches[0].id,firstPreview.snapshot.id);
  assert.equal(order.batches[0].status,"active");
  assert.equal(deliveries().length,1);
  console.log("Trial: presets, read-only check before real use, saved identity, example send guard, old price guard, sample and linked reply verified.");
})().finally(async()=>{if(browser) await browser.close();}).catch(error=>{console.error(error.stack);process.exitCode=1;});
