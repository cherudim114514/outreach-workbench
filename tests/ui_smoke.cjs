"use strict";
const {readFileSync} = require("node:fs");
const {spawn} = require("node:child_process");
const assert = require("node:assert/strict");
const {launchEdge, expectPreviewText} = require("./preview_checks.cjs");
const {basename, join} = require("node:path");

(async () => {
  const session = join(process.argv[2], "session.url");
  const install = process.argv[4];
  const service = install && spawn(join(install, "runtime", "python.exe"),["-I", "-B", join(install,"start.py"),
    "--verify-only","--no-open","--data",process.argv[2]],{windowsHide:true,stdio:"ignore"});
  let browser;
  try {
    let url;
    for (let i=0;i<100 && !url;i++) {
      try { url = readFileSync(session,"utf8"); }
      catch (error) {
        if (error.code !== "ENOENT") throw error;
        await new Promise(resolve => setTimeout(resolve,100));
      }
    }
    assert.ok(url, "No local workbench session started");
    browser = await launchEdge();
    const page = await browser.newPage({viewport:{width:1292,height:828}});
    const errors = [];
    page.on("pageerror", error => errors.push(error.message));
    const record = JSON.parse(await readFileSync(process.argv[3],"utf8"));
    await page.goto(url);
    await page.locator("body[data-ready=true]").waitFor();
    await page.getByRole("button",{name:"业务邮箱",exact:true}).click();
    await page.getByRole("heading",{name:"添加或检查发件邮箱",exact:true}).waitFor();
    const login = page.getByRole("button",{name:"登录邮箱并检查连接",exact:true});
    const save = page.getByRole("button",{name:"保存身份",exact:true});
    for (const control of [login,save]) {
      const box = await control.boundingBox();
      assert.ok(box && box.y >= 0 && box.y+box.height <= 828, "Mailbox action must be on the first screen");
    }
    assert.equal(await page.locator("#account-optional").getAttribute("open"),null);
    console.log("Formal mailbox: login check and save visible at 1292×828 before scrolling");
    if (process.env.OUTREACH_MAILBOX_CAPTURE)
      await page.screenshot({path:process.env.OUTREACH_MAILBOX_CAPTURE,fullPage:true});
    await login.click();
    assert.match(await page.locator("#account-target").textContent(), /smtp.qiye.aliyun.com:465/);
    await page.getByLabel("发件姓名").fill("Test Operator");
    await page.getByLabel("公司",{exact:true}).fill("Example Hardware");
    await page.getByLabel("发件邮箱",{exact:true}).fill("sender@example.test");
    await login.click();
    await page.locator("#account-feedback").getByText("离线验收实例已关闭外部连接",{exact:true}).waitFor();
    await page.locator("#server-fields summary").click();
    await page.getByRole("button",{name:"填写阿里邮箱服务器",exact:true}).click();
    assert.equal(await page.getByLabel("IMAP 主机").inputValue(),"imap.qiye.aliyun.com");
    assert.equal(await page.getByLabel("SMTP 主机").inputValue(),"smtp.qiye.aliyun.com");
    await page.locator("#account-optional summary").click();
    await page.getByLabel("本人样信测试邮箱").fill("self@example.test");
    await page.getByRole("button",{name:"保存身份"}).click();
    await page.locator("#identity").getByText("sender@example.test").waitFor();
    await page.locator("#account-feedback").getByText("已保存身份。可以检查邮箱连接。",{exact:true}).waitFor();

    await page.getByRole("button",{name:"报价与联系人",exact:true}).click();
    await page.locator("#quote-file").setInputFiles(record.quote);
    await page.locator("#sheets option").filter({hasText:"Quotation"}).waitFor({state:"attached"});
    assert.equal(await page.locator("#sheets").inputValue(),"");
    await page.locator("#sheets").selectOption("Quotation");
    await page.locator("#default-fields summary").click();
    await page.getByLabel("缺省交期").fill("3–7 business days");
    await page.getByRole("button",{name:"读取报价"}).click();
    await page.locator("#quote-list").getByText("ST12000NM0027",{exact:true}).waitFor();
    assert.equal(await page.locator("#quote-list tbody tr").count(),15);
    assert.equal(await page.locator("#quote-list").getByText("标红，留给同事",{exact:true}).count(),2);

    if (record.contacts) {
      const download = page.waitForEvent("download");
      await page.getByRole("link",{name:"下载 XLSX 联系人模板",exact:true}).click();
      assert.equal((await download).suggestedFilename(), "contact-template.xlsx");
      await page.locator("#quote-file").setInputFiles(record.syntheticQuote);
      await page.locator("#sheets option").filter({hasText:"Test Quote"}).waitFor({state:"attached"});
      await page.locator("#quote-meta").getByText(basename(record.syntheticQuote),{exact:false}).waitFor();
      await page.locator("#contacts-file").setInputFiles(record.contacts);
      await page.getByRole("button",{name:"读取联系人",exact:true}).waitFor();
      await page.getByLabel("联系人工作表").selectOption("错填示例");
      await page.getByRole("button",{name:"读取联系人",exact:true}).click();
      await page.locator("#contacts-feedback").getByText("已导入 1 条联系人。",{exact:true}).waitFor();
      await page.getByRole("button",{name:"审核与预览",exact:true}).click();
      await page.getByRole("button",{name:"生成本批预览",exact:true}).click();
      await page.locator("#review-guide").getByText("本批未生成邮件",{exact:false}).waitFor();
      await page.locator("#held").getByText("错填示例 · 第 2 行",{exact:false}).waitFor();
      await page.locator("#held").getByText("需求时间一栏像是填了料号",{exact:false}).waitFor();
      assert.equal(await page.locator("#send-panel").isVisible(),false);
      await page.getByRole("button",{name:"报价与联系人",exact:true}).click();
      await page.getByLabel("联系人工作表").selectOption("已修正");
      await page.getByRole("button",{name:"审核与预览",exact:true}).click();
      await page.getByRole("button",{name:"生成本批预览",exact:true}).click();
      await page.locator("#status").getByText("有新文件或导入设置尚未成功读取",{exact:false}).waitFor();
      await page.getByRole("button",{name:"报价与联系人",exact:true}).click();
      await page.getByLabel("无时区的需求时间所用来源时区").fill("Asia/Shanghai");
      await page.getByRole("button",{name:"读取联系人",exact:true}).click();
      await page.locator("#contacts-meta").getByText("已修正",{exact:false}).waitFor();
      await page.getByRole("button",{name:"审核与预览",exact:true}).click();
      await page.getByRole("button",{name:"生成本批预览",exact:true}).click();
      await page.locator("#envelope").getByText("buyer@customer.test",{exact:false}).waitFor();
      await page.locator("#send-panel").waitFor({state:"visible"});
    }

    await page.getByRole("button",{name:"审核与预览",exact:true}).click();
    await page.getByRole("button",{name:"打开虚构样信预览"}).click();
    await page.locator("#version").getByText("虚构样信 · 1 封",{exact:false}).waitFor();
    await expectPreviewText(page, "Demo enterprise SSD");
    assert.equal(await page.locator("#send-panel").isVisible(),false);
    if (await page.locator("#sample-schedule-form").count()) {
      await page.getByText("定时发送虚构样信",{exact:true}).click();
      await page.getByLabel("样信开始").fill("2027-01-01T10:00");
      await page.getByLabel("样信截止").fill("2027-01-01T10:05");
      page.once("dialog", dialog => dialog.accept("self@example.test"));
      await page.getByRole("button",{name:"确认定时样信",exact:true}).click();
      await page.locator("#status").getByText("离线验收实例已关闭外发",{exact:true}).waitFor();
    }
    await page.screenshot({path:record.screenshot, fullPage:true});

    await page.getByRole("button",{name:"发送与回信",exact:true}).click();
    assert.match(await page.locator("#app-version").textContent(), /^0\.\d+\.\d+$/);
    const reconcile = page.getByRole("button",{name:"连接邮箱核对",exact:true});
    await reconcile.click();
    await page.locator("#mail-feedback").getByText("离线验收实例已关闭外部连接",{exact:true}).waitFor();
    assert.equal(await reconcile.isEnabled(),true);
    await reconcile.click();
    await page.locator("#mail-feedback").getByText("离线验收实例已关闭外部连接",{exact:true}).waitFor();
    const sampleFile = page.locator("#sample-eml");
    await sampleFile.setInputFiles({name:"reply.eml",mimeType:"message/rfc822",buffer:Buffer.from("Subject: No match\r\n\r\n")});
    await page.locator("#mail-feedback").getByText("这份 EML 没有唯一匹配的近期样信",{exact:true}).waitFor();
    assert.equal(await sampleFile.inputValue(),"");

    await page.getByRole("button",{name:"模拟平台",exact:true}).click();
    await page.getByRole("button",{name:"模拟登录 / 重试",exact:true}).click();
    await page.getByText("已复核模拟报告",{exact:false}).waitFor();
    await page.getByRole("button",{name:"模拟会话过期",exact:true}).click();
    await page.locator("#mock-state").getByText("模拟登录已过期",{exact:false}).waitFor();
    await page.getByRole("button",{name:"模拟入口改版",exact:true}).click();
    await page.getByText("已复核模拟报告",{exact:false}).waitFor();
    await page.frameLocator("#mock-frame").getByRole("link",{name:"Insights / Demand →"}).click();
    await page.frameLocator("#mock-frame").getByText("Demo Hardware",{exact:true}).waitFor();
    assert.deepEqual(errors,[]);
    console.log("Windows Edge headless UI smoke passed");
  } finally {
    if (browser) await browser.close();
    if (service) service.kill();
  }
})().catch(error => {console.error(error.stack); process.exitCode = 1;});

