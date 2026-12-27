/* 火花管家 · 控制台逻辑（无依赖原生 JS） */
"use strict";

const $ = (id) => document.getElementById(id);
const TOKEN_KEY = "spark_token";
const VIEW_KEY = "spark_view";

let token = localStorage.getItem(TOKEN_KEY) || "";
let currentAccount = localStorage.getItem("spark_account") || "";
let qrPollTimer = null;

/* ---------- 通用请求 ---------- */
async function api(path, opts = {}) {
  const headers = { "Content-Type": "application/json", "X-Auth-Token": token };
  if (currentAccount) headers["X-Account"] = currentAccount;
  Object.assign(headers, opts.headers || {});
  const resp = await fetch(path, { ...opts, headers });
  if (resp.status === 401) throw new Error("令牌无效");
  if (!resp.ok) {
    const body = await resp.json().catch(() => ({}));
    throw new Error(body.detail || `请求失败 ${resp.status}`);
  }
  return resp.json();
}

function toast(msg, isErr = false) {
  // 简单的轻提示：复用侧栏状态 pill 下方区域
  const box = $("friend-count") || document.body;
  const el = document.createElement("div");
  el.textContent = msg;
  el.style.cssText = `position:fixed;bottom:24px;left:50%;transform:translateX(-50%);background:var(--panel);border:1px solid ${isErr ? "var(--red)" : "var(--cyan)"};color:${isErr ? "var(--red)" : "var(--text)"};padding:10px 18px;border-radius:10px;z-index:99;font-size:13px`;
  document.body.appendChild(el);
  setTimeout(() => el.remove(), 2600);
}

/* ---------- 令牌门 ---------- */
async function tryToken() {
  try {
    const r = await api("/api/auth/check", { method: "POST", body: JSON.stringify({ token }) });
    if (r.ok) return true;
  } catch (e) { /* fallthrough */ }
  return false;
}

async function enter() {
  token = $("token-input").value.trim();
  if (!token) return;
  const ok = await tryToken();
  if (ok) {
    localStorage.setItem(TOKEN_KEY, token);
    $("token-modal").classList.add("hidden");
    $("app").classList.remove("hidden");
    restoreView();
    loadStatus().catch(() => {});
  } else {
    $("token-err").textContent = "令牌无效，请检查 .env 中的 AUTH_TOKEN";
  }
}

/* ---------- 视图切换 ---------- */
const TITLES = { overview: "概览", accounts: "账号管理", friends: "火花好友", logs: "运行日志" };
const SEND_MODE_KEY = "spark_send_mode";
let friendsSendMode = "schedule";
try { friendsSendMode = localStorage.getItem(SEND_MODE_KEY) || "schedule"; } catch (e) { /* ignore */ }

/* 好友页：定时发送 / 立即发送 两种模式，只控制下面显示哪些设置 */
function applyFriendsMode(mode) {
  friendsSendMode = mode === "now" ? "now" : "schedule";
  try { localStorage.setItem(SEND_MODE_KEY, friendsSendMode); } catch (e) { /* ignore */ }
  const view = $("view-friends");
  if (view) {
    view.classList.toggle("mode-schedule", friendsSendMode === "schedule");
    view.classList.toggle("mode-now", friendsSendMode === "now");
  }
  document.querySelectorAll("#send-mode-tabs .seg-btn").forEach((b) => {
    b.classList.toggle("active", b.dataset.mode === friendsSendMode);
  });
}

function switchView(name) {
  try { localStorage.setItem(VIEW_KEY, name); } catch (e) { /* ignore */ }
  document.querySelectorAll(".nav-item").forEach((b) => b.classList.toggle("active", b.dataset.view === name));
  document.querySelectorAll(".view").forEach((v) => v.classList.add("hidden"));
  $("view-" + name).classList.remove("hidden");
  $("view-title").textContent = TITLES[name];
  const tl = $("topbar-login-btn");
  if (tl) tl.classList.toggle("hidden", name !== "accounts");
  const tabs = $("send-mode-tabs");
  if (tabs) tabs.classList.toggle("hidden", name !== "friends");
  // 账号下拉只在「好友」「日志」页显示（这两页按账号切换内容）
  const accSel = $("account-select");
  if (accSel) accSel.classList.toggle("hidden", !["friends", "logs"].includes(name));
  if (name === "logs") loadLogs();
  if (name === "friends") { applyFriendsMode(friendsSendMode); loadFriends(); loadConfig().catch(() => {}); }
  if (name === "accounts") loadAccounts();
  if (name === "overview") loadStatus();
}

