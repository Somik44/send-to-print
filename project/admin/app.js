(() => {
  const $ = (selector) => document.querySelector(selector);
  const loginScreen = $("#login-screen");
  const adminApp = $("#admin-app");
  const loginForm = $("#login-form");
  const loginError = $("#login-error");
  const notice = $("#notice");
  const shopSelect = $("#shop-select");
  const editForm = $("#edit-shop-form");
  const adminList = $("#admin-list");
  const logSourceList = $("#log-source-list");
  const logExportList = $("#log-export-list");
  const tokenKey = "stp-admin-token";
  const api = window.location.origin;
  let token = sessionStorage.getItem(tokenKey);
  let shops = [];
  let franchises = [];
  let selectedShop = null;

  const showNotice = (message, isError = false) => {
    notice.textContent = message;
    notice.classList.toggle("error", isError);
  };

  async function request(path, options = {}) {
    const headers = new Headers(options.headers || {});
    if (token) headers.set("Authorization", `Bearer ${token}`);
    if (options.body && !(options.body instanceof FormData)) {
      headers.set("Content-Type", "application/json");
    }
    const response = await fetch(`${api}${path}`, { ...options, headers });
    if (response.status === 401 && path !== "/admin/auth/login") {
      logout();
      throw new Error("Сеанс завершён. Войдите снова.");
    }
    const payload = await response.json().catch(() => ({}));
    if (!response.ok) throw new Error(payload.detail || `Ошибка сервера (${response.status})`);
    return payload;
  }

  async function hashPassword(value) {
    const bytes = new TextEncoder().encode(value);
    const digest = await crypto.subtle.digest("SHA-256", bytes);
    return Array.from(new Uint8Array(digest), (byte) => byte.toString(16).padStart(2, "0")).join("");
  }

  function showApp() {
    loginScreen.classList.add("hidden");
    adminApp.classList.remove("hidden");
  }

  function logout() {
    token = null;
    sessionStorage.removeItem(tokenKey);
    adminApp.classList.add("hidden");
    loginScreen.classList.remove("hidden");
    loginForm.reset();
  }

  function fillFranchiseSelect(select, selectedValue = "") {
    select.replaceChildren(new Option("Выберите франшизу", ""));
    franchises.forEach((franchise) => {
      const option = new Option(franchise.name, franchise.id);
      option.selected = String(franchise.id) === String(selectedValue);
      select.add(option);
    });
  }

  function fillShopSelect() {
    shopSelect.replaceChildren(new Option("Выберите точку печати", ""));
    shops.forEach((shop) => {
      const status = Number(shop.is_active) === 1 ? "активна" : "выключена";
      shopSelect.add(new Option(`${shop.name} · ${shop.address} · ${status}`, shop.ID_shop));
    });
  }

  function formatBytes(value) {
    const bytes = Number(value) || 0;
    if (bytes < 1024) return `${bytes} Б`;
    if (bytes < 1024 * 1024) return `${(bytes / 1024).toFixed(1)} КБ`;
    return `${(bytes / (1024 * 1024)).toFixed(1)} МБ`;
  }

  function formatDate(value) {
    const date = new Date(value);
    return Number.isNaN(date.getTime()) ? "Дата неизвестна" : date.toLocaleString("ru-RU");
  }

  async function refreshAdmins() {
    adminList.replaceChildren();
    const admins = await request("/admin/admins");
    if (!admins.length) {
      adminList.innerHTML = '<p class="empty-list">Администраторов пока нет.</p>';
      return;
    }
    admins.forEach((admin) => {
      const row = document.createElement("div");
      row.className = "admin-list-row";
      const name = document.createElement("b");
      name.textContent = admin.login;
      const detail = document.createElement("span");
      detail.textContent = `${Number(admin.is_active) ? "Активен" : "Отключён"} · создан ${formatDate(admin.created_at)}`;
      row.append(name, detail);
      adminList.append(row);
    });
  }

  async function refreshLogs() {
    const [sources, exports] = await Promise.all([
      request("/admin/log-sources"),
      request("/admin/log-exports"),
    ]);
    logSourceList.replaceChildren();
    if (!sources.length) {
      logSourceList.innerHTML = '<p class="empty-list">Источники логов не настроены.</p>';
    }
    sources.forEach((source) => {
      const label = document.createElement("label");
      label.className = `log-source${source.available ? "" : " log-source-unavailable"}`;
      const checkbox = document.createElement("input");
      checkbox.type = "checkbox";
      checkbox.name = "source";
      checkbox.value = source.id;
      checkbox.disabled = !source.available;
      const details = document.createElement("span");
      details.className = "log-source-details";
      const title = document.createElement("b");
      title.textContent = source.name;
      const description = document.createElement("small");
      description.textContent = source.available
        ? `${source.file_count} файл(ов), ${formatBytes(source.size_bytes)}`
        : "Файл лога пока не найден на сервере";
      details.append(title, description);
      const checkmark = document.createElement("i");
      checkmark.textContent = source.available ? "Выбрать" : "Недоступен";
      label.append(checkbox, details, checkmark);
      logSourceList.append(label);
    });

    logExportList.replaceChildren();
    if (!exports.length) {
      logExportList.innerHTML = '<p class="empty-list">Выгрузок пока нет.</p>';
      return;
    }
    exports.forEach((item) => {
      const row = document.createElement("article");
      row.className = "log-export-row";
      const icon = document.createElement("span");
      icon.className = "file-icon";
      icon.setAttribute("aria-hidden", "true");
      icon.textContent = "▤";
      const details = document.createElement("div");
      details.className = "log-export-details";
      const title = document.createElement("b");
      title.textContent = (item.sources || []).map((source) => source.name).join(", ") || "Логи сервиса";
      const meta = document.createElement("small");
      meta.textContent = `Создан ${formatDate(item.created_at)} · ${item.file_count} файл(ов) · ${formatBytes(item.size_bytes)} · хранится до ${formatDate(item.expires_at)}`;
      details.append(title, meta);
      const actions = document.createElement("div");
      actions.className = "log-export-actions";
      const download = document.createElement("button");
      download.type = "button";
      download.className = "button primary small-button";
      download.textContent = "Скачать";
      download.addEventListener("click", () => downloadLogExport(item.id).catch((error) => showNotice(error.message, true)));
      const remove = document.createElement("button");
      remove.type = "button";
      remove.className = "button ghost small-button";
      remove.textContent = "Удалить";
      remove.addEventListener("click", async () => {
        try {
          await request(`/admin/log-exports/${item.id}`, { method: "DELETE" });
          await refreshLogs();
          showNotice("Выгрузка удалена с сервера.");
        } catch (error) {
          showNotice(error.message, true);
        }
      });
      actions.append(download, remove);
      row.append(icon, details, actions);
      logExportList.append(row);
    });
  }

  async function downloadLogExport(exportId) {
    const response = await fetch(`${api}/admin/log-exports/${exportId}/download`, {
      headers: { Authorization: `Bearer ${token}` },
    });
    if (response.status === 401) {
      logout();
      throw new Error("Сеанс завершён. Войдите снова.");
    }
    if (!response.ok) {
      const payload = await response.json().catch(() => ({}));
      throw new Error(payload.detail || `Не удалось скачать архив (${response.status})`);
    }
    const blobUrl = URL.createObjectURL(await response.blob());
    const link = document.createElement("a");
    link.href = blobUrl;
    link.download = `send-to-print-logs-${exportId.slice(0, 8)}.zip`;
    document.body.append(link);
    link.click();
    link.remove();
    URL.revokeObjectURL(blobUrl);
  }

  async function refreshData() {
    showNotice("Загружаю список точек и франшиз…");
    const [shopResult, franchiseResult] = await Promise.all([
      request("/admin/shops"),
      request("/admin/franchise"),
    ]);
    shops = Array.isArray(shopResult) ? shopResult : [];
    franchises = Array.isArray(franchiseResult) ? franchiseResult : [];
    fillShopSelect();
    if (selectedShop) shopSelect.value = String(selectedShop);
    fillFranchiseSelect($("#create-franchise"));
    fillFranchiseSelect($("#edit-franchise"));
    if (selectedShop) {
      const stillExists = shops.some((shop) => Number(shop.ID_shop) === Number(selectedShop));
      if (stillExists) await loadShop(selectedShop);
      else {
        selectedShop = null;
        editForm.classList.add("hidden");
      }
    }
    showNotice(`Данные обновлены: точек — ${shops.length}, франшиз — ${franchises.length}.`);
  }

  async function loadShop(shopId) {
    if (!shopId) {
      selectedShop = null;
      editForm.classList.add("hidden");
      return;
    }
    const shop = await request(`/admin/shops/${shopId}`);
    selectedShop = Number(shopId);
    const fields = editForm.elements;
    for (const key of ["name", "address", "w_hours", "price_bw", "price_cl", "login"]) {
      fields.namedItem(key).value = shop[key] ?? "";
    }
    fillFranchiseSelect($("#edit-franchise"), shop.franchise_id);
    fields.namedItem("password").value = "";
    const active = Number(shop.is_active) === 1;
    $("#toggle-shop-button").textContent = active ? "Выключить точку" : "Включить точку";
    $("#toggle-shop-button").dataset.nextState = active ? "0" : "1";
    editForm.classList.remove("hidden");
  }

  loginForm.addEventListener("submit", async (event) => {
    event.preventDefault();
    loginError.textContent = "";
    const button = loginForm.querySelector("button[type=submit]");
    button.disabled = true;
    let didLogin = false;
    try {
      const response = await request("/admin/auth/login", {
        method: "POST",
        body: JSON.stringify({
          login: $("#admin-login").value.trim(),
          password: $("#admin-password").value,
        }),
      });
      token = response.access_token;
      sessionStorage.setItem(tokenKey, token);
      showApp();
      didLogin = true;
    } catch (error) {
      loginError.textContent = error.message || "Не удалось войти";
    } finally {
      button.disabled = false;
    }
    if (didLogin) refreshData().catch((error) => showNotice(error.message, true));
  });

  document.querySelectorAll(".mode-button").forEach((button) => {
    button.addEventListener("click", () => {
      document.querySelectorAll(".mode-button").forEach((item) => item.classList.toggle("active", item === button));
      document.querySelectorAll(".mode-panel").forEach((panel) => panel.classList.add("hidden"));
      const mode = button.dataset.mode;
      const selectedPanel = mode === "edit-shop" ? $("#edit-shop-panel")
        : mode === "create-franchise" ? $("#create-franchise-form")
          : mode === "admins" ? $("#create-admin-form")
            : mode === "logs" ? $("#logs-panel") : $("#create-shop-form");
      selectedPanel.classList.remove("hidden");
      const copy = {
        "create-shop": ["ПОДКЛЮЧЕНИЕ", "Добавить точку печати", "Укажите данные копицентра и доступ сотрудника.", "＋"],
        "edit-shop": ["УПРАВЛЕНИЕ ТОЧКАМИ", "Редактировать точку", "Обновите данные точки или измените доступ.", "✎"],
        "create-franchise": ["ПОДКЛЮЧЕНИЕ", "Создать франшизу", "Добавьте платёжные реквизиты новой франшизы.", "◇"],
        admins: ["УПРАВЛЕНИЕ ДОСТУПОМ", "Администраторы", "Добавляйте отдельные аккаунты для панели.", "♙"],
        logs: ["ЖУРНАЛЫ СЕРВИСА", "Выгрузка логов", "Создайте архив выбранных логов и скачайте его.", "▤"],
      }[mode];
      $("#form-eyebrow").textContent = copy[0];
      $("#form-title").textContent = copy[1];
      $("#form-description").textContent = copy[2];
      $("#head-symbol").textContent = copy[3];
      showNotice("");
      if (mode === "admins") refreshAdmins().catch((error) => showNotice(error.message, true));
      if (mode === "logs") refreshLogs().catch((error) => showNotice(error.message, true));
    });
  });

  $("#create-shop-form").addEventListener("submit", async (event) => {
    event.preventDefault();
    const form = event.currentTarget;
    const values = Object.fromEntries(new FormData(form));
    try {
      const payload = {
        name: values.name.trim(), address: values.address.trim(), w_hours: values.w_hours.trim(),
        login: values.login.trim(), price_bw: Number(values.price_bw), price_cl: Number(values.price_cl),
        password: await hashPassword(values.password), franchise_id: Number(values.franchise_id),
      };
      await request("/admin/shops", { method: "POST", body: JSON.stringify(payload) });
      form.reset();
      form.elements.namedItem("login").value = "login";
      await refreshData();
      showNotice("Точка добавлена.");
    } catch (error) {
      showNotice(error.message, true);
    }
  });

  shopSelect.addEventListener("change", async () => {
    try {
      await loadShop(shopSelect.value);
      showNotice("");
    } catch (error) {
      showNotice(error.message, true);
    }
  });

  editForm.addEventListener("submit", async (event) => {
    event.preventDefault();
    if (!selectedShop) return;
    const values = Object.fromEntries(new FormData(editForm));
    try {
      const payload = {
        name: values.name.trim(), address: values.address.trim(), w_hours: values.w_hours.trim(),
        login: values.login.trim(), price_bw: Number(values.price_bw), price_cl: Number(values.price_cl),
        franchise_id: Number(values.franchise_id),
      };
      if (values.password) payload.password = await hashPassword(values.password);
      await request(`/admin/shops/${selectedShop}`, { method: "PATCH", body: JSON.stringify(payload) });
      await refreshData();
      showNotice("Изменения сохранены.");
    } catch (error) {
      showNotice(error.message, true);
    }
  });

  $("#toggle-shop-button").addEventListener("click", async (event) => {
    if (!selectedShop) return;
    try {
      await request(`/admin/shops/${selectedShop}`, {
        method: "PATCH",
        body: JSON.stringify({ is_active: Number(event.currentTarget.dataset.nextState) }),
      });
      await refreshData();
      showNotice("Статус точки изменён.");
    } catch (error) {
      showNotice(error.message, true);
    }
  });

  $("#create-franchise-form").addEventListener("submit", async (event) => {
    event.preventDefault();
    const form = event.currentTarget;
    const values = Object.fromEntries(new FormData(form));
    try {
      await request("/admin/franchise", {
        method: "POST",
        body: JSON.stringify({ name: values.name.trim(), yk_shop_id: values.yk_shop_id.trim(), yk_secret_key: values.yk_secret_key }),
      });
      form.reset();
      await refreshData();
      showNotice("Франшиза создана.");
    } catch (error) {
      showNotice(error.message, true);
    }
  });

  $("#create-admin-form").addEventListener("submit", async (event) => {
    event.preventDefault();
    const form = event.currentTarget;
    const values = Object.fromEntries(new FormData(form));
    try {
      await request("/admin/admins", {
        method: "POST",
        body: JSON.stringify({ login: values.login.trim(), password: values.password }),
      });
      form.reset();
      await refreshAdmins();
      showNotice("Администратор добавлен.");
    } catch (error) {
      showNotice(error.message, true);
    }
  });

  $("#log-export-form").addEventListener("submit", async (event) => {
    event.preventDefault();
    const sources = [...logSourceList.querySelectorAll("input[name=source]:checked")].map((input) => input.value);
    if (!sources.length) {
      showNotice("Выберите хотя бы один доступный лог.", true);
      return;
    }
    try {
      const archive = await request("/admin/log-exports", {
        method: "POST",
        body: JSON.stringify({ sources }),
      });
      await refreshLogs();
      showNotice(`Архив создан: ${archive.file_count} файл(ов), ${formatBytes(archive.size_bytes)}. Он будет храниться 3 дня.`);
    } catch (error) {
      showNotice(error.message, true);
    }
  });

  $("#refresh-button").addEventListener("click", () => refreshData().catch((error) => showNotice(error.message, true)));
  $("#refresh-admins-button").addEventListener("click", () => refreshAdmins().catch((error) => showNotice(error.message, true)));
  $("#refresh-exports-button").addEventListener("click", () => refreshLogs().catch((error) => showNotice(error.message, true)));
  $("#logout-button").addEventListener("click", logout);

  if (token) {
    showApp();
    refreshData().catch(() => logout());
  }
})();
