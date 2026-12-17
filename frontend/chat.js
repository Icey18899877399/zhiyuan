// 智源平台 - 对话页面脚本（M3 中枢路由版）
//
// 后端契约：POST /api/chat
//   body: { question, agent?, profile? }
//   resp: { success, answer, intent, sub_intent?, retrieved, routing }
// agent 传空 → 中枢路由自动识别；传领域类别 → 手动指定领域（仍带子意图识别）。
// routing 内含意图识别结果、调度计划、受众画像与耗时，本页负责把过程讲给用户看。

const AUTO_AGENT = { key: "auto", name: "🧭 智能路由", guide: "直接问我任何校园问题，我会自动识别意图并调度对应的领域 Agent", category: null };

const agents = [
  AUTO_AGENT,
  { key: "study", name: "📖学业agent", guide: "你想了解哪些课程安排或学业政策？", category: "学业" },
  { key: "activity", name: "🪁活动agent", guide: "你想了解什么方面的校园活动？", category: "活动" },
  { key: "party", name: "🀄党团agent", guide: "你想了解党团事务的哪些内容？", category: "党团" },
  { key: "career", name: "🎓就业agent", guide: "升学、求职、就业手续或学院就业数据，都可以问我", category: "就业" },
  { key: "admin", name: "💼行政agent", guide: "你想办理哪项行政事务？", category: "其他" }
];

const agentTabs = document.getElementById("agentTabs");
const chatInput = document.getElementById("chatInput");
const chatBoard = document.getElementById("chatBoard");
const routeLine = document.getElementById("routeLine");
let currentAgent = agents[0];
let routeMode = "manual";

// 相对路径：FastAPI 单端口托管前端静态文件 + API，无需 BACKEND_URL
const API_URL = "/api/chat";

function renderAgentTabs() {
  agentTabs.innerHTML = "";
  agents.forEach((agent) => {
    const btn = document.createElement("button");
    btn.textContent = agent.name;
    if (agent.key === currentAgent.key) {
      btn.classList.add("active");
    }
    btn.addEventListener("click", () => {
      currentAgent = agent;
      chatInput.placeholder = agent.guide;
      renderAgentTabs();
      const tip = document.createElement("div");
      tip.className = "msg bot";
      tip.textContent = agent.key === "auto"
        ? "已切换到智能路由：我会先识别你的意图，再调度对应的领域 Agent 作答。"
        : `已切换到${agent.name}，${agent.guide}`;
      chatBoard.appendChild(tip);
      chatBoard.scrollTop = chatBoard.scrollHeight;
    });
    agentTabs.appendChild(btn);
  });
}

function syncAutoRoutedAgent(result) {
  const category = Array.isArray(result.intents) ? result.intents[0] : null;
  const routedAgent = agents.find((agent) => agent.category === category);
  if (!routedAgent || routedAgent.key === currentAgent.key) {
    return;
  }

  currentAgent = routedAgent;
  renderAgentTabs();
}

renderAgentTabs();

function getProfile() {
  // 「身份设置」页保存的画像随问随传，后端用于差异化回答
  try {
    return JSON.parse(localStorage.getItem("agent_profile") || "{}");
  } catch (_) {
    return {};
  }
}

async function sendMessageToBackend(question) {
  const response = await fetch(API_URL, {
    method: "POST",
    headers: { "Content-Type": "application/json" },
    body: JSON.stringify({
      question: question,
      agent: currentAgent.category,          // auto 模式下为 null → 走中枢路由
      profile: getProfile()
    })
  });
  if (!response.ok) {
    const text = await response.text().catch(() => "");
    throw new Error(`HTTP ${response.status}: ${text || response.statusText}`);
  }
  return await response.json();
}

// ─────────── 极简 Markdown 渲染（先转义再解析，防注入） ───────────
function escapeHtml(s) {
  return s.replace(/&/g, "&amp;").replace(/</g, "&lt;").replace(/>/g, "&gt;");
}

function inlineMd(s) {
  return escapeHtml(s)
    .replace(/\*\*([^*]+)\*\*/g, "<strong>$1</strong>")
    .replace(/\[([^\]]+)\]\((https?:[^)]+)\)/g, '<a href="$2" target="_blank" rel="noopener">$1</a>');
}