/* ---------- 状态与概览 ---------- */
async function loadStatus() {
  const s = await api("/api/status");
  syncAccountSelect(s.accounts || []);
  // 侧栏 pill
  $("side-running").textContent = s.running.active ? `运行中·${s.running.mode}` : "空闲";
  $("side-running").className = "pill " + (s.running.active ? "busy" : "idle");
  $("side-state").textContent = s.login_state ? "已登录" : "未登录";
  $("side-state").className = "pill " + (s.login_state ? "ok" : "idle");
  $("stop-btn").disabled = !s.running.active;

  const streakCount = s.accounts.length;
  $("stat-cards").innerHTML = `
    <div class="stat"><div class="v">${streakCount}</div><div class="l">账号数</div></div>
    <div class="stat"><div class="v">${s.login_state ? "✓" : "✗"}</div><div class="l">当前账号登录态</div></div>
    <div class="stat"><div class="v">${s.running.active ? "运行中" : "空闲"}</div><div class="l">任务状态</div></div>
    <div class="stat"><div class="v">${s.version}</div><div class="l">dy-xuhuohua 版本</div></div>`;

  const noAcc = !(s.accounts || []).length;
  $("overview-empty").classList.toggle("hidden", !noAcc);
  $("overview-schedule-panel").classList.toggle("hidden", noAcc);
  $("overview-spark-panel").classList.toggle("hidden", noAcc);

  const tb = $("schedule-table").querySelector("tbody");
  tb.innerHTML = s.schedule.map((x) => `
    <tr>
      <td>${x.name}</td>
      <td>${x.schedule_time}</td>
      <td>±${x.jitter_minutes} 分钟</td>
      <td>${x.next_run || "未排程"}</td>
      <td><span class="tag ${x.enabled ? "green" : "red"}">${x.enabled ? "启用" : "停用"}</span></td>
    </tr>`).join("");

  loadSparkOverview().catch(() => {});
}

/* 概览：火花概览（好友总数 / 火花分布 / 火花最久的几位） */
async function loadSparkOverview() {
  if (!$("spark-stats")) return;
  const r = await api("/api/friends");
  const list = r.friends || [];
  const active = list.filter((f) => (f.spark_days || 0) > 0).length;
  const rekindle = list.filter((f) => f.spark_state === "rekindling").length;
  const expiring = list.filter((f) => f.spark_state === "expiring").length;
  const selected = list.filter((f) => f.selected).length;
  const cells = [[list.length, "好友总数"], [active, "正常火花"], [rekindle, "重燃中"], [expiring, "即将消失"]];
  $("spark-stats").innerHTML = cells
    .map(([v, l]) => `<div class="spark-stat"><b>${v}</b><span>${l}</span></div>`)
    .join("");
  const top = list
    .filter((f) => (f.spark_days || 0) > 0)
    .sort((a, b) => b.spark_days - a.spark_days)
    .slice(0, 5);
  $("spark-top").innerHTML = top.length
    ? top
        .map(
          (f, i) =>
            `<div class="spark-row"><span class="rk">${i + 1}</span><span class="nm">${f.name}</span><span class="dy">🔥 ${f.spark_days} 天</span></div>`
        )
        .join("")
    : '<p class="muted" style="font-size:12.5px">还没有好友数据，去「💬 好友」页点「🚀 同步联系人」。</p>';
  if ($("spark-note")) {
    $("spark-note").textContent = `共 ${list.length} 人，已勾选 ${selected} 人；数据来自「💬 好友」页最近一次同步。`;
  }
}

