"use strict";
const {strict: assert} = require("node:assert");
const {spawnSync} = require("node:child_process");
const {existsSync, readFileSync, writeFileSync} = require("node:fs");
const {createServer} = require("node:http");
const {join} = require("node:path");
const {chromium} = require(process.env.OUTREACH_PLAYWRIGHT);

const [scenario, workbenchPort, sitePort, windowId, data, fixture, screenshots, pwsh, fixturePort] = process.argv.slice(2);
const localhost = port => "http://127.0.0.1:" + port;
const siteHost = localhost(fixturePort);
const workbenchAddress = localhost(workbenchPort);
const siteAddress = localhost(sitePort);
const wait = ms => new Promise(resolve => setTimeout(resolve, ms));
let retryRequests = 0;

function startFixture() {
  const server = createServer((req,res) => {
    const files = {"/index.html":"index.html", "/login.html":"login.html"};
    res.setHeader("Content-Type","text/html; charset=utf-8");
    res.setHeader("Cache-Control","no-store");
    if (Object.hasOwn(files,req.url)) return res.end(readFileSync(join(fixture,files[req.url])));
    if (req.url === "/retry.html") {
      res.statusCode = ++retryRequests === 1 ? 503 : 200;
      return res.end(res.statusCode === 503 ? "<h1>稍后重试</h1>" : "<h1>已恢复</h1>");
    }
    if (req.url === "/slow.html")
      return res.end('<meta charset=utf-8><h1>主文档就绪</h1><img src="/slow.svg" alt="">');
    if (req.url === "/slow-script.html")
      return res.end('<meta charset=utf-8><h1>正文已出现</h1><script src="/slow.js"></script>');
    if (req.url === "/slow.js") {
      res.setHeader("Content-Type","text/javascript; charset=utf-8");
      return setTimeout(() => res.end('document.body.dataset.scriptLoaded="true";'),14000);
    }
    if (req.url === "/slow.svg") {
      res.setHeader("Content-Type","image/svg+xml");
      return setTimeout(() => res.end('<svg xmlns="http://www.w3.org/2000/svg" width="1" height="1"></svg>'),12000);
    }
    if (req.url === "/tall.html")
      return res.end('<meta charset=utf-8><h1>滚动验证</h1><p style="margin-top:1600px">页尾</p>');
    res.statusCode = 404;
    res.end();
  });
  return new Promise((resolve,reject) => {
    server.once("error",reject);
    server.listen(Number(fixturePort),"127.0.0.1",resolve);
  });
}

function native(action, value) {
  const args = ["-NoProfile","-File",join(__dirname,"native_controls.ps1"),"-WindowProcessId",windowId,"-Action",action];
  if (value) args.push("-Value",value);
  const result = spawnSync(pwsh,args,{encoding:"utf8",windowsHide:true,timeout:12000});
  if (result.status !== 0) throw new Error(result.error?.message || result.stderr || action + " unavailable");
  return result.stdout.trim();
}

async function until(fn, description, duration = 12000) {
  const deadline = Date.now() + duration;
  let lastError;
  while (Date.now() < deadline) {
    try { if (await fn()) return; }
    catch (e) { lastError = e; }
    await wait(180);
  }
  throw new Error(description + (lastError ? "\n" + lastError.message : ""));
}

async function connect(endpoint, search) {
  await until(async () => {
    const reply = await fetch(endpoint+"/json/list");
    return (await reply.json()).some(t => t.type === "page" && search(t.url));
  }, "Expected browser target unavailable at " + (endpoint === workbenchAddress ? "workbench" : "website"));
  const browser = await chromium.connectOverCDP(endpoint);
  let page;
  await until(() => {
    page = browser.contexts().flatMap(c => c.pages()).find(p => search(p.url()));
    return !!page;
  }, "Expected page in its own browser environment");
  page.setDefaultTimeout(12000);
  return {browser,page};
}

const clickNative = name => native("Click",name);
const open = page => page.getByRole("button",{name:"内置浏览器",exact:true}).click();
const sheet = (page, name) => page.getByRole("heading",{name,exact:true}).waitFor();
const websiteURL = (page, expected) => until(async () => page.url() === expected &&
  native("Address") === expected, "Displayed address and actual page failed to match");

async function assertLocalState(local) {
  const counts = await local.evaluate(async () => {
    const token = sessionStorage.getItem("outreach-token");
    const res = await fetch("/api/state", {headers:{"X-Outreach-Token":token}});
    const {accounts, contact_count, trial, offline} = await res.json();
    return {accounts,contact_count,trial,offline};
  });
  assert.deepEqual(counts,{accounts:{},contact_count:0,trial:true,offline:true});
}

function capture(file) {
  if (!screenshots) return;
  try { native("Capture", join(screenshots,file)); }
  catch { console.log("Native window image unavailable in this desktop session"); }
}

async function capturePublicPage(page) {
  if (!screenshots) return;
  try {
    const target = await page.context().newCDPSession(page);
    try {
      const {data:png} = await target.send("Page.captureScreenshot",{format:"png",fromSurface:true});
      writeFileSync(join(screenshots,"BrokerBin_公开会员登录页.png"),Buffer.from(png,"base64"));
    } finally { await target.detach(); }
  } catch { console.log("Optional public page image unavailable"); }
}

