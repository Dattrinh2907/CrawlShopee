const ACTIVE_PROFILE_STORAGE_KEY = "spc_active_profile_id";
const WORKSPACE_STORAGE_PREFIX = "spc_ws_v1_";

const DEFAULT_SETTINGS = {
  requests_per_minute: 300,
  best_seller_min_sold: 500,
  new_days: 30,
  niche_min_sold: 10,
  niche_max_sold: 300,
  niche_min_comm: 5.0,
  niche_min_stock: 10,
  high_comm_min: 10.0,
};

const SEGMENT_LABELS = {
  best_seller: "Bán chạy",
  new_product: "Mới",
  niche: "Ngách",
  high_commission: "HH cao",
};

const state = {
  profileId: localStorage.getItem(ACTIVE_PROFILE_STORAGE_KEY) || "",
  deploymentMode: "local",
  workspace: null,
  activeJobControllers: new Map(),
  segments: new Set(),
  page: 0,
  limit: 50,
  totalProducts: 0,
  selectedIds: new Set(),
  productsById: new Map(),
  selectedCatIds: new Set(),
  categories: [],
  jobs: [],
};

function normalizeProfileId(raw) {
  const cleaned = String(raw || "")
    .trim()
    .toLowerCase()
    .replace(/[^a-z0-9_-]+/g, "_")
    .replace(/^_+|_+$/g, "");
  return cleaned || "guest_default";
}

function normalizeGuestInputToId(raw) {
  const cleaned = String(raw || "")
    .trim()
    .toLowerCase()
    .replace(/[^a-z0-9_-]+/g, "_")
    .replace(/^_+|_+$/g, "");
  if (!cleaned) return "guest_default";
  return cleaned.startsWith("guest_") ? cleaned : `guest_${cleaned}`;
}

function profileDisplayName(profileId) {
  const pid = profileId || "guest_default";
  if (!pid.startsWith("guest_")) {
    return `${pid} (Nội bộ)`;
  }
  const slug = pid.replace(/^guest_/, "");
  return slug === "default" ? "Khách" : `Khách: ${slug}`;
}

function createEmptyWorkspace(profileId) {
  return {
    profileId,
    role: profileId.startsWith("guest_") ? "guest" : "internal",
    apiKey: "",
    settings: { ...DEFAULT_SETTINGS },
    categories: [],
    products: [],
    videos: {},
    videoLinks: {},
    jobs: [],
    nextProductId: 1,
    nextJobId: 1,
  };
}

function loadWorkspace(profileId) {
  const pid = normalizeProfileId(profileId);
  try {
    const raw = localStorage.getItem(`${WORKSPACE_STORAGE_PREFIX}${pid}`);
    if (!raw) return createEmptyWorkspace(pid);
    const parsed = JSON.parse(raw);
    const ws = createEmptyWorkspace(pid);
    return {
      ...ws,
      ...parsed,
      profileId: pid,
      settings: { ...DEFAULT_SETTINGS, ...(parsed.settings || {}) },
      categories: Array.isArray(parsed.categories) ? parsed.categories : [],
      products: Array.isArray(parsed.products) ? parsed.products : [],
      videos: parsed.videos && typeof parsed.videos === "object" ? parsed.videos : {},
      videoLinks: parsed.videoLinks && typeof parsed.videoLinks === "object" ? parsed.videoLinks : {},
      jobs: Array.isArray(parsed.jobs) ? parsed.jobs : [],
      nextProductId: Number(parsed.nextProductId || 1),
      nextJobId: Number(parsed.nextJobId || 1),
    };
  } catch {
    return createEmptyWorkspace(pid);
  }
}

function saveWorkspace(ws = state.workspace) {
  if (!ws || !ws.profileId) return;
  try {
    localStorage.setItem(`${WORKSPACE_STORAGE_PREFIX}${ws.profileId}`, JSON.stringify(ws));
  } catch {
    // Ignore quota errors cleanly
  }
}

function isServerless() {
  return state.deploymentMode === "serverless";
}

function maskApiKey(rawKey) {
  const k = String(rawKey || "").trim();
  if (!k) return "";
  if (k.length <= 8) return "*".repeat(k.length);
  return `${k.slice(0, 6)}...${k.slice(-4)}`;
}

function normalizeCtimeSeconds(rawCtime) {
  if (rawCtime === null || rawCtime === undefined) return null;
  const num = Number(rawCtime);
  if (!Number.isFinite(num) || num <= 0) return null;
  return num > 100_000_000_000 ? Math.floor(num / 1000) : Math.floor(num);
}

function classifyProductJS(product, settings) {
  const s = { ...DEFAULT_SETTINGS, ...(settings || {}) };
  const nowTs = Math.floor(Date.now() / 1000);
  const histSold = Math.max(0, Math.floor(Number(product.historical_sold || 0)));
  const comm = Math.max(0, Number(product.comm_percent || 0));
  const stock = Math.max(0, Math.floor(Number(product.stock || 0)));
  const ctime = normalizeCtimeSeconds(product.ctime);

  const tags = [];
  if (histSold >= s.best_seller_min_sold) tags.push("best_seller");
  const isNew = ctime !== null && nowTs - ctime >= 0 && nowTs - ctime <= s.new_days * 86400;
  if (isNew) tags.push("new_product");
  if (histSold >= s.niche_min_sold && histSold <= s.niche_max_sold && comm >= s.niche_min_comm && stock >= s.niche_min_stock) {
    tags.push("niche");
  }
  if (comm >= s.high_comm_min) tags.push("high_commission");

  const commScore = Math.min(40, (comm / 15) * 40);
  let demandScore = 0;
  if (histSold <= 0) {
    demandScore = 0;
  } else if (histSold < s.niche_min_sold) {
    demandScore = (histSold / Math.max(1, s.niche_min_sold)) * 18;
  } else if (histSold <= s.niche_max_sold) {
    const mid = (s.niche_min_sold + s.niche_max_sold) / 2;
    const span = Math.max(1, (s.niche_max_sold - s.niche_min_sold) / 2);
    const closeness = Math.max(0, 1 - Math.abs(histSold - mid) / span);
    demandScore = 25 + 10 * closeness;
  } else {
    demandScore = Math.max(12, 25 - Math.min(13, (histSold - s.niche_max_sold) / 200));
  }
  const stockScore = stock > 0 ? Math.min(15, (stock / 50) * 15) : 0;
  const freshnessScore = isNew ? 10 : 0;
  const nicheScore = Math.round(Math.min(100, commScore + demandScore + stockScore + freshnessScore) * 100) / 100;
  return { tags, niche_score: nicheScore };
}

const COPY_ICON_SVG = '<svg viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="2" stroke-linecap="round" stroke-linejoin="round" aria-hidden="true"><rect x="9" y="9" width="13" height="13" rx="2"/><path d="M5 15H4a2 2 0 0 1-2-2V4a2 2 0 0 1 2-2h9a2 2 0 0 1 2 2v1"/></svg>';
const SORT_ARROWS_SVG = '<svg class="sort-arrows" viewBox="0 0 12 16" fill="none" aria-hidden="true"><path class="arrow-up" d="M6 2L9.5 6H2.5L6 2Z" fill="currentColor"/><path class="arrow-down" d="M6 14L2.5 10H9.5L6 14Z" fill="currentColor"/></svg>';

function syncSortHeaders() {
  const sortBy = document.getElementById("f-sort-by").value;
  const order = document.getElementById("f-order").value;
  const ariaVal = order === "asc" ? "ascending" : "descending";
  for (const btn of document.querySelectorAll("#products-table th .th-sort-btn")) {
    const th = btn.closest("th");
    if (!th) continue;
    const isActive = btn.dataset.sortCol === sortBy;
    th.setAttribute("aria-sort", isActive ? ariaVal : "none");
  }
}

function initSortableHeaders() {
  for (const btn of document.querySelectorAll("#products-table th .th-sort-btn")) {
    if (!btn.querySelector(".sort-arrows")) {
      btn.insertAdjacentHTML("beforeend", SORT_ARROWS_SVG);
    }
  }
  syncSortHeaders();
}

async function copyText(text) {
  if (!text) return false;
  if (navigator.clipboard && window.isSecureContext) {
    try {
      await navigator.clipboard.writeText(text);
      return true;
    } catch {
      // Fall through to execCommand fallback
    }
  }
  const ta = document.createElement("textarea");
  ta.value = text;
  ta.setAttribute("readonly", "");
  ta.style.position = "fixed";
  ta.style.opacity = "0";
  document.body.appendChild(ta);
  ta.select();
  let ok = false;
  try {
    ok = document.execCommand("copy");
  } finally {
    ta.remove();
  }
  return ok;
}

function renderCopyButton(rawUrl, label, shortText = "Sao chép") {
  const safe = safeMediaUrl(rawUrl);
  if (!safe) return "";
  return `<button type="button" class="icon-copy-btn" data-copy-text="${safe}" data-copy-label="${escapeHtml(label)}" title="Sao chép ${escapeHtml(label)}" aria-label="Sao chép ${escapeHtml(label)}">${COPY_ICON_SVG}<span>${escapeHtml(shortText)}</span></button>`;
}

async function handleCopyClick(event) {
  const copyBtn = event.target.closest("[data-copy-text]");
  if (!copyBtn) return false;
  const ok = await copyText(copyBtn.dataset.copyText);
  const label = copyBtn.dataset.copyLabel || "link";
  showToast(ok ? `Đã sao chép ${label}!` : "Không thể sao chép vào clipboard.", !ok);
  return true;
}

function escapeHtml(val) {
  return String(val ?? "")
    .replaceAll("&", "&amp;")
    .replaceAll("<", "&lt;")
    .replaceAll(">", "&gt;")
    .replaceAll('"', "&quot;")
    .replaceAll("'", "&#39;");
}

function safeMediaUrl(url) {
  if (!url || typeof url !== "string") return "";
  const t = url.trim();
  if (t.startsWith("https://") || t.startsWith("http://")) {
    return escapeHtml(t);
  }
  return "";
}

function formatMoney(vnd) {
  if (vnd === null || vnd === undefined || Number.isNaN(Number(vnd))) return "—";
  return `${new Intl.NumberFormat("vi-VN").format(Math.round(Number(vnd)))}đ`;
}

function formatEpochDate(sec) {
  if (!sec) return "—";
  return new Intl.DateTimeFormat("vi-VN", { dateStyle: "short" }).format(new Date(sec * 1000));
}

function formatTimeLocal(isoStr) {
  if (!isoStr) return "—";
  const d = new Date(isoStr);
  if (Number.isNaN(d.getTime())) return isoStr;
  return new Intl.DateTimeFormat("vi-VN", { dateStyle: "short", timeStyle: "short" }).format(d);
}

function showToast(msg, isError = false) {
  const region = document.getElementById("toast-region");
  const el = document.createElement("div");
  el.className = `toast${isError ? " is-error" : ""}`;
  el.textContent = msg;
  region.appendChild(el);
  setTimeout(() => el.remove(), 4200);
}