function syncAccountSelect(accounts) {
  const sel = $("account-select");
  if (!sel) return;
  if (!accounts.length) {
    sel.innerHTML = '<option value="">未登录</option>';
    sel.disabled = true;
    return;
  }
  sel.disabled = false;
  sel.innerHTML = accounts
    .map((a) => `<option value="${a.id}">${a.nickname || a.name || a.id}</option>`)
    .join("");
  if (!accounts.some((a) => a.id === currentAccount)) currentAccount = accounts[0].id;
  sel.value = currentAccount;
}

/* ---------- 账号 ---------- */
let loginTarget = null; // null = 扫码新增账号；字符串 = 给该账号重新扫码

const loginHeaders = () => ({ "X-Account": loginTarget || "" });

function accAvatar(name, seed) {
  const text = (name || "?").trim() || "?";
  const hue = Array.from(seed || text).reduce((a, c) => a + c.charCodeAt(0), 0) % 360;
  return `<span class="avatar" style="width:34px;height:34px;font-size:14px;background:linear-gradient(135deg,hsl(${hue},70%,58%),hsl(${(hue + 45) % 360},72%,44%))">${text[0]}</span>`;
}

async function loadAccounts() {
  const r = await api("/api/accounts");
  const list = r.accounts || [];
  syncAccountSelect(list);
  $("acc-count").textContent = list.length ? `共 ${list.length} 个` : "";
  const tb = $("accounts-table").querySelector("tbody");
  const table = $("accounts-table");
  const empty = $("acc-empty");
  if (!list.length) {
    tb.innerHTML = "";
    table.classList.add("hidden");
    empty.classList.remove("hidden");
    return;
  }
  table.classList.remove("hidden");
  empty.classList.add("hidden");
  tb.innerHTML = list
    .map((a) => {
      const status = a.logged_in
        ? '<span class="tag green">已登录</span>'
        : '<span class="tag red">登录已失效</span>';
      const timerOn = !!a.enabled;
      return `
    <tr>
      <td class="acc-chk"><input type="checkbox" class="acc-pick" data-id="${a.id}"></td>
      <td><div class="acc-user">${accAvatar(a.nickname, a.id)}<span class="nick">${a.nickname || a.id}</span></div></td>
      <td style="font-family:var(--font-m)">${a.douyin_id || "—"}</td>
      <td>${status}</td>
      <td>${a.friends_count || 0} 人</td>
      <td>
        <label class="timer-switch ${timerOn ? "on" : ""}" title="${timerOn ? "点击关闭定时发送" : "点击开启定时发送"}">
          <input type="checkbox" data-toggle="${a.id}" ${timerOn ? "checked" : ""}>
          <span class="ts-track"><span class="ts-thumb"></span></span>
          <span class="ts-text">${timerOn ? "已启动" : "已关闭"}</span>
        </label>
      </td>
      <td class="acc-ops">
        <button class="btn sm" data-relogin="${a.id}">${a.logged_in ? "重新扫码" : "去扫码"}</button>
        <button class="btn danger sm" data-del="${a.id}">移除</button>
      </td>
    </tr>`;
    })
    .join("");
  const allBox = $("acc-select-all");
  if (allBox) allBox.checked = false;
}

