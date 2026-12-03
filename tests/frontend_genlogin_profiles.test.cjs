const assert = require("node:assert/strict");
const fs = require("node:fs");
const path = require("node:path");
const test = require("node:test");
const vm = require("node:vm");

const root = path.resolve(__dirname, "..");
const appPath = path.join(root, "frontend", "static", "app.js");

class FakeElement {
  constructor() {
    this.className = "";
    this.textContent = "";
    this.children = [];
    this.style = {};
    this._value = "";
  }
  set value(value) { this._value = String(value); }
  get value() { return this._value; }
  replaceChildren(...children) {
    this.children = children;
    if (!children.some(child => child.value === this._value)) this._value = children[0]?.value || "";
  }
  appendChild(child) { this.children.push(child); }
  append(...children) { this.children.push(...children); }
}

function buildApp() {
  const initialChoice = new FakeElement();
  initialChoice.value = "";
  initialChoice.textContent = "Chọn profile";
  const elements = {
    "dashboard-genlogin-profile": new FakeElement(),
    "tiktok-status-badge": new FakeElement(),
    "tiktok-account-details": new FakeElement(),
    "detail-deliveries": new FakeElement(),
  };
  elements["dashboard-genlogin-profile"].replaceChildren(initialChoice);
  const document = {
    title: "Test",
    querySelectorAll: () => [],
    getElementById: id => elements[id] || null,
    createElement: tagName => Object.assign(new FakeElement(), { tagName }),
    addEventListener: () => {},
  };
  const source = fs.readFileSync(appPath, "utf8");
  const testableSource = source.replace("const app = new App();", "globalThis.AppForTest = App;");
  assert.notEqual(testableSource, source, "app.js bootstrap marker should be present");
  const context = vm.createContext({
    document,
    window: {
      location: { search: "", pathname: "/" }, history: { replaceState() {} },
      confirm: () => true,
    },
    localStorage: { getItem: () => null, setItem() {} },
    URLSearchParams,
    AbortController,
    FormData: class FormData {},
    console: { warn() {}, error() {} },
    fetch: async () => ({ ok: false, status: 401 }),
    setTimeout,
    clearTimeout,
    setInterval: () => 1,
    clearInterval() {},
  });
  vm.runInContext(testableSource, context, { filename: appPath });
  const app = new context.AppForTest();
  const toasts = [];
  app.showToast = (message, type) => toasts.push({ message, type });
  return { app, elements, toasts };
}

test("profile discovery consumes backend profiles and displays the exact ID and name", async () => {
  const { app, elements } = buildApp();
  const calls = [];
  app.fetchWithAuth = async (url, options) => {
    calls.push({ url, options });
    return { ok: true, json: async () => ({ profiles: [
      { profile_id: "gl-42", label: "Main TikTok", is_running: true },
    ] }) };
  };

  await app.discoverGenLoginProfiles();

  const select = elements["dashboard-genlogin-profile"];
  assert.equal(calls[0].url, "/api/genlogin/local-profiles");
  assert.equal(select.children.length, 2);
  assert.equal(select.children[1].value, "gl-42");
  assert.match(select.children[1].textContent, /Main TikTok/);
  assert.match(select.children[1].textContent, /ID: gl-42/);
  assert.match(select.children[1].textContent, /đang chạy/);
  assert.match(elements["tiktok-status-badge"].textContent, /API kết nối/);
});

test("a valid empty profile list is shown as empty only after a successful response", async () => {
  const { app, elements } = buildApp();
  app.fetchWithAuth = async () => ({ ok: true, json: async () => ({ profiles: [] }) });

  await app.discoverGenLoginProfiles();

  const select = elements["dashboard-genlogin-profile"];
  assert.equal(select.children.length, 1);
  assert.match(select.children[0].textContent, /không tìm thấy profile nào/);
  assert.match(elements["tiktok-status-badge"].textContent, /API kết nối/);
  assert.equal(elements["tiktok-status-badge"].className, "badge badge-warning");
});

test("timeout, HTTP errors, and malformed profile responses preserve prior options", async () => {
  const { app, elements } = buildApp();
  const select = elements["dashboard-genlogin-profile"];
  const saved = new FakeElement();
  saved.value = "saved-1";
  saved.textContent = "Saved profile";
  select.replaceChildren(saved);
  select.value = "saved-1";
  const scenarios = [
    {
      fetch: async () => ({ ok: false, status: 503,
        json: async () => ({ detail: { code: "genlogin_timeout", message: "Local API timed out" } }) }),
      expected: /timeout/i,
    },
    {
      fetch: async () => ({ ok: false, status: 502,
        json: async () => ({ detail: { code: "genlogin_http_error", message: "HTTP 502" } }) }),
      expected: /HTTP 502/,
    },
    {
      fetch: async () => ({ ok: true, json: async () => ({ items: [] }) }),
      expected: /sai định dạng/,
    },
    {
      fetch: async () => { const error = new Error("timed out"); error.name = "AbortError"; throw error; },
      expected: /timeout/i,
    },
  ];
  for (const scenario of scenarios) {
    app.fetchWithAuth = scenario.fetch;
    await app.discoverGenLoginProfiles();
    assert.equal(select.children.length, 1);
    assert.equal(select.children[0].value, "saved-1");
    assert.match(elements["tiktok-status-badge"].textContent, scenario.expected);
    assert.doesNotMatch(elements["tiktok-status-badge"].textContent, /không tìm thấy profile nào/i);
  }
});