function buildRequestHeaders(extraHeaders = {}) {
  const headers = { ...(extraHeaders || {}) };
  if (state.profileId) {
    headers["X-Profile-Id"] = state.profileId;
  }
  const apiKey = state.workspace && state.workspace.apiKey ? state.workspace.apiKey.trim() : "";
  if (apiKey) {
    headers["X-API-Key"] = apiKey;
  }
  return headers;
}

async function apiJson(url, options = {}) {
  const mergedOptions = {
    ...options,
    headers: buildRequestHeaders(options.headers),
  };
  const res = await fetch(url, mergedOptions);
  const data = await res.json().catch(() => ({}));
  if (!res.ok) {
    let errMsg = data.message || `HTTP ${res.status}`;
    if (Array.isArray(data.detail)) {
      errMsg = data.detail.map((d) => (d && typeof d === "object" ? d.msg || JSON.stringify(d) : String(d))).join("; ");
    } else if (typeof data.detail === "string" && data.detail) {
      errMsg = data.detail;
    }
    throw new Error(errMsg);
  }
  return data;
}

function setupDialogFallbacks() {
  if (!("closedBy" in HTMLDialogElement.prototype)) {
    for (const dialog of document.querySelectorAll('dialog[closedby="any"]')) {
      let pressedOutside = false;
      const outside = (e) => {
        const r = dialog.getBoundingClientRect();
        return e.clientX < r.left || e.clientX > r.right || e.clientY < r.top || e.clientY > r.bottom;
      };
      dialog.addEventListener("pointerdown", (e) => {
        pressedOutside = outside(e);
      });
      dialog.addEventListener("pointerup", (e) => {
        if (pressedOutside && outside(e)) dialog.close();
      });
    }
  }
}

function confirmAction(message) {
  const dialog = document.getElementById("confirm-dialog");
  document.getElementById("confirm-dialog-message").textContent = message;
  dialog.returnValue = "";
  return new Promise((resolve) => {
    const onClose = () => {
      const ok = dialog.returnValue === "confirm";
      dialog.returnValue = "";
      dialog.removeEventListener("close", onClose);
      resolve(ok);
    };
    dialog.addEventListener("close", onClose);
    dialog.showModal();
  });
}

function switchTab(tab) {
  for (const btn of document.querySelectorAll(".tab-btn")) {
    const active = btn.dataset.tab === tab;
    btn.classList.toggle("is-active", active);
    btn.setAttribute("aria-selected", String(active));
  }
  for (const panel of document.querySelectorAll(".tab-panel")) {
    const active = panel.id === `tab-${tab}`;
    panel.classList.toggle("is-active", active);
    panel.hidden = !active;
  }
  if (tab === "crawler") refreshCrawlJobs();
  if (tab === "explorer") refreshProducts();
}

function buildProductQueryParams({ includePagination = true } = {}) {
  const params = new URLSearchParams();
  if (state.segments.size > 0) params.set("segments", Array.from(state.segments).join(","));
  const map = [
    ["q", "f-q"],
    ["category_text", "f-category-text"],
    ["price_min", "f-price-min"],
    ["price_max", "f-price-max"],
    ["comm_min", "f-comm-min"],
    ["comm_max", "f-comm-max"],
    ["sold_min", "f-sold-min"],
    ["sold_max", "f-sold-max"],
    ["stock_min", "f-stock-min"],
    ["new_within_days", "f-new-days"],
    ["video_views_min", "f-video-views-min"],
    ["has_video", "f-has-video"],
  ];
  for (const [key, elId] of map) {
    const v = document.getElementById(elId).value.trim();
    if (v !== "") params.set(key, v);
  }
  params.set("sort_by", document.getElementById("f-sort-by").value);
  params.set("order", document.getElementById("f-order").value);
  if (includePagination) {
    params.set("limit", String(state.limit));
    params.set("offset", String(state.page * state.limit));
  }
  return params;
}

function updateApiKeyBannerVisibility(hasApiKey) {
  const banner = document.getElementById("api-key-banner");
  if (!banner) return;
  banner.classList.toggle("is-hidden", Boolean(hasApiKey));
}

function updateActiveProfileUI() {
  const badge = document.getElementById("active-profile-badge");
  if (badge) {
    badge.textContent = profileDisplayName(state.profileId || "guest_default");
  }
  for (const btn of document.querySelectorAll("[data-pick-profile]")) {
    btn.classList.toggle("is-active", btn.dataset.pickProfile === state.profileId);
  }
}

function computeWorkspaceStats(ws) {
  const counts = { all: 0, best_seller: 0, new_product: 0, niche: 0, high_commission: 0 };
  let productsWithVideo = 0;
  for (const p of ws.products || []) {
    counts.all += 1;
    const tags = Array.isArray(p.tags) ? p.tags : [];
    for (const seg of ["best_seller", "new_product", "niche", "high_commission"]) {
      if (tags.includes(seg)) counts[seg] += 1;
    }
    if (p.max_video_views !== null && p.max_video_views !== undefined) {
      productsWithVideo += 1;
    }
  }
  return {
    segment_counts: counts,
    products_total: counts.all,
    categories_count: (ws.categories || []).length,
    videos_total: Object.keys(ws.videos || {}).length,
    products_with_video: productsWithVideo,
  };
}

function queryWorkspaceProducts(ws, params, { includePagination = true } = {}) {
  const stats = computeWorkspaceStats(ws);
  const nowTs = Math.floor(Date.now() / 1000);
  const segParam = params.get("segments");
  const reqSegs = segParam ? segParam.split(",").map((s) => s.trim()).filter(Boolean) : [];
  const q = (params.get("q") || "").trim().toLowerCase();
  const catText = (params.get("category_text") || "").trim().toLowerCase();
  const priceMin = params.has("price_min") ? Number(params.get("price_min")) : null;
  const priceMax = params.has("price_max") ? Number(params.get("price_max")) : null;
  const commMin = params.has("comm_min") ? Number(params.get("comm_min")) : null;
  const commMax = params.has("comm_max") ? Number(params.get("comm_max")) : null;
  const soldMin = params.has("sold_min") ? Number(params.get("sold_min")) : null;
  const soldMax = params.has("sold_max") ? Number(params.get("sold_max")) : null;
  const stockMin = params.has("stock_min") ? Number(params.get("stock_min")) : null;
  const newWithinDays = params.has("new_within_days") ? Number(params.get("new_within_days")) : null;
  const videoViewsMin = params.has("video_views_min") ? Number(params.get("video_views_min")) : null;
  const hasVideo = params.get("has_video");
  const sortBy = params.get("sort_by") || "historical_sold";
  const order = (params.get("order") || "desc").toLowerCase() === "asc" ? 1 : -1;

  const filtered = (ws.products || []).filter((p) => {
    const tags = Array.isArray(p.tags) ? p.tags : [];
    if (reqSegs.length && !reqSegs.some((seg) => tags.includes(seg))) return false;
    if (q) {
      const hay = `${p.name || ""} ${p.shop_location || ""} ${p.item_id || ""}`.toLowerCase();
      if (!hay.includes(q)) return false;
    }
    if (catText) {
      const catHay = `${(p.categories || []).join(" > ")} ${p.source_category_name || ""}`.toLowerCase();
      if (!catHay.includes(catText)) return false;
    }
    const price = Number(p.price_vnd || 0);
    if (priceMin !== null && price < priceMin) return false;
    if (priceMax !== null && price > priceMax) return false;
    const comm = Number(p.comm_percent || 0);
    if (commMin !== null && comm < commMin) return false;
    if (commMax !== null && comm > commMax) return false;
    const sold = Number(p.historical_sold || 0);
    if (soldMin !== null && sold < soldMin) return false;
    if (soldMax !== null && sold > soldMax) return false;
    const stock = Number(p.stock || 0);
    if (stockMin !== null && stock < stockMin) return false;
    if (newWithinDays !== null) {
      const ctime = normalizeCtimeSeconds(p.ctime);
      if (!ctime || nowTs - ctime > newWithinDays * 86400) return false;
    }
    const hasVid = p.max_video_views !== null && p.max_video_views !== undefined;
    if (hasVideo === "true" && !hasVid) return false;
    if (hasVideo === "false" && hasVid) return false;
    if (videoViewsMin !== null && Number(p.max_video_views ?? -1) < videoViewsMin) return false;
    return true;
  });

  filtered.sort((a, b) => {
    let va = a[sortBy];
    let vb = b[sortBy];
    if (sortBy === "name" || sortBy === "source_category_name") {
      return String(va || "").localeCompare(String(vb || ""), "vi") * order;
    }
    if (va === null || va === undefined) va = order > 0 ? Number.MAX_SAFE_INTEGER : -1;
    if (vb === null || vb === undefined) vb = order > 0 ? Number.MAX_SAFE_INTEGER : -1;
    if (Number(va) === Number(vb)) return Number(a.id || 0) - Number(b.id || 0);
    return (Number(va) - Number(vb)) * order;
  });

  const total = filtered.length;
  if (!includePagination) {
    return { total, items: filtered, segment_counts: stats.segment_counts };
  }
  const limit = Number(params.get("limit") || state.limit || 50);
  const offset = Number(params.get("offset") || 0);
  return {
    total,
    items: filtered.slice(offset, offset + limit),
    segment_counts: stats.segment_counts,
  };
}

function downloadBlobFile(content, filename, mimeType) {
  const blob = new Blob([content], { type: mimeType });
  const url = URL.createObjectURL(blob);
  const a = document.createElement("a");
  a.href = url;
  a.download = filename;
  document.body.appendChild(a);
  a.click();
  a.remove();
  setTimeout(() => URL.revokeObjectURL(url), 1000);
}

function exportWorkspaceProducts(format) {
  const p = buildProductQueryParams({ includePagination: false });
  if (!isServerless()) {
    p.set("format", format);
    if (state.profileId) p.set("profile", state.profileId);
    window.location.href = `/api/products/export?${p.toString()}`;
    return;
  }
  const result = queryWorkspaceProducts(state.workspace, p, { includePagination: false });
  if (format === "json") {
    downloadBlobFile(
      JSON.stringify({ total: result.total, items: result.items }, null, 2),
      "shopee_products.json",
      "application/json;charset=utf-8"
    );
    return;
  }
  const cols = [
    "shop_id",
    "item_id",
    "name",
    "price_vnd",
    "comm_percent",
    "commission_vnd",
    "historical_sold",
    "monthly_sold",
    "stock",
    "ctime",
    "niche_score",
    "tags",
    "source_category_name",
    "max_video_views",
    "top_video_creator_name",
    "top_video_url",
    "product_url",
  ];
  const csvCell = (val) => {
    const s = Array.isArray(val) ? val.join("|") : String(val ?? "");
    return `"${s.replaceAll('"', '""')}"`;
  };
  const lines = [cols.join(",")];
  for (const item of result.items) {
    lines.push(cols.map((c) => csvCell(item[c])).join(","));
  }
  downloadBlobFile(`\uFEFF${lines.join("\n")}`, "shopee_products.csv", "text/csv;charset=utf-8");
}

