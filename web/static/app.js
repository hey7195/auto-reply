const state = {
  runtime: null,
  settings: null,
  conversations: [],
  failedOrders: [],
  selected: null,
  seenConversationActivity: {},
  refreshConversationsSeq: 0,
  messageRequestSeq: 0,
};

const $ = (id) => document.getElementById(id);

async function api(path, options = {}) {
  const response = await fetch(path, {
    headers: { "Content-Type": "application/json" },
    ...options,
  });
  if (!response.ok) {
    throw new Error(await responseErrorMessage(response));
  }
  return response.json();
}

async function responseErrorMessage(response) {
  const text = await response.text();
  try {
    const payload = JSON.parse(text);
    return payload.detail || payload.message || text;
  } catch (_error) {
    return text || `HTTP ${response.status}`;
  }
}

function showToast(message) {
  const toast = $("toast");
  toast.textContent = message;
  toast.hidden = false;
  clearTimeout(showToast.timer);
  showToast.timer = setTimeout(() => {
    toast.hidden = true;
  }, 2200);
}

function renderRuntime() {
  const runtime = state.runtime || {};
  const stateText = runtime.state || "unknown";
  const connectionText = runtime.connected
    ? "已连接"
    : stateText === "running"
      ? "连接中"
      : "未连接";
  $("toggleReplyButton").textContent = runtime.autoReplyEnabled ? "关闭自动回复" : "开启自动回复";
  renderStatusBadge(
    "stateBadge",
    `运行：${stateText}`,
    stateText === "running" ? "good" : stateText === "starting" ? "warn" : "neutral",
  );
  renderStatusBadge(
    "connectionBadge",
    connectionText,
    runtime.connected ? "good" : stateText === "running" ? "warn" : "neutral",
  );
  renderStatusBadge(
    "autoReplyBadge",
    runtime.autoReplyEnabled ? "自动回复：开启" : "自动回复：关闭",
    runtime.autoReplyEnabled ? "good" : "bad",
  );
}

function renderStatusBadge(id, text, tone) {
  const node = $(id);
  node.textContent = text;
  node.className = `status-badge ${tone}`;
}

function renderConversations() {
  const list = $("conversationList");
  list.innerHTML = "";
  if (!state.conversations.length) {
    list.innerHTML = '<p class="muted">暂无会话</p>';
    return;
  }
  state.conversations.forEach((item) => {
    const button = document.createElement("button");
    const role = item.last_role === "assistant" ? "已回复" : "买家消息";
    const time = item.last_timestamp ? new Date(item.last_timestamp).toLocaleString() : "";
    const title = conversationTitle(item);
    const active = state.selected && state.selected.chat_id === item.chat_id;
    const unread = isConversationUnread(item);
    button.type = "button";
    button.className = unread ? `conversation unread${active ? " active" : ""}` : `conversation${active ? " active" : ""}`;
    button.innerHTML = [
      `<div class="conversation-title-row"><strong>${escapeHtml(title)}</strong>${unread ? '<i class="conversation-unread-dot" title="未读消息" aria-label="未读消息"></i>' : ""}</div>`,
      `<span>${escapeHtml(item.last_content || "")}</span>`,
      `<small class="conversation-meta">${escapeHtml(role)}${time ? " · " + escapeHtml(time) : ""}</small>`,
    ].join("");
    button.addEventListener("click", () => selectConversation(item));
    list.appendChild(button);
  });
}

function conversationTitle(item) {
  if (!item) {
    return "";
  }
  return item.display_name || item.buyer_user_id || item.user_id || item.chat_id || "";
}

function conversationActivityKey(item) {
  if (!item) {
    return "";
  }
  return [item.chat_id || "", item.last_role || "", item.last_timestamp || "", item.last_content || ""].join("\u001f");
}

function markConversationRead(item) {
  if (!item || !item.chat_id) {
    return;
  }
  state.seenConversationActivity[item.chat_id] = conversationActivityKey(item);
}

function isConversationUnread(item) {
  if (!item || !item.chat_id || (state.selected && state.selected.chat_id === item.chat_id)) {
    return false;
  }
  return state.seenConversationActivity[item.chat_id] !== conversationActivityKey(item);
}

function renderMessages(messages) {
  const list = $("messageList");
  list.innerHTML = "";
  if (!messages.length) {
    list.innerHTML = '<p class="muted">暂无消息</p>';
    return;
  }
  messages.forEach((item) => {
    const node = document.createElement("div");
    node.className = `message ${item.role || "user"}`;
    node.innerHTML = `<strong>${escapeHtml(roleLabel(item.role))}</strong><div>${escapeHtml(item.content || "")}</div>`;
    list.appendChild(node);
  });
}