test("Local API failure keeps a profile saved in the app database available", async () => {
  const { app, elements } = buildApp();
  const calls = [];
  app.fetchWithAuth = async url => {
    calls.push(url);
    if (url === "/api/genlogin/local-profiles") {
      return { ok: false, status: 503,
        json: async () => ({ detail: { code: "genlogin_not_running", message: "GenLogin stopped" } }) };
    }
    return { ok: true, json: async () => [
      { profile_id: "saved-7", label: "Linked TikTok", is_active: true },
    ] };
  };

  await app.discoverGenLoginProfiles();

  const select = elements["dashboard-genlogin-profile"];
  assert.deepEqual(calls, ["/api/genlogin/local-profiles", "/api/genlogin/profiles"]);
  assert.equal(select.children[1].value, "saved-7");
  assert.match(select.children[1].textContent, /Linked TikTok/);
  assert.match(select.children[1].textContent, /ID: saved-7/);
  assert.match(elements["tiktok-status-badge"].textContent, /chưa chạy/);
});

test("open-upload calls the prefixed POST route and only reports confirmed ready", async () => {
  const { app, elements, toasts } = buildApp();
  const select = elements["dashboard-genlogin-profile"];
  const option = new FakeElement();
  option.value = "profile/42";
  select.replaceChildren(option);
  select.value = "profile/42";
  const calls = [];
  app.fetchWithAuth = async (url, options) => {
    calls.push({ url, options });
    return { ok: true, json: async () => ({ status: "ready", message: "Tab upload verified" }) };
  };
  await app.prepareGenLoginProfile();
  assert.equal(calls[0].url, "/api/genlogin/profiles/profile%2F42/open-upload");
  assert.equal(calls[0].options.method, "POST");
  assert.deepEqual(toasts.at(-1), { message: "Tab upload verified", type: "success" });

  app.fetchWithAuth = async () => ({ ok: false, status: 409,
    json: async () => ({ detail: { code: "manual_review", message: "No verified upload editor" } }) });
  await app.prepareGenLoginProfile();
  assert.equal(toasts.at(-1).type, "error");
  assert.match(toasts.at(-1).message, /No verified upload editor/);
});

test("delivery details distinguish empty composer, file selection, TikTok processing, and review", () => {
  const { app, elements } = buildApp();
  app.renderDeliveryDetails({ deliveries: [
    { id: 1, profile_id: "p1", status: "composer_empty" },
    { id: 2, profile_id: "p2", status: "file_selection_pending" },
    { id: 3, profile_id: "p3", status: "file_selected" },
    { id: 4, profile_id: "p4", status: "tiktok_processing" },
    { id: 5, profile_id: "p5", status: "caption_confirmed" },
    { id: 6, profile_id: "p6", status: "upload_complete" },
    { id: 7, profile_id: "p7", status: "manual_review" },
  ] });
  const text = [];
  const collect = element => {
    if (element.textContent) text.push(element.textContent);
    for (const child of element.children || []) collect(child);
  };
  collect(elements["detail-deliveries"]);
  const rendered = text.join("\n");

  assert.match(rendered, /Composer m\u1edf \u00b7 ch\u01b0a c\u00f3 video/);
  assert.match(rendered, /\u0110ang ch\u1ecdn file/);
  assert.match(rendered, /\u0110\u00e3 ch\u1ecdn file; ch\u1edd TikTok x\u00e1c nh\u1eadn/);
  assert.match(rendered, /TikTok \u0111ang x\u1eed l\u00fd file/);
  assert.match(rendered, /Caption \u0111\u00e3 x\u00e1c nh\u1eadn/);
  assert.match(rendered, /TikTok \u0111\u00e3 x\u1eed l\u00fd xong file/);
  assert.match(rendered, /C\u1ea7n ki\u1ec3m tra th\u1ee7 c\u00f4ng/);
});

test("a new file selection requires the explicit composer-cleared action", async () => {
  const { app, elements } = buildApp();
  const calls = [];
  app.fetchWithAuth = async (url, options) => {
    calls.push({ url, options });
    return { ok: true, json: async () => ({ status: "retry", message: "Queued" }) };
  };
  app.openVideoDetail = () => {};
  app.loadVideos = () => {};
  app.renderDeliveryDetails({ id: 23, deliveries: [{
    id: 13, profile_id: "26951297", status: "manual_review",
    file_selection_attempted: true,
    file_injected_at: "2026-12-02T17:18:01Z",
  }] });
  const buttons = [];
  const collect = element => {
    if (element.tagName === "button") buttons.push(element);
    for (const child of element.children || []) collect(child);
  };
  collect(elements["detail-deliveries"]);

  assert.equal(buttons.length, 2);
  assert.match(buttons[0].textContent, /Ki\u1ec3m tra composer/);
  assert.match(buttons[1].textContent, /d\u1ecdn composer/);
  await buttons[0].onclick();
  await buttons[1].onclick();

  assert.deepEqual(calls.map(call => JSON.parse(call.options.body).confirmed_clear), [false, true]);
  assert.ok(calls.every(call => call.url === "/api/videos/23/deliveries/13/retry"));
});
