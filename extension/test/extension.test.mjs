import assert from "node:assert/strict";
import { execFileSync } from "node:child_process";
import fs from "node:fs";
import path from "node:path";
import test from "node:test";
import { fileURLToPath } from "node:url";

import { ecb } from "@noble/ciphers/aes.js";
import { zipSync } from "fflate";
import ICAL from "ical.js";

import {
  buildHeaderRules,
  createRedirectTracker,
  isAllowedHelpLinkWhileShown,
  verifyAppSenderFor,
} from "../src/background_logic.js";
import { queryService } from "../src/campus_api.js";
import { courseReport } from "../src/campus_calendar.js";
import { parseDateTime } from "../src/campus_common.js";
import { bookReport } from "../src/campus_history.js";
import {
  CARD,
  CardQueryRejected,
  DISCOVERY,
  ENTRIES,
  LEARN,
  LOGIN,
  LoginRequired,
  NavigationPolicy,
  OAUTH,
  ORIGINS,
  REGISTRAR,
  REGISTRAR_HOST,
  SEATS,
  SPORTS,
  ServiceError,
  WEBVPN,
  allowed,
  createServiceClient,
  externalAuthUrl,
  isOauthAuthUrl,
  isWebvpnLoginUrl,
  isWebvpnPortalUrl,
  lbredirectHost,
  needsWebvpn,
  origin,
  seatCallback,
  webvpnPrefix,
} from "../src/campus_http.js";
import { parseRecords } from "../src/campus_imports.js";
import { venueReport } from "../src/campus_sports.js";
import {
  cardReport,
  checkCardPage,
  decryptAesEcb,
  diningReport,
  dormReport,
  fetchAllRecords,
} from "../src/dining.js";
import { BOOKINGS, bookingTarget, libraryReport } from "../src/library_seats.js";

const __dirname = path.dirname(fileURLToPath(import.meta.url));
const REPO_ROOT = path.resolve(__dirname, "../..");
const VENV_PYTHON = path.join(REPO_ROOT, ".thu-days/venv/bin/python");
const PYTHON = process.env.PYTHON || (fs.existsSync(VENV_PYTHON) ? VENV_PYTHON : "python3");

function encryptCardPayload(obj, key = "1234567890abcdef") {
  const plain = new TextEncoder().encode(JSON.stringify(obj));
  const cipher = ecb(new TextEncoder().encode(key)).encrypt(plain);
  return key + Buffer.from(cipher).toString("base64");
}

test("origin(), allowed(), NavigationPolicy, WebVPN & OAuth URL helpers", () => {
  assert.equal(origin("https://id.tsinghua.edu.cn:443/f/login"), "https://id.tsinghua.edu.cn");
  assert.equal(origin("HTTPS://ID.TSINGHUA.EDU.CN:443/f/login"), "https://id.tsinghua.edu.cn");
  assert.equal(origin("https://[::1]:443/"), "https://[::1]");
  assert.equal(origin("https://[::1]:0443/"), "https://[::1]:0443");
  assert.equal(origin("https://evil@id.tsinghua.edu.cn:443/f/login"), "https://evil@id.tsinghua.edu.cn:443");
  assert.equal(origin("https://[invalid/"), "");

  for (const url of [
    ...Object.values(ENTRIES),
    "https://id.tsinghua.edu.cn/",
    "https://idp.tsinghua.edu.cn/",
    "https://id.tsinghua.edu.cn:443/f/login",
    "HTTPS://ID.TSINGHUA.EDU.CN:443/f/login",
    "https://info.tsinghua.edu.cn:443/f/info/gxfw_fg/common/index",
    "https://zhjw.cic.tsinghua.edu.cn/",
    "about:blank",
  ]) {
    assert.equal(allowed(url), true, url);
  }

  for (const url of [
    "http://id.tsinghua.edu.cn/",
    "https://id.tsinghua.edu.cn.example.org/",
    "https://id.tsinghua.edu.cn@example.org/",
    "https://id.tsinghua.edu.cn:1234/",
    "https://evil@id.tsinghua.edu.cn:443/f/login",
    "https://@id.tsinghua.edu.cn:443/f/login",
    "https://user:pass@id.tsinghua.edu.cn:443/f/login",
    "https://id.tsinghua.edu.cn:0443/f/login",
    "https://id.tsinghua.edu.cn:bad/f/login",
    "https://[invalid/",
    "http://127.0.0.1/",
    "file:///",
    "about:srcdoc",
  ]) {
    assert.equal(allowed(url), false, url);
  }

  const policy = new NavigationPolicy();
  const vpnPrefix = "/https/" + "a1b2c3d4".repeat(8);
  const vpnProxyUrl = `${WEBVPN}${vpnPrefix}/f/info/gxfw_fg/common/index`;
  assert.equal(policy.allows(`${WEBVPN}/`), false);
  assert.equal(policy.allows(`${OAUTH}/thu-oauth/auth?client_id=WEBVPN`), false);
  policy.configure("info", { webvpn: true });
  assert.equal(policy.allows(`${WEBVPN}/`), true);
  assert.equal(policy.allows(`${WEBVPN}/login?code=1`), true);
  assert.equal(policy.allows(`${OAUTH}/thu-oauth/auth?client_id=WEBVPN`), true);
  assert.equal(policy.allows(vpnProxyUrl), false);
  assert.equal(policy.allows(`${OAUTH}/thu-oauth/../other`), false);
  policy.configure("dining", { webvpn: true });
  assert.equal(policy.allows(`${WEBVPN}/`), false);

  assert.equal(webvpnPrefix(`${WEBVPN}${vpnPrefix}/f/info`), vpnPrefix);
  assert.equal(webvpnPrefix(`${WEBVPN}${vpnPrefix}/%2e%2e/other`), null);
  assert.equal(webvpnPrefix(`${WEBVPN}${vpnPrefix}/..;a/other`), null);

  assert.equal(
    lbredirectHost(`${OAUTH}/lb-auth/lbredirect?scheme=https&host=${REGISTRAR_HOST}&port=443&uri=/`, [REGISTRAR_HOST]),
    REGISTRAR_HOST,
  );
  assert.equal(
    lbredirectHost(`${OAUTH}/lb-auth/lbredirect?scheme=https&host=${REGISTRAR_HOST}&port=443&uri=//evil.com`, [REGISTRAR_HOST]),
    null,
  );
  assert.equal(isOauthAuthUrl(`${OAUTH}/thu-oauth/callback?code=1`), true);
  assert.equal(isWebvpnLoginUrl(`${WEBVPN}/login`), true);
  assert.equal(isWebvpnPortalUrl(`${WEBVPN}/`), true);

  assert.equal(
    seatCallback("http://seat.lib.tsinghua.edu.cn/api/id_tsinghua_callback?ticket=abc"),
    "https://seat.lib.tsinghua.edu.cn/api/id_tsinghua_callback?ticket=abc",
  );
  assert.equal(seatCallback("http://seat.lib.tsinghua.edu.cn/api/id_tsinghua_callback"), null);
  assert.equal(
    externalAuthUrl("https://id.tsinghua.edu.cn/f/recovery/password/reset"),
    "https://id.tsinghua.edu.cn/f/recovery/password/reset",
  );
  assert.equal(externalAuthUrl("https://example.org/reset", { newWindow: true }), null);
  assert.equal(externalAuthUrl("https://info.tsinghua.edu.cn\\..\\secret", { userLink: true }), null);
  assert.throws(() => parseDateTime("2025-02-30T08:30:00Z", null), /日期和时间/);
  assert.throws(() => parseDateTime("2025-03-01T08:30:00+25:00", null), /日期和时间/);
});