/* ---------- 扫码登录（账号页内） ---------- */
async function startQrLogin(target) {
  loginTarget = target || null;
  $("qr-side").classList.remove("hidden");
  $("qr-img").removeAttribute("src");
  $("qr-img").classList.add("hidden");
  $("qr-loading").classList.remove("hidden");
  $("qr-code-row").classList.add("hidden");
  $("qr-code-input").value = "";
  $("qr-status").textContent = "正在打开抖音登录页…（约 20~40 秒）";
  document.querySelectorAll("#topbar-login-btn,#acc-empty-btn").forEach((b) => { b.disabled = true; });
  try {
    await api("/api/login/start", { method: "POST", body: "{}", headers: loginHeaders() });
  } catch (e) {
    $("qr-status").textContent = "❌ 启动失败：" + e.message;
    document.querySelectorAll("#topbar-login-btn,#acc-empty-btn").forEach((b) => { b.disabled = false; });
    return;
  }
  if (qrPollTimer) clearInterval(qrPollTimer);
  qrPollTimer = setInterval(async () => {
    try {
      const st = await api("/api/login/status", { headers: loginHeaders() });
      $("qr-status").textContent = st.message || st.status;
      if (st.status === "need_code") {
        $("qr-code-row").classList.remove("hidden");
        $("qr-img").classList.add("hidden");
        $("qr-loading").classList.add("hidden");
      } else {
        $("qr-code-row").classList.add("hidden");
      }
      if (st.qrcode && st.status === "waiting_scan") {
        // 二维码会变：过期自动刷新、触发安全验证换新码时都要跟着换图
        if ($("qr-img").getAttribute("src") !== st.qrcode) $("qr-img").src = st.qrcode;
        $("qr-img").classList.remove("hidden");
        $("qr-loading").classList.add("hidden");
      }
      if (["success", "expired", "failed", "cancelled"].includes(st.status)) {
        clearInterval(qrPollTimer);
        qrPollTimer = null;
        $("qr-code-row").classList.add("hidden");
        document.querySelectorAll("#topbar-login-btn,#acc-empty-btn").forEach((b) => { b.disabled = false; });
        if (st.status === "success") {
          $("qr-status").textContent = "✅ " + (st.message || "登录成功！");
          if (st.account && st.account.id) {
            currentAccount = st.account.id;
            try { localStorage.setItem("spark_account", currentAccount); } catch (e) { /* ignore */ }
          }
          setTimeout(() => {
            loadAccounts();
            loadStatus().catch(() => {});
            $("qr-side").classList.add("hidden");
          }, 600);
        } else if (st.status === "failed") {
          $("qr-status").textContent = "❌ " + (st.error || st.message || "登录失败");
        }
      }
    } catch (e) { /* 轮询失败忽略 */ }
  }, 2500);
}

/* ---------- 好友 ---------- */
let friendData = [];
let friendFilter = "all";

const FRIEND_TABS = [
  ["all", "全部"],
  ["active", "正常火花"],
  ["expiring", "即将消失"],
  ["rekindling", "重燃中"],
];

function friendCategory(f) {
  if (f.spark_state === "rekindling") return "rekindling";
  if (f.spark_state === "expiring") return "expiring";
  return "active";
}

function friendCounts() {
  const c = { all: friendData.length, active: 0, expiring: 0, rekindling: 0 };
  friendData.forEach((f) => { c[friendCategory(f)] += 1; });
  return c;
}

function sparkBadge(f) {
  if (f.spark_days > 0) return `<span class="days">🔥 ${f.spark_days} 天</span>`;
  if (f.spark_state === "rekindling") return `<span class="days days-rekindle">🔥 ${f.spark_label || "重燃中"}</span>`;
  if (f.spark_state === "expiring") return `<span class="days days-expiring">🔥 ${f.spark_label || "即将消失"}</span>`;
  return '<span class="days">无火花</span>';
}

function renderFriendTabs() {
  const el = $("friend-tabs");
  if (!el) return;
  const c = friendCounts();
  el.innerHTML = FRIEND_TABS.map(
    ([k, label]) => `<button type="button" class="friend-tab ${friendFilter === k ? "active" : ""}" data-filter="${k}">${label} <b>${c[k]}</b></button>`
  ).join("");
  el.querySelectorAll(".friend-tab").forEach((b) => {
    b.onclick = () => { friendFilter = b.dataset.filter; renderFriendTabs(); renderFriends(); };
  });
}

