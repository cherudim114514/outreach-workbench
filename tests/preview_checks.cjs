"use strict";
const {join} = require("node:path");
const modulePath = process.env.OUTREACH_PLAYWRIGHT;
const {chromium} = require(modulePath);
const {version} = require(join(modulePath, "package.json"));

function launchEdge() {
  const options = {channel:"msedge", headless:true};
  if (version === "1.66.0-alpha-2026-11-09") {
    // Match the stable test launcher for sandboxed srcdoc frames on Edge 159.
    // Keep this alpha's other feature switches when replacing --disable-features.
    const disabled = [
      "AvoidUnnecessaryBeforeUnloadCheckSync", "DestroyProfileOnBrowserClose",
      "HttpsUpgrades", "HttpsFirstBalancedModeAutoEnable", "LensOverlay", "MediaRouter",
      "PaintHolding", "ThirdPartyStoragePartitioning", "AvoidCorsURLLoaderRestartOnRedirect",
      "TcpPortRandomizationWin", "OptimizationHints", "NetworkTimeServiceQuerying", "AimEnabled",
      "PreconnectToSearch", "msForceBrowserSignIn", "msEdgeUpdateLaunchServicesPreferredVersion"
    ];
    const defaultSwitch = "--disable-features=" + disabled.join(",");
    options.ignoreDefaultArgs = [defaultSwitch];
    options.args = [defaultSwitch + ",RenderDocument"];
  }
  return chromium.launch(options);
}

async function expectPreviewText(page, text) {
  await page.getByRole("button", {name:"查看邮件", exact:true}).click();
  const cell = page.frameLocator("#mail-preview").getByText(text, {exact:true});
  await cell.waitFor({state:"visible"});
  return cell;
}

module.exports = {launchEdge, expectPreviewText};