function renderMarkdown(text) {
  const lines = (text || "").split("\n");
  let html = "", inTable = false;
  const closeTable = () => { if (inTable) { html += "</tbody></table>"; inTable = false; } };

  lines.forEach((raw) => {
    const line = raw.trimEnd();
    if (/^\|.*\|$/.test(line.trim())) {
      const cells = line.trim().slice(1, -1).split("|").map((c) => c.trim());
      if (/^[-: ]+$/.test(cells.join(""))) return;   // 表头分隔行
      if (!inTable) { html += '<table class="data-table"><tbody>'; inTable = true; }
      html += "<tr>" + cells.map((c) => `<td>${inlineMd(c)}</td>`).join("") + "</tr>";
      return;
    }
    closeTable();
    if (!line.trim()) { html += "<br/>"; return; }
    if (line.trim().startsWith(">")) { html += `<blockquote class="md-quote">${inlineMd(line.trim().slice(1).trim())}</blockquote>`; return; }
    if (/^[-—-]{3,}$/.test(line.trim())) { html += "<hr/>"; return; }
    html += inlineMd(line) + "<br/>";
  });
  closeTable();
  return html;
}

// ─────────── 路由过程渲染 ───────────
function renderRouting(routing) {
  if (!routing || !routing.intent) return "";
  const it = routing.intent;
  const chips = [];
  chips.push(`<span class="chip chip-primary">${it.primary_name || it.primary}</span>`);
  if (it.sub_intent_name) chips.push(`<span class="chip">${it.sub_intent_name}</span>`);
  (it.secondary || []).forEach((k) => {
    const d = (routing.domains || []).find((x) => x.domain === k);
    chips.push(`<span class="chip chip-secondary">+${d ? d.domain_name : k}</span>`);
  });
  if (routing.audience && routing.audience.key !== "default") {
    chips.push(`<span class="chip chip-audience">👤${routing.audience.name}</span>`);
  }
  chips.push(`<span class="chip chip-mode">${it.mode === "llm" ? "LLM 识别" : it.mode && it.mode.startsWith("manual") ? "手动指定" : "规则识别"} · ${Math.round(routing.latency_ms)}ms</span>`);

  const steps = [`🧭 意图识别 → <strong>${it.primary_name || ""}${it.sub_intent_name ? " · " + it.sub_intent_name : ""}</strong>`];
  (routing.domains || []).forEach((d) => {
    const q = d.question && d.question !== routing.intentQuestion ? `（子问题：${escapeHtml(d.question).slice(0, 30)}…）` : "";
    steps.push(`↳ 调度 <strong>${d.emoji}${d.domain_name}</strong>${d.sub_intent_name ? "·" + d.sub_intent_name : ""}${q}，检索命中 ${d.ref_count} 条${d.structured ? " + 就业数据表" : ""}`);
  });

  return `
    <div class="route-steps">${steps.map((s) => `<div class="route-step">${s}</div>`).join("")}</div>
    <div class="intent-chips">${chips.join("")}</div>`;
}

function renderHandoff(domains) {
  if (!domains) return "";
  const notes = [...new Set(domains.map((d) => d.handoff_note).filter(Boolean))];
  if (!notes.length) return "";
  return notes.map((n) => `<div class="handoff-note">🔗 跨域交接：${escapeHtml(n)}</div>`).join("");
}

function renderRetrieved(items) {
  if (!items || items.length === 0) {
    return null;
  }
  const lines = items.map((it) => {
    const url = it.source_url || "#";
    return `<li><a href="${url}" target="_blank" rel="noopener">${escapeHtml(it.title)}</a> <span class="subtext">[${escapeHtml(it.source)}]</span></li>`;
  });
  details.appendChild(list);
  return details;
}