function renderFriends() {
  $("friend-count").textContent = `共 ${friendData.length} 人 · 勾选 ${friendData.filter((f) => f.selected).length} 人`;
  const allSel = friendData.length > 0 && friendData.every((f) => f.selected);
  const ab = $("auto-select-btn");
  if (ab) ab.textContent = allSel ? "☑️ 取消全选" : "✨ 一键勾选火花好友";
  const list = friendFilter === "all" ? friendData : friendData.filter((f) => friendCategory(f) === friendFilter);
  const box = $("friends-list");
  if (!list.length) {
    box.innerHTML = `<p class="muted">${friendData.length ? "该分类下没有好友" : "还没有数据，先点「同步联系人」"}</p>`;
    return;
  }
  box.innerHTML = list.map((f) => {
    const hue = Array.from(f.name || "?").reduce((a, c) => a + c.charCodeAt(0), 0) % 360;
    const initial = (f.name || "?")[0];
    return `
    <label class="friend-row">
      <input type="checkbox" data-name="${f.name}" ${f.selected ? "checked" : ""}>
      <span class="avatar" style="background:linear-gradient(135deg,hsl(${hue},72%,56%),hsl(${(hue + 45) % 360},74%,42%))">${initial}</span>
      <span class="fname">${f.name}</span>
      ${sparkBadge(f)}
    </label>`;
  }).join("");
  box.onchange = (e) => {
    const t = e.target;
    if (t && t.matches && t.matches('input[type="checkbox"]')) {
      const f = friendData.find((x) => x.name === t.dataset.name);
      if (f) f.selected = t.checked;
      $("friend-count").textContent = `共 ${friendData.length} 人 · 勾选 ${friendData.filter((x) => x.selected).length} 人`;
    }
  };
}

async function loadFriends() {
  const r = await api("/api/friends");
  friendData = r.friends || [];
  try {
    const c = await api("/api/config");
    const input = $("quick-msg");
    if (input && document.activeElement !== input) input.value = c.quick_message || "";
    const gap = $("quick-gap");
    if (gap && document.activeElement !== gap) gap.value = Number(c.quick_gap_seconds ?? 3).toFixed(2);
  } catch (e) { /* 未授权时忽略 */ }
  renderFriendTabs();
  renderFriends();
}

async function saveQuickMessage(silent) {
  const el = $("quick-msg");
  if (!el) return;
  try {
    await api("/api/config", { method: "PUT", body: JSON.stringify({ quick_message: el.value }) });
    if (!silent) toast("文字已自动保存");
  } catch (e) {
    if (!silent) toast("保存失败", true);
  }
}

function normalizeGap() {
  const el = $("quick-gap");
  if (!el) return 3;
  let v = parseFloat(el.value);
  if (!isFinite(v) || v < 0) v = 0;
  if (v > 60) v = 60;
  v = Math.round(v * 100) / 100;
  el.value = v.toFixed(2);
  return v;
}

async function saveQuickGap(silent) {
  const v = normalizeGap();
  try {
    await api("/api/config", { method: "PUT", body: JSON.stringify({ quick_gap_seconds: v }) });
    if (!silent) toast(`发送间隔已保存：${v.toFixed(2)} 秒`);
  } catch (e) {
    if (!silent) toast("保存失败", true);
  }
}

async function saveSelection() {
  const visible = new Set(Array.from(document.querySelectorAll("#friends-list input")).map((i) => i.dataset.name));
  const checked = new Set(Array.from(document.querySelectorAll("#friends-list input:checked")).map((i) => i.dataset.name));
  friendData.forEach((f) => { if (visible.has(f.name)) f.selected = checked.has(f.name); });
  const on = friendData.filter((f) => f.selected).map((f) => f.name);
  const off = friendData.filter((f) => !f.selected).map((f) => f.name);
  await api("/api/friends/select", { method: "POST", body: JSON.stringify({ names: on, selected: true }) });
  if (off.length) {
    await api("/api/friends/select", { method: "POST", body: JSON.stringify({ names: off, selected: false }) });
  }
  toast("勾选已保存");
  renderFriends();
}