async function fixtureNavigation(local, page, site, localOrigin) {
  const homes = siteHost+"/index.html";
  await sheet(page,"虚构登录");
  await websiteURL(page,siteHost+"/login.html");
  native("Resize","760x600");
  await until(async () => await page.evaluate(() => innerWidth < 800),"Native narrow window did not resize");
  await websiteURL(page,siteHost+"/login.html");
  assert.throws(()=>clickNative("后退"),/Missing native button/);
  const collapsedHeight = await page.evaluate(() => innerHeight);
  clickNative("展开导航");
  await until(async () => await page.evaluate(() => innerHeight) < collapsedHeight,"Expanded toolbar should use a row");
  clickNative("收起导航");
  await until(async () => await page.evaluate(() => innerHeight) === collapsedHeight,"Collapsing should restore page area");
  await websiteURL(page,siteHost+"/login.html");
  await page.goto(siteHost+"/tall.html");
  await sheet(page,"滚动验证");
  await page.getByText("页尾",{exact:true}).scrollIntoViewIfNeeded();
  assert.ok(await page.evaluate(() => scrollY > 600),"Narrow window website should scroll");
  await websiteURL(page,siteHost+"/tall.html");
  native("Resize","1292x828");
  await until(async () => await page.evaluate(() => innerWidth > 1000),"Native window width did not restore");
  console.log("Compact navigation restored the full webpage area without changing its address");
  clickNative("展开导航");
  clickNative("官网首页");
  await sheet(page,"虚构网页首页");
  await websiteURL(page, homes);
  const bridge = await page.evaluate(async () => {
    const api = window.chrome?.webview;
    try { api?.postMessage?.("open-website"); } catch {}
    try {
      if (api?.hostObjects?.workbench)
        await api.hostObjects.workbench.openWebsite();
      else return "unavailable";
      return "call succeeded";
    } catch { return "unavailable"; }
  });
  assert.equal(bridge,"unavailable","External page must have no callable workbench host object");
  assert.equal(page.url(),homes,"External page cannot send the local browser command");
  await page.locator("#scratch").fill("本机虚构表单");
  clickNative("返回工作台");
  assert.equal(await local.locator('#preferences-form input[name="interval"]').inputValue(),"27");
  await open(local);
  assert.equal(await page.locator("#scratch").inputValue(),"本机虚构表单");
  console.log("Section switch preserved both pending workbench form and website form");

  await page.getByRole("link",{name:"打开虚构登录页",exact:true}).click();
  await sheet(page,"虚构登录");
  await websiteURL(page,siteHost+"/login.html");
  assert.equal(site.contexts().flatMap(c=>c.pages()).length,1);
  await page.getByRole("button",{name:"保存虚构状态",exact:true}).click();
  await page.getByText("虚构状态已保存",{exact:true}).waitFor();
  clickNative("后退");
  await sheet(page,"虚构网页首页");
  clickNative("前进");
  await sheet(page,"虚构登录");
  clickNative("刷新 / 重试");
  await page.getByText("虚构状态已保存",{exact:true}).waitFor();
  clickNative("官网首页");
  await sheet(page,"虚构网页首页");

  await page.getByRole("link",{name:"打开延迟资源页",exact:true}).click();
  await sheet(page,"主文档就绪");
  await until(() => native("Status").includes("页面已打开，其他内容仍在加载"),"Main document readiness not shown");
  clickNative("BrokerBin 登录");
  await sheet(page,"虚构登录");
  clickNative("官网首页");
  await sheet(page,"虚构网页首页");
  console.log("Main document ready status appeared before the slow resource; login shortcut was usable");

  await page.getByRole("link",{name:"打开延迟脚本页",exact:true}).click();
  await sheet(page,"正文已出现");
  await until(() => native("Status").includes("网站资源加载较慢"),"Slow status must appear before DOMContentLoaded");
  assert.equal(await page.evaluate(() => document.readyState),"loading");
  clickNative("BrokerBin 登录");
  await sheet(page,"虚构登录");
  clickNative("官网首页");
  await sheet(page,"虚构网页首页");
  console.log("Slow-page navigation hint appeared before DOMContentLoaded; native login shortcut remained available");

  const retry = siteHost+"/retry.html";
  await page.getByRole("link",{name:"打开故障页",exact:true}).click();
  await until(() => {
    const status = native("Status");
    if (!status.includes("网页加载失败（HTTP 503）")) throw new Error(status || "Native status was empty");
    return true;
  },"Failure label was not shown");
  assert.equal(retryRequests,1);
  clickNative("刷新 / 重试");
  await sheet(page,"已恢复");
  await websiteURL(page,retry);
  clickNative("BrokerBin 登录");
  await sheet(page,"虚构登录");
  await page.getByText("虚构状态已保存",{exact:true}).waitFor();

  const access = await page.evaluate(async url => {
    try { return (await fetch(url+"/api/state")).status; }
    catch { return "blocked"; }
  },localOrigin);
  assert.equal(access,"blocked","External site must be unable to read the local workbench API");
  await page.evaluate(url => { window.location.href = url + "/"; },localOrigin).catch(() => {});
  await until(() => native("Status").includes("已拦截"),"Local top-level navigation was not explicitly blocked");
  assert.equal(page.url(),siteHost+"/login.html");
  assert.equal(await page.evaluate(() => sessionStorage.getItem("outreach-token")),null);
  clickNative("返回工作台");
  await assertLocalState(local);
  await open(local);
  console.log("Fixture: home/login, popup in same view, history, refresh, failure and retry, local API and navigation barriers");
}