test("background_logic: DNR initiatorDomains, main-frame sender guard, help links, and redirect tracker", async () => {
  const extHost = "abcdefghijklmnopabcdefghijklmnop";
  const extOrigin = `chrome-extension://${extHost}`;
  const extBase = `${extOrigin}/`;

  const rules = buildHeaderRules(extHost);
  assert.equal(rules.length, 6);
  for (const rule of rules) {
    assert.deepEqual(rule.condition.initiatorDomains, [extHost]);
    assert.deepEqual(rule.condition.tabIds, [-1]);
    assert.equal(rule.condition.urlFilter.endsWith("^"), true, rule.condition.urlFilter);
  }

  const pageSections = { "/overview.html": "overview", "/dining.html": "dining" };
  assert.deepEqual(
    verifyAppSenderFor(
      { id: extHost, frameId: 0, url: `${extBase}overview.html`, tab: { id: 7 } },
      { runtimeId: extHost, extOrigin, pageSections },
    ),
    { tabId: 7, pathname: "/overview.html", section: "overview" },
  );
  assert.equal(
    verifyAppSenderFor(
      { id: extHost, frameId: 1, url: `${extBase}overview.html`, tab: { id: 7 } },
      { runtimeId: extHost, extOrigin, pageSections },
    ),
    null,
  );
  assert.equal(
    verifyAppSenderFor(
      { id: extHost, frameId: 0, url: `${extBase}overview.html`, tab: { id: -1 } },
      { runtimeId: extHost, extOrigin, pageSections },
    ),
    null,
  );
  assert.equal(
    verifyAppSenderFor(
      { id: extHost, frameId: 0, url: `${extBase}toString`, tab: { id: 7 } },
      { runtimeId: extHost, extOrigin, pageSections },
    ),
    null,
  );

  assert.equal(isAllowedHelpLinkWhileShown("https://id.tsinghua.edu.cn/f/recovery/password/reset"), true);
  assert.equal(isAllowedHelpLinkWhileShown(`${WEBVPN}/https/${"a".repeat(64)}/f/info`), false);
  assert.equal(isAllowedHelpLinkWhileShown(`${WEBVPN}:0443/https/${"a".repeat(64)}/f/info`), false);
  assert.equal(isAllowedHelpLinkWhileShown("https://info.tsinghua.edu.cn\\..\\secret"), false);

  const tracker = createRedirectTracker({ extOrigin, extBase, maxEntries: 3, waitMs: 200 });
  const targetUrl = "https://info.tsinghua.edu.cn/f/info/gxfw_fg/common/index";
  // 非本扩展发起方或非后台请求一律拒绝。
  assert.equal(
    tracker.record({ tabId: 1, initiator: extOrigin, statusCode: 302, url: targetUrl, responseHeaders: [] }),
    false,
  );
  assert.equal(
    tracker.record({ tabId: -1, initiator: "https://webvpn.tsinghua.edu.cn", statusCode: 302, url: targetUrl, responseHeaders: [] }),
    false,
  );
  assert.equal(
    tracker.record({ tabId: -1, statusCode: 302, url: targetUrl, responseHeaders: [] }),
    false,
  );
  assert.equal(tracker.size(), 0);

  // Firefox originUrl 发起方正常接收并遵守最大容量上限。
  for (let i = 0; i < 5; i += 1) {
    assert.equal(
      tracker.record({
        tabId: -1,
        originUrl: `${extBase}ext/background.js`,
        statusCode: 302,
        url: `${targetUrl}?i=${i}`,
        responseHeaders: [{ name: "Location", value: `https://id.tsinghua.edu.cn/?ticket=${i}` }],
      }),
      true,
    );
  }
  assert.equal(tracker.size(), 3);
  tracker.clearAll();
  assert.equal(tracker.size(), 0);

  // 异步竞态：waitFor 先于 onHeadersReceived 注册，事件到达后立即唤醒且不在内存残留 Location。
  const startAt = Date.now();
  const waitPromise = tracker.waitFor(targetUrl, startAt);
  setTimeout(() => {
    tracker.record({
      tabId: -1,
      initiator: extOrigin,
      statusCode: 307,
      url: targetUrl,
      responseHeaders: [{ name: "location", value: "https://oauth.tsinghua.edu.cn/lb-auth/lbredirect?scheme=https" }],
    });
  }, 15);
  const captured = await waitPromise;
  assert.equal(captured?.status, 307);
  assert.equal(captured?.location, "https://oauth.tsinghua.edu.cn/lb-auth/lbredirect?scheme=https");
  assert.equal(tracker.size(), 0);

  // AbortSignal 可立即中断等待。
  const ac = new AbortController();
  const abortedWait = tracker.waitFor(`${targetUrl}?abort=1`, Date.now(), ac.signal);
  ac.abort();
  await assert.rejects(() => abortedWait, { name: "AbortError" });
});