async function refreshHealth() {
  try {
    const h = await apiJson("/api/health");
    if (h.deployment_mode) state.deploymentMode = h.deployment_mode;
    const pill = document.getElementById("health-pill");
    const hasKey = isServerless()
      ? Boolean(state.workspace && state.workspace.apiKey && state.workspace.apiKey.trim())
      : Boolean(h.has_api_key);
    pill.textContent = hasKey
      ? isServerless()
        ? "API Key sẵn sàng (Vercel)"
        : "API Key sẵn sàng"
      : "Chưa có API Key";
    pill.className = `pill ${hasKey ? "pill-live" : "pill-paused"}`;
    updateApiKeyBannerVisibility(hasKey);

    if (isServerless() && state.workspace) {
      const stats = computeWorkspaceStats(state.workspace);
      document.getElementById("stat-total-products").textContent = stats.products_total;
      document.getElementById("stat-total-cats").textContent = stats.categories_count;
      document.getElementById("stat-total-videos").textContent = stats.videos_total;
      document.getElementById("stat-products-with-video").textContent = stats.products_with_video;
      updateSegmentCounts(stats.segment_counts);
    } else {
      document.getElementById("stat-total-products").textContent = h.products_total ?? 0;
      document.getElementById("stat-total-cats").textContent = h.categories_count ?? 0;
      document.getElementById("stat-total-videos").textContent = h.videos_total ?? 0;
      document.getElementById("stat-products-with-video").textContent = h.products_with_video ?? 0;
      updateSegmentCounts(h.segment_counts);
    }
  } catch {
    const pill = document.getElementById("health-pill");
    pill.textContent = "Mất kết nối";
    pill.className = "pill pill-failed";
  }
}

function updateSegmentCounts(counts) {
  if (!counts) return;
  for (const k of ["all", "best_seller", "new_product", "niche", "high_commission"]) {
    const el = document.getElementById(`seg-${k}`);
    if (el) el.textContent = counts[k] ?? 0;
  }
}

function syncCheckAllHeader(items) {
  const headerCb = document.getElementById("check-all-products");
  if (!headerCb) return;
  if (!items || !items.length) {
    headerCb.checked = false;
    return;
  }
  headerCb.checked = items.every((p) => state.selectedIds.has(p.id));
}

async function refreshProducts() {
  syncSortHeaders();
  let params = buildProductQueryParams({ includePagination: true });
  let data = isServerless() && state.workspace
    ? queryWorkspaceProducts(state.workspace, params, { includePagination: true })
    : await apiJson(`/api/products?${params.toString()}`);
  state.totalProducts = data.total || 0;
  if (state.page > 0 && state.page * state.limit >= state.totalProducts) {
    state.page = Math.max(0, Math.ceil(state.totalProducts / state.limit) - 1);
    params = buildProductQueryParams({ includePagination: true });
    data = isServerless() && state.workspace
      ? queryWorkspaceProducts(state.workspace, params, { includePagination: true })
      : await apiJson(`/api/products?${params.toString()}`);
    state.totalProducts = data.total || 0;
  }
  updateSegmentCounts(data.segment_counts);
  document.getElementById("products-matched-total").textContent = state.totalProducts;
  document.getElementById("page-indicator").textContent = `Trang ${state.page + 1} / ${Math.max(1, Math.ceil(state.totalProducts / state.limit))}`;
  document.getElementById("btn-prev-page").disabled = state.page <= 0;
  document.getElementById("btn-next-page").disabled = (state.page + 1) * state.limit >= state.totalProducts;

  const tbody = document.getElementById("products-tbody");
  const items = data.items || [];
  for (const p of items) {
    state.productsById.set(p.id, p);
  }
  syncCheckAllHeader(items);
  if (!items.length) {
    tbody.innerHTML = '<tr><td colspan="10" class="muted">Chưa có sản phẩm nào khớp bộ lọc. Hãy sang tab "Cào dữ liệu" để cào sản phẩm mới.</td></tr>';
    return;
  }
  tbody.innerHTML = items
    .map((p) => {
      const img = safeMediaUrl(p.image_url);
      const url = safeMediaUrl(p.product_url) || "#";
      const tagsHtml = (p.tags || [])
        .map((t) => `<span class="pill pill-${escapeHtml(t)}">${escapeHtml(SEGMENT_LABELS[t] || t)}</span>`)
        .join("");
      const cats = (p.categories && p.categories.length) ? p.categories.join(" > ") : (p.source_category_name || "—");
      const checked = state.selectedIds.has(p.id) ? "checked" : "";
      const hasVideo = p.max_video_views !== null && p.max_video_views !== undefined;
      const topVideoUrl = safeMediaUrl(p.top_video_url);
      const videoCellHtml = hasVideo
        ? `<div class="video-stat-cell">
             <strong>${new Intl.NumberFormat("vi-VN").format(p.max_video_views)} view</strong>
             <div class="muted">${escapeHtml(p.top_video_creator_name || "Creator")} · ${p.sampled_video_count || 1} video</div>
             <div class="row-gap">
               <button type="button" class="btn btn-link" data-product-videos="${p.id}">Xem (${p.sampled_video_count || 1})</button>
               ${topVideoUrl ? `<a class="btn btn-link" href="${topVideoUrl}" target="_blank" rel="noopener">MP4</a>` : ""}
               ${renderCopyButton(p.top_video_url, "link video MP4", "Copy")}
             </div>
           </div>`
        : '<span class="muted">Chưa có trong tập quét</span>';
      return `
        <tr>
          <td><input type="checkbox" data-select-product="${p.id}" ${checked}></td>
          <td>
            <div class="prod-cell">
              ${img ? `<img src="${img}" alt="">` : ""}
              <div>
                <a class="prod-name" href="${url}" target="_blank" rel="noopener">${escapeHtml(p.name)}</a>
                <div class="row-gap mt-xs">
                  <span class="muted">ID: ${p.item_id}${p.shop_location ? ` · ${escapeHtml(p.shop_location)}` : ""}</span>
                  ${renderCopyButton(p.product_url, "link sản phẩm", "Copy link")}
                </div>
              </div>
            </div>
          </td>
          <td>${videoCellHtml}</td>
          <td><strong>${formatMoney(p.price_vnd)}</strong></td>
          <td><strong>${Number(p.comm_percent || 0).toFixed(1)}%</strong></td>
          <td>${new Intl.NumberFormat("vi-VN").format(p.historical_sold || 0)}</td>
          <td>${new Intl.NumberFormat("vi-VN").format(p.stock || 0)}</td>
          <td>${escapeHtml(formatEpochDate(p.ctime))}</td>
          <td>
            <strong>${Number(p.niche_score || 0).toFixed(1)}</strong>
            <div class="tag-row">${tagsHtml}</div>
          </td>
          <td>${escapeHtml(cats)}</td>
        </tr>
      `;
    })
    .join("");
}

function updateSelectedCount() {
  const count = state.selectedIds.size;
  document.getElementById("selected-count").textContent = count;
  for (const el of document.querySelectorAll("[data-selected-count]")) {
    el.textContent = count;
  }
}

async function copySelectedUrls(kind) {
  if (!state.selectedIds.size) {
    return showToast("Hãy tick chọn ít nhất 1 sản phẩm.", true);
  }
  const urls = [];
  for (const id of state.selectedIds) {
    const p = state.productsById.get(id);
    if (!p) continue;
    const raw = kind === "video" ? p.top_video_url : p.product_url;
    if (raw && typeof raw === "string" && raw.trim()) {
      urls.push(raw.trim());
    }
  }
  if (!urls.length) {
    return showToast(
      kind === "video"
        ? "Các sản phẩm đã chọn chưa có link video creator."
        : "Không tìm thấy link sản phẩm hợp lệ để sao chép.",
      true
    );
  }
  const ok = await copyText(urls.join("\n"));
  if (ok) {
    showToast(`Đã sao chép ${urls.length} link ${kind === "video" ? "video MP4" : "sản phẩm"}!`);
  } else {
    showToast("Trình duyệt không cho phép truy cập clipboard.", true);
  }
}

// --- Categories & Crawl Jobs ---

async function refreshCategories() {
  if (isServerless() && state.workspace) {
    if (!state.workspace.categories.length) {
      try {
        const data = await apiJson("/api/categories");
        if (data.categories && data.categories.length) {
          state.workspace.categories = data.categories;
          saveWorkspace();
        }
      } catch {
        // Empty until user clicks Sync
      }
    }
    state.categories = state.workspace.categories || [];
    renderCategoryTree();
    return;
  }
  const data = await apiJson("/api/categories");
  state.categories = data.categories || [];
  renderCategoryTree();
}

function renderCategoryTree() {
  const filterText = document.getElementById("c-cat-filter").value.trim().toLowerCase();
  const box = document.getElementById("category-tree-box");
  if (!state.categories.length) {
    box.innerHTML = '<p class="muted">Chưa có danh mục. Bấm "Đồng bộ ngành hàng" ở góc phải.</p>';
    return;
  }
  const html = state.categories
    .map((root) => {
      const children = (root.children || []).filter(
        (c) => !filterText || c.display_name.toLowerCase().includes(filterText) || root.display_name.toLowerCase().includes(filterText)
      );
      const rootMatches = !filterText || root.display_name.toLowerCase().includes(filterText) || children.length > 0;
      if (!rootMatches) return "";
      const childrenHtml = children
        .map(
          (c) =>
            `<label class="check-inline"><input type="checkbox" name="crawl-catid" value="${c.catid}" ${state.selectedCatIds.has(c.catid) ? "checked" : ""}> ${escapeHtml(c.display_name)}</label>`
        )
        .join("");
      return `
        <div class="cat-root">
          <label class="check-inline"><strong><input type="checkbox" name="crawl-catid" value="${root.catid}" ${state.selectedCatIds.has(root.catid) ? "checked" : ""}> ${escapeHtml(root.display_name)}</strong></label>
          ${childrenHtml ? `<div class="cat-children">${childrenHtml}</div>` : ""}
        </div>
      `;
    })
    .join("");
  box.innerHTML = html || '<p class="muted">Không tìm thấy ngành hàng phù hợp.</p>';
  document.getElementById("selected-cats-count").textContent = state.selectedCatIds.size;
}

const liveRateTracker = new Map();