(async()=>{
  if (scenario !== "public") await startFixture();
  const localOrigin = new URL(readFileSync(join(data,"session.url"),"utf8")).origin;
  const {page:local} = await connect(workbenchAddress,u=>u.startsWith(localOrigin+"/"));
  await local.locator("body[data-ready=true]").waitFor();
  await assertLocalState(local);
  assert.equal(await local.getByRole("button",{name:"模拟平台",exact:true}).isVisible(),false);
  assert.equal(existsSync(join(data,"website-webview")),scenario === "reopen", "Website profile must be lazy and workspace-specific");
  if (scenario === "fixture") capture("内置浏览器_左侧入口.png");
  if (scenario === "fixture") {
    const mailboxRequests = [];
    const observe = request => { if (request.method() !== "GET") mailboxRequests.push(request.method()); };
    local.on("request",observe);
    await local.getByRole("button",{name:"业务邮箱",exact:true}).click();
    await sheet(local,"添加或检查发件邮箱");
    assert.match(await local.locator("#account-target").textContent(), /smtp.qq.com:465/);
    capture("试用_业务邮箱.png");
    local.off("request",observe);
    assert.deepEqual(mailboxRequests,[]);
    await local.getByRole("button",{name:"设置",exact:true}).click();
    await local.locator('#preferences-form input[name="interval"]').fill("27");
  }
  await open(local);
  const {browser:site,page} = await connect(siteAddress,u=>scenario === "public" ? u.startsWith("https://") : u.startsWith(siteHost+"/"));
  console.log("WebView2 website runtime",site.version());
  if (scenario === "fixture") await fixtureNavigation(local,page,site,localOrigin);
  if (scenario === "reopen" || scenario === "isolated") {
    await sheet(page,"虚构登录");
    const indicator = scenario === "reopen" ? "虚构状态已保存" : "没有虚构状态";
    await page.getByText(indicator,{exact:true}).waitFor();
    if (scenario === "reopen") {
      clickNative("展开导航");
      clickNative("清除浏览数据");
      if (process.env.OUTREACH_TEST_CLEANUP_FAILURE === "1") {
        native("WaitForClear");
        throw new Error("Intentional failure with clear confirmation still open");
      }
      native("ConfirmClear");
      await until(() => page.isClosed() || !site.isConnected(),
        "Original WebView2 page did not close after clear confirmation");
      const replacement = await connect(siteAddress,u=>u === siteHost+"/login.html");
      await sheet(replacement.page,"虚构登录");
      await replacement.page.getByText("没有虚构状态",{exact:true}).waitFor();
      clickNative("返回工作台");
      await assertLocalState(local);
      console.log("Reopen retained fictional site cookie and storage; clear removed both without changing workbench");
    } else console.log("Another workspace did not inherit fictional site cookie or storage");
  }
  if (scenario === "public") {
    await page.getByRole("heading",{name:"Member Login",exact:true}).waitFor({timeout:45000});
    await websiteURL(page,"https://members.brokerbin.com/");
    await page.locator("input[type=password]").waitFor();
    await capturePublicPage(page);
    await wait(650);
    capture("BrokerBin_默认会员登录.png");
    clickNative("展开导航");
    await wait(350);
    capture("BrokerBin_展开导航.png");
    clickNative("收起导航");
    clickNative("官网首页");
    await page.waitForURL("https://brokerbin.com/",{waitUntil:"commit",timeout:45000});
    await until(async () => {
      const links = await page.getByText("Login",{exact:true}).all();
      return (await Promise.all(links.map(link => link.isVisible()))).some(Boolean);
    },"No visible Login entry on the public homepage",45000);
    await websiteURL(page,"https://brokerbin.com/");
    await page.goto("https://brokerbin.com/sign-up",{waitUntil:"commit",timeout:45000});
    await websiteURL(page,"https://brokerbin.com/sign-up");
    await until(() => /Join 是申请入会|网站资源加载较慢/.test(native("Status")),"Sign-up recovery guidance was not shown");
    clickNative("BrokerBin 登录");
    await page.getByRole("heading",{name:"Member Login",exact:true}).waitFor({timeout:45000});
    await websiteURL(page,"https://members.brokerbin.com/");
    console.log("Actual default Member Login, public home and sign-up GET, then return to login; no account entry or submission");
  }
  process.exit(0);
})().catch(error=>{console.error(error.stack);process.exit(1)});
