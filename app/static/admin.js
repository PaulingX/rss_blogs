/* 后台管理脚本:竖向侧边栏布局,双视图(RSS 列表 / 失败重试)。
 * 功能:
 *  - 视图切换(侧边栏导航)
 *  - RSS 列表:分页、搜索、过滤、添加(模态框)、编辑(模态框)、启用/禁用
 *  - 失败重试:列表、单条重试、全部重试
 *  - 立即同步、登出
 * 所有请求自动携带 cookie,401 自动跳登录页。
 */

// ===== 工具函数 =====

/** 格式化日期时间(Asia/Shanghai 时区) */
function formatDate(value) {
  if (!value) return "";
  const date = new Date(value);
  if (Number.isNaN(date.getTime())) return "";
  return new Intl.DateTimeFormat("zh-CN", {
    year: "numeric",
    month: "2-digit",
    day: "2-digit",
    hour: "2-digit",
    minute: "2-digit",
    hour12: false,
    timeZone: "Asia/Shanghai",
  }).format(date);
}

/** 调用后端接口的统一封装,401 自动跳登录 */
async function api(path, options = {}) {
  const response = await fetch(path, {
    ...options,
    headers: { ...(options.headers || {}) },
    credentials: "same-origin",
  });
  if (response.status === 401) {
    window.location.href = "/admin/login";
    throw new Error("未登录");
  }
  return response;
}

