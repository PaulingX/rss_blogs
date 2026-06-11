const VISITED_KEY = "independent-blog-times:visited";
const pageIndicator = document.getElementById("page-indicator");
const pageIndicatorTop = document.getElementById("page-indicator-top");
const pagePrev = document.getElementById("page-prev");
const pageNext = document.getElementById("page-next");
const leftColumn = document.getElementById("column-left");
const rightColumn = document.getElementById("column-right");
const lastUpdated = document.getElementById("last-updated");
const emptyState = document.getElementById("empty-state");
const searchForm = document.getElementById("search-form");
const searchInput = document.getElementById("search-input");
const searchClear = document.getElementById("search-clear");

let currentItems = [];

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

function pickLatestDate(items, field) {
  let latest = null;
  for (const item of items) {
    const value = item?.[field];
    if (!value) continue;
    const date = new Date(value);
    if (Number.isNaN(date.getTime())) continue;
    if (!latest || date > latest) latest = date;
  }
  return latest;
}

function loadVisitedLinks() {
  try {
    const raw = localStorage.getItem(VISITED_KEY);
    if (!raw) return new Set();
    const parsed = JSON.parse(raw);
    if (Array.isArray(parsed)) return new Set(parsed);
  } catch {
    return new Set();
  }
  return new Set();
}

function saveVisitedLinks() {
  try {
    localStorage.setItem(VISITED_KEY, JSON.stringify([...visitedLinks]));
  } catch {
    // Private browsing may block storage.
  }
}

function renderItem(item) {
  const row = document.createElement("div");
  row.className = "item-row";

  const blog = document.createElement("div");
  blog.className = "item-blog";
  blog.textContent = item.blogname || "";

  const title = document.createElement("div");
  title.className = "item-title";
  const link = document.createElement("a");
  link.href = item.link;
  link.target = "_blank";
  link.rel = "noopener noreferrer";
  link.textContent = item.title || item.link || "Untitled";
  if (link.href && visitedLinks.has(link.href)) {
    link.classList.add("is-visited");
  }
  link.addEventListener("click", () => {
    if (!link.href) return;
    visitedLinks.add(link.href);
    saveVisitedLinks();
    link.classList.add("is-visited");
  });
  title.appendChild(link);

  const date = document.createElement("div");
  date.className = "item-date";
  date.textContent = formatDate(item.createdat);

  row.appendChild(blog);
  row.appendChild(title);
  row.appendChild(date);
  return row;
}

function renderColumns(items) {
  const isWide = window.matchMedia("(min-width: 1024px)").matches;
  leftColumn.innerHTML = "";
  rightColumn.innerHTML = "";
  emptyState.classList.toggle("hidden", items.length > 0);

  if (isWide) {
    rightColumn.classList.remove("hidden");
    items.forEach((item, index) => {
      const column = index % 2 === 0 ? leftColumn : rightColumn;
      column.appendChild(renderItem(item));
    });
  } else {
    rightColumn.classList.add("hidden");
    items.forEach((item) => leftColumn.appendChild(renderItem(item)));
  }
}

function getPageFromUrl() {
  const params = new URLSearchParams(window.location.search);
  const page = Number(params.get("page"));
  return Number.isFinite(page) && page > 0 ? page : 1;
}

function getSearchFromUrl() {
  const params = new URLSearchParams(window.location.search);
  return (params.get("q") || "").trim();
}

function setPageInUrl(page, search) {
  const params = new URLSearchParams(window.location.search);
  params.set("page", String(page));
  if (search) {
    params.set("q", search);
  } else {
    params.delete("q");
  }
  const nextUrl = `${window.location.pathname}?${params.toString()}`;
  window.history.replaceState({}, "", nextUrl);
}

function updatePager(page, totalPages) {
  const label = `Page ${page} / ${totalPages}`;
  pageIndicator.textContent = label;
  pageIndicatorTop.textContent = label;
  pagePrev.disabled = page <= 1;
  pageNext.disabled = page >= totalPages;
}

async function loadPage(page = 1) {
  try {
    const search = searchInput.value.trim();
    lastUpdated.textContent = "正在读取最新文章...";
    const params = new URLSearchParams({
      page: String(page),
      pageSize: "20",
    });
    if (search) params.set("q", search);
    const response = await fetch(`/api/posts?${params.toString()}`, {
      cache: "no-store",
    });
    if (!response.ok) {
      throw new Error(`Failed to fetch page ${page}`);
    }
    const data = await response.json();
    currentItems = Array.isArray(data.items) ? data.items : [];
    renderColumns(currentItems);

    const totalPages = Number(data.totalPages) || 1;
    updatePager(Number(data.page) || page, totalPages);
    setPageInUrl(Number(data.page) || page, search);

    const latestPost = pickLatestDate(currentItems, "createdat");
    if (latestPost) {
      const timeLabel = formatDate(latestPost);
      lastUpdated.textContent = timeLabel ? `Last update: ${timeLabel}` : "Latest update ready";
    } else {
      lastUpdated.textContent = "No updates yet";
    }
  } catch (error) {
    console.error(error);
    currentItems = [];
    renderColumns(currentItems);
    lastUpdated.textContent = "Failed to load latest updates";
  }
}

window.addEventListener("resize", () => {
  renderColumns(currentItems);
});

pagePrev.addEventListener("click", () => {
  const page = getPageFromUrl();
  if (page > 1) loadPage(page - 1);
});

pageNext.addEventListener("click", () => {
  const page = getPageFromUrl();
  loadPage(page + 1);
});

searchForm.addEventListener("submit", (event) => {
  event.preventDefault();
  loadPage(1);
});

searchClear.addEventListener("click", () => {
  searchInput.value = "";
  loadPage(1);
});

const visitedLinks = loadVisitedLinks();
searchInput.value = getSearchFromUrl();
loadPage(getPageFromUrl());