test("diningReport matches Python app.dining_report byte-for-byte on sample_dining.json + dorm classification", () => {
  const sampleRows = JSON.parse(fs.readFileSync(path.join(REPO_ROOT, "sample_dining.json"), "utf-8"));
  const dates = sampleRows.map((row) => String(row.txdate).slice(0, 10)).sort();
  const jsReport = diningReport(sampleRows, dates[0], dates[dates.length - 1]);

  const pyJson = execFileSync(
    PYTHON,
    [
      "-B",
      "-c",
      "import json; from pathlib import Path; from app import dining_report; rows = json.loads(Path('sample_dining.json').read_text(encoding='utf-8')); dates = sorted(str(r['txdate'])[:10] for r in rows); print(json.dumps(dining_report(rows, dates[0], dates[-1]), ensure_ascii=False))",
    ],
    { cwd: REPO_ROOT, encoding: "utf-8" },
  );
  const pyReport = JSON.parse(pyJson);
  assert.deepEqual(jsReport, pyReport);

  const dormMixed = [
    { id: 1, mername: "紫荆公寓5号楼_淋浴扣费", txamt: 350, txdate: "2026-03-01 21:10:00", txname: "持卡人消费" },
    { id: 2, mername: "国铁科林_直饮水机01", txamt: 120, txdate: "2026-03-01 10:05:00", txname: "持卡人消费" },
    { id: 3, mername: "学生公寓洗衣房_烘干机", txamt: 400, txdate: "2026-03-02 15:00:00", txname: "持卡人消费" },
    { id: 4, mername: "紫荆5号楼_电费充值", txamt: 500, txdate: "2026-03-03 09:00:00", txname: "持卡人消费" },
    { id: 5, mername: "桃李园_开水白菜窗口", txamt: 1600, txdate: "2026-03-03 12:00:00", txname: "持卡人消费" },
    { id: 6, mername: "紫荆公寓便利店_矿泉水", txamt: 300, txdate: "2026-03-03 13:00:00", txname: "持卡人消费" },
  ];
  const combined = diningReport(dormMixed, "2026-01-01", "2026-12-31");
  assert.equal(combined.count, 2);
  assert.equal(combined.total, 1900);
  const dorm = dormReport(dormMixed, "2026-01-01", "2026-12-31");
  assert.equal(dorm.count, 4);
  assert.equal(dorm.total, 1370);
  assert.deepEqual(
    dorm.groups.map((g) => g.name),
    ["宿舍其他", "洗衣烘干", "洗澡淋浴", "接水饮水"],
  );
});

test("AES-128-ECB card decryption, pagination dedup, HTML login eviction, and cardReport", async () => {
  const row1 = { id: "101", mername: "清芬园_一楼套餐", txamt: 1500, txdate: "2026-04-01 12:00:00", txname: "持卡人消费" };
  const row2 = { id: "102", mername: "紫荆公寓_浴室淋浴", txamt: 280, txdate: "2026-04-01 22:00:00", txname: "持卡人消费" };
  const encrypted = encryptCardPayload({ resultData: { total: 2, rows: [row1, row2] } });
  const decrypted = JSON.parse(decryptAesEcb(encrypted));
  assert.equal(decrypted.resultData.rows.length, 2);

  // 分页跨页重复必须拒绝。
  const seen = new Set();
  checkCardPage([row1], seen);
  assert.throws(() => checkCardPage([row1], seen), CardQueryRejected);

  // 固定格式错误码允许展示，非固定格式不透传。
  await assert.rejects(
    () =>
      fetchAllRecords(
        async () => ({ success: false, message: "CORE10001" }),
        "2026000001",
        "2026-01-01",
        "2026-12-31",
      ),
    /CORE10001/,
  );

  // 完整 cardReport 流程 + HTTP 200 HTML 登录页抛出 LoginRequired。
  let mode = "ok";
  const client = createServiceClient({
    service: "dining",
    fetcher: async (url) => {
      if (url.endsWith("/login/getUserInfoFromToken")) {
        if (mode === "html") {
          return { url, status: 200, isRedirect: false, text: '<form action="/login"><input type="password"></form>' };
        }
        return {
          url,
          status: 200,
          isRedirect: false,
          text: JSON.stringify({ success: true, resultData: { logintype: "1", loginuser: "2026000001" } }),
        };
      }
      if (url.endsWith("/business/querySelfTradeList")) {
        return {
          url,
          status: 200,
          isRedirect: false,
          text: JSON.stringify({ success: true, data: encrypted }),
        };
      }
      return { url, status: 404, isRedirect: false, text: "" };
    },
  });

  const report = await cardReport(client, "2026-01-01", "2026-12-31");
  assert.equal(report.count, 1);
  assert.equal(report.total, 1500);
  assert.equal(report.dorm.count, 1);
  assert.equal(report.dorm.total, 280);

  mode = "html";
  await assert.rejects(() => cardReport(client, "2026-01-01", "2026-12-31"), LoginRequired);
});

