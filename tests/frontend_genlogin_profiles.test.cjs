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
    this._value = "";
  }
  set value(value) { this._value = String(value); }
  get value() { return this._value; }
  replaceChildren(...children) {
    this.children = children;
    if (!children.some(child => child.value === this._value)) this._value = children[0]?.value || "";
  }
  appendChild(child) { this.children.push(child); }
}

function buildApp() {
  const initialChoice = new FakeElement();
  initialChoice.value = "";
  initialChoice.textContent = "Chọn profile";
  const elements = {
    "dashboard-genlogin-profile": new FakeElement(),
    "tiktok-status-badge": new FakeElement(),
    "tiktok-account-details": new FakeElement(),
  };
  elements["dashboard-genlogin-profile"].replaceChildren(initialChoice);
  const document = {
    title: "Test",
    querySelectorAll: () => [],
    getElementById: id => elements[id] || null,
    createElement: () => new FakeElement(),
    addEventListener: () => {},
  };
  const source = fs.readFileSync(appPath, "utf8");
  const testableSource = source.replace("const app = new App();", "globalThis.AppForTest = App;");
  assert.notEqual(testableSource, source, "app.js bootstrap marker should be present");
  const context = vm.createContext({
    document,
    window: { location: { search: "", pathname: "/" }, history: { replaceState() {} } },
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