function updateLiveCrawlBar(jobs) {
  const bar = document.getElementById("live-crawl-bar");
  if (!bar) return;
  const running = (jobs || []).filter((j) => j.status === "running");
  if (!running.length) {
    bar.classList.add("is-hidden");
    liveRateTracker.clear();
    return;
  }
  const now = Date.now();
  let saved = 0;
  let found = 0;
  let done = 0;
  let total = 0;
  for (const j of running) {
    saved += Number(j.items_saved || 0);
    found += Number(j.items_found || 0);
    done += Number(j.completed_targets || 0);
    total += Number(j.total_targets || 0);
    if (!liveRateTracker.has(j.id)) {
      liveRateTracker.set(j.id, { t0: now, base: Number(j.items_saved || 0) });
    }
  }
  let rate = 0;
  for (const j of running) {
    const tr = liveRateTracker.get(j.id);
    const minutes = (now - tr.t0) / 60000;
    if (minutes > 0.05) rate += Math.max(0, Number(j.items_saved || 0) - tr.base) / minutes;
  }
  const nf = new Intl.NumberFormat("vi-VN");
  document.getElementById("live-crawl-title").textContent =
    running.length > 1 ? `Đang chạy ${running.length} tác vụ` : `Đang cào: ${running[0].name}`;
  document.getElementById("live-saved").textContent = nf.format(saved);
  document.getElementById("live-found").textContent = nf.format(found);
  document.getElementById("live-targets").textContent = `${done}/${total}`;
  document.getElementById("live-rate").textContent = nf.format(Math.round(rate));
  bar.classList.remove("is-hidden");
}

async function refreshCrawlJobs() {
  if (isServerless() && state.workspace) {
    state.jobs = [...(state.workspace.jobs || [])].sort((a, b) => Number(b.id) - Number(a.id));
  } else {
    const data = await apiJson("/api/crawl-jobs");
    state.jobs = data.jobs || [];
  }
  updateLiveCrawlBar(state.jobs);
  const tbody = document.getElementById("crawl-jobs-tbody");
  if (!state.jobs.length) {
    tbody.innerHTML = '<tr><td colspan="5" class="muted">Chưa có tác vụ cào nào.</td></tr>';
    return;
  }
  tbody.innerHTML = state.jobs
    .map((j) => {
      const btns = [`<button type="button" class="btn btn-secondary btn-sm" data-job-logs="${j.id}">Log</button>`];
      if (j.status === "pending" || j.status === "running") {
        btns.push(`<button type="button" class="btn btn-secondary btn-sm" data-job-pause="${j.id}">Tạm dừng</button>`);
      }
      if (j.status === "paused" || j.status === "failed") {
        btns.push(`<button type="button" class="btn btn-primary btn-sm" data-job-resume="${j.id}">Tiếp tục</button>`);
      }
      if (j.status === "pending" || j.status === "running" || j.status === "paused") {
        btns.push(`<button type="button" class="btn btn-ghost btn-sm" data-job-cancel="${j.id}">Huỷ</button>`);
      }
      if (j.status !== "running") {
        btns.push(`<button type="button" class="btn btn-ghost btn-sm" data-job-delete="${j.id}">Xoá</button>`);
      }
      return `
        <tr>
          <td>
            <strong>#${j.id} · ${escapeHtml(j.name)}</strong>
            <div class="muted">${escapeHtml(j.mode)} · ${escapeHtml(formatTimeLocal(j.created_at))}</div>
            ${j.error_message ? `<div class="muted" style="color:var(--danger)">${escapeHtml(j.error_message)}</div>` : ""}
          </td>
          <td>${j.completed_targets}/${j.total_targets}</td>
          <td>${j.items_saved} (tìm thấy ${j.items_found})</td>
          <td><span class="pill pill-${escapeHtml(j.status)}">${escapeHtml(j.status)}</span></td>
          <td><div class="row-gap" style="flex-wrap:wrap">${btns.join("")}</div></td>
        </tr>
      `;
    })
    .join("");
}

async function openJobLogs(jobId) {
  let job;
  let logs;
  if (isServerless() && state.workspace) {
    job = (state.workspace.jobs || []).find((j) => Number(j.id) === Number(jobId));
    if (!job) throw new Error("Không tìm thấy tác vụ.");
    logs = job.logs || [];
  } else {
    const data = await apiJson(`/api/crawl-jobs/${jobId}/logs`);
    job = data.job;
    logs = data.logs || [];
  }
  document.getElementById("logs-dialog-title").textContent = `Nhật ký Tác vụ #${job.id} (${job.status})`;
  const body = document.getElementById("logs-dialog-body");
  const errNote = job.error_message ? `<p class="muted" style="color:var(--danger)">${escapeHtml(job.error_message)}</p>` : "";
  body.innerHTML = errNote + (logs.length
    ? logs.map((l) => `<div class="log-line">[${escapeHtml(formatTimeLocal(l.created_at))}] <strong>${escapeHtml(l.level)}</strong> ${escapeHtml(l.message)}</div>`).join("")
    : '<p class="muted">Chưa có log nào.</p>');
  document.getElementById("logs-dialog").showModal();
}

async function openProductVideos(productId) {
  let product = {};
  let videos = [];
  if (isServerless() && state.workspace) {
    product = (state.workspace.products || []).find((p) => Number(p.id) === Number(productId)) || {};
    const key = product.shop_id && product.item_id ? `${product.shop_id}_${product.item_id}` : "";
    const postIds = (key && state.workspace.videoLinks[key]) || [];
    videos = postIds
      .map((pid) => state.workspace.videos[pid])
      .filter(Boolean)
      .sort((a, b) => Number(b.views || 0) - Number(a.views || 0));
  } else {
    const data = await apiJson(`/api/products/${productId}/videos`);
    product = data.product || {};
    videos = data.videos || [];
  }
  document.getElementById("product-videos-title").textContent = `Video Creator gắn SP: ${product.name || productId}`;
  const body = document.getElementById("product-videos-body");
  if (!videos.length) {
    body.innerHTML = '<p class="muted">Chưa có video creator nào khớp sản phẩm này trong tập quét.</p>';
  } else {
    body.innerHTML = videos
      .map((v) => {
        const cover = safeMediaUrl(v.cover_url);
        const mp4 = safeMediaUrl(v.video_url);
        return `
          <div class="video-card">
            ${cover ? `<img class="video-thumb" src="${cover}" alt="">` : ""}
            <div style="flex:1;min-width:0">
              <div><strong>${new Intl.NumberFormat("vi-VN").format(v.views || 0)} view</strong> · ${escapeHtml(v.creator_display)} <span class="muted">(UID: ${v.user_id || "—"})</span></div>
              <div class="muted">Thích: ${new Intl.NumberFormat("vi-VN").format(v.likes || 0)} · Bình luận: ${new Intl.NumberFormat("vi-VN").format(v.comments || 0)} · Nguồn: ${escapeHtml(v.source_type || "timeline")}</div>
              ${v.caption ? `<div style="margin-top:0.25rem;word-break:break-word">${escapeHtml(v.caption)}</div>` : ""}
              <div class="row-gap mt-xs">
                <span class="muted">post_id: <code>${escapeHtml(v.post_id)}</code></span>
                ${mp4 ? `<a class="btn btn-secondary btn-sm" href="${mp4}" target="_blank" rel="noopener">Mở MP4 không logo</a>` : ""}
                ${renderCopyButton(v.video_url, "link video MP4", "Sao chép link MP4")}
              </div>
            </div>
          </div>
        `;
      })
      .join("");
  }
  document.getElementById("product-videos-dialog").showModal();
}

// --- Settings & Serverless Workspace Engine ---

async function refreshSettings() {
  if (isServerless() && state.workspace) {
    const s = { ...DEFAULT_SETTINGS, ...(state.workspace.settings || {}) };
    const k = (state.workspace.apiKey || "").trim();
    document.getElementById("s-key-status").textContent = k
      ? `Key riêng của ${profileDisplayName(state.profileId)}: ${maskApiKey(k)}`
      : "Chưa cấu hình API Key riêng (bắt buộc trên Vercel)";
    document.getElementById("s-rpm").value = s.requests_per_minute;
    document.getElementById("s-best-sold").value = s.best_seller_min_sold;
    document.getElementById("s-new-days").value = s.new_days;
    document.getElementById("s-niche-min-sold").value = s.niche_min_sold;
    document.getElementById("s-niche-max-sold").value = s.niche_max_sold;
    document.getElementById("s-niche-min-comm").value = s.niche_min_comm;
    document.getElementById("s-niche-min-stock").value = s.niche_min_stock;
    document.getElementById("s-high-comm").value = s.high_comm_min;
    return;
  }
  const data = await apiJson("/api/settings");
  const s = data.settings;
  document.getElementById("s-key-status").textContent = s.has_custom_api_key
    ? `Key lưu riêng (${profileDisplayName(state.profileId)}): ${s.api_key_masked}`
    : s.has_effective_api_key
      ? "Đang dùng SHOPEE_API_KEY từ .env"
      : "Chưa cấu hình API Key";
  document.getElementById("s-rpm").value = s.requests_per_minute;
  document.getElementById("s-best-sold").value = s.best_seller_min_sold;
  document.getElementById("s-new-days").value = s.new_days;
  document.getElementById("s-niche-min-sold").value = s.niche_min_sold;
  document.getElementById("s-niche-max-sold").value = s.niche_max_sold;
  document.getElementById("s-niche-min-comm").value = s.niche_min_comm;
  document.getElementById("s-niche-min-stock").value = s.niche_min_stock;
  document.getElementById("s-high-comm").value = s.high_comm_min;
}

function reclassifyWorkspaceProducts(ws) {
  let count = 0;
  for (const p of ws.products || []) {
    const res = classifyProductJS(p, ws.settings);
    p.tags = res.tags;
    p.niche_score = res.niche_score;
    count += 1;
  }
  return count;
}

function recomputeWorkspaceVideoStats(ws) {
  for (const p of ws.products || []) {
    const key = `${p.shop_id}_${p.item_id}`;
    const linkedIds = ws.videoLinks[key] || [];
    if (!linkedIds.length) continue;
    const vids = linkedIds.map((pid) => ws.videos[pid]).filter(Boolean);
    if (!vids.length) continue;
    vids.sort((a, b) => Number(b.views || 0) - Number(a.views || 0));
    const top = vids[0];
    p.max_video_views = Number(top.views || 0);
    p.top_video_url = top.video_url || "";
    p.top_video_creator_name = top.creator_display || "";
    p.sampled_video_count = vids.length;
  }
}

function mergeItemsIntoWorkspace(ws, rawItems) {
  const indexByKey = new Map();
  ws.products.forEach((p, idx) => indexByKey.set(`${p.shop_id}_${p.item_id}`, idx));
  let saved = 0;
  for (const raw of rawItems || []) {
    const key = `${raw.shop_id}_${raw.item_id}`;
    const cls = classifyProductJS(raw, ws.settings);
    const existingIdx = indexByKey.get(key);
    if (existingIdx !== undefined) {
      const prev = ws.products[existingIdx];
      ws.products[existingIdx] = {
        ...prev,
        ...raw,
        id: prev.id,
        categories: raw.categories && raw.categories.length ? raw.categories : prev.categories || [],
        source_category_name: raw.source_category_name || prev.source_category_name || "",
        tags: cls.tags,
        niche_score: cls.niche_score,
        max_video_views: prev.max_video_views ?? null,
        top_video_url: prev.top_video_url ?? null,
        top_video_creator_name: prev.top_video_creator_name ?? null,
        sampled_video_count: prev.sampled_video_count ?? 0,
      };
    } else {
      const rec = {
        ...raw,
        id: ws.nextProductId++,
        categories: raw.categories || [],
        tags: cls.tags,
        niche_score: cls.niche_score,
        max_video_views: null,
        top_video_url: null,
        top_video_creator_name: null,
        sampled_video_count: 0,
      };
      indexByKey.set(key, ws.products.length);
      ws.products.push(rec);
    }
    saved += 1;
  }
  recomputeWorkspaceVideoStats(ws);
  return saved;
}