test("libraryReport pagination, empty/full-page cross-verification, and mismatch rejection", async () => {
  const makePage = (rowsHtml, { statusSelected = "4", statusLabel = "已使用", pagerHtml = "" } = {}) => `
    <html><body>
      <select name="status">
        <option value="${statusSelected}" selected>${statusLabel}</option>
      </select>
      <table>
        <tr><th>预约号</th><th>预约空间</th><th>开始时间</th><th>结束时间</th><th>当前状态</th></tr>
        ${rowsHtml}
      </table>
      <div class="pagination">${pagerHtml}</div>
    </body></html>`;

  const rowHtml = (id, status = "已使用") =>
    `<tr><td>${id}</td><td>西馆-二层-阅览区:W2-001</td><td>2026-05-01 09:00:00</td><td>2026-05-01 11:30:00</td><td>${status}</td></tr>`;

  // 空表触发全量核对并一致通过。
  const emptyClient = createServiceClient({
    service: "library",
    fetcher: async (url) => {
      if (url.includes("status=4")) {
        return {
          url,
          status: 200,
          isRedirect: false,
          text: makePage("<tr><td>暂无数据</td></tr>", { statusSelected: "4", statusLabel: "已使用" }),
        };
      }
      return {
        url,
        status: 200,
        isRedirect: false,
        text: makePage(rowHtml("A1", "已取消"), { statusSelected: "", statusLabel: "全部" }),
      };
    },
  });
  const emptyReport = await libraryReport(emptyClient, "2026-01-01", "2026-12-31");
  assert.equal(emptyReport.rows.length, 0);
  assert.equal(emptyReport.summary.checked_total, 1);

  // 两份列表不一致必须拒绝。
  const mismatchClient = createServiceClient({
    service: "library",
    fetcher: async (url) => {
      if (url.includes("status=4")) {
        return {
          url,
          status: 200,
          isRedirect: false,
          text: makePage("<tr><td>暂无数据</td></tr>", { statusSelected: "4", statusLabel: "已使用" }),
        };
      }
      return {
        url,
        status: 200,
        isRedirect: false,
        text: makePage(rowHtml("A1", "已使用"), { statusSelected: "", statusLabel: "全部" }),
      };
    },
  });
  await assert.rejects(() => libraryReport(mismatchClient, "2026-01-01", "2026-12-31"), ServiceError);

  assert.equal(
    bookingTarget(`${BOOKINGS}?status=4&r=5`, "http://seat.lib.tsinghua.edu.cn/user/index/book/p/2", 2).toString(),
    "https://seat.lib.tsinghua.edu.cn/user/index/book/p/2?r=5&status=4",
  );

  // <br> 分隔的日期与时间按空格拼接解析。
  const brClient = createServiceClient({
    service: "library",
    fetcher: async (url) => ({
      url,
      status: 200,
      isRedirect: false,
      text: makePage(
        "<tr><td>B1</td><td>西馆-二层-阅览区:W2-001</td><td>2026-05-01<br>09:00:00</td><td>2026-05-01<br>11:30:00</td><td>已使用</td></tr>",
        { statusSelected: "4", statusLabel: "已使用", pagerHtml: '<span class="rows">共 1 条</span>' },
      ),
    }),
  });
  const brReport = await libraryReport(brClient, "2026-01-01", "2026-12-31");
  assert.equal(brReport.rows.length, 1);
  assert.equal(brReport.rows[0][0], "2026-05-01");
  assert.equal(brReport.rows[0][1], "09:00:00");
});

test("courseReport handles dynamic WebVPN prefix rotation, strict JSONP, and off-origin rejection", async () => {
  const year = new Date().getFullYear();
  const prefix = "/https/" + "1111aaaa".repeat(8);
  const probeUrl = `${OAUTH}/lb-auth/lbredirect?scheme=https&host=${REGISTRAR_HOST}&port=443&uri=/`;

  const client = createServiceClient({
    service: "courses",
    fetcher: async (url) => {
      if (url.endsWith("/f/wlxt/index/course/student/")) {
        return {
          url,
          status: 200,
          isRedirect: false,
          text: '<script>var XSLB = "研究生";</script><a href="?_csrf=tok-123">x</a>',
        };
      }
      if (url.includes("/b/wlxt/common/auth/gnt")) {
        return { url, status: 200, isRedirect: false, text: JSON.stringify("ticket-xyz") };
      }
      if (url.startsWith(`${REGISTRAR}/j_acegi_login.do`)) {
        return { url, status: 307, isRedirect: true, location: probeUrl, text: "" };
      }
      if (url === probeUrl) {
        return { url, status: 307, isRedirect: true, location: `${WEBVPN}${prefix}/`, text: "" };
      }
      if (url.startsWith(`${WEBVPN}${prefix}/j_acegi_login.do`)) {
        return { url, status: 200, isRedirect: false, text: "ok" };
      }
      if (url.startsWith(`${WEBVPN}${prefix}/jxmh_out.do`)) {
        const parsed = new URL(url);
        const startParam = parsed.searchParams.get("p_start_date");
        const isChange = parsed.searchParams.get("sjtzb") === "true";
        if (!isChange && startParam === `${year}0101`) {
          const payload = [
            { fl: "上课", nq: `${year}-01-05`, nr: "机器学习", kssj: "09:50" },
            { fl: "个人日历", nq: `${year}-01-05`, nr: "跳过", kssj: "10:00" },
          ];
          return { url, status: 200, isRedirect: false, text: `thuDaysCalendar(${JSON.stringify(payload)})` };
        }
        if (isChange && startParam === `${year}0101`) {
          const payload = [{ fl: "调课", rq: `${year}-01-06`, tzlx: "补周一课" }];
          return { url, status: 200, isRedirect: false, text: `thuDaysCalendar(${JSON.stringify(payload)})` };
        }
        return { url, status: 200, isRedirect: false, text: "thuDaysCalendar([])" };
      }
      return { url, status: 404, isRedirect: false, text: "" };
    },
  });

  const report = await courseReport(client, year);
  assert.deepEqual(report.rows, [
    { day: `${year}-01-05`, name: "机器学习", time: "09:50", minutes: null, km: null, kind: "课表" },
    { day: `${year}-01-06`, name: "补周一课", time: "", minutes: null, km: null, kind: "调课" },
  ]);
  assert.deepEqual([...client.webvpnPrefixes], [prefix]);

  // 禁止跨源请求与未登记的 WebVPN 前缀。
  await assert.rejects(() => client.get("https://card.tsinghua.edu.cn/"), ServiceError);
  await assert.rejects(() => client.get(`${WEBVPN}/https/${"9999ffff".repeat(8)}/jxmh_out.do`), ServiceError);

  // 原型链属性名不得被识别为有效课程类别。
  const protoCourseClient = createServiceClient({
    service: "courses",
    fetcher: async (url) => {
      if (url.endsWith("/f/wlxt/index/course/student/")) {
        return { url, status: 200, isRedirect: false, text: '<script>var XSLB = "本科生";</script><a href="?_csrf=t">x</a>' };
      }
      if (url.includes("/b/wlxt/common/auth/gnt")) {
        return { url, status: 200, isRedirect: false, text: JSON.stringify("tk") };
      }
      if (url.startsWith(`${REGISTRAR}/j_acegi_login.do`)) {
        return { url, status: 200, isRedirect: false, text: "ok" };
      }
      return {
        url,
        status: 200,
        isRedirect: false,
        text: `thuDaysCalendar(${JSON.stringify([{ fl: "toString", nq: `${year}-01-05`, nr: "坏数据", kssj: "08:00" }])})`,
      };
    },
  });
  await assert.rejects(() => courseReport(protoCourseClient, year), ServiceError);

  // needsWebvpn 探测。
  const vpnNeeded = await needsWebvpn("https://info.tsinghua.edu.cn/f/info/gxfw_fg/common/index", "info.tsinghua.edu.cn", {
    fetcher: async (url) => ({
      url,
      status: 307,
      isRedirect: true,
      location: `${OAUTH}/lb-auth/lbredirect?scheme=https&host=info.tsinghua.edu.cn&port=443&uri=/`,
      text: "",
    }),
  });
  assert.equal(vpnNeeded, true);
});