/** HTML 转义,防止 XSS */
function escapeHtml(value) {
  return String(value || "")
    .replace(/&/g, "&amp;")
    .replace(/</g, "&lt;")
    .replace(/>/g, "&gt;")
    .replace(/"/g, "&quot;")
    .replace(/'/g, "&#39;");
}

/** 解析标签字符串为数组(分号分隔) */
function parseTags(raw) {
  return raw
    ? raw
        .split(/[;；,，]/)
        .map((t) => t.trim())
        .filter(Boolean)
    : [];
}

// ===== 视图切换 =====

const viewTitle = document.getElementById("view-title");
const viewSubtitle = document.getElementById("view-subtitle");
const viewRss = document.getElementById("view-rss");
const viewFailures = document.getElementById("view-failures");
const navItems = document.querySelectorAll(".nav-item");

/** 切换视图 */
function switchView(name) {
  if (name === "rss") {
    viewRss.classList.remove("hidden");
    viewFailures.classList.add("hidden");
    viewTitle.textContent = "RSS 列表";
    viewSubtitle.textContent = "管理所有 RSS 源:添加、修改、启用/禁用。";
    loadRss(currentRssPage);
  } else if (name === "failures") {
    viewRss.classList.add("hidden");
    viewFailures.classList.remove("hidden");
    viewTitle.textContent = "失败重试";
    viewSubtitle.textContent = "抓取失败的 RSS 列表,可单条重试或全部重试。";
    loadFailures(currentFailuresPage);
  }
  // 更新侧边栏激活态
  navItems.forEach((btn) => {
    if (btn.dataset.view === name) {
      btn.classList.add("nav-item-active");
    } else {
      btn.classList.remove("nav-item-active");
    }
  });
}

navItems.forEach((btn) => {
  btn.addEventListener("click", () => switchView(btn.dataset.view));
});

// ===== 顶部状态条 =====

const statusRunning = document.getElementById("status-running");
const statusLast = document.getElementById("status-last");
const statusPending = document.getElementById("status-pending");

async function loadStatus() {
  try {
    const response = await api("/api/admin/status");
    const data = await response.json();
    statusRunning.textContent = data.running ? "正在同步..." : "空闲";
    if (data.last_run) {
      const r = data.last_run;
      const time = r.finished_at || r.started_at;
      statusLast.textContent = `最近一次:${r.status} · ${formatDate(time)}`;
    } else {
      statusLast.textContent = "暂无采集记录";
    }
    statusPending.textContent = `待重试失败:${data.pending_failures}`;
  } catch {
    statusRunning.textContent = "状态获取失败";
  }
}

// ===== 立即同步 + 登出 =====

document.getElementById("side-crawl").addEventListener("click", async () => {
  const btn = document.getElementById("side-crawl");
  btn.disabled = true;
  btn.textContent = "同步中...";
  try {
    const response = await api("/api/admin/crawl", { method: "POST" });
    const data = await response.json();
    btn.textContent = data.started ? "已触发 ✓" : data.message || "已在同步";
  } catch {
    btn.textContent = "触发失败";
  } finally {
    setTimeout(() => {
      btn.disabled = false;
      btn.textContent = "立即同步";
    }, 2000);
    await loadStatus();
  }
});

document.getElementById("side-logout").addEventListener("click", async () => {
  await api("/api/admin/logout", { method: "POST" });
  window.location.href = "/admin/login";
});

// ===== RSS 列表视图 =====

const rssBody = document.getElementById("rss-body");
const rssEmpty = document.getElementById("rss-empty");
const rssPrev = document.getElementById("rss-prev");
const rssNext = document.getElementById("rss-next");
const rssPage = document.getElementById("rss-page");
const rssSearchInput = document.getElementById("rss-search");
const rssActiveFilter = document.getElementById("rss-active-filter");

let currentRssPage = 1;

/** 加载 RSS 列表 */
async function loadRss(page = 1) {
  currentRssPage = page;
  const params = new URLSearchParams({ page: String(page), pageSize: "30" });
  const q = rssSearchInput.value.trim();
  if (q) params.set("q", q);
  const activeValue = rssActiveFilter.value;
  if (activeValue) params.set("active", activeValue);

  try {
    const response = await api(`/api/admin/blogs?${params}`);
    const data = await response.json();
    const items = data.items || [];
    if (items.length === 0) {
      rssBody.innerHTML = "";
      rssEmpty.classList.remove("hidden");
    } else {
      rssEmpty.classList.add("hidden");
      rssBody.innerHTML = items.map(renderRssRow).join("");
      // 绑定每行的操作按钮
      items.forEach((item) => {
        const editBtn = document.getElementById(`rss-edit-${item.id}`);
        if (editBtn) editBtn.addEventListener("click", () => openRssModal(item));
        const toggleBtn = document.getElementById(`rss-toggle-${item.id}`);
        if (toggleBtn) toggleBtn.addEventListener("click", () => toggleRssActive(item));
      });
    }
    // 分页
    const totalPages = data.totalPages || 1;
    rssPage.textContent = `第 ${page} / ${totalPages} 页`;
    rssPrev.disabled = page <= 1;
    rssNext.disabled = page >= totalPages;
  } catch {
    rssEmpty.classList.remove("hidden");
    rssEmpty.textContent = "加载失败";
  }
}

/** 渲染 RSS 单行 HTML */
function renderRssRow(item) {
  const source = item.added_manually ? "手动" : "CSV";
  const sourceClass = item.added_manually ? "source-manual" : "source-csv";
  const activeLabel = item.active ? "启用" : "禁用";
  const activeBtn = item.active ? "禁用" : "启用";
  return `
    <tr>
      <td class="px-3 py-2 font-semibold">${escapeHtml(item.name)}</td>
      <td class="px-3 py-2 text-ink/60 max-w-[200px] truncate" title="${escapeHtml(item.site_url)}">
        <a href="${escapeHtml(item.site_url)}" target="_blank" rel="noopener" class="hover:underline">${escapeHtml(item.site_url)}</a>
      </td>
      <td class="px-3 py-2 text-ink/60 max-w-[260px] truncate" title="${escapeHtml(item.rss_url)}">${escapeHtml(item.rss_url)}</td>
      <td class="px-3 py-2 text-ink/60 text-xs">${(item.tags || []).map(escapeHtml).join(" / ")}</td>
      <td class="px-3 py-2"><span class="source-pill ${sourceClass}">${source}</span></td>
      <td class="px-3 py-2"><span class="status-pill" data-status="${item.active ? "resolved" : "pending"}">${activeLabel}</span></td>
      <td class="px-3 py-2 text-right whitespace-nowrap">
        <button id="rss-edit-${item.id}" class="border border-ink/20 px-2 py-1 text-[0.6rem] uppercase tracking-[0.15em] hover:border-ink/40 mr-1">编辑</button>
        <button id="rss-toggle-${item.id}" class="border border-ink/20 px-2 py-1 text-[0.6rem] uppercase tracking-[0.15em] hover:border-ink/40">${activeBtn}</button>
      </td>
    </tr>`;
}

/** 启用/禁用 RSS */
async function toggleRssActive(item) {
  const nextActive = !item.active;
  try {
    const response = await api(`/api/admin/blogs/${item.id}/active`, {
      method: "PATCH",
      headers: { "Content-Type": "application/json" },
      body: JSON.stringify({ active: nextActive }),
    });
    if (response.ok) {
      await loadRss(currentRssPage);
    }
  } catch {
    // 忽略
  }
}

// RSS 列表事件绑定
document.getElementById("rss-search-btn").addEventListener("click", () => loadRss(1));
rssSearchInput.addEventListener("keydown", (e) => {
  if (e.key === "Enter") loadRss(1);
});
rssActiveFilter.addEventListener("change", () => loadRss(1));
rssPrev.addEventListener("click", () => loadRss(Math.max(1, currentRssPage - 1)));
rssNext.addEventListener("click", () => loadRss(currentRssPage + 1));

// ===== RSS 添加/编辑模态框 =====

const rssModal = document.getElementById("rss-modal");
const rssModalTitle = document.getElementById("rss-modal-title");
const rssModalId = document.getElementById("rss-modal-id");
const rssModalName = document.getElementById("rss-modal-name");
const rssModalSite = document.getElementById("rss-modal-site");
const rssModalRss = document.getElementById("rss-modal-rss");
const rssModalTags = document.getElementById("rss-modal-tags");
const rssModalError = document.getElementById("rss-modal-error");
const rssModalForm = document.getElementById("rss-modal-form");

/** 打开模态框:无参数=添加,有参数=编辑 */
function openRssModal(item = null) {
  rssModalError.classList.add("hidden");
  rssModalError.textContent = "";
  if (item) {
    // 编辑模式
    rssModalTitle.textContent = "编辑 RSS";
    rssModalId.value = item.id;
    rssModalName.value = item.name || "";
    rssModalSite.value = item.site_url || "";
    rssModalRss.value = item.rss_url || "";
    rssModalTags.value = (item.tags || []).join("; ");
  } else {
    // 添加模式
    rssModalTitle.textContent = "添加 RSS";
    rssModalForm.reset();
    rssModalId.value = "";
  }
  rssModal.classList.remove("hidden");
}

function closeRssModal() {
  rssModal.classList.add("hidden");
  rssModalError.classList.add("hidden");
}

document.getElementById("btn-add-rss").addEventListener("click", () => openRssModal());
document.getElementById("rss-modal-close").addEventListener("click", closeRssModal);
document.getElementById("rss-modal-cancel").addEventListener("click", closeRssModal);
// 点击遮罩关闭
rssModal.addEventListener("click", (e) => {
  if (e.target === rssModal) closeRssModal();
});

/** 提交模态框:根据 id 判断添加或编辑 */
rssModalForm.addEventListener("submit", async (event) => {
  event.preventDefault();
  rssModalError.classList.add("hidden");
  const submitBtn = document.getElementById("rss-modal-submit");
  submitBtn.disabled = true;
  submitBtn.textContent = "保存中...";

  const payload = {
    name: rssModalName.value.trim(),
    site_url: rssModalSite.value.trim(),
    rss_url: rssModalRss.value.trim(),
    tags: parseTags(rssModalTags.value),
  };

  try {
    const id = rssModalId.value;
    let response;
    if (id) {
      // 编辑:PUT /api/admin/blogs/{id}
      response = await api(`/api/admin/blogs/${id}`, {
        method: "PUT",
        headers: { "Content-Type": "application/json" },
        body: JSON.stringify(payload),
      });
    } else {
      // 添加:POST /api/admin/blogs
      response = await api("/api/admin/blogs", {
        method: "POST",
        headers: { "Content-Type": "application/json" },
        body: JSON.stringify(payload),
      });
    }
    const data = await response.json();
    if (response.ok && data.ok) {
      closeRssModal();
      await loadRss(currentRssPage);
    } else {
      rssModalError.textContent = data.detail || "保存失败";
      rssModalError.classList.remove("hidden");
    }
  } catch {
    rssModalError.textContent = "网络错误";
    rssModalError.classList.remove("hidden");
  } finally {
    submitBtn.disabled = false;
    submitBtn.textContent = "保存";
  }
});

// ===== 失败重试视图 =====

const failuresBody = document.getElementById("failures-body");
const failuresEmpty = document.getElementById("failures-empty");
const failuresFilter = document.getElementById("failures-filter");
const failuresPrev = document.getElementById("failures-prev");
const failuresNext = document.getElementById("failures-next");
const failuresPage = document.getElementById("failures-page");

let currentFailuresPage = 1;

async function loadFailures(page = 1) {
  currentFailuresPage = page;
  const status = failuresFilter.value;
  const params = new URLSearchParams({ page: String(page), pageSize: "50" });
  if (status) params.set("status", status);
  try {
    const response = await api(`/api/admin/failures?${params}`);
    const data = await response.json();
    const items = data.items || [];
    if (items.length === 0) {
      failuresBody.innerHTML = "";
      failuresEmpty.classList.remove("hidden");
    } else {
      failuresEmpty.classList.add("hidden");
      failuresBody.innerHTML = items.map(renderFailureRow).join("");
      items.forEach((item) => {
        const btn = document.getElementById(`retry-${item.id}`);
        if (btn) btn.addEventListener("click", () => retryOne(item.id));
      });
    }
    const total = data.total || 0;
    const totalPages = Math.max(Math.ceil(total / (data.pageSize || 50)), 1);
    failuresPage.textContent = `第 ${page} / ${totalPages} 页`;
    failuresPrev.disabled = page <= 1;
    failuresNext.disabled = page >= totalPages;
  } catch {
    failuresEmpty.classList.remove("hidden");
    failuresEmpty.textContent = "加载失败";
  }
}

function renderFailureRow(item) {
  const canRetry = item.status === "pending";
  return `
    <tr>
      <td class="px-3 py-2">${escapeHtml(item.blog_name)}</td>
      <td class="px-3 py-2 text-ink/60 max-w-xs truncate" title="${escapeHtml(item.rss_url)}">${escapeHtml(item.rss_url)}</td>
      <td class="px-3 py-2 text-ink/60 max-w-xs truncate" title="${escapeHtml(item.error_message || "")}">${escapeHtml(item.error_message || "")}</td>
      <td class="px-3 py-2 text-ink/60 whitespace-nowrap">${formatDate(item.failed_at)}</td>
      <td class="px-3 py-2"><span class="status-pill" data-status="${item.status}">${item.status}</span></td>
      <td class="px-3 py-2 text-right">
        <button id="retry-${item.id}"
          class="border border-ink/30 px-3 py-1 text-[0.65rem] uppercase tracking-[0.2em] hover:border-ink/50 ${canRetry ? "" : "opacity-40 cursor-not-allowed"}"
          ${canRetry ? "" : "disabled"}>
          重试
        </button>
      </td>
    </tr>`;
}

async function retryOne(id) {
  try {
    const response = await api(`/api/admin/failures/${id}/retry`, { method: "POST" });
    const data = await response.json();
    if (response.ok && data.ok) {
      await loadFailures(currentFailuresPage);
      await loadStatus();
    }
  } catch {
    // 忽略
  }
}

document.getElementById("retry-all").addEventListener("click", async () => {
  const btn = document.getElementById("retry-all");
  btn.disabled = true;
  btn.textContent = "触发中...";
  try {
    const response = await api("/api/admin/failures/retry-all", { method: "POST" });
    const data = await response.json();
    if (response.ok && data.ok) {
      btn.textContent = data.started ? `已触发 ${data.count} 条` : data.message || "无可重试";
      await loadFailures(currentFailuresPage);
      await loadStatus();
    }
  } catch {
    btn.textContent = "触发失败";
  } finally {
    setTimeout(() => {
      btn.disabled = false;
      btn.textContent = "全部重试";
    }, 2000);
  }
});

failuresFilter.addEventListener("change", () => loadFailures(1));
failuresPrev.addEventListener("click", () => loadFailures(Math.max(1, currentFailuresPage - 1)));
failuresNext.addEventListener("click", () => loadFailures(currentFailuresPage + 1));

// ===== 初始化 =====
loadStatus();
loadRss(1);
// 每 10 秒刷新一次状态
setInterval(loadStatus, 10000);
