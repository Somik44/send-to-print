(() => {
  "use strict";

  const $ = (selector, root = document) => root.querySelector(selector);
  const $$ = (selector, root = document) => [...root.querySelectorAll(selector)];
  const storage = { token: "stp-web-token", shop: "stp-web-shop" };
  const state = { api: "", token: "", shop: null, orders: [], filter: "all", query: "", loading: false, lastUpdated: null };

  const loginScreen = $("#login-screen");
  const appShell = $("#app-shell");
  const loginForm = $("#login-form");
  const loginError = $("#login-error");
  const loginInput = $("#shop-login");
  const passwordInput = $("#password");
  const ordersArea = $("#orders-area");
  const modalBackdrop = $("#modal-backdrop");

  function cleanApiUrl(value) {
    return value.trim().replace(/\/+$/, "");
  }

  function configuredApiUrl() {
    return cleanApiUrl(window.STP_API_URL || window.location.origin);
  }

  function escapeHtml(value) {
    return String(value ?? "").replace(/[&<>"']/g, (char) => ({ "&": "&amp;", "<": "&lt;", ">": "&gt;", '"': "&quot;", "'": "&#39;" })[char]);
  }

  function filenameOf(path) {
    const raw = String(path || "").split(/[\\/]/).pop() || "Файл заказа";
    try { return decodeURIComponent(raw); } catch { return raw; }
  }

  function extensionOf(name) {
    const ext = name.split(".").pop().toLowerCase();
    return /^[a-z0-9]{1,5}$/.test(ext) && name.includes(".") ? ext.toUpperCase() : "FILE";
  }

  function prettyPrice(price) {
    const amount = Number(price);
    return Number.isFinite(amount) ? `${new Intl.NumberFormat("ru-RU", { maximumFractionDigits: 2 }).format(amount)} ₽` : "Цена не указана";
  }

  function relativeTime(value) {
    if (!value) return "";
    const date = new Date(value);
    if (Number.isNaN(date.getTime())) return "";
    const minutes = Math.max(0, Math.floor((Date.now() - date.getTime()) / 60000));
    if (minutes < 1) return "Только что";
    if (minutes < 60) return `${minutes} мин. назад`;
    const hours = Math.floor(minutes / 60);
    if (hours < 24) return `${hours} ч. назад`;
    return date.toLocaleDateString("ru-RU", { day: "numeric", month: "short" });
  }

  function firstLetter(value) {
    return String(value || "S").trim().charAt(0).toUpperCase() || "S";
  }

  function setAuthError(message) {
    loginError.textContent = message || "";
  }

  async function sha256(value) {
    if (!globalThis.crypto?.subtle) throw new Error("Для защищённого входа откройте страницу по HTTPS или на localhost.");
    const bytes = new TextEncoder().encode(value);
    const digest = await crypto.subtle.digest("SHA-256", bytes);
    return [...new Uint8Array(digest)].map((byte) => byte.toString(16).padStart(2, "0")).join("");
  }

  async function apiRequest(path, options = {}) {
    const headers = new Headers(options.headers || {});
    if (state.token) headers.set("Authorization", `Bearer ${state.token}`);
    const response = await fetch(`${state.api}${path}`, { ...options, headers });
    if (response.status === 401) {
      signOut("Сессия истекла. Войдите ещё раз.");
      throw new Error("Сессия истекла");
    }
    return response;
  }

  function explainNetworkError(error) {
    if (error instanceof TypeError) return "Не удалось связаться с сервером. Проверьте адрес API и подключение. Если страница и API открыты на разных адресах, серверу нужно разрешить запросы из браузера (CORS).";
    return error.message || "Не удалось выполнить запрос.";
  }

  loginForm.addEventListener("submit", async (event) => {
    event.preventDefault();
    setAuthError("");
    const api = configuredApiUrl();
    const login = loginInput.value.trim();
    const password = passwordInput.value;
    if (!api || !login || !password) return;
    const submit = $(".login-submit", loginForm);
    submit.disabled = true;
    submit.innerHTML = "<span>Подключаемся…</span><span class=\"spinner spinner-button\"></span>";
    try {
      state.api = api;
      const passwordHash = await sha256(password);
      const body = new URLSearchParams({ login, password_hash: passwordHash });
      const response = await fetch(`${api}/auth/login`, { method: "POST", body });
      if (response.status === 401) throw new Error("Неверный логин или пароль точки. Проверьте данные и попробуйте снова.");
      if (response.status === 403) throw new Error("Эта точка выключена или недоступна. Обратитесь к администратору.");
      if (response.status === 429) throw new Error("Слишком много попыток. Немного подождите и попробуйте снова.");
      if (!response.ok) throw new Error(`Сервер вернул ошибку ${response.status}. Проверьте адрес API.`);
      const result = await response.json();
      state.token = result.access_token;
      state.shop = result.shop_info;
      sessionStorage.setItem(storage.token, state.token);
      sessionStorage.setItem(storage.shop, JSON.stringify(state.shop));
      passwordInput.value = "";
      showWorkspace();
      await loadOrders();
    } catch (error) {
      setAuthError(explainNetworkError(error));
    } finally {
      submit.disabled = false;
      submit.innerHTML = "<span>Войти в рабочее место</span><span class=\"button-arrow\">→</span>";
    }
  });

  $("#password-toggle").addEventListener("click", (event) => {
    const button = event.currentTarget;
    const visible = passwordInput.type === "text";
    passwordInput.type = visible ? "password" : "text";
    button.textContent = visible ? "Показать" : "Скрыть";
    button.setAttribute("aria-label", visible ? "Показать пароль" : "Скрыть пароль");
  });

  function showWorkspace() {
    loginScreen.classList.add("hidden");
    appShell.classList.remove("hidden");
    const name = state.shop?.name || "Точка печати";
    const letter = firstLetter(name);
    $("#sidebar-shop-name").textContent = name;
    $("#shop-address").textContent = state.shop?.address || "Ваши заказы в одном месте";
    $("#shop-avatar").textContent = letter;
    $("#top-avatar").textContent = letter;
    document.title = `Заказы — ${name} · Send to Print`;
  }

  function signOut(message = "") {
    state.token = "";
    state.shop = null;
    state.orders = [];
    sessionStorage.removeItem(storage.token);
    sessionStorage.removeItem(storage.shop);
    appShell.classList.add("hidden");
    loginScreen.classList.remove("hidden");
    document.title = "Send to Print — заказы";
    if (message) setAuthError(message);
  }

  function startWorkspace() {
    state.api = configuredApiUrl();
    state.token = sessionStorage.getItem(storage.token) || "";
    try { state.shop = JSON.parse(sessionStorage.getItem(storage.shop) || "null"); } catch { state.shop = null; }
    if (state.api && state.token && state.shop) {
      showWorkspace();
      loadOrders();
    }
  }

  async function loadOrders() {
    if (!state.token || state.loading) return;
    state.loading = true;
    const button = $("#refresh-button");
    button.classList.add("is-loading");
    if (!state.orders.length) ordersArea.innerHTML = '<div class="loading-panel"><span class="spinner"></span><span>Загружаем заказы…</span></div>';
    try {
      const params = new URLSearchParams();
      params.append("status", "created");
      params.append("status", "ready");
      const response = await apiRequest(`/orders?${params}`);
      if (response.status === 429) throw new Error("Слишком много запросов. Подождите немного перед обновлением.");
      if (!response.ok) throw new Error(`Не удалось загрузить заказы (${response.status}).`);
      const orders = await response.json();
      const unique = new Map(orders.filter((order) => order && order.ID != null).map((order) => [String(order.ID), order]));
      state.orders = [...unique.values()].filter((order) => ["created", "ready"].includes(order.status));
      state.lastUpdated = new Date();
      renderOrders();
      $("#last-updated").textContent = `Обновлено в ${state.lastUpdated.toLocaleTimeString("ru-RU", { hour: "2-digit", minute: "2-digit" })}`;
    } catch (error) {
      if (error.message !== "Сессия истекла") {
        showToast(explainNetworkError(error), true);
        if (!state.orders.length) renderError(error);
      }
    } finally {
      state.loading = false;
      button.classList.remove("is-loading");
    }
  }

  function renderError(error) {
    ordersArea.innerHTML = `<div class="empty-panel"><div class="empty-symbol">!</div><b>Не удалось загрузить заказы</b><p>${escapeHtml(explainNetworkError(error))}</p><button class="order-button order-button-primary" id="retry-orders" type="button">Попробовать снова</button></div>`;
    $("#retry-orders")?.addEventListener("click", loadOrders);
  }

  function visibleOrders() {
    const query = state.query.trim().toLocaleLowerCase("ru-RU");
    return state.orders.filter((order) => {
      if (state.filter !== "all" && order.status !== state.filter) return false;
      if (!query) return true;
      const haystack = `${order.ID} ${filenameOf(order.file_path)} ${order.note || ""}`.toLocaleLowerCase("ru-RU");
      return haystack.includes(query);
    });
  }

  function orderDate(order) {
    return order.created_at || order.created || order.date || order.createdAt || "";
  }

  function orderCard(order) {
    const isCreated = order.status === "created";
    const name = filenameOf(order.file_path);
    const label = isCreated ? "Создан" : "Готов к выдаче";
    const type = extensionOf(name);
    const note = order.note ? `<p class="order-note"><strong>Комментарий:</strong> ${escapeHtml(order.note)}</p>` : "";
    const time = relativeTime(orderDate(order));
    const actions = isCreated
      ? `<button class="order-button" data-action="info" data-id="${escapeHtml(order.ID)}" type="button">Информация</button><button class="order-button order-button-primary" data-action="download" data-id="${escapeHtml(order.ID)}" type="button">Скачать файл</button><button class="order-button order-button-ready" data-action="ready" data-id="${escapeHtml(order.ID)}" type="button">Готово <span>→</span></button>`
      : `<button class="order-button order-button-green" data-action="code" data-id="${escapeHtml(order.ID)}" type="button">Код выдачи</button><button class="order-button order-button-ready" data-action="complete" data-id="${escapeHtml(order.ID)}" type="button">Выдать <span>→</span></button>`;
    return `<article class="order-card" data-order-id="${escapeHtml(order.ID)}"><div class="order-card-top"><div class="file-type-icon ${isCreated ? "" : "file-type-icon-green"}">${escapeHtml(type)}</div><div class="file-meta"><div class="order-title-line"><span class="order-title">Заказ №${escapeHtml(order.ID)}</span><span class="order-status ${isCreated ? "" : "status-ready"}">${label}</span></div><div class="file-name" title="${escapeHtml(name)}">${escapeHtml(name)}</div>${note}</div><div class="order-price">${escapeHtml(prettyPrice(order.price))}</div></div><div class="order-separator"></div><div class="order-actions">${actions}${time ? `<span class="order-time">${escapeHtml(time)}</span>` : ""}</div></article>`;
  }

  function renderOrders() {
    const createdCount = state.orders.filter((order) => order.status === "created").length;
    const readyCount = state.orders.filter((order) => order.status === "ready").length;
    $("#created-count").textContent = createdCount;
    $("#ready-count").textContent = readyCount;
    $("#total-count").textContent = state.orders.length;
    $("#nav-count").textContent = state.orders.length;
    $("#all-tab-count").textContent = state.orders.length;
    $("#created-tab-count").textContent = createdCount;
    $("#ready-tab-count").textContent = readyCount;
    const orders = visibleOrders();
    $("#orders-subtitle").textContent = state.query ? `Найдено: ${orders.length}` : `Актуальный список · ${orders.length} ${pluralOrders(orders.length)}`;
    if (!orders.length) {
      const filtered = state.filter !== "all" || Boolean(state.query);
      ordersArea.innerHTML = `<div class="empty-panel"><div class="empty-symbol">${filtered ? "⌕" : "✓"}</div><b>${filtered ? "Ничего не найдено" : "Пока нет активных заказов"}</b><p>${filtered ? "Измените запрос или выберите другой фильтр." : "Новые заказы появятся здесь автоматически после обновления."}</p>${filtered ? "" : '<button class="order-button order-button-primary" id="empty-refresh" type="button">Обновить список</button>'}</div>`;
      $("#empty-refresh")?.addEventListener("click", loadOrders);
      return;
    }
    const showCreated = state.filter !== "ready";
    const showReady = state.filter !== "created";
    const created = orders.filter((order) => order.status === "created");
    const ready = orders.filter((order) => order.status === "ready");
    const groups = [];
    if (showCreated) groups.push(`<section class="order-column"><div class="column-heading"><span class="column-dot"></span>Новые заказы<span class="column-total">${created.length}</span></div>${created.length ? created.map(orderCard).join("") : groupEmpty("Нет новых заказов")}</section>`);
    if (showReady) groups.push(`<section class="order-column"><div class="column-heading"><span class="column-dot column-dot-green"></span>Готовые к выдаче<span class="column-total">${ready.length}</span></div>${ready.length ? ready.map(orderCard).join("") : groupEmpty("Нет готовых заказов")}</section>`);
    ordersArea.innerHTML = groups.join("");
    $$('[data-action]', ordersArea).forEach((button) => button.addEventListener("click", handleOrderAction));
  }

  function groupEmpty(text) {
    return `<div class="empty-panel" style="min-height:100px;padding:15px"><p>${text}</p></div>`;
  }

  function pluralOrders(count) {
    const n = Math.abs(count) % 100;
    if (n >= 11 && n <= 19) return "заказов";
    switch (n % 10) { case 1: return "заказ"; case 2: case 3: case 4: return "заказа"; default: return "заказов"; }
  }

  async function handleOrderAction(event) {
    const button = event.currentTarget;
    const order = state.orders.find((item) => String(item.ID) === String(button.dataset.id));
    if (!order) return;
    switch (button.dataset.action) {
      case "info": return showOrderInfo(order);
      case "code": return showPickupCode(order);
      case "ready": return confirmStatus(order, "ready");
      case "complete": return confirmStatus(order, "completed");
      case "download": return downloadOrderFile(order, button);
    }
  }

  function openModal({ title, content, symbol = "✳", confirmText = "Понятно", cancelText = "", onConfirm = null }) {
    $("#modal-title").textContent = title;
    $("#modal-content").innerHTML = content;
    $("#modal-symbol").textContent = symbol;
    const actions = $("#modal-actions");
    actions.innerHTML = `${cancelText ? `<button class="modal-cancel" id="modal-cancel" type="button">${escapeHtml(cancelText)}</button>` : ""}<button class="modal-confirm" id="modal-confirm" type="button">${escapeHtml(confirmText)}</button>`;
    $("#modal-cancel")?.addEventListener("click", closeModal);
    $("#modal-confirm").addEventListener("click", async () => {
      if (!onConfirm) return closeModal();
      const button = $("#modal-confirm");
      button.disabled = true;
      button.textContent = "Выполняем…";
      try { await onConfirm(); closeModal(); } catch (error) { closeModal(); showToast(error.message || "Не удалось выполнить действие", true); }
    });
    modalBackdrop.classList.remove("hidden");
    $("#modal-confirm").focus();
  }

  function closeModal() { modalBackdrop.classList.add("hidden"); }

  function showOrderInfo(order) {
    const name = filenameOf(order.file_path);
    openModal({ title: `Информация о заказе №${order.ID}`, symbol: "▤", content: `<div class="modal-detail-grid"><div class="modal-detail"><span>Файл</span><b>${escapeHtml(name)}</b></div><div class="modal-detail"><span>Стоимость печати</span><b>${escapeHtml(prettyPrice(order.price))}</b></div><div class="modal-detail"><span>Тип печати</span><b>${escapeHtml(order.color || "Не указан")}</b></div><div class="modal-detail"><span>Статус</span><b>${order.status === "created" ? "Создан" : "Готов к выдаче"}</b></div></div><p style="margin:12px 0 0"><b>Комментарий:</b> ${escapeHtml(order.note || "Нет комментария")}</p>` });
  }

  function showPickupCode(order) {
    const code = order.con_code || "—";
    openModal({ title: `Проверка заказа №${order.ID}`, symbol: "✓", confirmText: "Готово", content: `<p>Попросите клиента назвать код и сверьте его перед выдачей заказа.</p><div class="modal-code">${escapeHtml(code)}</div><div class="modal-detail-grid"><div class="modal-detail"><span>Стоимость печати</span><b>${escapeHtml(prettyPrice(order.price))}</b></div><div class="modal-detail"><span>Статус</span><b>Готов к выдаче</b></div></div>` });
  }

  function confirmStatus(order, newStatus) {
    const isReady = newStatus === "ready";
    const title = isReady ? `Заказ №${order.ID} готов?` : `Выдать заказ №${order.ID}?`;
    const text = isReady ? "Заказ будет перемещён в список готовых к выдаче. Клиент получит уведомление." : "Перед выдачей сверьте проверочный код с клиентом. После подтверждения заказ будет закрыт.";
    openModal({ title, symbol: isReady ? "↗" : "✓", content: `<p>${text}</p>${!isReady ? `<div class="modal-code">${escapeHtml(order.con_code || "—")}</div>` : ""}`, cancelText: "Отмена", confirmText: isReady ? "Отметить готовым" : "Подтвердить выдачу", onConfirm: () => updateOrderStatus(order, isReady ? "ready" : "complete") });
  }

  async function updateOrderStatus(order, endpoint) {
    const response = await apiRequest(`/orders/${encodeURIComponent(order.ID)}/${endpoint}`, { method: "POST" });
    if (!response.ok) {
      const body = await response.json().catch(() => ({}));
      throw new Error(body.detail || `Не удалось обновить заказ (${response.status}).`);
    }
    showToast(endpoint === "ready" ? `Заказ №${order.ID} отмечен как готовый` : `Заказ №${order.ID} выдан клиенту`);
    await loadOrders();
  }

  async function downloadOrderFile(order, button) {
    button.disabled = true;
    const oldText = button.innerHTML;
    button.textContent = "Скачиваем…";
    try {
      const filename = filenameOf(order.file_path);
      const response = await apiRequest(`/files/${encodeURIComponent(filename)}`);
      if (!response.ok) throw new Error(response.status === 404 ? "Файл заказа не найден на сервере." : `Не удалось скачать файл (${response.status}).`);
      const blob = await response.blob();
      const url = URL.createObjectURL(blob);
      const link = document.createElement("a");
      link.href = url;
      link.download = filename;
      document.body.append(link);
      link.click();
      link.remove();
      setTimeout(() => URL.revokeObjectURL(url), 1000);
      showToast(`Файл «${filename}» скачан`);
    } catch (error) {
      showToast(explainNetworkError(error), true);
    } finally {
      button.disabled = false;
      button.innerHTML = oldText;
    }
  }

  function showToast(message, isError = false) {
    const toast = document.createElement("div");
    toast.className = `toast${isError ? " toast-error" : ""}`;
    toast.textContent = message;
    $("#toast-region").append(toast);
    setTimeout(() => toast.remove(), 4800);
  }

  function showHelp() {
    openModal({ title: "Работа с заказами", symbol: "?", content: "<p><b>1.</b> В новых заказах откройте информацию и скачайте файл для печати.</p><p><b>2.</b> После печати нажмите «Готово» — клиент получит уведомление.</p><p><b>3.</b> При выдаче попросите клиента назвать код, сверьте его и подтвердите выдачу.</p><p>Поддержка: <a href=\"https://t.me/shmoshlover\" target=\"_blank\" rel=\"noreferrer\">@shmoshlover</a> · +7 (930) 709-80-86</p>" });
  }

  $("#refresh-button").addEventListener("click", loadOrders);
  $("#tip-refresh").addEventListener("click", loadOrders);
  $("#search-input").addEventListener("input", (event) => { state.query = event.target.value; renderOrders(); });
  $$(".filter-tab").forEach((button) => button.addEventListener("click", () => {
    state.filter = button.dataset.filter;
    $$(".filter-tab").forEach((tab) => tab.classList.toggle("filter-active", tab === button));
    renderOrders();
  }));
  $("#logout-button").addEventListener("click", () => signOut());
  $("#top-avatar").addEventListener("click", () => signOut());
  $("#help-button").addEventListener("click", showHelp);
  $("#footer-help").addEventListener("click", showHelp);
  $("#modal-close").addEventListener("click", closeModal);
  modalBackdrop.addEventListener("click", (event) => { if (event.target === modalBackdrop) closeModal(); });
  document.addEventListener("keydown", (event) => {
    if (event.key === "Escape") closeModal();
    if ((event.metaKey || event.ctrlKey) && event.key.toLowerCase() === "k" && !appShell.classList.contains("hidden")) { event.preventDefault(); $("#search-input").focus(); }
  });

  setInterval(() => { if (!appShell.classList.contains("hidden")) loadOrders(); }, 350000);
  startWorkspace();
})();