test("venueReport & bookReport filtering, dedup, and active-loan matching", async () => {
  const sportsClient = createServiceClient({
    service: "sports",
    headers: { token: "tok-sports" },
    fetcher: async (url) => {
      if (url.endsWith("/reserveRecord")) {
        return {
          url,
          status: 200,
          isRedirect: false,
          text: JSON.stringify({
            code: 0,
            count: 3,
            data: [
              {
                resvUuid: "u1",
                resvStatus: "RESV_END",
                resvExtendStatus: 0,
                sceneUseType: "SPORT_FIELD",
                siteVoList: [{ siteName: "西操网球场" }],
                resvTime: { startTime: "2026-06-01 16:00-17:00" },
              },
              {
                resvUuid: "u2",
                resvStatus: "RESV_END",
                resvExtendStatus: 0,
                sceneUseType: "SPORT_PERSON",
                resvMemberVos: [{ status: 64 }],
                siteVoList: [{ siteName: "气膜馆" }],
                resvTime: { startTime: "2026-06-02 18:00" },
              },
              {
                resvUuid: "u3",
                resvStatus: "RESV_END",
                resvExtendStatus: 0,
                sceneUseType: "SPORT_FIELD",
                siteVoList: [{ siteName: "游泳馆" }],
                resvTime: { startTime: "2026-06-03 19:00" },
              },
            ],
          }),
        };
      }
      return {
        url,
        status: 200,
        isRedirect: false,
        text: JSON.stringify({
          code: 0,
          count: 1,
          data: [
            {
              resvUuid: "u3",
              resvStatus: "RESV_END",
              resvExtendStatus: 0,
              sceneUseType: "SPORT_FIELD",
              siteVoList: [{ siteName: "游泳馆" }],
              resvTime: { startTime: "2026-06-03 19:00" },
            },
          ],
        }),
      };
    },
  });

  const sportsReport = await venueReport(sportsClient, 2026);
  assert.deepEqual(sportsReport.rows, [
    { day: "2026-06-01", name: "西操网球场", time: "16:00", minutes: null, km: null, kind: "场馆预约" },
    { day: "2026-06-03", name: "游泳馆", time: "19:00", minutes: null, km: null, kind: "活动预约" },
  ]);

  // 原型链状态名不得通过校验。
  const protoSportsClient = createServiceClient({
    service: "sports",
    headers: { token: "tok-sports" },
    fetcher: async (url) => ({
      url,
      status: 200,
      isRedirect: false,
      text: JSON.stringify({
        code: 0,
        count: 1,
        data: [{ resvUuid: "u9", resvStatus: "toString", resvExtendStatus: 0, sceneUseType: "SPORT_FIELD" }],
      }),
    }),
  });
  await assert.rejects(() => venueReport(protoSportsClient, 2026), ServiceError);

  const booksClient = createServiceClient({
    service: "books",
    headers: { PrimoAuthorization: "Bearer jwt-book" },
    fetcher: async (url) => {
      if (url.endsWith("/loans")) {
        return {
          url,
          status: 200,
          isRedirect: false,
          text: JSON.stringify({
            code: 200,
            data: {
              status: "ok",
              data: {
                loans: {
                  showmore: ["N"],
                  loan: [{ loanid: "L1", loandate: "2026-04-10", title: "算法导论" }],
                },
              },
            },
          }),
        };
      }
      return {
        url,
        status: 200,
        isRedirect: false,
        text: JSON.stringify({
          code: 200,
          total: 2,
          data: [
            { loanid: "L1", loandate: "2026-04-10", booktitle: "算法导论", returntime: "" },
            { loanid: "L2", loandate: "2026-04-10", booktitle: "算法导论", returntime: "2026-04-20" },
          ],
        }),
      };
    },
  });

  const booksReport = await queryService("books", booksClient, "2026000001", "2026-01-01", "2026-12-31");
  assert.equal(booksReport.rows.length, 2);
  assert.deepEqual(
    booksReport.rows.map((r) => r.kind),
    ["借阅中", "借阅历史"],
  );
});

