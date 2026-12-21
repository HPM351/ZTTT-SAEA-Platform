import assert from "node:assert/strict";
import test from "node:test";
import axios from "axios";
import { installDesktopUpdate, updateDownloadLabel } from "../src/utils/desktopUpdate.js";

const info = {
  source_url: "fixture", current_version: "0.7.4", latest_version: "0.7.5", kind: "patch", can_install: true,
  sha256: "a".repeat(64), size: 2048, full_sha256: "b".repeat(64), full_size: 96 * 1024 ** 2,
};

test("both options show download sizes, including small patches", () => {
  assert.equal(updateDownloadLabel(info), "下载补丁 · 2 KB");
  assert.equal(updateDownloadLabel(info, "full"), "改用完整包 · 96.0 MB");
  assert.equal(updateDownloadLabel({ ...info, kind: "full" }), "下载完整包 · 96.0 MB");
});

test("send only the selected version and signed metadata to Tauri and surface native refusals", async t => {
  const requests = [], commands = [];
  let altered = {}, refused = false;
  t.mock.method(axios, "post", async (url, body) => {
    requests.push({ url, ...body });
    return { data: { status: "success", update: {
      ...body, fromVersion: body.kind === "patch" ? "0.7.4" : "", signature: "fixture",
      path: "ignored.exe", ...altered,
    } } };
  });
  globalThis.window = { __TAURI_INTERNALS__: { invoke: async (name, args) => {
    commands.push({ name, args });
    if (refused) throw "签名验证失败";
    return true;
  } } };
  t.after(() => { delete globalThis.window; });
  await assert.rejects(installDesktopUpdate({ ...info, can_install: false }), /发布页/);
  assert.equal(requests.length, 0);
  await installDesktopUpdate(info);
  assert.deepEqual(requests[0], {
    url: "/api/desktop/install_update", kind: "patch", source_url: "fixture", version: "0.7.5", sha256: info.sha256,
  });
  assert.deepEqual(commands[0], { name: "launch_desktop_update", args: {
    kind: "patch", version: "0.7.5", fromVersion: "0.7.4", sha256: info.sha256, signature: "fixture",
  } });
  await installDesktopUpdate(info, "full");
  assert.equal(commands[1].args.fromVersion, "");
  assert.equal(commands[1].args.sha256, info.full_sha256);
  for (altered of [{ signature: "" }, { fromVersion: "0.7.3" }, { sha256: info.full_sha256 }]) {
    await assert.rejects(installDesktopUpdate(info), /不符/);
  }
  assert.equal(commands.length, 2);
  altered = {};
  refused = true;
  await assert.rejects(installDesktopUpdate(info), /签名验证失败/);
});