function renderAnswer(result, intentLabel) {
  const message = document.createElement("div");
  message.className = "msg bot";

  const heading = document.createElement("strong");
  heading.textContent = `[${intentLabel}]`;
  message.appendChild(heading);

  const metadata = document.createElement("span");
  metadata.className = "subtext";
  const expertLabel = result.experts && result.experts.length
    ? ` · 专家：${result.experts.join("、")}`
    : "";
  const routeSourceLabels = {
    manual: "手动选择",
    rules: "关键词规则",
    llm: "大模型识别"
  };
  const routeSourceLabel = routeSourceLabels[result.route_source] || "未知";
  const answerModeLabels = {
    llm: "大模型专家回答",
    retrieval_fallback: "本地检索降级",
    no_context: "无可靠资料，未调用模型"
  };
  const answerMode = answerModeLabels[result.answer_mode] || "未知回答方式";
  metadata.textContent = `${expertLabel} · 路由：${routeSourceLabel} · 置信度 ${(Number(result.confidence || 0) * 100).toFixed(0)}% · ${answerMode}`;
  message.appendChild(metadata);

  (result.warnings || []).forEach((warningText) => {
    const warning = document.createElement("div");
    warning.className = "answer-warning";
    warning.textContent = warningText;
    message.appendChild(warning);
  });

  const answer = document.createElement("div");
  answer.className = "answer-text";
  answer.textContent = result.answer || "";
  message.appendChild(answer);

  const references = renderRetrieved(result.retrieved);
  if (references) {
    message.appendChild(references);
  }
  return message;
}

async function sendMessage() {
  const text = chatInput.value.trim();
  if (!text) {
    return;
  }

  const userMsg = document.createElement("div");
  userMsg.className = "msg user";
  userMsg.textContent = text;
  chatBoard.appendChild(userMsg);

  chatInput.value = "";
  chatBoard.scrollTop = chatBoard.scrollHeight;

  const loadingMsg = document.createElement("div");
  loadingMsg.className = "msg bot routing-msg";
  loadingMsg.textContent = currentAgent.key === "auto"
    ? "🧭 意图识别中，正在调度领域 Agent…"
    : "正在思考中...";
  chatBoard.appendChild(loadingMsg);
  chatBoard.scrollTop = chatBoard.scrollHeight;

  const requestMode = routeMode;
  const requestAgent = currentAgent;

  try {
    const result = await sendMessageToBackend(text, requestMode, requestAgent);
    chatBoard.removeChild(loadingMsg);

    const botMsg = document.createElement("div");
    botMsg.className = "msg bot";
    const refs = renderRetrieved(result.retrieved);
    botMsg.innerHTML = `
      ${renderRouting(result.routing)}
      ${renderHandoff(result.routing && result.routing.domains)}
      <div class="answer-body">${renderMarkdown(result.answer || "")}</div>
      ${refs}`;
    chatBoard.appendChild(botMsg);
    chatBoard.scrollTop = chatBoard.scrollHeight;
  } catch (error) {
    chatBoard.removeChild(loadingMsg);
    const errorMsg = document.createElement("div");
    errorMsg.className = "msg bot";
    errorMsg.textContent = `服务暂时不可用：${error.message}`;
    chatBoard.appendChild(errorMsg);
    chatBoard.scrollTop = chatBoard.scrollHeight;
  }
}

const routeModeToggle = document.getElementById("routeModeToggle");
function updateRouteModeToggle() {
  routeModeToggle.querySelectorAll("[data-route-mode]").forEach((button) => {
    const isActive = button.dataset.routeMode === routeMode;
    button.classList.toggle("active", isActive);
    button.setAttribute("aria-pressed", String(isActive));
  });
}

updateRouteModeToggle();
routeModeToggle.addEventListener("click", (event) => {
  const button = event.target.closest("[data-route-mode]");
  if (!button || button.dataset.routeMode === routeMode) {
    return;
  }

  routeMode = button.dataset.routeMode;
  updateRouteModeToggle();
  chatInput.placeholder = routeMode === "auto"
    ? "直接输入问题，系统自动分配专家"
    : currentAgent.guide;
  routeLine.textContent = routeMode === "auto"
    ? "自动路由已开启，将按问题识别一个或多个专家"
    : "手动路由已开启，使用当前 Agent 标签";
});

document.getElementById("sendBtn").addEventListener("click", sendMessage);
chatInput.addEventListener("keydown", (event) => {
  if (event.key === "Enter") {
    sendMessage();
  }
});

// 欢迎语
(function welcome() {
  const w = document.createElement("div");
  w.className = "msg bot";
  w.innerHTML = "你好，我是「智源」中枢路由助手 🧭<br/>" +
    "直接描述你的问题（也可以一次问两件事），我会自动识别意图并调度 " +
    "<strong>学业 / 活动 / 党团 / 就业 / 行政</strong> 领域 Agent 并行作答；" +
    "在「身份设置」页填写年级与标签后，回答会更贴合你的处境。";
  chatBoard.appendChild(w);
})();