function roleLabel(role) {
  if (role === "assistant") {
    return "自动回复";
  }
  if (role === "system") {
    return "系统";
  }
  return "买家";
}

function renderSettings() {
  const settings = state.settings || {};
  $("cardApiUrl").value = settings.cardApiUrl || "";
  $("cardApiMaxUses").value = settings.cardApiMaxUses || 5;
  $("cardApiDurationDays").value = settings.cardApiDurationDays || 1;
  $("welcomeText").value = settings.welcomeText || "";
  $("replyRulesText").value = settings.replyRulesText || "";
  $("autoReplyEnabled").checked = Boolean(settings.autoReplyEnabled);
  $("deliveryEnabled").checked = Boolean(settings.deliveryEnabled);
  $("simulateHumanTyping").checked = Boolean(settings.simulateHumanTyping);
  $("cardApiToken").placeholder = settings.cardApiTokenConfigured ? "已配置，留空不修改" : "未配置";
}

function renderFailedOrders() {
  const list = $("failedOrderList");
  list.innerHTML = "";
  if (!state.failedOrders.length) {
    list.innerHTML = '<p class="muted">暂无发货失败订单</p>';
    return;
  }
  state.failedOrders.forEach((item) => {
    const card = document.createElement("article");
    card.className = "delivery-card";
    card.innerHTML = [
      '<div class="delivery-card-title">发货失败</div>',
      `<div class="delivery-card-row"><span>原因：</span><strong>${escapeHtml(item.last_error || "卡密接口返回库存不足")}</strong></div>`,
      `<div class="delivery-card-row"><span>订单号：</span><strong>${escapeHtml(item.order_id || "")}</strong></div>`,
      `<div class="delivery-card-row"><span>买家：</span><strong>${escapeHtml(item.buyer_name || item.buyer_user_id || "")}</strong></div>`,
      '<div class="delivery-card-actions"></div>',
    ].join("");
    const actions = card.querySelector(".delivery-card-actions");
    actions.appendChild(orderActionButton("重新生成卡密", () => redeliverOrder(item.order_id)));
    actions.appendChild(orderActionButton("手动发货", () => markManualDelivered(item.order_id)));
    actions.appendChild(orderActionButton("标记已处理", () => markOrderHandled(item.order_id)));
    list.appendChild(card);
  });
}

function orderActionButton(text, onClick) {
  const button = document.createElement("button");
  button.type = "button";
  button.className = text === "重新生成卡密" ? "" : "secondary";
  button.textContent = text;
  button.addEventListener("click", onClick);
  return button;
}

async function refreshRuntime() {
  state.runtime = await api("/api/runtime/status");
  renderRuntime();
}

async function refreshSettings() {
  state.settings = await api("/api/settings");
  renderSettings();
}

async function refreshFailedOrders() {
  state.failedOrders = await api("/api/orders");
  renderFailedOrders();
}

async function refreshConversations({ preserveSelection = true, selectFirstWhenMissing = true } = {}) {
  const requestSeq = ++state.refreshConversationsSeq;
  const selectedChatId = state.selected && state.selected.chat_id;
  const conversations = await api("/api/conversations");
  if (requestSeq !== state.refreshConversationsSeq) {
    return;
  }
  state.conversations = conversations;
  if (preserveSelection && selectedChatId) {
    state.selected = state.conversations.find((item) => item.chat_id === selectedChatId) || null;
  } else if (selectFirstWhenMissing && state.conversations.length) {
    state.selected = state.conversations[0];
  } else {
    state.selected = null;
  }
  if (state.selected) {
    markConversationRead(state.selected);
  }
  renderConversations();
  if (state.selected) {
    await loadMessages(state.selected.chat_id);
  } else {
    $("chatTitle").textContent = "消息";
    renderMessages([]);
  }
}

async function refreshSelectedMessages() {
  if (!state.selected) {
    return;
  }
  await loadMessages(state.selected.chat_id);
}

async function selectConversation(item) {
  state.selected = item;
  markConversationRead(item);
  $("chatTitle").textContent = `消息：${conversationTitle(item)}`;
  renderConversations();
  await loadMessages(item.chat_id);
}

async function loadMessages(chatId) {
  const requestSeq = ++state.messageRequestSeq;
  $("chatTitle").textContent = `消息：${conversationTitle(state.selected) || chatId}`;
  const messages = await api(`/api/conversations/${encodeURIComponent(chatId)}/messages`);
  if (requestSeq !== state.messageRequestSeq || !state.selected || state.selected.chat_id !== chatId) {
    return;
  }
  renderMessages(messages);
  markConversationRead(state.conversations.find((item) => item.chat_id === chatId) || state.selected);
  renderConversations();
}

