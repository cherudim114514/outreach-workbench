"use strict";
// Read-only comparison of three public documents in a fresh browser or isolated WebView2.
const {chromium} = require(process.env.OUTREACH_PLAYWRIGHT);
const urls = ["https://brokerbin.com/", "https://brokerbin.com/sign-up", "https://members.brokerbin.com/"];
const endpoint = process.argv[2];
const pause = ms => new Promise(resolve => setTimeout(resolve,ms));

function label(raw) {
  try { const u = new URL(raw); return u.host+u.pathname; }
  catch { return "other"; }
}

async function sample(page, url, width, viewport = false) {
  const failures = new Set();
  const nonGet = new Set();
  const failed = req => failures.add(req.resourceType()+" "+label(req.url())+" "+req.failure()?.errorText);
  const response = res => { if (res.status() >= 400) failures.add(res.request().resourceType()+" "+label(res.url())+" HTTP "+res.status()); };
  const safeRequest = route => {
    const req = route.request();
    const method = req.method();
    if (method !== "GET" || (req.isNavigationRequest() && req.frame() === page.mainFrame() && !urls.includes(req.url()))) {
      if (method !== "GET") nonGet.add(method+" "+label(req.url()));
      return route.abort();
    }
    return route.continue();
  };
  if (viewport) await page.setViewportSize({width,height:708});
  page.on("requestfailed",failed);
  page.on("response",response);
  await page.route("**/*",safeRequest);
  try {
    const started = Date.now();
    await page.goto(url,{waitUntil:"commit",timeout:23000});
    const commitMs = Date.now()-started;
    const readings = [];
    for (const delay of [1500,5000,11000]) {
      if (delay) await pause(delay);
      const result = await page.evaluate(() => {
        if (!document.body) return {width:innerWidth,state:document.readyState,bodyReady:false};
        function visible(node) {
          if (node.checkVisibility) return node.checkVisibility({visibilityProperty:true}) && node.getBoundingClientRect().height > 0;
          return node.getClientRects().length > 0 && getComputedStyle(node).visibility !== "hidden";
        }
        const hrefs = [...document.querySelectorAll("a")].filter(a => ["Login","Join","Home","About","Solutions","Memberships","Resources","Contact"].includes(a.textContent.trim()));
        const firstRows = hrefs.filter(visible).map(a => ({text:a.textContent.trim(),y:Math.round(a.getBoundingClientRect().y)}))
          .filter(a=>a.y>=0 && a.y<590);
        const shell = [...document.querySelectorAll(".elementor-nav-menu--dropdown, [class*='mobile-menu'], [class*='w-nav-overlay'], [class*='mobile-nav']")];
        const body = document.body.innerText;
        const css = [...document.querySelectorAll('link[rel~="stylesheet"]')].map(node=>({
          file:(new URL(node.href)).host+(new URL(node.href)).pathname,loaded:!!node.sheet
        }));
        const iconFamilies = [...new Set([...document.querySelectorAll("i, [class*='icon']")].filter(visible)
          .map(i=>getComputedStyle(i,"::before"))
          .filter(s=> !["none", "normal",'""'].includes(s.content)).map(s=>s.fontFamily))].slice(0,12);
        const firstScroll = scrollY;
        scrollTo(0,420);
        const scrolls = scrollY > firstScroll;
        scrollTo(0,firstScroll);
        return {
          width:innerWidth, state:document.readyState, bodyReady:true, title:document.title, scrollHeight:document.documentElement.scrollHeight,
          firstRows, scrolls, visibleMobileContainers:shell.filter(visible).length,
          admissionConfirmation:body.includes("We've received your application"), signupForm:body.includes("Submit Application"),
          memberLogin:body.includes("Member Login"), css:css.filter(item=>!item.loaded),
          iconFamilies, fonts:[...document.fonts].map(f=>[f.family,f.status]).filter(f=>f[1]!=="unloaded").slice(0,28)
        };
      });
      readings.push({seconds:Math.round((Date.now()-started)/1000),...result});
    }
    console.log(JSON.stringify({page:label(url),width,commitMs,readings,
      failed:[...failures].filter(x=>!/^(image|document) .* ERR_ABORTED/.test(x)).slice(0,18),blockedNonGet:[...nonGet]}));
  } finally {
    await page.unroute("**/*",safeRequest);
    page.off("requestfailed",failed);
    page.off("response",response);
  }
}

(async()=>{
  const browser = endpoint ? await chromium.connectOverCDP(endpoint) : await chromium.launch({
    channel:"msedge",headless:true,args:["--disable-features=RenderDocument"]
  });
  let page;
  if (endpoint) {
    for(let i=0;i<70&&!page;i++) {
      page=browser.contexts().flatMap(x=>x.pages()).find(x=>urls.includes(x.url()));
      if(!page) await pause(150);
    }
  } else page=await browser.newPage();
  if (!page) throw new Error("Public pane unavailable");
  console.log(JSON.stringify({engine:endpoint ? "WebView2":"Edge",version:browser.version()}));
  for (const url of urls) {
    try { await sample(page,url,1292,!endpoint); }
    catch (error) { console.log(JSON.stringify({page:label(url),error:error.message.split("\n")[0]})); }
  }
  if (!endpoint) {
    try { await sample(page,urls[1],760,true); }
    catch (error) { console.log(JSON.stringify({page:label(urls[1]),width:760,error:error.message.split("\n")[0]})); }
    await browser.close();
  }
  process.exit(0);
})().catch(error=>{console.error(error.message);process.exit(1);});