function linkVideosIntoWorkspace(ws, videosList) {
  const byShopItem = new Map();
  const byItemId = new Map();
  for (const p of ws.products) {
    byShopItem.set(`${p.shop_id}_${p.item_id}`, p);
    if (!byItemId.has(String(p.item_id))) byItemId.set(String(p.item_id), []);
    byItemId.get(String(p.item_id)).push(p);
  }
  let matchedCount = 0;
  for (const v of videosList || []) {
    if (!v || !v.post_id) continue;
    ws.videos[v.post_id] = v;
    for (const ref of v.items || []) {
      const exactKey = `${ref.shop_id}_${ref.item_id}`;
      const matched = [];
      if (byShopItem.has(exactKey)) {
        matched.push(byShopItem.get(exactKey));
      } else if (byItemId.has(String(ref.item_id))) {
        matched.push(...byItemId.get(String(ref.item_id)));
      }
      for (const p of matched) {
        const k = `${p.shop_id}_${p.item_id}`;
        if (!ws.videoLinks[k]) ws.videoLinks[k] = [];
        if (!ws.videoLinks[k].includes(v.post_id)) {
          ws.videoLinks[k].push(v.post_id);
          matchedCount += 1;
        }
      }
    }
  }
  recomputeWorkspaceVideoStats(ws);
  return matchedCount;
}

function appendJobLog(job, level, message) {
  job.logs = job.logs || [];
  job.logs.push({
    level,
    message,
    created_at: new Date().toISOString(),
  });
  if (job.logs.length > 200) job.logs = job.logs.slice(-200);
}

function buildCategoryLookup(categories) {
  const map = new Map();
  for (const root of categories || []) {
    map.set(Number(root.catid), root);
    for (const c of root.children || []) {
      map.set(Number(c.catid), c);
    }
  }
  return map;
}

function buildServerlessTargets(payload, categories) {
  if (payload.mode === "keywords") {
    return (payload.keywords || []).map((kw) => ({ type: "keyword", keyword: kw }));
  }
  if (payload.mode === "video_index") {
    const targets = [];
    if (payload.include_timeline !== false) targets.push({ type: "video", kind: "timeline" });
    for (const tag of payload.hashtags || []) {
      targets.push({ type: "video", kind: "hashtag", hashtag: tag });
    }
    if ((payload.creator_user_ids || []).length) {
      const uids = payload.creator_user_ids;
      for (let i = 0; i < uids.length; i += 5) {
        targets.push({ type: "video", kind: "creator_batch", user_ids: uids.slice(i, i + 5) });
      }
    }
    return targets;
  }
  const catMap = buildCategoryLookup(categories);
  const seen = new Set();
  const targets = [];
  const addCat = (cat) => {
    if (!cat || seen.has(Number(cat.catid))) return;
    seen.add(Number(cat.catid));
    const catLabel = cat.display_name || cat.name || String(cat.catid);
    targets.push({
      type: "category",
      catid: Number(cat.catid),
      cat_name: catLabel,
      keyword: catLabel,
    });
  };
  if (payload.mode === "all_categories") {
    for (const root of categories || []) {
      if (payload.include_subcategories && root.children && root.children.length) {
        for (const c of root.children) addCat(c);
      } else {
        addCat(root);
      }
    }
    return targets;
  }
  for (const cid of payload.catids || []) {
    const cat = catMap.get(Number(cid));
    if (!cat) continue;
    if (payload.include_subcategories && cat.children && cat.children.length) {
      for (const c of cat.children) addCat(c);
    } else {
      addCat(cat);
    }
  }
  return targets;
}

function sleepWithAbort(ms, signal) {
  if (ms <= 0) return Promise.resolve();
  return new Promise((resolve) => {
    const timer = setTimeout(resolve, ms);
    if (signal) {
      signal.addEventListener(
        "abort",
        () => {
          clearTimeout(timer);
          resolve();
        },
        { once: true }
      );
    }
  });
}

async function apiJsonWithRetry(url, options, signal, onRetryLog) {
  let attempt = 0;
  while (true) {
    try {
      return await apiJson(url, options);
    } catch (err) {
      if (signal && signal.aborted) throw err;
      const msg = String(err?.message || "");
      const is429 = msg.includes("429") || msg.toLowerCase().includes("rate limit");
      const isTransient5xx = msg.includes("HTTP 504") || msg.includes("HTTP 502") || msg.includes("HTTP 503");
      if (is429 && attempt < 3) {
        attempt += 1;
        if (onRetryLog) onRetryLog(`Gặp giới hạn tốc độ (429), tạm nghỉ 20s rồi thử lại (lần ${attempt}/3)...`);
        await sleepWithAbort(20_000, signal);
        if (signal && signal.aborted) throw err;
        continue;
      }
      if (isTransient5xx && attempt < 2) {
        attempt += 1;
        if (onRetryLog) onRetryLog(`Server phản hồi chậm (${msg}), thử lại sau 2.5s...`);
        await sleepWithAbort(2_500, signal);
        if (signal && signal.aborted) throw err;
        continue;
      }
      throw err;
    }
  }
}

async function runServerlessJob(jobId) {
  const ws = state.workspace;
  if (!ws) return;
  const job = (ws.jobs || []).find((j) => Number(j.id) === Number(jobId));
  if (!job) return;
  if (!(ws.apiKey || "").trim()) {
    job.status = "failed";
    job.error_message = "Chưa nhập ChoCode API Key cho tài khoản hiện tại.";
    appendJobLog(job, "ERROR", job.error_message);
    saveWorkspace(ws);
    await refreshCrawlJobs();
    return;
  }

  const controller = new AbortController();
  const runKey = `${ws.profileId}:${job.id}`;
  state.activeJobControllers.set(runKey, controller);
  job.status = "running";
  job.error_message = "";
  saveWorkspace(ws);
  await refreshCrawlJobs();

  const delayMs = Math.max(0, Math.round(60_000 / Math.max(1, Number(ws.settings?.requests_per_minute || 8))));
  let stepCalled = 0;

  try {
    if (job.mode === "enrich_selected") {
      const pairs = job.enrich_pairs || [];
      const batchSize = 5;
      for (let idx = job.cursor_idx || 0; idx < pairs.length; idx += batchSize) {
        if (controller.signal.aborted || state.workspace !== ws || job.status !== "running") break;
        if (stepCalled > 0) await sleepWithAbort(delayMs, controller.signal);
        if (controller.signal.aborted || job.status !== "running") break;
        const batch = pairs.slice(idx, idx + batchSize);
        const res = await apiJson("/api/products/detail-step", {
          method: "POST",
          headers: { "Content-Type": "application/json" },
          body: JSON.stringify({ items: batch }),
          signal: controller.signal,
        });
        stepCalled += 1;
        const saved = mergeItemsIntoWorkspace(ws, res.items || []);
        job.items_found += (res.items || []).length;
        job.items_saved += saved;
        job.completed_targets = Math.min(job.total_targets, idx + batch.length);
        job.cursor_idx = idx + batch.length;
        appendJobLog(job, "INFO", `Đã làm giàu lô ${job.completed_targets}/${job.total_targets} SP (lưu ${saved}).`);
        saveWorkspace(ws);
        await Promise.all([refreshCrawlJobs(), refreshProducts(), refreshHealth()]);
      }
    } else {
      const targets = job.targets || [];
      const preFilter = job.pre_filter || {};
      const maxItems = Number(preFilter.max_items || 0);
      const pagesPerTarget = maxItems > 0 ? 5000 : Math.max(1, Number(job.pages_per_target || 1));
      const quotaReached = () => maxItems > 0 && Number(job.items_saved || 0) >= maxItems;
      const crawlSource = preFilter.crawl_source || "unisearch";
      const enrichAffiliate = Boolean(preFilter.enrich_affiliate || crawlSource === "affiliate_clip");

      for (let tIdx = job.target_idx || 0; tIdx < targets.length; tIdx += 1) {
        if (controller.signal.aborted || state.workspace !== ws || job.status !== "running" || quotaReached()) break;
        const target = targets[tIdx];
        if (!job.target_cursor) {
          job.target_cursor = { cursor: "0", offset: 0, pageNo: 1, pageContext: "" };
        }
        const startPage = job.page_idx || 0;
        let finishedTarget = true;

        for (let pIdx = startPage; pIdx < pagesPerTarget; pIdx += 1) {
          if (controller.signal.aborted || state.workspace !== ws || job.status !== "running") {
            finishedTarget = false;
            break;
          }
          if (quotaReached()) break;
          if (stepCalled > 0) await sleepWithAbort(delayMs, controller.signal);
          if (controller.signal.aborted || state.workspace !== ws || job.status !== "running") {
            finishedTarget = false;
            break;
          }

          if (target.type === "video") {
            const res = await apiJson("/api/video-index/step", {
              method: "POST",
              headers: { "Content-Type": "application/json" },
              body: JSON.stringify({
                kind: target.kind,
                hashtag: target.hashtag || "",
                user_ids: target.user_ids || [],
                page_no: job.target_cursor.pageNo || 1,
                page_context: typeof job.target_cursor.pageContext === "string" ? job.target_cursor.pageContext : "",
              }),
              signal: controller.signal,
            });
            stepCalled += 1;
            const vids = res.videos || [];
            const matched = linkVideosIntoWorkspace(ws, vids);
            job.items_found += vids.length;
            job.items_saved += matched;
            job.target_cursor.pageContext = typeof res.next_page_context === "string" ? res.next_page_context : "";
            job.target_cursor.pageNo = res.next_page_no || (pIdx + 2);
            job.page_idx = pIdx + 1;
            appendJobLog(
              job,
              "INFO",
              `Video [${target.kind}${target.hashtag ? ` #${target.hashtag}` : ""}] trang ${pIdx + 1}: +${vids.length} video, khớp ${matched} SP.`
            );
            saveWorkspace(ws);
            await Promise.all([refreshCrawlJobs(), refreshProducts(), refreshHealth()]);
            if (!res.has_more) break;
          } else {
            const res = await apiJsonWithRetry(
              "/api/crawl/step",
              {
                method: "POST",
                headers: { "Content-Type": "application/json" },
                body: JSON.stringify({
                  keyword: target.keyword || target.cat_name || "",
                  catid: target.catid ?? null,
                  cat_name: target.cat_name || null,
                  cursor: job.target_cursor.cursor || "0",
                  offset: job.target_cursor.offset || 0,
                  crawl_source: crawlSource,
                  enrich_affiliate: false,
                  enrich_detail: false,
                  pre_filter: preFilter,
                  is_first_page: pIdx === 0,
                }),
                signal: controller.signal,
              },
              controller.signal,
              (msg) => {
                appendJobLog(job, "INFO", msg);
                saveWorkspace(ws);
              }
            );
            stepCalled += 1;
            let items = res.items || [];
            if (enrichAffiliate && items.length) {
              const enrichedAll = [];
              for (let a = 0; a < items.length; a += 20) {
                if (controller.signal.aborted || state.workspace !== ws || job.status !== "running") break;
                await sleepWithAbort(delayMs, controller.signal);
                if (controller.signal.aborted || state.workspace !== ws || job.status !== "running") break;
                const chunk = items.slice(a, a + 20);
                const aff = await apiJsonWithRetry(
                  "/api/products/affiliate-step",
                  {
                    method: "POST",
                    headers: { "Content-Type": "application/json" },
                    body: JSON.stringify({ items: chunk }),
                    signal: controller.signal,
                  },
                  controller.signal,
                  (msg) => {
                    appendJobLog(job, "INFO", msg);
                    saveWorkspace(ws);
                  }
                );
                if (aff.items && aff.items.length) enrichedAll.push(...aff.items);
              }
              if (enrichedAll.length) items = enrichedAll;
            }
            if (job.enrich_detail && items.length) {
              for (let b = 0; b < items.length; b += 5) {
                if (controller.signal.aborted || state.workspace !== ws || job.status !== "running") break;
                await sleepWithAbort(delayMs, controller.signal);
                if (controller.signal.aborted || state.workspace !== ws || job.status !== "running") break;
                const chunk = items.slice(b, b + 5).map((it) => ({ shop_id: it.shop_id, item_id: it.item_id }));
                const det = await apiJsonWithRetry(
                  "/api/products/detail-step",
                  {
                    method: "POST",
                    headers: { "Content-Type": "application/json" },
                    body: JSON.stringify({ items: chunk }),
                    signal: controller.signal,
                  },
                  controller.signal,
                  (msg) => {
                    appendJobLog(job, "INFO", msg);
                    saveWorkspace(ws);
                  }
                );
                mergeItemsIntoWorkspace(ws, det.items || []);
              }
            }
            const saved = mergeItemsIntoWorkspace(ws, items);
            job.items_found += Number(res.found || items.length);
            job.items_saved += saved;
            job.target_cursor.cursor = res.next_cursor ?? "0";
            job.target_cursor.offset = res.next_offset ?? ((job.target_cursor.offset || 0) + Number(res.found || 0));
            job.page_idx = pIdx + 1;
            const targetLabel = target.cat_name || target.keyword || "Target";
            appendJobLog(job, "INFO", `[${targetLabel}] trang ${pIdx + 1}: tìm thấy ${res.found || 0}, lưu ${saved}.`);
            saveWorkspace(ws);
            await Promise.all([refreshCrawlJobs(), refreshProducts(), refreshHealth()]);
            if (!res.has_more) break;
          }
        }
        if (finishedTarget && job.status === "running") {
          job.completed_targets = tIdx + 1;
          job.target_idx = tIdx + 1;
          job.page_idx = 0;
          job.target_cursor = null;
          saveWorkspace(ws);
        }
      }
    }

    if (job.status === "running") {
      job.status = "completed";
      appendJobLog(job, "INFO", `Hoàn tất tác vụ #${job.id}: lưu ${job.items_saved} mục.`);
    }
  } catch (err) {
    if (err.name === "AbortError" || job.status === "paused" || job.status === "cancelled") {
      // Stopped cleanly by user
    } else {
      job.status = "failed";
      job.error_message = err.message;
      appendJobLog(job, "ERROR", err.message);
    }
  } finally {
    state.activeJobControllers.delete(runKey);
    saveWorkspace(ws);
    await Promise.all([refreshCrawlJobs(), refreshProducts(), refreshHealth()]);
  }
}