/* ---------- 配置 ---------- */
/* 发送方式=续火花表情时，隐藏「发文字」的输入框和「一键发送」 */
function applySendModeClass(mode) {
  const v = $("view-friends");
  if (!v) return;
  v.classList.toggle("send-emoji", mode === "emoji");
  v.classList.toggle("send-text", mode !== "emoji");
}

async function loadConfig() {
  const c = await api("/api/config");
  $("cfg-time").value = c.schedule_time || "21:00";
  $("cfg-send-mode").value = c.send_mode || "text";
  $("cfg-jitter").value = c.jitter_minutes;
  $("cfg-gap-min").value = c.send_gap_min;
  $("cfg-gap-max").value = c.send_gap_max;
  $("cfg-messages").value = (c.messages || []).join("\n");
  applySendModeClass(c.send_mode || "text");
}

async function saveConfig() {
  const body = {
    schedule_time: $("cfg-time").value,
    send_mode: $("cfg-send-mode").value,
    jitter_minutes: parseInt($("cfg-jitter").value, 10),
    send_gap_min: parseInt($("cfg-gap-min").value, 10),
    send_gap_max: parseInt($("cfg-gap-max").value, 10),
    messages: $("cfg-messages").value.split("\n").map((s) => s.trim()).filter(Boolean),
  };
  await api("/api/config", { method: "PUT", body: JSON.stringify(body) });
  applySendModeClass($("cfg-send-mode").value);
  toast("设置已保存，定时任务已重排");
}

/* ---------- 日志 ---------- */
async function loadLogs() {
  const r = await api("/api/logs?lines=200");
  $("logs-box").textContent = r.lines.join("\n") || "暂无日志";
}

/* ---------- 事件绑定 ---------- */
$("token-btn").onclick = enter;
$("token-input").addEventListener("keydown", (e) => { if (e.key === "Enter") enter(); });
$("account-select").onchange = (e) => {
  currentAccount = e.target.value;
  try { localStorage.setItem("spark_account", currentAccount); } catch (err) { /* ignore */ }
  refreshAll();
};

document.querySelectorAll("#nav .nav-item").forEach((b) => (b.onclick = () => switchView(b.dataset.view)));
document.querySelectorAll("#send-mode-tabs .seg-btn").forEach((b) => (b.onclick = () => applyFriendsMode(b.dataset.mode)));
document.querySelectorAll("[data-run]").forEach((b) => {
  b.onclick = async () => {
    const r = await api("/api/run", { method: "POST", body: JSON.stringify({ mode: b.dataset.run }) });
    if (r.ok) toast(`已启动：${b.dataset.run === "dry" ? "模拟演练" : b.dataset.run === "sync" ? "仅同步好友" : "正式发送"}（查看日志页）`);
    else toast(r.error || "启动失败", true);
  };
});
$("stop-btn").onclick = async () => { await api("/api/stop", { method: "POST", body: "{}" }); toast("已发送停止请求"); };

$("shutdown-btn").onclick = async () => {
  if (!confirm("确定要关闭火花管家服务吗？\n关闭后需要重新双击「一键启动.bat」才能再打开。")) return;
  try {
    await api("/api/shutdown", { method: "POST", body: "{}" });
  } catch (e) {
    toast("关闭失败：" + e.message, true);
    return;
  }
  document.body.innerHTML =
    '<div class="shutdown-screen"><div><h1>⏻</h1><h2>火花管家已关闭</h2><p>后端服务已停止，可以关闭这个页面了。<br>下次使用请双击项目里的「一键启动.bat」。</p></div></div>';
};

$("accounts-table").addEventListener("click", async (e) => {
  const btn = e.target.closest("button");
  if (!btn) return;
  if (btn.dataset.relogin) {
    startQrLogin(btn.dataset.relogin);
  } else if (btn.dataset.del) {
    if (confirm("确认移除这个抖音号？登录态与好友数据会归档保留。")) {
      await api(`/api/accounts/${btn.dataset.del}`, { method: "DELETE" });
      if (currentAccount === btn.dataset.del) currentAccount = "";
      loadAccounts(); loadStatus();
    }
  }
});