test("parseRecords supports CSV, TSV, XLSX (with ZIP bomb/encryption guards), and ICS (with RRULE & TZ guards)", async () => {
  // CSV & TSV
  const csv = Buffer.from("\uFEFF日期,运动项目,时长(分钟),距离(公里)\n2026-03-01 07:30,紫操晨跑,35,5.2\n2025-03-01,往年,10,1\n", "utf-8");
  const csvRows = await parseRecords("sports", "run.csv", csv, 2026);
  assert.deepEqual(csvRows, [{ day: "2026-03-01", name: "紫操晨跑", minutes: 35, km: 5.2, time: "07:30" }]);

  // Real XLSX built with openpyxl (verify numeric title "1984" and boolean rejection)
  const xlsxB64 = execFileSync(
    PYTHON,
    [
      "-B",
      "-c",
      "import base64, io; from openpyxl import Workbook; wb = Workbook(); ws = wb.active; ws.append(['借阅日期', '书名']); ws.append(['2026-02-14', 1984]); buf = io.BytesIO(); wb.save(buf); print(base64.b64encode(buf.getvalue()).decode())",
    ],
    { cwd: REPO_ROOT, encoding: "utf-8" },
  ).trim();
  const xlsxRows = await parseRecords("books", "books.xlsx", Buffer.from(xlsxB64, "base64"), 2026);
  assert.deepEqual(xlsxRows, [{ day: "2026-02-14", name: "1984", minutes: null, km: null, time: "" }]);

  // ZIP 炸弹防护（> 32 MB 解压上限、伪造文件头未压缩大小、加密工作簿与合法压缩体含 PK\x03\x04 均正确处理）
  const bomb = zipSync({ "big.xml": new Uint8Array(33 * 1024 * 1024) });
  await assert.rejects(() => parseRecords("books", "bomb.xlsx", bomb, 2026), /工作簿过大/);

  // 伪造本地头与中央目录未压缩大小为 100 字节的 64 MB 炸弹必须即时拦截。
  const bomb64 = new Uint8Array(zipSync({ "big.xml": new Uint8Array(64 * 1024 * 1024) }));
  const dv64 = new DataView(bomb64.buffer, bomb64.byteOffset, bomb64.byteLength);
  dv64.setUint32(22, 100, true);
  for (let i = 0; i < bomb64.length - 46; i += 1) {
    if (dv64.getUint32(i, true) === 0x02014b50) dv64.setUint32(i + 24, 100, true);
  }
  const bombStart = Date.now();
  await assert.rejects(() => parseRecords("books", "spoofed.xlsx", bomb64, 2026), /工作簿/);
  assert.ok(Date.now() - bombStart < 1500, "伪造头炸弹拦截耗时过长");

  // 加密标志位（bit 0）置位的 ZIP 必须提示导出未加密工作簿。
  const encZip = new Uint8Array(zipSync({ "a.xml": new TextEncoder().encode("abc") }));
  const dvEnc = new DataView(encZip.buffer, encZip.byteOffset, encZip.byteLength);
  dvEnc.setUint16(6, dvEnc.getUint16(6, true) | 1, true);
  for (let i = 0; i < encZip.length - 46; i += 1) {
    if (dvEnc.getUint32(i, true) === 0x02014b50) {
      dvEnc.setUint16(i + 8, dvEnc.getUint16(i + 8, true) | 1, true);
    }
  }
  await assert.rejects(() => parseRecords("books", "enc.xlsx", encZip, 2026), /未加密的工作簿/);

  // 合法未加密 XLSX（内容中即使包含 PK\x03\x04 + 奇数标志字节也不得误报为加密）。
  const pkSignatureXlsxB64 = execFileSync(
    PYTHON,
    [
      "-B",
      "-c",
      "import base64, io; from openpyxl import Workbook; wb = Workbook(); ws = wb.active; ws.append(['借阅日期', '书名']); ws.append(['2026-02-14', 'PK34_测试']); buf = io.BytesIO(); wb.save(buf); raw = buf.getvalue(); from zipfile import ZipFile, ZIP_STORED; out = io.BytesIO(); z_in = ZipFile(io.BytesIO(raw)); z_out = ZipFile(out, 'w', compression=ZIP_STORED); [z_out.writestr(i.filename, z_in.read(i.filename)) for i in z_in.infolist()]; z_out.writestr('docProps/extra.bin', b'PK\\x03\\x04\\x14\\x00\\x01\\x00' + b'0'*30); z_out.close(); print(base64.b64encode(out.getvalue()).decode())",
    ],
    { cwd: REPO_ROOT, encoding: "utf-8" },
  ).trim();
  const pkSigRows = await parseRecords("books", "pk.xlsx", Buffer.from(pkSignatureXlsxB64, "base64"), 2026);
  assert.deepEqual(pkSigRows, [{ day: "2026-02-14", name: "PK34_测试", minutes: null, km: null, time: "" }]);

  // ICS 日历：UTC 跨日转亚洲/上海、EXDATE 与 CANCELLED 处理、DoS RRULE 拦截
  const ics = [
    "BEGIN:VCALENDAR",
    "VERSION:2.0",
    "BEGIN:VEVENT",
    "UID:c1@thu",
    "DTSTART:20260301T163000Z",
    "DTEND:20260301T180500Z",
    "SUMMARY:操作系统",
    "RRULE:FREQ=WEEKLY;COUNT=3",
    "EXDATE:20260308T163000Z",
    "END:VEVENT",
    "END:VCALENDAR",
  ].join("\r\n");
  const icsRows = await parseRecords("courses", "term.ics", Buffer.from(ics, "utf-8"), 2026);
  assert.deepEqual(icsRows, [
    { day: "2026-03-02", name: "操作系统", minutes: 95, km: null, time: "00:30" },
    { day: "2026-03-16", name: "操作系统", minutes: 95, km: null, time: "00:30" },
  ]);

  // 无内嵌 VTIMEZONE 的标准 IANA TZID（Etc/UTC、America/New_York、Europe/Berlin）必须与 Python 完全一致。
  const ianaIcs = [
    "BEGIN:VCALENDAR",
    "VERSION:2.0",
    "BEGIN:VEVENT",
    "UID:tz1@thu",
    "DTSTART;TZID=Etc/UTC:20250908T233000",
    "DTEND;TZID=Etc/UTC:20250909T010000",
    "SUMMARY:UTC课",
    "END:VEVENT",
    "BEGIN:VEVENT",
    "UID:tz2@thu",
    "DTSTART;TZID=America/New_York:20250908T080000",
    "DTEND;TZID=America/New_York:20250908T093000",
    "SUMMARY:NY课",
    "END:VEVENT",
    "BEGIN:VEVENT",
    "UID:tz3@thu",
    "DTSTART;TZID=Europe/Berlin:20250908T233000",
    "DTEND;TZID=Europe/Berlin:20250909T003000",
    "SUMMARY:Berlin课",
    "END:VEVENT",
    "END:VCALENDAR",
  ].join("\r\n");
  const ianaRows = await parseRecords("courses", "iana.ics", Buffer.from(ianaIcs, "utf-8"), 2025);
  assert.deepEqual(ianaRows, [
    { day: "2025-09-08", name: "NY课", minutes: 90, km: null, time: "20:00" },
    { day: "2025-09-09", name: "Berlin课", minutes: 60, km: null, time: "05:30" },
    { day: "2025-09-09", name: "UTC课", minutes: 90, km: null, time: "07:30" },
  ]);

  // 自定义 VTIMEZONE 隔离：解析完成后不得污染 ICAL.TimezoneService，且不得覆盖内置 UTC。
  const customTzIcs = [
    "BEGIN:VCALENDAR",
    "VERSION:2.0",
    "BEGIN:VTIMEZONE",
    "TZID:Custom/Fake",
    "BEGIN:STANDARD",
    "DTSTART:19700101T000000",
    "TZOFFSETFROM:+0300",
    "TZOFFSETTO:+0300",
    "END:STANDARD",
    "END:VTIMEZONE",
    "BEGIN:VTIMEZONE",
    "TZID:UTC",
    "BEGIN:STANDARD",
    "DTSTART:19700101T000000",
    "TZOFFSETFROM:-0500",
    "TZOFFSETTO:-0500",
    "END:STANDARD",
    "END:VTIMEZONE",
    "BEGIN:VEVENT",
    "UID:cust1@thu",
    "DTSTART;TZID=Custom/Fake:20250501T100000",
    "SUMMARY:自定义时区课",
    "END:VEVENT",
    "BEGIN:VEVENT",
    "UID:utc1@thu",
    "DTSTART;TZID=UTC:20250501T000000",
    "SUMMARY:内置UTC课",
    "END:VEVENT",
    "END:VCALENDAR",
  ].join("\r\n");
  const customTzRows = await parseRecords("courses", "custom.ics", Buffer.from(customTzIcs, "utf-8"), 2025);
  assert.deepEqual(customTzRows, [
    { day: "2025-05-01", name: "内置UTC课", minutes: null, km: null, time: "08:00" },
    { day: "2025-05-01", name: "自定义时区课", minutes: null, km: null, time: "15:00" },
  ]);
  assert.equal(ICAL.TimezoneService.has("Custom/Fake"), false);

  // 冷启动（ICAL.TimezoneService._hard_reset() 后）：TZID=Z 必须成功解析，且内置 UTC/GMT 不得在 finally 被误删。
  ICAL.TimezoneService._hard_reset();
  const coldZIcs = [
    "BEGIN:VCALENDAR",
    "VERSION:2.0",
    "BEGIN:VEVENT",
    "UID:cold-z@thu",
    "DTSTART;TZID=Z:20250501T000000",
    "SUMMARY:冷启动Z课",
    "END:VEVENT",
    "END:VCALENDAR",
  ].join("\r\n");
  const coldZRows = await parseRecords("courses", "cold-z.ics", Buffer.from(coldZIcs, "utf-8"), 2025);
  assert.deepEqual(coldZRows, [{ day: "2025-05-01", name: "冷启动Z课", minutes: null, km: null, time: "08:00" }]);

  ICAL.TimezoneService._hard_reset();
  const coldUtcIcs = [
    "BEGIN:VCALENDAR",
    "VERSION:2.0",
    "BEGIN:VTIMEZONE",
    "TZID:UTC",
    "BEGIN:STANDARD",
    "DTSTART:19700101T000000",
    "TZOFFSETFROM:-0500",
    "TZOFFSETTO:-0500",
    "END:STANDARD",
    "END:VTIMEZONE",
    "BEGIN:VEVENT",
    "UID:cold-utc@thu",
    "DTSTART;TZID=UTC:20250501T000000",
    "SUMMARY:冷启动UTC课",
    "END:VEVENT",
    "BEGIN:VEVENT",
    "UID:cold-gmt@thu",
    "DTSTART;TZID=GMT:20250501T010000",
    "SUMMARY:冷启动GMT课",
    "END:VEVENT",
    "END:VCALENDAR",
  ].join("\r\n");
  const coldUtcRows = await parseRecords("courses", "cold-utc.ics", Buffer.from(coldUtcIcs, "utf-8"), 2025);
  assert.deepEqual(coldUtcRows, [
    { day: "2025-05-01", name: "冷启动UTC课", minutes: null, km: null, time: "08:00" },
    { day: "2025-05-01", name: "冷启动GMT课", minutes: null, km: null, time: "09:00" },
  ]);
  assert.ok(ICAL.TimezoneService.get("UTC"));
  assert.ok(ICAL.TimezoneService.get("GMT"));

  // RECURRENCE-ID 跨年改期不得截断本年后续重复课程，且 UTC RECURRENCE-ID 不得重复统计。
  const recMoveIcs = [
    "BEGIN:VCALENDAR",
    "VERSION:2.0",
    "BEGIN:VEVENT",
    "UID:move@thu",
    "DTSTART:20250303T080000",
    "DTEND:20250303T093500",
    "SUMMARY:高等数学",
    "RRULE:FREQ=WEEKLY;COUNT=4",
    "END:VEVENT",
    "BEGIN:VEVENT",
    "UID:move@thu",
    "RECURRENCE-ID:20250310T080000",
    "DTSTART:20260110T080000",
    "DTEND:20260110T093500",
    "SUMMARY:高等数学（改期）",
    "END:VEVENT",
    "END:VCALENDAR",
  ].join("\r\n");
  const recMoveRows = await parseRecords("courses", "move.ics", Buffer.from(recMoveIcs, "utf-8"), 2025);
  assert.deepEqual(
    recMoveRows.map((r) => r.day),
    ["2025-03-03", "2025-03-17", "2025-03-24"],
  );

  const utcRecIdIcs = [
    "BEGIN:VCALENDAR",
    "VERSION:2.0",
    "BEGIN:VEVENT",
    "UID:utc-other@thu",
    "DTSTART;TZID=Asia/Shanghai:20250303T080000",
    "DTEND;TZID=Asia/Shanghai:20250303T093500",
    "SUMMARY:概率论",
    "RRULE:FREQ=WEEKLY;COUNT=3",
    "END:VEVENT",
    "BEGIN:VEVENT",
    "UID:utc-rec@thu",
    "DTSTART;TZID=Asia/Shanghai:20250303T080000",
    "DTEND;TZID=Asia/Shanghai:20250303T093500",
    "SUMMARY:线性代数",
    "RRULE:FREQ=WEEKLY;COUNT=3",
    "END:VEVENT",
    "BEGIN:VEVENT",
    "UID:utc-rec@thu",
    "RECURRENCE-ID:20250310T000000Z",
    "DTSTART;TZID=Asia/Shanghai:20250311T100000",
    "DTEND;TZID=Asia/Shanghai:20250311T113500",
    "SUMMARY:线性代数（调课）",
    "END:VEVENT",
    "END:VCALENDAR",
  ].join("\r\n");
  const utcRecIdRows = await parseRecords("courses", "utc-rec.ics", Buffer.from(utcRecIdIcs, "utf-8"), 2025);
  assert.deepEqual(utcRecIdRows, [
    { day: "2025-03-03", name: "概率论", minutes: 95, km: null, time: "08:00" },
    { day: "2025-03-03", name: "线性代数", minutes: 95, km: null, time: "08:00" },
    { day: "2025-03-10", name: "概率论", minutes: 95, km: null, time: "08:00" },
    { day: "2025-03-11", name: "线性代数（调课）", minutes: 95, km: null, time: "10:00" },
    { day: "2025-03-17", name: "概率论", minutes: 95, km: null, time: "08:00" },
    { day: "2025-03-17", name: "线性代数", minutes: 95, km: null, time: "08:00" },
  ]);

  // 公开真实日历夹具（全量 309 条欧洲夏令时与多 UID 改期 + RDATE）与 Python 端逐项完全一致。
  const fixtureMeta = JSON.parse(
    execFileSync(
      PYTHON,
      [
        "-B",
        "-c",
        "import json; from pathlib import Path; import recurring_ical_events; from campus_imports import parse_records; root = Path(recurring_ical_events.__file__).parent / 'test' / 'calendars'; f1 = root / 'machbar_16_feb_2019.ics'; f2 = root / 'rdate_hackerpublicradio.ics'; print(json.dumps({'f1': str(f1), 'r1': parse_records('courses', f1.name, f1.read_bytes(), 2019), 'f2': str(f2), 'r2': parse_records('courses', f2.name, f2.read_bytes(), 2013)}, ensure_ascii=False))",
      ],
      { cwd: REPO_ROOT, encoding: "utf-8" },
    ),
  );
  const sortAll = (rows) =>
    [...rows].sort((a, b) => `${a.day}|${a.time}|${a.name}|${a.minutes}`.localeCompare(`${b.day}|${b.time}|${b.name}|${b.minutes}`));
  const jsMachbarAll = await parseRecords("courses", "machbar_16_feb_2019.ics", fs.readFileSync(fixtureMeta.f1), 2019);
  assert.equal(jsMachbarAll.length, fixtureMeta.r1.length);
  assert.deepEqual(sortAll(jsMachbarAll), sortAll(fixtureMeta.r1));
  const jsRdate = await parseRecords("courses", "rdate_hackerpublicradio.ics", fs.readFileSync(fixtureMeta.f2), 2013);
  assert.deepEqual(jsRdate, fixtureMeta.r2);

  // DoS 防护：FREQ=SECONDLY、超大 INTERVAL 与 100 年跨度多事件空转均在毫秒级拦截。
  const dosCases = [
    "DTSTART:20260301T080000Z\r\nRRULE:FREQ=SECONDLY;COUNT=5",
    "DTSTART:20260101T080000Z\r\nRRULE:FREQ=DAILY;INTERVAL=1000000000",
    "DTSTART:20260101T080000Z\r\nRRULE:FREQ=WEEKLY;INTERVAL=1000000;BYMONTH=2",
  ];
  for (const body of dosCases) {
    const dosIcs = `BEGIN:VCALENDAR\r\nVERSION:2.0\r\nBEGIN:VEVENT\r\nUID:bad@thu\r\n${body}\r\nSUMMARY:坏规则\r\nEND:VEVENT\r\nEND:VCALENDAR`;
    const started = Date.now();
    await assert.rejects(() => parseRecords("courses", "dos.ics", Buffer.from(dosIcs, "utf-8"), 2026), /重复规则不适用于课表/);
    assert.ok(Date.now() - started < 300, `DoS 规则拦截超时: ${body}`);
  }

  const manyEvents = [];
  for (let i = 0; i < 100; i += 1) {
    manyEvents.push(
      `BEGIN:VEVENT\r\nUID:m${i}@thu\r\nDTSTART:19260101T080000Z\r\nSUMMARY:百年${i}\r\nRRULE:FREQ=MONTHLY;BYMONTHDAY=1,2,3,4,5,6,7,8,9,10,11,12,13,14,15,16,17,18,19,20,21,22,23,24,25,26,27,28,29,30,31\r\nEND:VEVENT`,
    );
  }
  const centuryIcs = `BEGIN:VCALENDAR\r\nVERSION:2.0\r\n${manyEvents.join("\r\n")}\r\nEND:VCALENDAR`;
  const centuryStart = Date.now();
  await assert.rejects(() => parseRecords("courses", "century.ics", Buffer.from(centuryIcs, "utf-8"), 2026), /步数过多/);
  assert.ok(Date.now() - centuryStart < 1000, "百年空转防护超时");
});