function pauseActiveServerlessRunsForProfile(profileId) {
  for (const [runKey, ctrl] of state.activeJobControllers.entries()) {
    if (runKey.startsWith(`${profileId}:`)) {
      const jid = Number(runKey.split(":")[1]);
      const ws = state.workspace;
      if (ws && ws.profileId === profileId) {
        const j = (ws.jobs || []).find((x) => Number(x.id) === jid);
        if (j && j.status === "running") {
          j.status = "paused";
          appendJobLog(j, "INFO", "Tạm dừng do chuyển tài khoản.");
        }
        saveWorkspace(ws);
      }
      ctrl.abort();
      state.activeJobControllers.delete(runKey);
    }
  }
}

async function selectProfile(rawProfileId, { apiKey = "", closeModal = true, silent = false } = {}) {
  const newId = normalizeProfileId(rawProfileId);
  if (state.profileId && state.profileId !== newId) {
    pauseActiveServerlessRunsForProfile(state.profileId);
  }
  state.profileId = newId;
  localStorage.setItem(ACTIVE_PROFILE_STORAGE_KEY, newId);
  state.workspace = loadWorkspace(newId);

  const trimmedKey = String(apiKey || "").trim();
  if (trimmedKey) {
    state.workspace.apiKey = trimmedKey;
    saveWorkspace();
  }

  state.selectedIds.clear();
  state.productsById.clear();
  state.selectedCatIds.clear();
  state.page = 0;
  document.getElementById("check-all-products").checked = false;
  updateSelectedCount();
  updateActiveProfileUI();

  if (trimmedKey && !isServerless()) {
    try {
      await apiJson("/api/settings", {
        method: "PUT",
        headers: { "Content-Type": "application/json" },
        body: JSON.stringify({ api_key: trimmedKey }),
      });
    } catch {
      // Ignore if local backend rejects malformed test key; UI refreshes below
    }
  }

  await Promise.all([refreshHealth(), refreshCategories(), refreshProducts(), refreshCrawlJobs(), refreshSettings()]);
  if (closeModal) {
    const dlg = document.getElementById("profile-dialog");
    if (dlg && dlg.open) dlg.close();
  }
  if (!silent) {
    showToast(`Đã chuyển sang tài khoản: ${profileDisplayName(newId)}`);
  }
}

function openProfileDialog() {
  updateActiveProfileUI();
  document.getElementById("profile-dialog").showModal();
}

async function saveApiKeyForCurrentProfile(rawKey) {
  const key = String(rawKey || "").trim();
  if (!key) {
    showToast("Vui lòng nhập ChoCode API Key hợp lệ.", true);
    return;
  }
  if (!state.profileId) {
    state.profileId = "guest_default";
    localStorage.setItem(ACTIVE_PROFILE_STORAGE_KEY, state.profileId);
  }
  if (!state.workspace) {
    state.workspace = loadWorkspace(state.profileId);
  }
  state.workspace.apiKey = key;
  saveWorkspace();
  if (!isServerless()) {
    await apiJson("/api/settings", {
      method: "PUT",
      headers: { "Content-Type": "application/json" },
      body: JSON.stringify({ api_key: key }),
    });
  }
  await Promise.all([refreshSettings(), refreshHealth()]);
  showToast(`Đã lưu API Key riêng cho ${profileDisplayName(state.profileId)}.`);
}