async function saveSettings(event) {
  event.preventDefault();
  const payload = {
    autoReplyEnabled: $("autoReplyEnabled").checked,
    deliveryEnabled: $("deliveryEnabled").checked,
    simulateHumanTyping: $("simulateHumanTyping").checked,
    cardApiUrl: $("cardApiUrl").value,
    cardApiToken: $("cardApiToken").value,
    cardApiMaxUses: Number($("cardApiMaxUses").value || 5),
    cardApiDurationDays: Number($("cardApiDurationDays").value || 1),
    welcomeText: $("welcomeText").value,
    replyRulesText: $("replyRulesText").value,
  };
  try {
    state.settings = await api("/api/settings", {
      method: "PUT",
      body: JSON.stringify(payload),
    });
    $("cardApiToken").value = "";
    renderSettings();
    showToast("设置已保存");
  } catch (error) {
    showToast(`保存失败：${error.message}`);
  }
}

async function sendReply(event) {
  event.preventDefault();
  if (!state.selected) {
    showToast("请先选择会话");
    return;
  }
  const text = $("replyText").value.trim();
  if (!text) {
    showToast("回复内容不能为空");
    return;
  }
  try {
    await api(`/api/conversations/${encodeURIComponent(state.selected.chat_id)}/reply`, {
      method: "POST",
      body: JSON.stringify({ buyerUserId: state.selected.buyer_user_id || state.selected.user_id, text }),
    });
    $("replyText").value = "";
    showToast("已发送");
    await refreshConversations();
  } catch (error) {
    showToast(`发送失败：${error.message}`);
  }
}

async function deleteSelectedConversation() {
  if (!state.selected) {
    showToast("请先选择会话");
    return;
  }
  if (!confirm("确定删除当前会话？")) {
    return;
  }
  try {
    await api(`/api/conversations/${encodeURIComponent(state.selected.chat_id)}`, {
      method: "DELETE",
    });
    state.selected = null;
    $("chatTitle").textContent = "消息";
    renderMessages([]);
    showToast("会话已删除");
    await refreshConversations({ preserveSelection: false, selectFirstWhenMissing: false });
  } catch (error) {
    showToast(`删除失败：${error.message}`);
  }
}

async function redeliverOrder(orderId) {
  try {
    await api(`/api/orders/${encodeURIComponent(orderId)}/redeliver`, { method: "POST" });
    showToast("已重新请求生成卡密");
    await refreshFailedOrders();
  } catch (error) {
    showToast(`重新生成失败：${error.message}`);
  }
}

async function markManualDelivered(orderId) {
  try {
    await api(`/api/orders/${encodeURIComponent(orderId)}/manual-delivered`, { method: "POST" });
    showToast("已标记手动发货");
    await refreshFailedOrders();
  } catch (error) {
    showToast(`标记失败：${error.message}`);
  }
}

async function markOrderHandled(orderId) {
  try {
    await api(`/api/orders/${encodeURIComponent(orderId)}/mark-handled`, { method: "POST" });
    showToast("已标记处理");
    await refreshFailedOrders();
  } catch (error) {
    showToast(`标记失败：${error.message}`);
  }
}

function escapeHtml(value) {
  return String(value).replace(/[&<>"']/g, (char) => ({
    "&": "&amp;",
    "<": "&lt;",
    ">": "&gt;",
    '"': "&quot;",
    "'": "&#39;",
  }[char]));
}

function bindEvents() {
  $("startButton").addEventListener("click", async () => {
    state.runtime = await api("/api/runtime/start", { method: "POST" });
    renderRuntime();
  });
  $("stopButton").addEventListener("click", async () => {
    state.runtime = await api("/api/runtime/stop", { method: "POST" });
    renderRuntime();
  });
  $("toggleReplyButton").addEventListener("click", async () => {
    const enabled = !(state.runtime && state.runtime.autoReplyEnabled);
    state.runtime = await api(`/api/auto-reply/${enabled ? "enable" : "disable"}`, { method: "POST" });
    renderRuntime();
  });
  $("refreshButton").addEventListener("click", refreshConversations);
  $("deleteConversationButton").addEventListener("click", deleteSelectedConversation);
  $("settingsForm").addEventListener("submit", saveSettings);
  $("replyForm").addEventListener("submit", sendReply);
  $("replyText").addEventListener("keydown", (event) => {
    if (event.key === "Enter" && !event.shiftKey && !event.ctrlKey && !event.metaKey) {
      event.preventDefault();
      $("replyForm").requestSubmit();
    }
  });
}

async function boot() {
  bindEvents();
  try {
    await Promise.all([refreshRuntime(), refreshSettings(), refreshConversations(), refreshFailedOrders()]);
    setInterval(refreshRuntime, 2000);
    setInterval(refreshConversations, 3000);
    setInterval(refreshFailedOrders, 5000);
  } catch (error) {
    showToast(`加载失败：${error.message}`);
  }
}

boot();
