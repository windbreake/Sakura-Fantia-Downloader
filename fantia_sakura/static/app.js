"use strict";

const $ = (id) => document.getElementById(id);
const PAGE_SIZE = 24;

const state = {
  auth: null,
  artists: [],
  meta: null,
  resources: [],
  total: 0,
  totalPages: 1,
  page: 1,
  pageSize: PAGE_SIZE,
  filters: { artist: "", plan: "", kind: "", month: "", tag: "", q: "" },
  selected: new Set(),
  filteredIds: null,
  filteredKey: "",
  mode: "zip",
  selects: {},
  syncPollTimer: null,
  jobPollTimer: null,
  watchedJobs: new Set(),
  activeJobIds: new Set(),
  activeJobCount: 0,
  jobHideTimer: null,
  defaultDestination: "",
  manager: {
    open: false,
    jobs: [],
    filter: "all",
    timer: null,
    polling: false,
    sig: "",
    details: new Set(),
    folderPath: "",
    folderParent: null,
  },
  requestSeq: 0,
  loadingResources: false,
  logs: {
    items: [],
    lastId: 0,
    source: "",
    open: false,
    unread: 0,
    polling: false,
    timer: null,
  },
};

const ESC_MAP = { "&": "&amp;", "<": "&lt;", ">": "&gt;", '"': "&quot;", "'": "&#39;" };
function esc(v) {
  return String(v ?? "").replace(/[&<>"']/g, (m) => ESC_MAP[m]);
}

async function api(path, options = {}) {
  const opts = { ...options, headers: { ...(options.headers || {}) } };
  if (opts.body && typeof opts.body !== "string") {
    opts.headers["Content-Type"] = "application/json";
    opts.body = JSON.stringify(opts.body);
  }
  const res = await fetch(path, opts);
  let data = null;
  try { data = await res.json(); } catch (_) { /* ignore */ }
  if (!res.ok || (data && data.ok === false)) {
    throw new Error((data && (data.error || data.message)) || `请求失败 (${res.status})`);
  }
  return data;
}

function toast(message, type = "") {
  const el = document.createElement("div");
  el.className = `toast ${type}`.trim();
  el.textContent = message;
  $("toastStack").appendChild(el);
  setTimeout(() => el.remove(), 4500);
}

function formatSize(bytes) {
  const n = Number(bytes || 0);
  if (!n) return "";
  const units = ["B", "KB", "MB", "GB", "TB"];
  let i = 0, v = n;
  while (v >= 1024 && i < units.length - 1) { v /= 1024; i++; }
  return `${v >= 10 || i === 0 ? Math.round(v) : v.toFixed(1)} ${units[i]}`;
}

function formatMonth(m) {
  if (!m || m.length !== 6) return m || "";
  return `${m.slice(0, 4)}年${Number(m.slice(4))}月`;
}

function formatClock(iso) {
  if (!iso) return "";
  const d = new Date(iso);
  if (Number.isNaN(d.getTime())) return "";
  return d.toLocaleTimeString("zh-CN", { hour: "2-digit", minute: "2-digit", hour12: false });
}

function formatDateTime(iso) {
  if (!iso) return "";
  const d = new Date(iso);
  if (Number.isNaN(d.getTime())) return "";
  return d.toLocaleString("zh-CN", {
    month: "2-digit", day: "2-digit", hour: "2-digit", minute: "2-digit", hour12: false,
  });
}

const DEST_STORAGE_KEY = "sakura.fantia.destination";

function savedDestination() {
  try { return localStorage.getItem(DEST_STORAGE_KEY) || ""; } catch (_) { return ""; }
}

function setDestination(path, announce = false) {
  const value = String(path || "").trim();
  $("destInput").value = value;
  try {
    if (value) localStorage.setItem(DEST_STORAGE_KEY, value);
    else localStorage.removeItem(DEST_STORAGE_KEY);
  } catch (_) { /* storage unavailable */ }
  if (announce && value) toast(`保存位置已设置为：${value}`, "success");
}

function filterKey() {
  return JSON.stringify(state.filters);
}

function filterParams() {
  const params = new URLSearchParams();
  Object.entries(state.filters).forEach(([k, v]) => { if (v) params.set(k, v); });
  return params;
}

function closeAllSelects(except = null) {
  document.querySelectorAll(".custom-select.open").forEach((el) => {
    if (el !== except) {
      el.classList.remove("open");
      const menu = el.querySelector(".select-menu");
      if (menu) { menu.style.left = ""; menu.style.right = ""; }
    }
  });
}

function makeSelect(containerId, onChange, caption = "") {
  const root = $(containerId);
  root.innerHTML = "";
  const trigger = document.createElement("button");
  trigger.type = "button";
  trigger.className = "select-trigger";
  trigger.setAttribute("aria-haspopup", "listbox");
  const copy = document.createElement("span");
  copy.className = "select-copy";
  const captionEl = document.createElement("span");
  captionEl.className = "select-caption";
  captionEl.textContent = caption;
  const text = document.createElement("span");
  text.className = "select-text";
  copy.append(captionEl, text);
  const chevron = document.createElementNS("http://www.w3.org/2000/svg", "svg");
  chevron.setAttribute("class", "icon icon-sm");
  chevron.innerHTML = '<use href="#i-chevron"></use>';
  trigger.append(copy, chevron);
  const menu = document.createElement("div");
  menu.className = "select-menu";
  menu.setAttribute("role", "listbox");
  root.append(trigger, menu);

  let value = "";
  let options = [];
  let placeholder = "全部";

  function updateLabel() {
    const hit = options.find((o) => String(o.value) === String(value));
    text.textContent = hit ? hit.label : placeholder;
    const active = String(value) !== "" && !!hit;
    root.classList.toggle("has-value", active);
    trigger.classList.toggle("is-placeholder", !active);
    const full = `${caption ? caption + "：" : ""}${text.textContent}`;
    trigger.title = full;
    trigger.setAttribute("aria-label", full);
  }
  function renderMenu() {
    menu.innerHTML = "";
    const all = [{ value: "", label: placeholder }, ...options];
    for (const opt of all) {
      const btn = document.createElement("button");
      btn.type = "button";
      btn.className = "select-option" + (String(opt.value) === String(value) ? " selected" : "");
      btn.setAttribute("role", "option");
      btn.title = opt.label;
      const label = document.createElement("span");
      label.className = "opt-label";
      label.textContent = opt.label;
      btn.appendChild(label);
      if (opt.count !== undefined && opt.count !== null) {
        const cnt = document.createElement("span");
        cnt.className = "opt-count";
        cnt.textContent = String(opt.count);
        btn.appendChild(cnt);
      }
      btn.addEventListener("click", (e) => {
        e.stopPropagation();
        root.classList.remove("open");
        menu.style.left = "";
        menu.style.right = "";
        value = String(opt.value);
        updateLabel();
        renderMenu();
        onChange(value);
      });
      menu.appendChild(btn);
    }
  }
  function positionMenu() {
    menu.style.left = "";
    menu.style.right = "";
    menu.style.maxHeight = "";
    const rect = menu.getBoundingClientRect();
    if (!rect.width) return;
    if (rect.right > window.innerWidth - 12) {
      menu.style.left = "auto";
      menu.style.right = "0";
    }
    if (rect.bottom > window.innerHeight - 12) {
      menu.style.maxHeight = `${Math.max(160, rect.top - 20)}px`;
    }
  }
  trigger.addEventListener("click", (e) => {
    e.stopPropagation();
    const willOpen = !root.classList.contains("open");
    closeAllSelects(root);
    root.classList.toggle("open", willOpen);
    if (willOpen) {
      positionMenu();
      const first = menu.querySelector(".select-option.selected") || menu.querySelector(".select-option");
      if (first) first.scrollIntoView({ block: "nearest" });
    }
  });
  root.addEventListener("click", (e) => e.stopPropagation());
  return {
    setOptions(opts, newPlaceholder) {
      options = opts || [];
      placeholder = newPlaceholder || placeholder;
      if (!options.some((o) => String(o.value) === String(value))) value = "";
      updateLabel();
      renderMenu();
      return value;
    },
    setValue(v) { value = String(v ?? ""); updateLabel(); renderMenu(); },
    getValue() { return value; },
    setDisabled(disabled) { trigger.disabled = !!disabled; },
  };
}

/* ---------------- auth ---------------- */
function userName(auth) {
  const u = (auth && auth.user) || {};
  return u.name || u.nickname || (u.id ? `用户 ${u.id}` : "");
}

function updateAccountButton() {
  const auth = state.auth || {};
  const label = $("accountLabel");
  const avatar = $("accountAvatar");
  if (auth.logged_in) {
    const name = userName(auth);
    label.textContent = name || "已绑定 Fantia 账户";
    avatar.textContent = (name || "F").trim().slice(0, 1).toUpperCase();
  } else {
    label.textContent = "绑定 Fantia 账户";
    avatar.innerHTML = '<svg class="icon"><use href="#i-user"></use></svg>';
  }
}

function renderAuthModal(auth) {
  const dot = $("authDot");
  const title = $("authStatusTitle");
  const desc = $("authStatusDesc");
  dot.classList.toggle("online", !!auth.logged_in);
  if (auth.logged_in) {
    const name = userName(auth);
    title.textContent = `已绑定${name ? " · " + name : " Fantia 账户"}`;
    const extra = auth.followed_fanclub_ids ? `已关注 ${auth.followed_fanclub_ids.length} 个订阅。` : "";
    desc.textContent = `会话有效。${extra}可以重新读取浏览器会话，或粘贴 Cookie 绑定其他账户。`;
  } else {
    title.textContent = "尚未绑定 Fantia 账户";
    desc.textContent = auth.error
      ? `当前会话不可用：${auth.error}`
      : "先点击“打开 Fantia 登录页”，在浏览器完成登录后点击“读取浏览器并绑定”。";
  }
}

function showAuthMessage(message, type = "") {
  const el = $("authMessage");
  el.textContent = message;
  el.className = `auth-message ${type}`.trim();
  el.classList.remove("hidden");
}

async function openLoginDialog() {
  $("authMessage").classList.add("hidden");
  try {
    const auth = await api("/api/auth/status");
    state.auth = auth;
    updateAccountButton();
    renderAuthModal(auth);
  } catch (e) {
    renderAuthModal({ logged_in: false });
  }
  $("loginDialog").showModal();
}

async function handleAuthSuccess(result) {
  showAuthMessage(`绑定成功，已绑定 ${userName(result) || "Fantia 账户"}。正在增量检查订阅更新…`, "success");
  state.auth = await api("/api/auth/status");
  updateAccountButton();
  renderAuthModal(state.auth);
  await loadSyncStatus();
  if (result.sync && result.sync.status) renderSync(result.sync);
  pollSync();
  setTimeout(() => {
    if ($("loginDialog").open) $("loginDialog").close();
  }, 900);
}

/* ---------------- artists ---------------- */
function renderArtists() {
  const nav = $("artistNav");
  nav.innerHTML = "";
  const allCount = state.artists.reduce((s, a) => s + Number(a.resource_count || 0), 0);
  $("allCount").textContent = String(allCount);
  $("allArtistsBtn").classList.toggle("active", !state.filters.artist);
  for (const a of state.artists) {
    const btn = document.createElement("button");
    btn.type = "button";
    btn.className = "nav-item artist-item" + (String(state.filters.artist) === String(a.fanclub_id) ? " active" : "");
    btn.dataset.artist = String(a.fanclub_id);
    const name = a.creator_name || a.name || `订阅 ${a.fanclub_id}`;
    btn.innerHTML = `
      <span class="artist-avatar">${esc(name.trim().slice(0, 1) || "F")}</span>
      <span class="artist-info">
        <span class="nav-label artist-name">${esc(name)}</span>
        <span class="artist-meta">${esc(a.fanclub_name || a.name || "")}</span>
      </span>
      <span class="nav-count">${Number(a.resource_count || 0)}</span>`;
    btn.addEventListener("click", () => chooseArtist(String(a.fanclub_id)));
    nav.appendChild(btn);
  }
  if (!state.artists.length) {
    const empty = document.createElement("div");
    empty.className = "side-empty";
    empty.textContent = state.auth && state.auth.logged_in ? "尚未同步订阅" : "绑定 Fantia 账户后同步订阅";
    nav.appendChild(empty);
  }
}

function updateHeading() {
  const active = state.artists.find((a) => String(a.fanclub_id) === String(state.filters.artist));
  if (active) {
    const name = active.creator_name || active.name || "创作者";
    $("breadcrumb").textContent = `全部订阅 / ${name}`;
    $("pageTitle").textContent = name;
    $("pageSub").textContent = `${active.fanclub_name || active.name || ""} · ${active.resource_count || 0} 条资源 · ${(active.plans || []).length} 个会员档次`;
  } else {
    $("breadcrumb").textContent = "工作台 / 全部订阅";
    $("pageTitle").textContent = "全部订阅";
    const total = state.artists.reduce((s, a) => s + Number(a.resource_count || 0), 0);
    $("pageSub").textContent = state.artists.length
      ? `共 ${state.artists.length} 位创作者 · ${total} 条资源。点击左侧创作者分类继续筛选和下载。`
      : "绑定 Fantia 账户并扫描账号关注的全部订阅。";
  }
}

async function loadArtists() {
  const data = await api("/api/artists");
  state.artists = data.artists || [];
  if (state.filters.artist && !state.artists.some((a) => String(a.fanclub_id) === state.filters.artist)) {
    state.filters.artist = "";
  }
  renderArtists();
  updateHeading();
}

function resetFilters(keepArtist = true) {
  state.filters = {
    artist: keepArtist ? state.filters.artist : "",
    plan: "", kind: "", month: "", tag: "", q: "",
  };
  $("searchInput").value = "";
  Object.values(state.selects).forEach((s) => s.setValue(""));
  state.page = 1;
  state.filteredIds = null;
  state.filteredKey = "";
}

async function chooseArtist(id) {
  state.filters.artist = String(id || "");
  resetFilters(true);
  renderArtists();
  updateHeading();
  await refreshMeta();
  await loadResources();
}

function onFilterChange() {
  state.page = 1;
  state.filteredIds = null;
  state.filteredKey = "";
  loadResources();
}

/* ---------------- meta/selects ---------------- */
async function refreshMeta() {
  const data = await api(`/api/meta?artist=${encodeURIComponent(state.filters.artist)}`);
  state.meta = data;
  if (!state.filters.artist && data.default_destination && !state.defaultDestination) {
    state.defaultDestination = data.default_destination;
  }
  if (!$("destInput").value) {
    $("destInput").value = savedDestination() || state.defaultDestination || data.default_destination || "";
  }
  const planOpts = (data.plans || []).map((p) => ({
    value: String(p.plan_id),
    label: `${p.name || "未命名档次"}（¥${p.price}） · ${p.is_joined === true ? "直接订阅" : p.is_joined === false ? "未直接订阅" : "订阅状态未知"}${p.count ? " · 已收录可访问资源" : " · 暂未收录资源（不代表无权限）"}`,
    count: p.count,
  }));
  const kindOpts = (data.kinds || []).map((k) => ({ value: k.value, label: k.label, count: k.count }));
  const monthOpts = (data.months || []).map((m) => ({ value: m.value, label: formatMonth(m.value), count: m.count }));
  const tagOpts = (data.tags || []).slice(0, 80).map((t) => ({ value: t.value, label: t.value, count: t.count }));
  state.selects.plan.setOptions(planOpts, "全部会员档次");
  state.selects.kind.setOptions(kindOpts, "全部资源类型");
  state.selects.month.setOptions(monthOpts, "全部月份");
  state.selects.tag.setOptions(tagOpts, "全部标签");
  // setOptions may reset a now-invalid value; sync state.filters accordingly.
  state.filters.plan = state.selects.plan.getValue();
  state.filters.kind = state.selects.kind.getValue();
  state.filters.month = state.selects.month.getValue();
  state.filters.tag = state.selects.tag.getValue();
}

/* ---------------- resources / pagination ---------------- */
async function loadResources() {
  const seq = ++state.requestSeq;
  state.loadingResources = true;
  const list = $("resourceList");
  list.classList.add("is-loading");
  try {
    const params = filterParams();
    params.set("limit", String(state.pageSize));
    params.set("page", String(state.page));
    const data = await api(`/api/resources?${params.toString()}`);
    if (seq !== state.requestSeq) return;
    const totalPages = Math.max(1, Number(data.total_pages || 1));
    if (state.page > totalPages) {
      state.page = totalPages;
      state.loadingResources = false;
      await loadResources();
      return;
    }
    state.resources = data.items || [];
    state.total = Number(data.total || 0);
    state.totalPages = totalPages;
    state.page = Number(data.page || state.page) || 1;
    renderResources();
    renderPagination();
    updateSelectionUI();
    const key = filterKey();
    if (state.filteredKey !== key) {
      state.filteredIds = null;
      state.filteredKey = key;
    }
    ensureFilteredIds();
  } catch (e) {
    if (seq === state.requestSeq) toast(`加载资源失败：${e.message}`, "error");
  } finally {
    if (seq === state.requestSeq) {
      state.loadingResources = false;
      list.classList.remove("is-loading");
    }
  }
}

async function ensureFilteredIds() {
  const key = filterKey();
  if (state.filteredIds && state.filteredKey === key) return state.filteredIds;
  try {
    const qs = filterParams().toString();
    const data = await api(`/api/resource-ids${qs ? "?" + qs : ""}`);
    if (state.filteredKey === key) {
      state.filteredIds = (data.ids || []).map(String);
      updateSelectAll();
    }
    return data.ids || [];
  } catch (_) {
    return null;
  }
}

function skeletonRows() {
  return Array.from({ length: 6 }).map(() => `
    <div class="resource-row skeleton-row">
      <span></span>
      <div class="skeleton sk-thumb"></div>
      <div>
        <div class="skeleton sk-line" style="width: 64%"></div>
        <div class="skeleton sk-line short"></div>
        <div class="skeleton sk-line" style="width: 46%"></div>
      </div>
    </div>`).join("");
}

function makeRowDownloadButton(r) {
  const dl = document.createElement("button");
  dl.type = "button";
  dl.className = "row-download";
  const modeLabel = state.mode === "zip" ? "ZIP 打包" : "原文件";
  dl.title = `按当前设置下载此资源（${modeLabel}）`;
  dl.innerHTML = '<svg class="icon"><use href="#i-download"></use></svg><span>下载</span>';
  const id = String(r.content_id);
  if (state.activeJobIds.has(id)) {
    dl.disabled = true;
    dl.classList.add("busy");
  }
  dl.addEventListener("click", (e) => {
    e.stopPropagation();
    startRowDownload(r, dl);
  });
  return dl;
}

function syncRowDownloadButtons() {
  document.querySelectorAll(".resource-row[data-id]").forEach((row) => {
    const btn = row.querySelector(".row-download");
    if (!btn) return;
    const busy = state.activeJobIds.has(row.dataset.id);
    btn.disabled = busy;
    btn.classList.toggle("busy", busy);
  });
}

function renderResources() {
  const list = $("resourceList");
  list.innerHTML = "";
  if (!state.resources.length) {
    const hasAuth = state.auth && state.auth.logged_in;
    const hasArtists = state.artists.length > 0;
    const filtered = Object.entries(state.filters).some(([k, v]) => k !== "artist" && v);
    const box = document.createElement("div");
    box.className = "empty-state";
    if (!hasAuth) {
      box.innerHTML = `<div class="empty-art">✿</div><h2>绑定 Fantia 账户，开始构建资源库</h2>
        <p>绑定 Fantia 会话后会自动扫描账号关注的所有创作者、会员档次、作品和可下载资源。</p>`;
      const btn = document.createElement("button");
      btn.className = "primary-button";
      btn.textContent = "绑定 Fantia 账户";
      btn.addEventListener("click", openLoginDialog);
      box.appendChild(btn);
    } else if (!hasArtists) {
      box.innerHTML = `<div class="empty-art">✿</div><h2>还没有订阅数据</h2>
        <p>点击“同步全部订阅”，检查账号关注的创作者、会员档次和资源缩略图信息。</p>`;
      const btn = document.createElement("button");
      btn.className = "primary-button";
      btn.textContent = "立即同步全部订阅";
      btn.addEventListener("click", () => startSync(false));
      box.appendChild(btn);
    } else {
      box.innerHTML = `<div class="empty-art">✿</div><h2>${filtered ? "没有符合筛选条件的资源" : "该分类暂时没有资源"}</h2>
        <p>${filtered ? "尝试清除部分筛选条件，或切换到其他会员档次和资源类型。" : "可以点击“同步全部订阅”更新最新内容。"}</p>`;
      if (filtered) {
        const btn = document.createElement("button");
        btn.className = "secondary-button";
        btn.textContent = "重置筛选";
        btn.addEventListener("click", () => handleReset());
        box.appendChild(btn);
      }
    }
    list.appendChild(box);
    $("resultCount").textContent = "0 条资源";
    updateSelectionUI();
    return;
  }

  const frag = document.createDocumentFragment();
  for (const r of state.resources) {
    const row = document.createElement("article");
    const id = String(r.content_id);
    row.className = "resource-row" + (state.selected.has(id) ? " selected" : "");
    row.dataset.id = id;

    const cb = document.createElement("input");
    cb.type = "checkbox";
    cb.dataset.id = id;
    cb.checked = state.selected.has(id);
    cb.setAttribute("aria-label", `选择 ${r.title || r.content_id}`);
    cb.addEventListener("change", () => {
      if (cb.checked) state.selected.add(id);
      else state.selected.delete(id);
      row.classList.toggle("selected", cb.checked);
      updateSelectionUI();
    });

    const thumb = document.createElement("div");
    thumb.className = "thumb placeholder";
    thumb.innerHTML = `<span class="thumb-fallback">✿</span>`;
    if (r.has_thumbnail) {
      const img = document.createElement("img");
      img.decoding = "async";
      img.alt = "";
      img.src = `/api/thumbnail/${encodeURIComponent(r.content_id)}`;
      img.addEventListener("load", () => thumb.classList.remove("placeholder"));
      img.addEventListener("error", () => thumb.classList.add("placeholder"));
      thumb.appendChild(img);
    }

    const main = document.createElement("div");
    main.className = "resource-main";
    const title = document.createElement("div");
    title.className = "resource-title";
    title.textContent = r.title || r.post_title || `资源 ${r.content_id}`;
    title.title = title.textContent;
    const post = document.createElement("div");
    post.className = "resource-post";
    const postText = r.post_title && r.post_title !== r.title ? r.post_title : "";
    post.textContent = postText || (r.filename || "");
    post.title = post.textContent;
    post.classList.toggle("hidden", !post.textContent);

    const meta = document.createElement("div");
    meta.className = "resource-meta";
    const chips = [];
    if (!state.filters.artist && r.artist_creator) chips.push({ text: r.artist_creator, cls: "" });
    if (r.plan_name) chips.push({ text: `${r.plan_name} · ¥${r.plan_price ?? 0}`, cls: "plan" });
    chips.push({ text: r.kind_label || r.kind || "其他", cls: "kind" });
    if (r.month) chips.push({ text: formatMonth(r.month), cls: "" });
    if (r.micro_count) chips.push({ text: `${r.micro_count} 个素材`, cls: "" });
    for (const c of chips) {
      const span = document.createElement("span");
      span.className = `meta-chip ${c.cls}`.trim();
      span.textContent = c.text;
      meta.appendChild(span);
    }
    main.append(title, post, meta);

    const side = document.createElement("div");
    side.className = "resource-side";
    const size = formatSize(r.file_size);
    if (size) {
      const s = document.createElement("span");
      s.className = "resource-size";
      s.textContent = size;
      side.appendChild(s);
    } else if (r.micro_count) {
      const s = document.createElement("span");
      s.className = "resource-size";
      s.textContent = `${r.micro_count} 张`;
      side.appendChild(s);
    }
    const actions = document.createElement("div");
    actions.className = "resource-actions";
    const link = document.createElement("a");
    link.className = "external-link";
    link.href = r.post_url || `https://fantia.jp/posts/${r.post_id}`;
    link.target = "_blank";
    link.rel = "noopener noreferrer";
    link.innerHTML = `查看帖子 <svg class="icon"><use href="#i-external"></use></svg>`;
    actions.append(link, makeRowDownloadButton(r));
    side.appendChild(actions);

    row.append(cb, thumb, main, side);
    row.addEventListener("click", (e) => {
      if (e.target.closest("a, input, button, label")) return;
      cb.checked = !cb.checked;
      cb.dispatchEvent(new Event("change"));
    });
    frag.appendChild(row);
  }
  list.appendChild(frag);

  $("resultCount").textContent = `共 ${state.total} 条资源 · 第 ${state.page}/${state.totalPages} 页`;
  syncRowDownloadButtons();
}

function pageNumbers(current, total) {
  if (total <= 7) return Array.from({ length: total }, (_, i) => i + 1);
  const nums = new Set([1, total, current, current - 1, current + 1]);
  if (current <= 3) [2, 3, 4].forEach((n) => nums.add(n));
  if (current >= total - 2) [total - 1, total - 2, total - 3].forEach((n) => nums.add(n));
  const sorted = [...nums].filter((n) => n >= 1 && n <= total).sort((a, b) => a - b);
  const out = [];
  let prev = 0;
  for (const n of sorted) {
    if (prev && n - prev > 1) out.push("…");
    out.push(n);
    prev = n;
  }
  return out;
}

function goToPage(n) {
  const target = Math.min(state.totalPages, Math.max(1, Number(n) || 1));
  if (target === state.page) return;
  state.page = target;
  loadResources();
  window.scrollTo({ top: 0, behavior: "smooth" });
}

function renderPagination() {
  const root = $("pagination");
  root.innerHTML = "";
  if (!state.total || state.totalPages <= 1) {
    root.classList.add("hidden");
    return;
  }
  root.classList.remove("hidden");

  const prev = document.createElement("button");
  prev.type = "button";
  prev.className = "page-arrow";
  prev.disabled = state.page <= 1;
  prev.setAttribute("aria-label", "上一页");
  prev.innerHTML = '<svg class="icon"><use href="#i-chevron-left"></use></svg>';
  prev.addEventListener("click", () => goToPage(state.page - 1));
  root.appendChild(prev);

  for (const p of pageNumbers(state.page, state.totalPages)) {
    if (p === "…") {
      const gap = document.createElement("span");
      gap.className = "page-gap";
      gap.textContent = "…";
      root.appendChild(gap);
      continue;
    }
    const btn = document.createElement("button");
    btn.type = "button";
    btn.className = "page-num" + (p === state.page ? " active" : "");
    btn.textContent = String(p);
    btn.setAttribute("aria-label", `第 ${p} 页`);
    if (p === state.page) btn.setAttribute("aria-current", "page");
    btn.addEventListener("click", () => goToPage(p));
    root.appendChild(btn);
  }

  const next = document.createElement("button");
  next.type = "button";
  next.className = "page-arrow";
  next.disabled = state.page >= state.totalPages;
  next.setAttribute("aria-label", "下一页");
  next.innerHTML = '<svg class="icon"><use href="#i-chevron-right"></use></svg>';
  next.addEventListener("click", () => goToPage(state.page + 1));
  root.appendChild(next);

  const info = document.createElement("span");
  info.className = "page-info";
  info.textContent = `第 ${state.page} / ${state.totalPages} 页 · 每页 ${state.pageSize} 条`;
  root.appendChild(info);
}

function updateSelectAll() {
  const all = $("selectAll");
  if (!state.resources.length) {
    all.checked = false;
    all.indeterminate = false;
    all.disabled = true;
    return;
  }
  all.disabled = false;
  const ids = state.filteredIds && state.filteredKey === filterKey()
    ? state.filteredIds
    : state.resources.map((r) => String(r.content_id));
  let selectedCount = 0;
  for (const id of ids) {
    if (state.selected.has(String(id))) selectedCount++;
  }
  all.checked = ids.length > 0 && selectedCount === ids.length;
  all.indeterminate = selectedCount > 0 && selectedCount < ids.length;
}

function updateSelectionUI() {
  $("selectedCount").textContent = `已选 ${state.selected.size} 项`;
  const sub = $("dockSub");
  if (state.selected.size) {
    sub.textContent = state.mode === "zip"
      ? "按帖子打包为 ZIP，保存到目标路径"
      : "按创作者 / 帖子目录保存原文件";
  } else {
    sub.textContent = "勾选资源后可选择打包或下载原文件，也可点击每行右侧的下载按钮";
  }
  document.querySelectorAll(".resource-row[data-id]").forEach((row) => {
    const id = row.dataset.id;
    const cb = row.querySelector('input[type="checkbox"]');
    if (cb) cb.checked = state.selected.has(id);
    row.classList.toggle("selected", state.selected.has(id));
  });
  updateSelectAll();
}

async function handleReset() {
  resetFilters(true);
  renderArtists();
  await refreshMeta();
  await loadResources();
}

/* ---------------- live logs ---------------- */
const LOG_SOURCE_LABELS = { sync: "同步", download: "下载", auth: "账户", system: "系统" };

function logEntryNode(entry) {
  const item = document.createElement("div");
  item.className = `log-item log-${entry.level || "info"}`;
  const head = document.createElement("div");
  head.className = "log-item-head";
  const time = document.createElement("span");
  time.className = "log-time";
  time.textContent = entry.time || String(entry.ts || "").slice(11, 19);
  const source = document.createElement("span");
  source.className = `log-source src-${entry.source || "system"}`;
  source.textContent = LOG_SOURCE_LABELS[entry.source] || entry.source || "系统";
  const id = document.createElement("span");
  id.className = "log-id";
  id.textContent = `#${entry.id}`;
  head.append(time, source, id);
  const msg = document.createElement("div");
  msg.className = "log-message";
  msg.textContent = entry.message || "";
  item.append(head, msg);
  return item;
}

function logListNearBottom() {
  const list = $("logList");
  return list.scrollHeight - list.scrollTop - list.clientHeight < 90;
}

function scrollLogsToBottom() {
  const list = $("logList");
  list.scrollTop = list.scrollHeight;
}

function renderLogItems() {
  const list = $("logList");
  list.innerHTML = "";
  if (!state.logs.items.length) {
    const empty = document.createElement("div");
    empty.className = "log-empty";
    empty.textContent = state.logs.source ? "该来源暂时没有日志" : "暂无日志";
    list.appendChild(empty);
    return;
  }
  const frag = document.createDocumentFragment();
  for (const entry of state.logs.items) frag.appendChild(logEntryNode(entry));
  list.appendChild(frag);
  scrollLogsToBottom();
}

function appendLogEntries(entries) {
  const list = $("logList");
  if (!list.querySelector(".log-item")) list.innerHTML = "";
  const wasNearBottom = logListNearBottom();
  const frag = document.createDocumentFragment();
  for (const entry of entries) frag.appendChild(logEntryNode(entry));
  list.appendChild(frag);
  if ($("logAutoScroll").checked && (wasNearBottom || state.logs.open)) {
    const shouldStick = wasNearBottom || state.logs.items.length <= entries.length;
    if (shouldStick || !state.logs.open) scrollLogsToBottom();
  }
}

function updateLogBadge() {
  const badge = $("logUnread");
  const n = state.logs.unread;
  badge.textContent = n > 99 ? "99+" : String(n);
  badge.classList.toggle("hidden", n <= 0);
}

async function loadLogs(reset = false) {
  const L = state.logs;
  if (L.polling) return;
  L.polling = true;
  try {
    const params = new URLSearchParams();
    // While the drawer is closed keep the cursor global so the unread badge
    // counts new activity from every source. Only apply the source filter
    // while the drawer is open.
    if (L.open && L.source) params.set("source", L.source);
    params.set("limit", reset ? "300" : "200");
    if (!reset && L.lastId) params.set("after", String(L.lastId));
    const data = await api(`/api/logs?${params.toString()}`);
    const items = data.items || [];
    const nextId = Number(data.max_id ?? data.last_id ?? 0);
    if (reset) L.lastId = nextId;
    else if (nextId > L.lastId) L.lastId = nextId;
    if (reset) {
      L.items = items;
      renderLogItems();
    } else if (items.length) {
      L.items.push(...items);
      if (L.items.length > 800) L.items = L.items.slice(-800);
      appendLogEntries(items);
    }
    if (!L.open && !reset && items.length) {
      L.unread = Math.min(999, L.unread + items.length);
      updateLogBadge();
    }
    if (L.open) {
      $("logSummary").textContent = `共 ${L.items.length} 条 · 实时接收中`;
      if (!L.items.length) renderLogItems();
    }
  } catch (e) {
    if (L.open) $("logSummary").textContent = `日志读取失败：${e.message}`;
  } finally {
    L.polling = false;
  }
}

function startLogPolling() {
  if (state.logs.timer) return;
  state.logs.timer = setInterval(() => { loadLogs(false); }, 1400);
}

async function openLogDrawer() {
  if (state.manager.open) closeManagerDrawer();
  const L = state.logs;
  L.open = true;
  L.unread = 0;
  updateLogBadge();
  $("logDrawer").classList.add("open");
  $("logDrawer").setAttribute("aria-hidden", "false");
  $("logBackdrop").classList.add("open");
  document.body.classList.add("drawer-open");
  while (L.polling) await new Promise((r) => setTimeout(r, 50));
  $("logList").innerHTML = '<div class="log-empty">正在加载日志…</div>';
  $("logSummary").textContent = "正在连接实时日志…";
  await loadLogs(true);
  scrollLogsToBottom();
}

function closeLogDrawer() {
  const L = state.logs;
  L.open = false;
  $("logDrawer").classList.remove("open");
  $("logDrawer").setAttribute("aria-hidden", "true");
  $("logBackdrop").classList.remove("open");
  if (!state.manager.open) document.body.classList.remove("drawer-open");
}

/* ---------------- sync ---------------- */
function syncActive(s) {
  return !!(s && (["running", "queued"].includes(s.status) || s.queued));
}

function renderSync(s) {
  const running = syncActive(s);
  const paused = !!(s && s.paused_for_download);
  const btn = $("syncBtn");
  btn.disabled = running;
  btn.classList.toggle("spinning", running);
  $("syncBtnText").textContent = running
    ? (paused ? "同步已让行下载" : (s.queued ? "同步中 · 新扫描排队" : "正在同步订阅…"))
    : "同步全部订阅";
  const status = $("syncStatus");
  const interval = s && s.auto_sync_interval_minutes
    ? `每 ${s.auto_sync_interval_minutes} 分钟自动同步`
    : "每 30 分钟自动同步";
  const next = s && s.next_auto_sync_at ? ` · 下次 ${formatClock(s.next_auto_sync_at)}` : "";
  if (running) {
    if (paused) {
      status.textContent = `${s.message || "检测到下载任务，同步暂停让行…"} 下载完成后自动继续。`;
    } else {
      const seen = s.resources_seen ? ` · 已读取 ${s.resources_seen} 条` : "";
      const queued = s.queued ? "（完成后将执行新的扫描）" : "";
      status.textContent = `${s.message || "正在同步…"}${seen}${queued}`;
    }
  } else if (s && s.status === "error") {
    status.textContent = `同步失败：${s.message || s.error || "未知错误"}`;
  } else if (s && s.status === "complete") {
    status.textContent = `${s.message || "同步完成"} · ${interval}${next}`;
  } else if (s && s.status === "interrupted") {
    status.textContent = `上次同步中断，可重新同步 · ${interval}${next}`;
  } else {
    status.textContent = `${s && s.message ? s.message : "尚未同步"} · ${interval}${next}`;
  }
}

async function loadSyncStatus() {
  try {
    const s = await api("/api/sync/status");
    renderSync(s);
    if (syncActive(s)) pollSync();
    return s;
  } catch (e) {
    $("syncStatus").textContent = `无法读取同步状态：${e.message}`;
    return null;
  }
}

let lastLibrarySync = null;

async function refreshSyncedLibrary(s) {
  const revision = s.finished_at || s.started_at || "";
  if (!revision || revision === lastLibrarySync) return;
  state.filteredIds = null;
  state.filteredKey = "";
  await loadArtists();
  await refreshMeta();
  await loadResources();
  lastLibrarySync = revision;
}

function pollSync() {
  if (state.syncPollTimer) return;
  const tick = async () => {
    state.syncPollTimer = null;
    let s;
    try {
      s = await api("/api/sync/status");
    } catch (e) {
      $("syncStatus").textContent = `同步状态读取失败：${e.message}`;
      state.syncPollTimer = setTimeout(tick, 10000);
      return;
    }
    renderSync(s);
    if (syncActive(s)) {
      state.syncPollTimer = setTimeout(tick, 1200);
      return;
    }
    try {
      if (s.status === "complete" || s.status === "error") await refreshSyncedLibrary(s);
    } catch (e) {
      console.warn("同步后刷新资源失败，将自动重试", e);
    } finally {
      // Keep watching even while idle: server startup/scheduled syncs can begin
      // without this tab calling startSync(), including after a server restart.
      state.syncPollTimer = setTimeout(tick, 10000);
    }
  };
  state.syncPollTimer = setTimeout(tick, 700);
}

async function startSync(force = false) {
  try {
    const res = await api("/api/sync", { method: "POST", body: { force } });
    if (res.status) renderSync(res.status);
    pollSync();
    if (!res.started) toast(res.queued ? "已有同步任务正在运行，已排队执行新的扫描" : "已有同步任务正在运行");
  } catch (e) {
    toast(`无法开始同步：${e.message}`, "error");
  }
}

/* ---------------- download ---------------- */
const JOB_PANEL_LINGER_MS = 5000;

function clearJobHideTimer() {
  if (state.jobHideTimer) {
    clearTimeout(state.jobHideTimer);
    state.jobHideTimer = null;
  }
}

function scheduleJobPanelHide() {
  clearJobHideTimer();
  state.jobHideTimer = setTimeout(() => {
    state.jobHideTimer = null;
    // A newer active job may have taken over the panel in the meantime.
    if (!state.watchedJobs.size && !state.activeJobIds.size) {
      $("jobPanel").classList.add("hidden");
    }
  }, JOB_PANEL_LINGER_MS);
}

function updateJobPanel(job) {
  const panel = $("jobPanel");
  panel.classList.remove("hidden");
  const terminal = ["complete", "partial", "error"].includes(job.status);
  if (terminal) scheduleJobPanelHide();
  else clearJobHideTimer();
  const p = job.progress || { done: 0, total: 0, current: "" };
  const total = Number(p.total || 0);
  const done = Number(p.done || 0);
  const pct = total > 0 ? Math.min(100, Math.round((done / total) * 100)) : (job.status === "complete" ? 100 : 0);
  const labels = {
    queued: "下载任务排队中",
    running: "正在下载资源",
    complete: "下载完成",
    partial: "部分下载完成",
    error: "下载失败",
  };
  $("jobTitle").textContent = labels[job.status] || "下载任务";
  $("jobPercent").textContent = `${job.status === "complete" ? 100 : pct}%`;
  $("jobBar").style.width = `${job.status === "complete" ? 100 : pct}%`;
  const detail = $("jobDetail");
  if (job.status === "running" || job.status === "queued") {
    detail.textContent = `${done}/${total} · ${p.current || "准备中…"} · 同步会在下载期间自动暂停让行`;
  } else if (job.status === "error") {
    detail.textContent = job.error || "没有资源下载成功";
  } else if (job.result) {
    const outs = job.result.outputs || [];
    const failed = (job.result.failed || []).length;
    detail.textContent = `已保存到 ${job.result.destination || ""}${outs.length ? ` · ${outs.length} 个输出` : ""}${failed ? ` · ${failed} 项失败` : ""}`;
  }
}

function setActiveJobIds(jobs) {
  const active = new Set();
  let activeCount = 0;
  for (const job of jobs) {
    if (!["queued", "running"].includes(job.status)) continue;
    activeCount += 1;
    for (const id of (job.params && job.params.ids) || []) active.add(String(id));
  }
  state.activeJobIds = active;
  state.activeJobCount = activeCount;
  syncRowDownloadButtons();
  updateManagerBadge();
}

function updateManagerBadge() {
  const badge = $("managerActiveCount");
  if (!badge) return;
  const n = Number(state.activeJobCount || 0);
  badge.textContent = n > 99 ? "99+" : String(n);
  badge.classList.toggle("hidden", n <= 0);
}

function pollJobs() {
  if (state.jobPollTimer) return;
  const tick = async () => {
    state.jobPollTimer = null;
    try {
      const data = await api("/api/jobs");
      const jobs = data.jobs || [];
      setActiveJobIds(jobs);
      for (const id of [...state.watchedJobs]) {
        const job = jobs.find((j) => j.id === id);
        if (!job) { state.watchedJobs.delete(id); continue; }
        if (["queued", "running"].includes(job.status)) continue;
        state.watchedJobs.delete(id);
        updateJobPanel(job);
        if (job.status === "complete") toast("下载完成，文件已保存到目标路径", "success");
        else if (job.status === "partial") toast("部分资源下载完成，请查看任务面板", "");
        else toast(`下载失败：${job.error || "未知错误"}`, "error");
      }
      const active = jobs.find((j) => ["queued", "running"].includes(j.status));
      if (active) updateJobPanel(active);
      if (state.watchedJobs.size > 0 || active) {
        state.jobPollTimer = setTimeout(tick, 1000);
      }
    } catch (e) {
      $("jobDetail").textContent = `任务状态读取失败：${e.message}`;
      if (state.watchedJobs.size > 0) state.jobPollTimer = setTimeout(tick, 1600);
    }
  };
  tick();
}

function watchJob(job) {
  if (job && job.id) {
    state.watchedJobs.add(job.id);
    updateJobPanel(job);
    if (job.params && job.params.ids) {
      const next = new Set(state.activeJobIds);
      for (const id of job.params.ids) next.add(String(id));
      state.activeJobIds = next;
      syncRowDownloadButtons();
    }
  }
  pollJobs();
}

async function loadLatestJob() {
  try {
    const data = await api("/api/jobs");
    const jobs = data.jobs || [];
    setActiveJobIds(jobs);
    const active = jobs.find((j) => ["queued", "running"].includes(j.status));
    if (active) {
      state.watchedJobs.add(active.id);
      updateJobPanel(active);
      pollJobs();
    }
  } catch (_) { /* non-fatal */ }
}

/* ---------------- download manager drawer ---------------- */
const JOB_STATUS_LABELS = {
  queued: "排队中",
  running: "下载中",
  complete: "已完成",
  partial: "部分完成",
  error: "失败",
};

function jobModeLabel(job) {
  return (job.params && job.params.mode) === "files" ? "原文件" : "ZIP 打包";
}

function jobItemCount(job) {
  const ids = (job.params && job.params.ids) || [];
  return Number((job.params && job.params.count) || ids.length || 0);
}

function jobPercentValue(job) {
  if (job.status === "complete") return 100;
  const p = job.progress || {};
  const total = Number(p.total || 0);
  const done = Number(p.done || 0);
  if (total > 0) return Math.min(100, Math.round((done / total) * 100));
  return 0;
}

function jobMatchesFilter(job, filter) {
  if (filter === "active") return ["queued", "running"].includes(job.status);
  if (filter === "complete") return job.status === "complete";
  if (filter === "failed") return ["partial", "error"].includes(job.status);
  return true;
}

function managerJobCard(job) {
  const active = ["queued", "running"].includes(job.status);
  const result = job.result && typeof job.result === "object" ? job.result : {};
  const params = job.params && typeof job.params === "object" ? job.params : {};
  const outputs = Array.isArray(result.outputs) ? result.outputs : [];
  const outputInfo = Array.isArray(result.output_info) ? result.output_info : [];
  const failed = Array.isArray(result.failed) ? result.failed : [];
  const destination = result.destination || params.destination || "";
  const card = document.createElement("article");
  card.className = "job-card" + (active ? " is-active" : "");

  const head = document.createElement("div");
  head.className = "job-card-head";
  const titleWrap = document.createElement("div");
  titleWrap.className = "job-card-title-wrap";
  const badge = document.createElement("span");
  badge.className = `job-status ${job.status || "queued"}`;
  badge.textContent = JOB_STATUS_LABELS[job.status] || job.status || "任务";
  const title = document.createElement("span");
  title.className = "job-card-title";
  title.textContent = `${jobModeLabel(job)} · ${jobItemCount(job)} 项`;
  title.title = title.textContent;
  titleWrap.append(badge, title);
  const time = document.createElement("span");
  time.className = "job-card-time";
  time.textContent = formatDateTime(job.finished_at || job.created_at);
  time.title = job.finished_at ? `完成于 ${job.finished_at}` : `创建于 ${job.created_at || ""}`;
  head.append(titleWrap, time);
  card.appendChild(head);

  const dest = document.createElement("div");
  dest.className = "job-card-dest";
  dest.textContent = destination ? `保存到 ${destination}` : "保存到默认下载目录";
  card.appendChild(dest);

  const pct = jobPercentValue(job);
  const bar = document.createElement("div");
  bar.className = "job-card-progress";
  const fill = document.createElement("span");
  fill.style.width = `${pct}%`;
  bar.appendChild(fill);
  card.appendChild(bar);

  const meta = document.createElement("div");
  meta.className = "job-card-meta";
  if (active) {
    const p = job.progress || {};
    const total = Number(p.total || 0);
    const done = Number(p.done || 0);
    meta.textContent = job.status === "queued"
      ? `排队等待中…（${jobItemCount(job)} 项）`
      : `${done}/${total || jobItemCount(job)} · ${p.current || "准备中…"} · ${pct}%`;
  } else if (job.status === "error") {
    meta.textContent = job.error || "没有资源下载成功";
  } else {
    const parts = [`成功 ${Number(result.downloaded || 0)} 项`];
    if (failed.length) parts.push(`失败 ${failed.length} 项`);
    if (outputs.length) parts.push(`${outputs.length} 个输出`);
    meta.textContent = parts.join(" · ");
    if (job.error) meta.textContent += ` · ${job.error}`;
  }
  card.appendChild(meta);

  const actions = document.createElement("div");
  actions.className = "job-card-actions";
  if (!active) {
    const retry = document.createElement("button");
    retry.type = "button";
    retry.className = "job-action primary";
    retry.dataset.action = "retry";
    retry.dataset.job = job.id;
    retry.textContent = "重新下载";
    retry.title = "按原任务参数创建一个新的下载任务";
    actions.appendChild(retry);

    const openBtn = document.createElement("button");
    openBtn.type = "button";
    openBtn.className = "job-action";
    openBtn.dataset.action = "open";
    openBtn.dataset.job = job.id;
    openBtn.textContent = "打开位置";
    actions.appendChild(openBtn);

    const delRecord = document.createElement("button");
    delRecord.type = "button";
    delRecord.className = "job-action danger";
    delRecord.dataset.action = "delete";
    delRecord.dataset.job = job.id;
    delRecord.textContent = "删除记录";
    delRecord.title = "只删除任务历史，保留已下载的文件";
    actions.appendChild(delRecord);

    if (outputs.length) {
      const delFiles = document.createElement("button");
      delFiles.type = "button";
      delFiles.className = "job-action danger";
      delFiles.dataset.action = "delete-files";
      delFiles.dataset.job = job.id;
      delFiles.textContent = "删除记录和文件";
      delFiles.title = "删除任务历史，并删除该任务生成的所有本地输出";
      actions.appendChild(delFiles);
    }
  }
  if (actions.childElementCount) card.appendChild(actions);

  const details = document.createElement("details");
  details.className = "job-details";
  details.dataset.job = job.id;
  if (state.manager.details.has(job.id)) details.open = true;
  const summary = document.createElement("summary");
  summary.textContent = `查看详情 · 任务 ${job.id}`;
  details.appendChild(summary);

  const infoBlock = document.createElement("div");
  infoBlock.className = "job-detail-block";
  const created = formatDateTime(job.created_at) || "—";
  const finished = formatDateTime(job.finished_at) || "—";
  infoBlock.textContent = `创建：${created} · 结束：${finished}\n保存位置：${destination || state.defaultDestination || "默认目录"}`;
  details.appendChild(infoBlock);

  if (outputInfo.length) {
    const list = document.createElement("ul");
    list.className = "job-output-list";
    for (const info of outputInfo) {
      const li = document.createElement("li");
      li.className = "job-output" + (info.exists ? "" : " missing");
      const name = document.createElement("span");
      name.className = "out-name";
      name.textContent = info.name || info.path || "输出";
      name.title = info.path || "";
      const metaSpan = document.createElement("span");
      metaSpan.className = "out-meta";
      metaSpan.textContent = info.exists
        ? (info.is_dir ? "文件夹" : (formatSize(info.size) || "文件"))
        : "已不存在";
      li.append(name, metaSpan);
      if (info.exists) {
        const openFile = document.createElement("button");
        openFile.type = "button";
        openFile.dataset.action = "open-output";
        openFile.dataset.path = info.path || "";
        openFile.textContent = "打开";
        li.appendChild(openFile);
      }
      list.appendChild(li);
    }
    details.appendChild(list);
  }

  if (failed.length) {
    const failBlock = document.createElement("div");
    failBlock.className = "job-detail-block";
    const lines = failed.slice(0, 12).map((f) => `· ${f.id || "未知资源"}：${f.error || "失败"}`);
    if (failed.length > 12) lines.push(`…另有 ${failed.length - 12} 项失败`);
    failBlock.textContent = `失败明细：\n${lines.join("\n")}`;
    details.appendChild(failBlock);
  }
  card.appendChild(details);
  return card;
}

function renderManagerJobs() {
  const list = $("managerList");
  if (!list) return;
  // Preserve expanded detail sections across refresh.
  list.querySelectorAll(".job-details").forEach((d) => {
    if (!d.dataset.job) return;
    if (d.open) state.manager.details.add(d.dataset.job);
    else state.manager.details.delete(d.dataset.job);
  });
  list.innerHTML = "";
  const jobs = state.manager.jobs.filter((j) => jobMatchesFilter(j, state.manager.filter));
  if (!jobs.length) {
    const empty = document.createElement("div");
    empty.className = "manager-empty";
    empty.textContent = state.manager.filter === "all"
      ? "还没有下载任务。勾选资源并点击“开始下载”，或使用每行右侧的下载按钮。"
      : "这个筛选条件下暂时没有任务。";
    list.appendChild(empty);
    return;
  }
  const frag = document.createDocumentFragment();
  for (const job of jobs) frag.appendChild(managerJobCard(job));
  list.appendChild(frag);
}

async function loadManagerJobs() {
  if (state.manager.polling) return;
  state.manager.polling = true;
  try {
    const data = await api("/api/jobs?limit=200");
    const jobs = (data.jobs || []).filter((j) => !j.kind || j.kind === "download");
    state.manager.jobs = jobs;
    setActiveJobIds(jobs);
    const sig = JSON.stringify(jobs.map((j) => [
      j.id, j.status, j.progress && j.progress.done, j.finished_at,
      j.result && {
        outputs: (j.result.outputs || []).length,
        failed: (j.result.failed || []).length,
        exists: (j.result.output_info || []).map((o) => o.exists),
      },
    ]));
    if (sig !== state.manager.sig) {
      state.manager.sig = sig;
      renderManagerJobs();
    }
    $("managerSummary").textContent = `共 ${jobs.length} 个任务 · ${state.activeJobCount} 个进行中`;
  } catch (e) {
    if (state.manager.open) $("managerSummary").textContent = `读取任务失败：${e.message}`;
  } finally {
    state.manager.polling = false;
  }
}

async function openFolderPath(path, select = false) {
  if (!path) { toast("没有可打开的位置", "error"); return; }
  try {
    const res = await api("/api/fs/open-folder", { method: "POST", body: { path, select: !!select } });
    if (res.path) toast(`已打开：${res.path}`);
  } catch (e) {
    toast(`无法打开位置：${e.message}`, "error");
  }
}

function requireManagerConfirm(btn, label, action) {
  if (btn.dataset.armed === "1") {
    btn.dataset.armed = "";
    btn.disabled = true;
    action();
    return;
  }
  btn.dataset.armed = "1";
  const original = btn.textContent;
  btn.classList.add("confirming");
  btn.textContent = label;
  setTimeout(() => {
    if (btn.isConnected && btn.dataset.armed === "1") {
      btn.dataset.armed = "";
      btn.classList.remove("confirming");
      btn.textContent = original;
    }
  }, 4000);
}

async function handleManagerAction(e) {
  const btn = e.target.closest("button[data-action]");
  if (!btn || !$("managerList").contains(btn)) return;
  const action = btn.dataset.action;
  if (action === "open-output") {
    await openFolderPath(btn.dataset.path, true);
    return;
  }
  const jobId = btn.dataset.job;
  if (!jobId) return;
  if (action === "open") {
    const job = state.manager.jobs.find((j) => j.id === jobId);
    const info = (job && job.result && job.result.output_info) || [];
    const existing = info.find((o) => o.exists);
    const destination = (job && job.result && job.result.destination) ||
      (job && job.params && job.params.destination) || $("destInput").value.trim();
    await openFolderPath(existing ? existing.path : destination, Boolean(existing));
  } else if (action === "retry") {
    btn.disabled = true;
    try {
      const res = await api(`/api/jobs/${encodeURIComponent(jobId)}/retry`, { method: "POST", body: {} });
      toast(`已创建重新下载任务（${jobItemCount(res.job)} 项）`, "success");
      if (res.job) watchJob(res.job);
      state.manager.sig = "";
      await loadManagerJobs();
      pollJobs();
    } catch (err) {
      toast(`重新下载失败：${err.message}`, "error");
      btn.disabled = false;
    }
  } else if (action === "delete") {
    requireManagerConfirm(btn, "再次点击确认删除记录", async () => {
      try {
        await api(`/api/jobs/${encodeURIComponent(jobId)}`, { method: "DELETE" });
        toast(`已删除下载记录 ${jobId}`);
        state.manager.sig = "";
        await loadManagerJobs();
        pollJobs();
      } catch (err) {
        toast(`删除失败：${err.message}`, "error");
        btn.disabled = false;
      }
    });
  } else if (action === "delete-files") {
    requireManagerConfirm(btn, "再次点击确认删除记录和文件", async () => {
      try {
        const res = await api(`/api/jobs/${encodeURIComponent(jobId)}?files=1`, { method: "DELETE" });
        const removed = (res.removed_files || []).length;
        const failed = (res.failed_files || []).length;
        toast(`已删除任务 ${jobId}${removed ? ` 及 ${removed} 个本地输出` : ""}${failed ? `（${failed} 个文件未删除）` : ""}`, failed ? "error" : "success");
        state.manager.sig = "";
        await loadManagerJobs();
        pollJobs();
      } catch (err) {
        toast(`删除失败：${err.message}`, "error");
        btn.disabled = false;
      }
    });
  }
}

async function openManagerDrawer() {
  if (state.logs.open) closeLogDrawer();
  state.manager.open = true;
  $("managerDrawer").classList.add("open");
  $("managerDrawer").setAttribute("aria-hidden", "false");
  $("managerBackdrop").classList.add("open");
  document.body.classList.add("drawer-open");
  if (state.manager.timer) clearInterval(state.manager.timer);
  await loadManagerJobs();
  state.manager.timer = setInterval(() => {
    if (state.manager.open) loadManagerJobs();
  }, 2000);
}

function closeManagerDrawer() {
  state.manager.open = false;
  if (state.manager.timer) {
    clearInterval(state.manager.timer);
    state.manager.timer = null;
  }
  $("managerDrawer").classList.remove("open");
  $("managerDrawer").setAttribute("aria-hidden", "true");
  $("managerBackdrop").classList.remove("open");
  if (!state.logs.open) document.body.classList.remove("drawer-open");
}

/* ---------------- destination picker ---------------- */
async function loadFolderDir(path) {
  const list = $("folderList");
  list.innerHTML = '<div class="folder-empty">正在读取文件夹…</div>';
  try {
    const data = await api(`/api/fs/list-dirs?path=${encodeURIComponent(path || "")}`);
    state.manager.folderPath = data.path || "";
    state.manager.folderParent = data.parent || null;
    $("folderPath").textContent = state.manager.folderPath;
    $("folderPath").title = state.manager.folderPath;
    $("folderUp").disabled = !state.manager.folderParent;
    list.innerHTML = "";
    const dirs = data.dirs || [];
    if (!dirs.length) {
      const empty = document.createElement("div");
      empty.className = "folder-empty";
      empty.textContent = "这个文件夹里没有子文件夹，可直接选择当前目录。";
      list.appendChild(empty);
    }
    for (const dir of dirs) {
      const item = document.createElement("button");
      item.type = "button";
      item.className = "folder-item";
      item.title = dir.path;
      item.innerHTML = '<svg class="icon"><use href="#i-folder"></use></svg>';
      const name = document.createElement("span");
      name.className = "folder-name";
      name.textContent = dir.name;
      item.appendChild(name);
      item.addEventListener("click", () => loadFolderDir(dir.path));
      list.appendChild(item);
    }
    if (data.truncated) {
      const note = document.createElement("div");
      note.className = "folder-empty";
      note.textContent = "子文件夹过多，仅显示前 500 个，可直接输入路径。";
      list.appendChild(note);
    }
  } catch (e) {
    list.innerHTML = "";
    const empty = document.createElement("div");
    empty.className = "folder-empty";
    empty.textContent = `无法读取文件夹：${e.message}`;
    list.appendChild(empty);
  }
}

async function openFolderBrowser(notice = "") {
  $("folderHint").textContent = notice || "当前环境无法打开系统文件夹选择器，请在下方浏览并选择目录。";
  const dialog = $("folderDialog");
  if (!dialog.open) dialog.showModal();
  const start = $("destInput").value.trim() || state.defaultDestination || "";
  await loadFolderDir(start);
}

async function pickDestination() {
  const btn = $("pickFolderBtn");
  const input = $("destInput");
  const start = input.value.trim();
  btn.disabled = true;
  try {
    const res = await api("/api/fs/pick-folder", { method: "POST", body: { start } });
    if (res.path) {
      setDestination(res.path, true);
      return;
    }
    if (res.canceled) return;
    if (res.fallback) {
      await openFolderBrowser(res.error || "");
      return;
    }
    toast(res.error || "未能选择文件夹", "error");
  } catch (e) {
    toast(`无法打开系统文件夹选择器：${e.message}`, "error");
    await openFolderBrowser("无法打开系统文件夹选择器，请在下方浏览并选择目录。");
  } finally {
    btn.disabled = false;
  }
}

async function startDownload() {
  if (!state.selected.size) {
    toast("请先勾选要下载的资源");
    return;
  }
  const btn = $("downloadBtn");
  btn.disabled = true;
  try {
    const ids = [...state.selected];
    const data = await api("/api/download", {
      method: "POST",
      body: {
        ids,
        mode: state.mode,
        destination: $("destInput").value.trim(),
      },
    });
    watchJob(data.job);
    toast(`已创建下载任务（${ids.length} 项 · ${state.mode === "zip" ? "ZIP 打包" : "原文件"}）`);
  } catch (e) {
    toast(`无法开始下载：${e.message}`, "error");
  } finally {
    btn.disabled = false;
  }
}

async function startRowDownload(r, btn) {
  const id = String(r.content_id);
  if (btn.disabled || state.activeJobIds.has(id)) return;
  btn.disabled = true;
  btn.classList.add("busy");
  try {
    const modeLabel = state.mode === "zip" ? "ZIP 打包" : "原文件";
    const data = await api("/api/download", {
      method: "POST",
      body: {
        ids: [id],
        mode: state.mode,
        destination: $("destInput").value.trim(),
      },
    });
    watchJob(data.job);
    toast(`已加入下载队列：${r.title || id}（${modeLabel}）`, "success");
  } catch (e) {
    toast(`无法下载：${e.message}`, "error");
    btn.disabled = false;
    btn.classList.remove("busy");
  }
}

/* ---------------- init/events ---------------- */
function bindEvents() {
  document.addEventListener("click", () => closeAllSelects());
  document.addEventListener("keydown", (e) => {
    if (e.key !== "Escape") return;
    if (state.manager.open) closeManagerDrawer();
    else if (state.logs.open) closeLogDrawer();
  });

  $("allArtistsBtn").addEventListener("click", () => chooseArtist(""));
  $("syncBtn").addEventListener("click", () => startSync(false));
  $("managerBtn").addEventListener("click", () => {
    if (state.manager.open) closeManagerDrawer();
    else openManagerDrawer();
  });
  $("managerClose").addEventListener("click", closeManagerDrawer);
  $("managerBackdrop").addEventListener("click", closeManagerDrawer);
  $("managerRefresh").addEventListener("click", () => {
    state.manager.sig = "";
    loadManagerJobs();
  });
  $("managerFilters").addEventListener("click", (e) => {
    const btn = e.target.closest(".log-filter");
    if (!btn) return;
    const filter = btn.dataset.status || "all";
    if (filter === state.manager.filter) return;
    state.manager.filter = filter;
    document.querySelectorAll("#managerFilters .log-filter").forEach((b) => b.classList.toggle("active", b === btn));
    renderManagerJobs();
  });
  $("managerList").addEventListener("click", handleManagerAction);
  $("pickFolderBtn").addEventListener("click", pickDestination);
  $("openDestBtn").addEventListener("click", () => {
    const path = $("destInput").value.trim() || state.defaultDestination;
    openFolderPath(path, false);
  });
  $("destInput").addEventListener("change", () => {
    const value = $("destInput").value.trim();
    if (!value) {
      $("destInput").value = state.defaultDestination || "";
      return;
    }
    setDestination(value);
  });
  $("folderClose").addEventListener("click", () => $("folderDialog").close());
  $("folderCancel").addEventListener("click", () => $("folderDialog").close());
  $("folderDialog").addEventListener("click", (e) => {
    if (e.target === $("folderDialog")) $("folderDialog").close();
  });
  $("folderUp").addEventListener("click", () => {
    if (state.manager.folderParent) loadFolderDir(state.manager.folderParent);
  });
  $("folderChoose").addEventListener("click", () => {
    if (!state.manager.folderPath) return;
    setDestination(state.manager.folderPath, true);
    $("folderDialog").close();
  });

  $("logBtn").addEventListener("click", () => {
    if (state.logs.open) closeLogDrawer();
    else openLogDrawer();
  });
  $("logClose").addEventListener("click", closeLogDrawer);
  $("logBackdrop").addEventListener("click", closeLogDrawer);
  $("logFilters").addEventListener("click", (e) => {
    const btn = e.target.closest(".log-filter");
    if (!btn || state.logs.polling) return;
    const source = btn.dataset.source || "";
    if (source === state.logs.source) return;
    state.logs.source = source;
    state.logs.items = [];
    document.querySelectorAll(".log-filter").forEach((b) => b.classList.toggle("active", b === btn));
    $("logList").innerHTML = '<div class="log-empty">正在加载日志…</div>';
    loadLogs(true);
  });

  $("refreshBtn").addEventListener("click", async () => {
    const btn = $("refreshBtn");
    btn.classList.add("spinning");
    try {
      await loadArtists();
      await refreshMeta();
      await loadResources();
    } finally {
      btn.classList.remove("spinning");
      setTimeout(() => btn.classList.remove("spinning"), 100);
    }
  });
  $("resetBtn").addEventListener("click", handleReset);
  $("loginBtn").addEventListener("click", openLoginDialog);
  $("loginClose").addEventListener("click", () => $("loginDialog").close());
  $("loginDialog").addEventListener("click", (e) => {
    if (e.target === $("loginDialog")) $("loginDialog").close();
  });

  $("openLoginBtn").addEventListener("click", async () => {
    try {
      const res = await api("/api/auth/browser/open", { method: "POST" });
      showAuthMessage(res.message || "已打开 Fantia 登录页", "success");
    } catch (e) {
      showAuthMessage(e.message, "error");
    }
  });
  $("importBrowserBtn").addEventListener("click", async () => {
    const btn = $("importBrowserBtn");
    btn.disabled = true;
    showAuthMessage("正在读取浏览器会话…");
    try {
      const res = await api("/api/auth/import/browser", { method: "POST" });
      await handleAuthSuccess(res);
    } catch (e) {
      showAuthMessage(e.message, "error");
    } finally {
      btn.disabled = false;
    }
  });
  $("importCookieBtn").addEventListener("click", async () => {
    const text = $("cookieInput").value.trim();
    if (!text) { showAuthMessage("请先粘贴 Cookie", "error"); return; }
    const btn = $("importCookieBtn");
    btn.disabled = true;
    showAuthMessage("正在验证并绑定 Fantia 账户…");
    try {
      const res = await api("/api/auth/import/cookie", { method: "POST", body: { cookie: text } });
      $("cookieInput").value = "";
      await handleAuthSuccess(res);
    } catch (e) {
      showAuthMessage(e.message, "error");
    } finally {
      btn.disabled = false;
    }
  });

  $("selectAll").addEventListener("change", async () => {
    const checkbox = $("selectAll");
    const want = checkbox.checked;
    checkbox.disabled = true;
    try {
      const ids = (await ensureFilteredIds()) || state.resources.map((r) => String(r.content_id));
      if (want) {
        for (const id of ids) state.selected.add(String(id));
        toast(`已选择当前筛选结果的全部 ${ids.length} 项`);
      } else {
        for (const id of ids) state.selected.delete(String(id));
      }
    } finally {
      checkbox.disabled = false;
      updateSelectionUI();
    }
  });

  document.querySelectorAll("#modeControl button").forEach((btn) => {
    btn.addEventListener("click", () => {
      state.mode = btn.dataset.mode;
      document.querySelectorAll("#modeControl button").forEach((b) => b.classList.toggle("active", b === btn));
      updateSelectionUI();
      document.querySelectorAll(".row-download").forEach((b) => {
        b.title = `按当前设置下载此资源（${state.mode === "zip" ? "ZIP 打包" : "原文件"}）`;
      });
    });
  });
  $("downloadBtn").addEventListener("click", startDownload);

  let searchTimer = null;
  $("searchInput").addEventListener("input", () => {
    if (searchTimer) clearTimeout(searchTimer);
    searchTimer = setTimeout(() => {
      state.filters.q = $("searchInput").value.trim();
      onFilterChange();
    }, 260);
  });
}

async function init() {
  state.selects.plan = makeSelect("planSelect", (v) => { state.filters.plan = v; onFilterChange(); }, "会员档次");
  state.selects.kind = makeSelect("kindSelect", (v) => { state.filters.kind = v; onFilterChange(); }, "资源类型");
  state.selects.month = makeSelect("monthSelect", (v) => { state.filters.month = v; onFilterChange(); }, "月份");
  state.selects.tag = makeSelect("tagSelect", (v) => { state.filters.tag = v; onFilterChange(); }, "标签");
  bindEvents();
  $("resourceList").innerHTML = skeletonRows();
  try {
    state.auth = await api("/api/auth/status");
    updateAccountButton();
  } catch (_) { state.auth = { logged_in: false }; }
  try {
    await loadArtists();
    await loadSyncStatus();
    await refreshMeta();
    await loadResources();
    pollSync();
    await loadLatestJob();
    await loadLogs(true);
    startLogPolling();
  } catch (e) {
    toast(`初始化失败：${e.message}`, "error");
    $("resourceList").innerHTML = "";
  }
}

document.addEventListener("DOMContentLoaded", init);
