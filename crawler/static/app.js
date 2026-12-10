const SEGMENT_LABELS = {
  best_seller: "Bán chạy",
  new_product: "Mới",
  niche: "Ngách",
  high_commission: "HH cao",
};

const state = {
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

async function apiJson(url, options = {}) {
  const res = await fetch(url, options);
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

async function refreshHealth() {
  try {
    const h = await apiJson("/api/health");
    const pill = document.getElementById("health-pill");
    pill.textContent = h.has_api_key ? "API Key sẵn sàng" : "Chưa có API Key";
    pill.className = `pill ${h.has_api_key ? "pill-live" : "pill-paused"}`;
    document.getElementById("stat-total-products").textContent = h.products_total ?? 0;
    document.getElementById("stat-total-cats").textContent = h.categories_count ?? 0;
    document.getElementById("stat-total-videos").textContent = h.videos_total ?? 0;
    document.getElementById("stat-products-with-video").textContent = h.products_with_video ?? 0;
    updateSegmentCounts(h.segment_counts);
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
  let data = await apiJson(`/api/products?${params.toString()}`);
  state.totalProducts = data.total || 0;
  if (state.page > 0 && state.page * state.limit >= state.totalProducts) {
    state.page = Math.max(0, Math.ceil(state.totalProducts / state.limit) - 1);
    params = buildProductQueryParams({ includePagination: true });
    data = await apiJson(`/api/products?${params.toString()}`);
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

async function refreshCrawlJobs() {
  const data = await apiJson("/api/crawl-jobs");
  state.jobs = data.jobs || [];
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
  const data = await apiJson(`/api/crawl-jobs/${jobId}/logs`);
  const job = data.job;
  const logs = data.logs || [];
  document.getElementById("logs-dialog-title").textContent = `Nhật ký Tác vụ #${job.id} (${job.status})`;
  const body = document.getElementById("logs-dialog-body");
  const errNote = job.error_message ? `<p class="muted" style="color:var(--danger)">${escapeHtml(job.error_message)}</p>` : "";
  body.innerHTML = errNote + (logs.length
    ? logs.map((l) => `<div class="log-line">[${escapeHtml(formatTimeLocal(l.created_at))}] <strong>${escapeHtml(l.level)}</strong> ${escapeHtml(l.message)}</div>`).join("")
    : '<p class="muted">Chưa có log nào.</p>');
  document.getElementById("logs-dialog").showModal();
}

async function openProductVideos(productId) {
  const data = await apiJson(`/api/products/${productId}/videos`);
  const product = data.product || {};
  const videos = data.videos || [];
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

// --- Settings ---

async function refreshSettings() {
  const data = await apiJson("/api/settings");
  const s = data.settings;
  document.getElementById("s-key-status").textContent = s.has_custom_api_key
    ? `Key lưu riêng: ${s.api_key_masked}`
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

function bindEvents() {
  setupDialogFallbacks();
  document.getElementById("logs-dialog-close").addEventListener("click", () => document.getElementById("logs-dialog").close());
  document.getElementById("product-videos-close").addEventListener("click", () => document.getElementById("product-videos-dialog").close());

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

  document.getElementById("btn-export-csv").addEventListener("click", () => {
    const p = buildProductQueryParams({ includePagination: false });
    p.set("format", "csv");
    window.location.href = `/api/products/export?${p.toString()}`;
  });

  document.getElementById("btn-export-json").addEventListener("click", () => {
    const p = buildProductQueryParams({ includePagination: false });
    p.set("format", "json");
    window.location.href = `/api/products/export?${p.toString()}`;
  });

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
    try {
      const res = await apiJson("/api/products/enrich-selected", {
        method: "POST",
        headers: { "Content-Type": "application/json" },
        body: JSON.stringify({ product_ids: Array.from(state.selectedIds) }),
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
    if (!(await confirmAction(`Xoá ${ids.length} sản phẩm đã chọn khỏi kho SQLite?`))) return;
    try {
      const res = await apiJson("/api/products/delete-selected", {
        method: "POST",
        headers: { "Content-Type": "application/json" },
        body: JSON.stringify({ product_ids: ids }),
      });
      for (const id of ids) {
        state.selectedIds.delete(id);
        state.productsById.delete(id);
      }
      document.getElementById("check-all-products").checked = false;
      updateSelectedCount();
      await Promise.all([refreshProducts(), refreshHealth()]);
      showToast(`Đã xoá ${res.deleted} sản phẩm.`);
    } catch (err) {
      showToast(`Lỗi xoá sản phẩm: ${err.message}`, true);
    }
  });

  document.getElementById("btn-delete-all").addEventListener("click", async () => {
    if (!(await confirmAction("Xoá TOÀN BỘ danh sách sản phẩm đã cào trong kho SQLite? (Không thể hoàn tác)"))) return;
    try {
      const res = await apiJson("/api/products", { method: "DELETE" });
      state.selectedIds.clear();
      state.productsById.clear();
      document.getElementById("check-all-products").checked = false;
      updateSelectedCount();
      state.page = 0;
      await Promise.all([refreshProducts(), refreshHealth()]);
      showToast(`Đã xoá toàn bộ ${res.deleted} sản phẩm.`);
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

  document.getElementById("c-only-affiliate").addEventListener("change", (e) => {
    document.getElementById("c-enrich-affiliate-wrap").classList.toggle("is-hidden", e.target.checked);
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
    const onlyAffiliate = document.getElementById("c-only-affiliate").checked;
    const preFilter = {
      crawl_source: onlyAffiliate ? "affiliate_clip" : "all",
      enrich_affiliate: onlyAffiliate || document.getElementById("c-enrich-affiliate").checked,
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

    try {
      const res = await apiJson("/api/crawl-jobs", {
        method: "POST",
        headers: { "Content-Type": "application/json" },
        body: JSON.stringify({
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
        }),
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
      const res = await apiJson("/api/settings", {
        method: "PUT",
        headers: { "Content-Type": "application/json" },
        body: JSON.stringify(payload),
      });
      document.getElementById("s-api-key").value = "";
      await Promise.all([refreshSettings(), refreshProducts(), refreshHealth()]);
      showToast(`Đã lưu cài đặt (phân loại lại ${res.reclassified} sản phẩm).`);
    } catch (err) {
      showToast(`Lỗi lưu cài đặt: ${err.message}`, true);
    }
  });
}

async function boot() {
  initSortableHeaders();
  bindEvents();
  await Promise.all([refreshHealth(), refreshCategories(), refreshProducts(), refreshCrawlJobs(), refreshSettings()]);
  setInterval(async () => {
    try {
      await refreshHealth();
      if (document.getElementById("tab-crawler").classList.contains("is-active")) {
        await refreshCrawlJobs();
      }
    } catch {
      // Ignore transient poll errors
    }
  }, 3000);
}

boot().catch((err) => showToast(`Khởi tạo thất bại: ${err.message}`, true));
