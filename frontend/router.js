// 路由总览页：意图体系可视化 + 实时路由预览
// 契约：GET /api/intents/taxonomy、GET /api/intents/capability、POST /api/intents/preview

function escapeHtml(s) {
  return String(s ?? "").replace(/&/g, "&amp;").replace(/</g, "&lt;").replace(/>/g, "&gt;");
}

// ─────────── 意图体系树 ───────────
function renderDomainTree(payload) {
  const host = document.getElementById("domainTree");
  host.innerHTML = payload.domains.map((d) => {
    const subs = (d.sub_intents || []).map(
      (s) => `<li class="tree-sub"><span class="chip">${escapeHtml(s.name)}</span><span class="tree-intro">${escapeHtml(s.intro)}</span></li>`
    ).join("");
    return `
      <div class="tree-domain">
        <div class="tree-domain-head"><span class="tree-emoji">${d.emoji}</span>
          <strong>${escapeHtml(d.name)}</strong>
          <span class="subtext">检索分类：${d.category ? escapeHtml(d.category) : "不限"}</span>
        </div>
        <div class="tree-intro">${escapeHtml(d.intro)}</div>
        ${subs ? `<ul class="tree-subs">${subs}</ul>` : ""}
      </div>`;
  }).join("");
}

function renderHandoffRules(payload) {
  const host = document.getElementById("handoffRules");
  host.innerHTML = payload.handoff_rules.map((r) => `
    <div class="rule-card">
      <div class="rule-head"><strong>${escapeHtml(r.scene)}</strong>
        <span class="chip chip-primary">${escapeHtml(r.owner_name)}主责</span>
        ${r.handoff_to_names.length ? `<span class="chip chip-secondary">↔ ${r.handoff_to_names.map(escapeHtml).join("、")}</span>` : ""}
      </div>
      <div class="rule-note">${escapeHtml(r.note)}</div>
    </div>`).join("");
}

function renderAudiences(payload) {
  const host = document.getElementById("audienceList");
  host.innerHTML = payload.audiences.map((a) => `
    <div class="rule-card">
      <div class="rule-head"><strong>👤 ${escapeHtml(a.name)}</strong></div>
      <div class="rule-note">${escapeHtml(a.focus)}</div>
    </div>`).join("");
}

function renderCapability(cap) {
  const host = document.getElementById("dataCapability");
  host.innerHTML = `
    <div class="rule-card">
      <div class="rule-head"><strong>指标 ${cap.indicators.length} 项</strong></div>
      <div class="rule-note">${cap.indicators.map(escapeHtml).join(" · ")}</div>
    </div>
    <div class="rule-card">
      <div class="rule-head"><strong>数据维度</strong></div>
      <div class="rule-note">专业：${cap.majors.map(escapeHtml).join("、")}<br/>学历：${cap.degrees.map(escapeHtml).join("、")} ｜ 年份：${cap.years.map(escapeHtml).join(" / ")}</div>
    </div>
    <div class="rule-card">
      <div class="rule-head"><strong>口径</strong>${cap.is_sample ? '<span class="chip chip-secondary">示例数据</span>' : '<span class="chip">正式口径</span>'}</div>
      <div class="rule-note">${escapeHtml(cap.note)}</div>
    </div>`;
}

// ─────────── 路由预览 ───────────
async function runPreview(question) {
  const host = document.getElementById("previewResult");
  host.innerHTML = '<div class="msg bot">🧭 识别中…</div>';
  try {
    const resp = await fetch("/api/intents/preview", {
      method: "POST",
      headers: { "Content-Type": "application/json" },
      body: JSON.stringify({ question })
    });
    if (!resp.ok) throw new Error(`HTTP ${resp.status}`);
    const data = await resp.json();
    const it = data.intent;
    const modeText = it.mode === "llm" ? "LLM 识别" : it.mode && it.mode.startsWith("manual") ? "手动指定" : "规则识别";
    const branches = (data.dispatch || []).map((d, i) => `
      <div class="dispatch-branch">
        <div class="route-step">↳ 分支 ${i + 1}：<strong>${escapeHtml(d.domain_name)}</strong>${d.sub_intent_name ? " · " + escapeHtml(d.sub_intent_name) : ""}</div>
        <div class="tree-intro">子问题：${escapeHtml(d.question)}</div>
        <ul class="dispatch-refs">${(d.retrieved || []).map((r) => `<li>📎 ${escapeHtml(r.title)} <span class="subtext">[${escapeHtml(r.category)}]</span></li>`).join("") || '<li class="subtext">（检索为空）</li>'}</ul>
      </div>`).join("");
    host.innerHTML = `
      <div class="route-steps">
        <div class="route-step">🧭 意图识别 → <strong>${escapeHtml(it.primary_name)}</strong>${it.sub_intent_name ? " · " + escapeHtml(it.sub_intent_name) : ""}（置信度 ${(it.confidence * 100).toFixed(0)}%，${modeText}）</div>
        ${it.compound ? '<div class="route-step">🔀 判定为<strong>复合意图</strong>，将并行调度多个领域 Agent 后汇聚结果</div>' : '<div class="route-step">✅ 单一领域，单路调度</div>'}
      </div>
      <div class="intent-chips">
        <span class="chip chip-primary">${escapeHtml(it.primary_name)}</span>
        ${it.sub_intent_name ? `<span class="chip">${escapeHtml(it.sub_intent_name)}</span>` : ""}
        ${(it.secondary || []).map(() => "").join("")}
      </div>
      ${branches}`;
  } catch (e) {
    host.innerHTML = `<div class="msg bot">预览失败：${escapeHtml(e.message)}（请确认后端已启动）</div>`;
  }
}

// ─────────── 初始化 ───────────
async function init() {
  try {
    const [taxonomy, capability] = await Promise.all([
      fetch("/api/intents/taxonomy").then((r) => r.json()),
      fetch("/api/intents/capability").then((r) => r.json())
    ]);
    renderDomainTree(taxonomy);
    renderHandoffRules(taxonomy);
    renderAudiences(taxonomy);
    renderCapability(capability);
  } catch (e) {
    document.getElementById("domainTree").textContent = "加载失败，请确认后端已启动：" + e.message;
  }

  document.getElementById("previewBtn").addEventListener("click", () => {
    const q = document.getElementById("previewInput").value.trim();
    if (q) runPreview(q);
  });
  document.getElementById("previewInput").addEventListener("keydown", (e) => {
    if (e.key === "Enter") document.getElementById("previewBtn").click();
  });
  document.querySelectorAll(".example-chip").forEach((btn) => {
    btn.addEventListener("click", () => {
      document.getElementById("previewInput").value = btn.dataset.q;
      runPreview(btn.dataset.q);
    });
  });
}

document.addEventListener("DOMContentLoaded", init);