$("accounts-table").addEventListener("change", async (e) => {
  const t = e.target;
  if (t.classList && t.classList.contains("acc-pick")) {
    syncAccSelectAll();
    return;
  }
  if (t.matches && t.matches("input[data-toggle]")) {
    try {
      await api(`/api/accounts/${t.dataset.toggle}/toggle`, { method: "POST", body: JSON.stringify({ enabled: t.checked }) });
      toast(t.checked ? "已启用定时发送" : "已停用定时发送");
    } catch (err) {
      toast("操作失败：" + err.message, true);
    }
    loadAccounts(); loadStatus();
  }
});

function accPickedIds() {
  return Array.from(document.querySelectorAll("#accounts-table .acc-pick:checked")).map((c) => c.dataset.id);
}
function syncAccSelectAll() {
  const boxes = Array.from(document.querySelectorAll("#accounts-table .acc-pick"));
  const all = $("acc-select-all");
  if (all) all.checked = boxes.length > 0 && boxes.every((b) => b.checked);
}
$("acc-select-all").addEventListener("change", (e) => {
  document.querySelectorAll("#accounts-table .acc-pick").forEach((c) => { c.checked = e.target.checked; });
});
async function batchToggle(enabled) {
  const ids = accPickedIds();
  if (!ids.length) { toast("先勾选账号", true); return; }
  if (ids.length > 1 && !confirm(`${enabled ? "启用" : "停用"} ${ids.length} 个账号的定时发送？`)) return;
  for (const id of ids) {
    try { await api(`/api/accounts/${id}/toggle`, { method: "POST", body: JSON.stringify({ enabled }) }); } catch (e) { /* ignore */ }
  }
  toast(`已${enabled ? "启用" : "停用"} ${ids.length} 个账号的定时发送`);
  loadAccounts(); loadStatus();
}
$("acc-enable-sel").onclick = () => batchToggle(true);
$("acc-disable-sel").onclick = () => batchToggle(false);

$("topbar-login-btn").onclick = () => startQrLogin(null);
$("overview-goto-accounts").onclick = () => switchView("accounts");
$("acc-empty-btn").onclick = () => startQrLogin(null);
$("qr-cancel-btn").onclick = async () => {
  if (qrPollTimer) { clearInterval(qrPollTimer); qrPollTimer = null; }
  $("qr-side").classList.add("hidden");
  document.querySelectorAll("#topbar-login-btn,#acc-empty-btn").forEach((b) => { b.disabled = false; });
  try { await api("/api/login/cancel", { method: "POST", body: "{}", headers: loginHeaders() }); } catch (e) { /* ignore */ }
};
$("qr-close-btn").onclick = () => $("qr-cancel-btn").click();

async function submitLoginCode() {
  const code = ($("qr-code-input").value || "").trim();
  if (!code) return;
  try {
    const r = await api("/api/login/code", { method: "POST", body: JSON.stringify({ code }), headers: loginHeaders() });
    $("qr-status").textContent = r.ok ? "正在校验验证码…" : "❌ " + (r.message || "提交失败");
    if (r.ok) $("qr-code-input").value = "";
  } catch (e) {
    $("qr-status").textContent = "❌ " + e.message;
  }
}
$("qr-code-btn").onclick = submitLoginCode;
$("qr-code-input").addEventListener("keydown", (e) => { if (e.key === "Enter") submitLoginCode(); });

$("sync-btn").onclick = async () => {
  const r = await api("/api/friends/sync", { method: "POST", body: "{}" });
  if (r.ok) { toast("同步已开始，10~30 秒后点「刷新」查看"); setTimeout(loadFriends, 8000); }
  else toast(r.error || "启动失败", true);
};
$("auto-select-btn").onclick = async () => {
  if (!friendData.length) { await loadFriends(); }
  if (!friendData.length) { toast("还没有好友数据，先同步联系人", true); return; }
  const allSel = friendData.every((f) => f.selected);
  const names = friendData.map((f) => f.name);
  await api("/api/friends/select", { method: "POST", body: JSON.stringify({ names, selected: !allSel }) });
  toast(allSel ? "已取消全选" : `已全选 ${names.length} 人`);
  await loadFriends();
};
$("save-select-btn").onclick = saveSelection;