function bindEvents() {
  setupDialogFallbacks();
  document.getElementById("logs-dialog-close").addEventListener("click", () => document.getElementById("logs-dialog").close());
  document.getElementById("product-videos-close").addEventListener("click", () => document.getElementById("product-videos-dialog").close());
  document.getElementById("profile-dialog-close").addEventListener("click", () => document.getElementById("profile-dialog").close());

  document.getElementById("btn-switch-profile").addEventListener("click", openProfileDialog);
  document.getElementById("btn-open-api-key").addEventListener("click", () => {
    switchTab("settings");
    document.getElementById("s-api-key").focus();
  });

  document.getElementById("internal-login-form").addEventListener("submit", async (e) => {
    e.preventDefault();
    const input = document.getElementById("internal-username-input");
    const username = input.value.trim();
    if (!username) return;
    try {
      const res = await apiJson("/api/profiles/login", {
        method: "POST",
        headers: { "Content-Type": "application/json" },
        body: JSON.stringify({ username }),
      });
      input.value = "";
      await selectProfile(res.profile_id);
    } catch (err) {
      showToast(err.message || "Tên tài khoản nội bộ không đúng.", true);
    }
  });

  document.getElementById("guest-profile-form").addEventListener("submit", async (e) => {
    e.preventDefault();
    const guestId = normalizeGuestInputToId(document.getElementById("guest-id-input").value);
    const guestKey = document.getElementById("guest-api-key-input").value.trim();
    try {
      await selectProfile(guestId, { apiKey: guestKey });
      document.getElementById("guest-api-key-input").value = "";
    } catch (err) {
      showToast(`Lỗi đăng nhập Khách: ${err.message}`, true);
    }
  });

  document.getElementById("banner-key-form").addEventListener("submit", async (e) => {
    e.preventDefault();
    const input = document.getElementById("banner-api-key");
    try {
      await saveApiKeyForCurrentProfile(input.value);
      input.value = "";
    } catch (err) {
      showToast(`Lỗi lưu API Key: ${err.message}`, true);
    }
  });

  document.querySelector(".tab-bar").addEventListener("click", (e) => {
    const btn = e.target.closest(".tab-btn");
    if (btn) switchTab(btn.dataset.tab);
  });

  document.getElementById("btn-seg-all").addEventListener("click", () => {
    state.segments.clear();
    for (const cb of document.querySelectorAll('input[name="seg-filter"]')) cb.checked = false;
    document.getElementById("btn-seg-all").classList.add("is-active");
    state.page = 0;
    refreshProducts();
  });

  document.getElementById("segment-bar").addEventListener("change", (e) => {
    const cb = e.target.closest('input[name="seg-filter"]');
    if (!cb) return;
    if (cb.checked) state.segments.add(cb.value);
    else state.segments.delete(cb.value);
    document.getElementById("btn-seg-all").classList.toggle("is-active", state.segments.size === 0);
    state.page = 0;
    refreshProducts();
  });

  document.getElementById("filter-form").addEventListener("submit", (e) => {
    e.preventDefault();
    state.page = 0;
    refreshProducts();
  });

  document.getElementById("btn-reset-filters").addEventListener("click", () => {
    document.getElementById("filter-form").reset();
    state.segments.clear();
    for (const cb of document.querySelectorAll('input[name="seg-filter"]')) cb.checked = false;
    document.getElementById("btn-seg-all").classList.add("is-active");
    state.page = 0;
    refreshProducts();
  });

  document.getElementById("btn-prev-page").addEventListener("click", () => {
    if (state.page > 0) {
      state.page -= 1;
      refreshProducts();
    }
  });
  document.getElementById("btn-next-page").addEventListener("click", () => {
    if ((state.page + 1) * state.limit < state.totalProducts) {
      state.page += 1;
      refreshProducts();
    }
  });

  document.getElementById("btn-export-csv").addEventListener("click", () => exportWorkspaceProducts("csv"));
  document.getElementById("btn-export-json").addEventListener("click", () => exportWorkspaceProducts("json"));

  document.getElementById("check-all-products").addEventListener("change", (e) => {
    for (const cb of document.querySelectorAll("[data-select-product]")) {
      cb.checked = e.target.checked;
      const id = Number(cb.dataset.selectProduct);
      if (e.target.checked) state.selectedIds.add(id);
      else state.selectedIds.delete(id);
    }
    updateSelectedCount();
  });

  document.getElementById("products-tbody").addEventListener("change", (e) => {
    const cb = e.target.closest("[data-select-product]");
    if (!cb) return;
    const id = Number(cb.dataset.selectProduct);
    if (cb.checked) state.selectedIds.add(id);
    else state.selectedIds.delete(id);
    updateSelectedCount();
    const visibleCbs = Array.from(document.querySelectorAll("[data-select-product]"));
    document.getElementById("check-all-products").checked =
      visibleCbs.length > 0 && visibleCbs.every((el) => el.checked);
  });

  document.getElementById("products-tbody").addEventListener("click", async (e) => {
    if (await handleCopyClick(e)) return;
    const btn = e.target.closest("[data-product-videos]");
    if (!btn) return;
    try {
      await openProductVideos(Number(btn.dataset.productVideos));
    } catch (err) {
      showToast(`Lỗi tải video sản phẩm: ${err.message}`, true);
    }
  });

  document.getElementById("product-videos-body").addEventListener("click", (e) => {
    void handleCopyClick(e);
  });

  document.getElementById("btn-copy-selected-products").addEventListener("click", () => copySelectedUrls("product"));
  document.getElementById("btn-copy-selected-videos").addEventListener("click", () => copySelectedUrls("video"));

  document.querySelector("#products-table thead").addEventListener("click", (e) => {
    const btn = e.target.closest(".th-sort-btn[data-sort-col]");
    if (!btn) return;
    const col = btn.dataset.sortCol;
    const sortEl = document.getElementById("f-sort-by");
    const orderEl = document.getElementById("f-order");
    if (sortEl.value === col) {
      orderEl.value = orderEl.value === "desc" ? "asc" : "desc";
    } else {
      sortEl.value = col;
      orderEl.value = col === "name" || col === "source_category_name" ? "asc" : "desc";
    }
    state.page = 0;
    syncSortHeaders();
    refreshProducts();
  });

  document.getElementById("f-sort-by").addEventListener("change", () => {
    state.page = 0;
    syncSortHeaders();
    refreshProducts();
  });
  document.getElementById("f-order").addEventListener("change", () => {
    state.page = 0;
    syncSortHeaders();
    refreshProducts();
  });

  document.getElementById("btn-enrich-selected").addEventListener("click", async () => {
    if (!state.selectedIds.size) return showToast("Hãy tick chọn ít nhất 1 sản phẩm.", true);
    const ids = Array.from(state.selectedIds);
    if (isServerless() && state.workspace) {
      const pairs = ids
        .map((id) => state.productsById.get(id) || state.workspace.products.find((p) => Number(p.id) === Number(id)))
        .filter((p) => p && p.shop_id && p.item_id)
        .map((p) => ({ shop_id: p.shop_id, item_id: p.item_id }));
      if (!pairs.length) return showToast("Không tìm thấy shop_id/item_id hợp lệ.", true);
      const job = {
        id: state.workspace.nextJobId++,
        name: `Làm giàu ${pairs.length} SP đã chọn`,
        mode: "enrich_selected",
        status: "pending",
        total_targets: pairs.length,
        completed_targets: 0,
        items_found: 0,
        items_saved: 0,
        enrich_pairs: pairs,
        cursor_idx: 0,
        error_message: "",
        created_at: new Date().toISOString(),
        logs: [],
      };
      appendJobLog(job, "INFO", `Khởi tạo làm giàu ${pairs.length} SP (Vercel mode).`);
      state.workspace.jobs.unshift(job);
      saveWorkspace();
      state.selectedIds.clear();
      document.getElementById("check-all-products").checked = false;
      updateSelectedCount();
      showToast(`Đã tạo tác vụ làm giàu #${job.id}.`);
      switchTab("crawler");
      void runServerlessJob(job.id);
      return;
    }
    try {
      const res = await apiJson("/api/products/enrich-selected", {
        method: "POST",
        headers: { "Content-Type": "application/json" },
        body: JSON.stringify({ product_ids: ids }),
      });
      state.selectedIds.clear();
      document.getElementById("check-all-products").checked = false;
      updateSelectedCount();
      showToast(`Đã tạo tác vụ làm giàu #${res.job.id}.`);
      switchTab("crawler");
    } catch (err) {
      showToast(`Lỗi tạo tác vụ: ${err.message}`, true);
    }
  });

  document.getElementById("btn-delete-selected").addEventListener("click", async () => {
    if (!state.selectedIds.size) return showToast("Hãy tick chọn ít nhất 1 sản phẩm để xoá.", true);
    const ids = Array.from(state.selectedIds);
    if (!(await confirmAction(`Xoá ${ids.length} sản phẩm đã chọn khỏi kho dữ liệu của tài khoản này?`))) return;
    try {
      let deletedCount = 0;
      if (isServerless() && state.workspace) {
        const idSet = new Set(ids.map(Number));
        const before = state.workspace.products.length;
        state.workspace.products = state.workspace.products.filter((p) => !idSet.has(Number(p.id)));
        deletedCount = before - state.workspace.products.length;
        saveWorkspace();
      } else {
        const res = await apiJson("/api/products/delete-selected", {
          method: "POST",
          headers: { "Content-Type": "application/json" },
          body: JSON.stringify({ product_ids: ids }),
        });
        deletedCount = res.deleted;
      }
      for (const id of ids) {
        state.selectedIds.delete(id);
        state.productsById.delete(id);
      }
      document.getElementById("check-all-products").checked = false;
      updateSelectedCount();
      await Promise.all([refreshProducts(), refreshHealth()]);
      showToast(`Đã xoá ${deletedCount} sản phẩm.`);
    } catch (err) {
      showToast(`Lỗi xoá sản phẩm: ${err.message}`, true);
    }
  });

  document.getElementById("btn-delete-all").addEventListener("click", async () => {
    if (!(await confirmAction("Xoá TOÀN BỘ danh sách sản phẩm đã cào của tài khoản này? (Không thể hoàn tác)"))) return;
    try {
      let deletedCount = 0;
      if (isServerless() && state.workspace) {
        deletedCount = state.workspace.products.length;
        state.workspace.products = [];
        saveWorkspace();
      } else {
        const res = await apiJson("/api/products", { method: "DELETE" });
        deletedCount = res.deleted;
      }
      state.selectedIds.clear();
      state.productsById.clear();
      document.getElementById("check-all-products").checked = false;
      updateSelectedCount();
      state.page = 0;
      await Promise.all([refreshProducts(), refreshHealth()]);
      showToast(`Đã xoá toàn bộ ${deletedCount} sản phẩm.`);
    } catch (err) {
      showToast(`Lỗi xoá toàn bộ sản phẩm: ${err.message}`, true);
    }
  });

  // Crawler tab
  document.getElementById("c-mode").addEventListener("change", (e) => {
    const m = e.target.value;
    const isVideo = m === "video_index";
    document.getElementById("c-keywords-wrap").classList.toggle("is-hidden", m !== "keywords");
    document.getElementById("c-categories-wrap").classList.toggle("is-hidden", m !== "categories");
    document.getElementById("c-all-cats-wrap").classList.toggle("is-hidden", m !== "all_categories");
    document.getElementById("c-video-index-wrap").classList.toggle("is-hidden", !isVideo);
    document.getElementById("c-product-options").classList.toggle("is-hidden", isVideo);
    document.getElementById("c-enrich-wrap").classList.toggle("is-hidden", isVideo);
    if (isVideo) {
      document.getElementById("c-prefilter-box").classList.add("is-hidden");
    } else {
      document.getElementById("c-prefilter-box").classList.toggle("is-hidden", !document.getElementById("c-filter-on-save").checked);
    }
  });

  document.getElementById("c-filter-on-save").addEventListener("change", (e) => {
    document.getElementById("c-prefilter-box").classList.toggle("is-hidden", !e.target.checked);
  });

  document.getElementById("btn-suggest-creators").addEventListener("click", async () => {
    showToast("Đang lấy danh sách Creator Shopee Video nổi bật...");
    try {
      const res = await apiJson("/api/video-index/suggested-creators?limit=15");
      const creators = res.creators || [];
      if (!creators.length) return showToast("Không có creator gợi ý lúc này.", true);
      const el = document.getElementById("c-v-creators");
      const existing = new Set(el.value.split(/[\r\n,\s]+/).map((s) => s.trim()).filter(Boolean));
      let added = 0;
      for (const c of creators) {
        if (c.user_id && !existing.has(String(c.user_id))) {
          existing.add(String(c.user_id));
          added += 1;
        }
      }
      el.value = Array.from(existing).join("\n");
      showToast(`Đã thêm ${added} User ID Creator gợi ý vào Watchlist.`);
    } catch (err) {
      showToast(`Lỗi lấy gợi ý Creator: ${err.message}`, true);
    }
  });

  document.getElementById("c-cat-filter").addEventListener("input", renderCategoryTree);
  document.getElementById("category-tree-box").addEventListener("change", (e) => {
    const cb = e.target.closest('input[name="crawl-catid"]');
    if (!cb) return;
    const cid = Number(cb.value);
    if (cb.checked) state.selectedCatIds.add(cid);
    else state.selectedCatIds.delete(cid);
    document.getElementById("selected-cats-count").textContent = state.selectedCatIds.size;
  });
  document.getElementById("btn-clear-cats").addEventListener("click", () => {
    state.selectedCatIds.clear();
    for (const cb of document.querySelectorAll('input[name="crawl-catid"]')) cb.checked = false;
    document.getElementById("selected-cats-count").textContent = "0";
  });

  document.getElementById("btn-sync-categories").addEventListener("click", async () => {
    showToast("Đang đồng bộ cây ngành hàng Shopee...");
    try {
      const res = await apiJson("/api/categories/sync", { method: "POST" });
      state.categories = res.categories || [];
      if (isServerless() && state.workspace) {
        state.workspace.categories = state.categories;
        saveWorkspace();
      }
      renderCategoryTree();
      refreshHealth();
      showToast(`Đã đồng bộ ${res.synced} ngành hàng.`);
    } catch (err) {
      showToast(`Lỗi đồng bộ: ${err.message}`, true);
    }
  });

  document.getElementById("crawl-form").addEventListener("submit", async (e) => {
    e.preventDefault();
    const mode = document.getElementById("c-mode").value;
    const catids = Array.from(state.selectedCatIds);
    const keywords = document.getElementById("c-keywords").value.split(/\r?\n/).map((s) => s.trim()).filter(Boolean);
    const hashtags = document.getElementById("c-v-hashtags").value.split(/\r?\n/).map((s) => s.trim()).filter(Boolean);
    const creatorUserIds = document
      .getElementById("c-v-creators")
      .value.split(/[\r\n,\s]+/)
      .map((s) => s.trim())
      .filter((s) => /^\d+$/.test(s))
      .map((s) => Number(s));
    const enrichDetail = mode !== "video_index" && document.getElementById("c-enrich-detail").checked;
    const crawlSource = document.getElementById("c-crawl-source").value;
    const preFilter = {
      crawl_source: crawlSource,
      enrich_affiliate: crawlSource === "affiliate_clip" || document.getElementById("c-enrich-affiliate").checked,
    };
    if (document.getElementById("c-filter-on-save").checked) {
      preFilter.filter_on_save = true;
      const reqSegs = [];
      if (document.getElementById("c-save-only-niche").checked) reqSegs.push("niche");
      if (document.getElementById("c-save-only-new").checked) reqSegs.push("new_product");
      if (reqSegs.length) preFilter.required_segments = reqSegs;
      const numPairs = [
        ["price_min", "c-pf-price-min"],
        ["price_max", "c-pf-price-max"],
        ["min_stock", "c-pf-min-stock"],
        ["min_comm", "c-pf-min-comm"],
        ["sold_min", "c-pf-sold-min"],
        ["sold_max", "c-pf-sold-max"],
      ];
      for (const [key, id] of numPairs) {
        const val = document.getElementById(id).value.trim();
        if (val !== "") preFilter[key] = Number(val);
      }
    }

    const maxItems = Number(document.getElementById("c-max-items").value || 0);
    if (maxItems > 0) preFilter.max_items = maxItems;

    const bodyPayload = {
      name: document.getElementById("c-name").value.trim(),
      mode,
      catids,
      include_subcategories: document.getElementById("c-include-subcats").checked,
      keywords,
      include_timeline: document.getElementById("c-v-timeline").checked,
      hashtags,
      creator_user_ids: creatorUserIds,
      pages_per_target: Number(document.getElementById("c-pages").value || 2),
      enrich_detail: enrichDetail,
      pre_filter: preFilter,
    };

    if (isServerless() && state.workspace) {
      if (!(state.workspace.apiKey || "").trim()) {
        showToast("Hãy nạp ChoCode API Key cho tài khoản hiện tại trước khi chạy.", true);
        return;
      }
      const targets = buildServerlessTargets(bodyPayload, state.workspace.categories || state.categories);
      if (!targets.length) {
        showToast("Không có mục tiêu cào nào (hãy chọn ngành hàng, nhập từ khoá hoặc nguồn video).", true);
        return;
      }
      const job = {
        id: state.workspace.nextJobId++,
        name: bodyPayload.name || `Tác vụ ${mode}`,
        mode,
        status: "pending",
        total_targets: targets.length,
        completed_targets: 0,
        items_found: 0,
        items_saved: 0,
        targets,
        target_idx: 0,
        page_idx: 0,
        target_cursor: null,
        pages_per_target: bodyPayload.pages_per_target,
        enrich_detail: bodyPayload.enrich_detail,
        pre_filter: bodyPayload.pre_filter,
        error_message: "",
        created_at: new Date().toISOString(),
        logs: [],
      };
      appendJobLog(job, "INFO", `Tạo tác vụ #${job.id} (${targets.length} mục tiêu, chạy từng bước qua Vercel).`);
      state.workspace.jobs.unshift(job);
      saveWorkspace();
      await refreshCrawlJobs();
      showToast(`Đã tạo tác vụ #${job.id} (${targets.length} mục tiêu).`);
      void runServerlessJob(job.id);
      return;
    }

    try {
      const res = await apiJson("/api/crawl-jobs", {
        method: "POST",
        headers: { "Content-Type": "application/json" },
        body: JSON.stringify(bodyPayload),
      });
      await refreshCrawlJobs();
      showToast(`Đã tạo tác vụ #${res.job.id} (${res.job.total_targets} mục tiêu).`);
    } catch (err) {
      showToast(`Lỗi tạo tác vụ: ${err.message}`, true);
    }
  });

  document.getElementById("btn-refresh-jobs").addEventListener("click", refreshCrawlJobs);
  document.getElementById("crawl-jobs-tbody").addEventListener("click", async (e) => {
    try {
      const logBtn = e.target.closest("[data-job-logs]");
      if (logBtn) return await openJobLogs(Number(logBtn.dataset.jobLogs));

      if (isServerless() && state.workspace) {
        const findJob = (id) => (state.workspace.jobs || []).find((j) => Number(j.id) === Number(id));
        const pauseBtn = e.target.closest("[data-job-pause]");
        if (pauseBtn) {
          const j = findJob(pauseBtn.dataset.jobPause);
          if (j) {
            j.status = "paused";
            appendJobLog(j, "INFO", "Người dùng tạm dừng tác vụ.");
            saveWorkspace();
            const ctrl = state.activeJobControllers.get(`${state.workspace.profileId}:${j.id}`);
            if (ctrl) ctrl.abort();
          }
          await refreshCrawlJobs();
          return showToast("Đã gửi lệnh tạm dừng.");
        }
        const resumeBtn = e.target.closest("[data-job-resume]");
        if (resumeBtn) {
          const j = findJob(resumeBtn.dataset.jobResume);
          if (j) {
            void runServerlessJob(j.id);
          }
          return showToast("Đã tiếp tục chạy.");
        }
        const cancelBtn = e.target.closest("[data-job-cancel]");
        if (cancelBtn) {
          const j = findJob(cancelBtn.dataset.jobCancel);
          if (j) {
            j.status = "cancelled";
            appendJobLog(j, "INFO", "Người dùng huỷ tác vụ.");
            saveWorkspace();
            const ctrl = state.activeJobControllers.get(`${state.workspace.profileId}:${j.id}`);
            if (ctrl) ctrl.abort();
          }
          await refreshCrawlJobs();
          return showToast("Đã huỷ tác vụ.");
        }
        const delBtn = e.target.closest("[data-job-delete]");
        if (delBtn) {
          if (!(await confirmAction("Xoá tác vụ này khỏi lịch sử?"))) return;
          const delId = Number(delBtn.dataset.jobDelete);
          state.workspace.jobs = (state.workspace.jobs || []).filter((j) => Number(j.id) !== delId);
          saveWorkspace();
          await refreshCrawlJobs();
          return showToast("Đã xoá tác vụ.");
        }
        return;
      }

      const pauseBtn = e.target.closest("[data-job-pause]");
      if (pauseBtn) {
        await apiJson(`/api/crawl-jobs/${pauseBtn.dataset.jobPause}/pause`, { method: "POST" });
        await refreshCrawlJobs();
        return showToast("Đã gửi lệnh tạm dừng.");
      }
      const resumeBtn = e.target.closest("[data-job-resume]");
      if (resumeBtn) {
        await apiJson(`/api/crawl-jobs/${resumeBtn.dataset.jobResume}/resume`, { method: "POST" });
        await refreshCrawlJobs();
        return showToast("Đã tiếp tục chạy.");
      }
      const cancelBtn = e.target.closest("[data-job-cancel]");
      if (cancelBtn) {
        await apiJson(`/api/crawl-jobs/${cancelBtn.dataset.jobCancel}/cancel`, { method: "POST" });
        await refreshCrawlJobs();
        return showToast("Đã huỷ tác vụ.");
      }
      const delBtn = e.target.closest("[data-job-delete]");
      if (delBtn) {
        if (!(await confirmAction("Xoá tác vụ này khỏi lịch sử?"))) return;
        await apiJson(`/api/crawl-jobs/${delBtn.dataset.jobDelete}`, { method: "DELETE" });
        await refreshCrawlJobs();
        showToast("Đã xoá tác vụ.");
      }
    } catch (err) {
      showToast(`Lỗi thao tác: ${err.message}`, true);
    }
  });

  // Settings
  document.getElementById("settings-form").addEventListener("submit", async (e) => {
    e.preventDefault();
    const payload = {
      requests_per_minute: Number(document.getElementById("s-rpm").value),
      best_seller_min_sold: Number(document.getElementById("s-best-sold").value),
      new_days: Number(document.getElementById("s-new-days").value),
      niche_min_sold: Number(document.getElementById("s-niche-min-sold").value),
      niche_max_sold: Number(document.getElementById("s-niche-max-sold").value),
      niche_min_comm: Number(document.getElementById("s-niche-min-comm").value),
      niche_min_stock: Number(document.getElementById("s-niche-min-stock").value),
      high_comm_min: Number(document.getElementById("s-high-comm").value),
    };
    const keyVal = document.getElementById("s-api-key").value.trim();
    if (keyVal) payload.api_key = keyVal;

    try {
      let reclassified = 0;
      if (isServerless() && state.workspace) {
        const { api_key: newKey, ...thresholds } = payload;
        state.workspace.settings = { ...DEFAULT_SETTINGS, ...thresholds };
        if (newKey) state.workspace.apiKey = newKey;
        reclassified = reclassifyWorkspaceProducts(state.workspace);
        saveWorkspace();
      } else {
        if (keyVal && state.workspace) {
          state.workspace.apiKey = keyVal;
          saveWorkspace();
        }
        const res = await apiJson("/api/settings", {
          method: "PUT",
          headers: { "Content-Type": "application/json" },
          body: JSON.stringify(payload),
        });
        reclassified = res.reclassified;
      }
      document.getElementById("s-api-key").value = "";
      await Promise.all([refreshSettings(), refreshProducts(), refreshHealth()]);
      showToast(`Đã lưu cài đặt (phân loại lại ${reclassified} sản phẩm).`);
    } catch (err) {
      showToast(`Lỗi lưu cài đặt: ${err.message}`, true);
    }
  });
}

async function boot() {
  initSortableHeaders();
  bindEvents();

  let hasSavedProfile = Boolean(localStorage.getItem(ACTIVE_PROFILE_STORAGE_KEY));
  try {
    const profRes = await apiJson("/api/profiles");
    if (profRes.deployment_mode) state.deploymentMode = profRes.deployment_mode;
  } catch {
    // Fallback cleanly if endpoint unreachable transiently
  }

  const initialProfile = hasSavedProfile
    ? normalizeProfileId(localStorage.getItem(ACTIVE_PROFILE_STORAGE_KEY))
    : "guest_default";
  await selectProfile(initialProfile, { closeModal: false, silent: true });

  if (!hasSavedProfile) {
    openProfileDialog();
  }

  setInterval(async () => {
    try {
      if (!isServerless()) await refreshCrawlJobs();
    } catch {
      // Ignore transient poll errors
    }
  }, 1000);

  setInterval(async () => {
    try {
      await refreshHealth();
    } catch {
      // Ignore transient poll errors
    }
  }, 3000);
}

boot().catch((err) => showToast(`Khởi tạo thất bại: ${err.message}`, true));