let quickSaveTimer = null;
$("quick-msg").addEventListener("input", () => {
  clearTimeout(quickSaveTimer);
  quickSaveTimer = setTimeout(() => saveQuickMessage(true), 700);
});
$("quick-msg").addEventListener("blur", () => saveQuickMessage(false));
$("quick-gap").addEventListener("change", () => saveQuickGap(false));
$("quick-gap").addEventListener("blur", () => normalizeGap());
$("quick-send-btn").onclick = async () => {
  const text = ($("quick-msg").value || "").trim();
  if (!text) { toast("先输入要发送的文字", true); return; }
  const names = friendData.filter((f) => f.selected).map((f) => f.name);
  if (!names.length) { toast("还没有勾选好友", true); return; }
  if (names.length > 3 && !confirm(`确认把这条消息发给这 ${names.length} 人？\n\n${names.join("、")}`)) return;
  await saveQuickMessage(true);
  const r = await api("/api/quick-send", { method: "POST", body: JSON.stringify({ text, names }) });
  if (r.ok) toast(`已开始发送给 ${names.length} 人（看日志页）`);
  else toast(r.error || "发送失败", true);
};
$("quick-emoji-btn").onclick = async () => {
  const names = friendData.filter((f) => f.selected).map((f) => f.name);
  if (!names.length) { toast("还没有勾选好友", true); return; }
  if (names.length > 3 && !confirm(`确认给这 ${names.length} 人各发一个「续火花」表情？\n\n${names.join("、")}`)) return;
  const r = await api("/api/quick-send", { method: "POST", body: JSON.stringify({ text: "", names, mode: "emoji" }) });
  if (r.ok) toast(`已开始发送续火花表情给 ${names.length} 人（看日志页）`);
  else toast(r.error || "发送失败", true);
};

$("cfg-save-btn").onclick = saveConfig;
$("cfg-send-mode").addEventListener("change", () => applySendModeClass($("cfg-send-mode").value));
$("logs-refresh-btn").onclick = loadLogs;
$("logs-auto").onchange = (e) => {
  if (e.target.checked) window.__logTimer = setInterval(() => { if (!$("view-logs").classList.contains("hidden")) loadLogs(); }, 4000);
  else clearInterval(window.__logTimer);
};

/* ---------- 刷新调度 ---------- */
function restoreView() {
  const valid = ["overview", "accounts", "friends", "logs"];
  let saved = "overview";
  try { saved = localStorage.getItem(VIEW_KEY) || location.hash.replace("#", "") || "overview"; } catch (e) { /* ignore */ }
  if (!valid.includes(saved)) saved = "overview";
  switchView(saved);
}

async function refreshAll() {
  try { await loadStatus(); } catch (e) { /* 未授权时忽略 */ }
}
setInterval(() => {
  if ($("app") && !$("app").classList.contains("hidden")) {
    if (!$("view-overview").classList.contains("hidden")) loadStatus().catch(() => {});
    if (!$("view-logs").classList.contains("hidden") && $("logs-auto").checked) loadLogs().catch(() => {});
  }
}, 5000);

/* ---------- 顶栏：滚动后出现阴影（毛玻璃吸顶） ---------- */
const topbarEl = document.querySelector(".topbar");
function syncTopbarShadow() {
  if (topbarEl) topbarEl.classList.toggle("scrolled", window.scrollY > 6);
}
window.addEventListener("scroll", syncTopbarShadow, { passive: true });
syncTopbarShadow();

/* ---------- 启动 ---------- */
(async function init() {
  if (token) {
    if (await tryToken()) {
      $("token-modal").classList.add("hidden");
      $("app").classList.remove("hidden");
      restoreView();
      loadStatus().catch(() => {});
      return;
    }
  }
  $("token-modal").classList.remove("hidden");
})();
