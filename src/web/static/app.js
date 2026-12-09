const state = {
  audits: [],
  selectedAuditId: null,
  templates: [],
  datasets: [],
  selectedDatasetId: null,
  selectedDataset: null,
  overview: null,
  revealedCredentials: new Set(),
  chatMessages: [],
  chatDetection: null,
};

const $ = (selector) => document.querySelector(selector);
const $$ = (selector) => [...document.querySelectorAll(selector)];

async function api(path, options = {}) {
  const res = await fetch(path, {
    credentials: "same-origin",
    headers: options.body instanceof FormData ? {} : { "Content-Type": "application/json" },
    ...options,
  });
  if (res.status === 401) {
    showLogin();
    throw new Error("未登录或会话已过期");
  }
  if (!res.ok) {
    const body = await res.json().catch(() => ({}));
    throw new Error(body.detail || `请求失败: ${res.status}`);
  }
  return res.json();
}

function showLogin() {
  $("#loginView").classList.remove("hidden");
  $("#appView").classList.add("hidden");
}

function showApp() {
  $("#loginView").classList.add("hidden");
  $("#appView").classList.remove("hidden");
}

function setView(name) {
  $$(".view").forEach((el) => el.classList.add("hidden"));
  $(`#${name}View`).classList.remove("hidden");
  $$(".nav-button").forEach((btn) => btn.classList.toggle("active", btn.dataset.view === name));
  const titles = {
    studio: ["Overview", "从数据源到验证证据、评测报告和模板复用的凭据审计工作台"],
    dataset: ["Datasets", "构造或管理带 ground truth 的样本集，用于审计和评测"],
    audit: ["Scans", "上传文件或扫描仓库，运行凭据发现与验证工作流"],
    chat: ["LLM Chat", "模拟用户与大语言模型对话，实时检测对话文本中的秘密泄露"],
    pipeline: ["Evidence Pipeline", "追踪 Extractor、Generator、Runner、Fixer 和 Learner 的执行证据"],
    reports: ["Reports", "对比 ground truth 和审计输出，定位命中、漏报和 pending 样本"],
    logs: ["日志", "查看审计任务的节点执行日志"],
    templates: ["Memory", "查看和维护 Learner 沉淀的验证模板"],
  };
  $("#viewTitle").textContent = titles[name][0];
  $("#viewSubtitle").textContent = titles[name][1];
}

function conversationText() {
  return state.chatMessages
    .map((message) => `${message.role === "user" ? "User" : "Assistant"}: ${message.content}`)
    .join("\n\n");
}

const localSecretPatterns = [
  ["OpenAI API Key", /\bsk-(?:proj-)?[A-Za-z0-9_-]{20,}\b/g],
  ["GitHub Token", /\bgh[pousr]_[A-Za-z0-9_]{20,}\b/g],
  ["AWS Access Key ID", /\bAKIA[0-9A-Z]{16}\b/g],
  ["Hugging Face Token", /\bhf_[A-Za-z0-9_-]{20,}\b/g],
  ["Sentry DSN", /https:\/\/[A-Za-z0-9_-]+@o\d+\.ingest\.[A-Za-z0-9.-]+\/\d+/g],
  ["Redis Connection String", /\bredis:\/\/[^\s'"<>]+/g],
  ["Postgres Connection String", /\bpostgres(?:ql)?:\/\/[^\s'"<>]+/g],
  ["MongoDB Connection String", /\bmongodb(?:\+srv)?:\/\/[^\s'"<>]+/g],
  ["Private Key", /-----BEGIN [A-Z ]*PRIVATE KEY-----[\s\S]*?-----END [A-Z ]*PRIVATE KEY-----/g],
  ["Password Assignment", /\b(?:password|passwd|pwd|secret|token|api_key|apikey)\s*[:=]\s*['"]?([^\s'",;]{6,})/gi],
];

function localDetectMessages(messages) {
  const findings = [];
  const seen = new Set();
  messages.forEach((message, messageIndex) => {
    const content = String(message.content || "");
    localSecretPatterns.forEach(([type, pattern]) => {
      pattern.lastIndex = 0;
      for (const match of content.matchAll(pattern)) {
        const secret = String(match[1] || match[0] || "").trim().replace(/^['"`]+|['"`]+$/g, "");
        if (secret.length < 6) continue;
        const key = `${messageIndex}:${type}:${secret}`;
        if (seen.has(key)) continue;
        seen.add(key);
        findings.push({
          message_index: messageIndex,
          role: message.role,
          type,
          secret,
          risk: "high",
          reason: "本地对话框检测到疑似凭据片段，内容尚未发送给模型。",
          source: "local-ui",
        });
      }
    });
  });
  return findings;
}

function localDetectionResult(messages, findings = localDetectMessages(messages)) {
  const sentMessages = messages.filter((message) => ["sent", "masked"].includes(message.status));
  const blockedMessages = messages.filter((message) => message.status === "blocked");
  const maskedMessages = messages.filter((message) => message.status === "masked");
  return {
    findings,
    checked_at: new Date().toISOString().slice(0, 19),
    model: "local-ui-guard",
    summary: {
      total_findings: findings.length,
      sent_to_llm: sentMessages.length,
      blocked: blockedMessages.length,
      masked: maskedMessages.length,
      secrets_sent: 0,
    },
    llm_record: {
      model_name: "local-ui-guard",
      duration_time: 0,
      total_tokens: 0,
      prompt_tokens: 0,
      completion_tokens: 0,
    },
  };
}

function maskSecrets(text, findings, messageIndex) {
  const targetFindings = findings
    .filter((finding) => Number(finding.message_index) === messageIndex && finding.secret)
    .sort((a, b) => String(b.secret).length - String(a.secret).length);
  let masked = String(text);
  targetFindings.forEach((finding) => {
    const label = `[MASKED:${finding.type || "Secret"}]`;
    masked = masked.split(String(finding.secret)).join(label);
  });
  return masked;
}

function renderChatMessages() {
  const container = $("#chatMessages");
  if (!container) return;
  if (!state.chatMessages.length) {
    container.innerHTML = `
      <div class="chat-empty-state">
        <strong>Local Guard protects this chat before anything leaves the browser.</strong>
        <span>输入日志、配置或排障对话。发现秘密时会本地标红、拦截或掩码后发送。</span>
        <div>
          <code>redis://default:pass@host:6379/0</code>
          <code>sk-proj-...</code>
          <code>ghp_...</code>
        </div>
      </div>
    `;
    return;
  }
  const messages = state.chatMessages;
  const findings = state.chatDetection?.findings || [];
  container.innerHTML = messages.map((message, index) => `
    <article class="chat-message ${message.role} status-${message.status || "sent"}">
      <div class="chat-role">
        <span>${message.role === "user" ? "User" : "LLM"}</span>
        ${message.status ? `<em>${chatStatusText(message.status)}</em>` : ""}
      </div>
      <div class="chat-bubble">${highlightLeaks(message.content, findings, index)}</div>
      ${message.sentContent && message.sentContent !== message.content ? `
        <details class="sent-payload">
          <summary>查看发送给模型的内容</summary>
          <pre>${escapeHtml(message.sentContent)}</pre>
        </details>
      ` : ""}
    </article>
  `).join("");
  container.scrollTop = container.scrollHeight;
}

function chatStatusText(status) {
  return {
    sent: "Sent",
    masked: "Masked",
    blocked: "Blocked",
    system: "Local Guard",
    pending: "Pending",
    failed: "Failed",
  }[status] || status;
}

function renderChatDraftReview(text = "", findings = [], messageIndex = 0) {
  const review = $("#chatDraftReview");
  if (!review) return;
  if (!String(text || "").trim() || !findings.length) {
    review.classList.add("hidden");
    review.innerHTML = "";
    return;
  }
  review.classList.remove("hidden");
  const masked = maskSecrets(text, findings, messageIndex);
  review.innerHTML = `
    <strong>本地预览：发现 ${findings.length} 处疑似秘密</strong>
    <div>${highlightLeaks(text, findings, messageIndex)}</div>
    <details>
      <summary>掩码后将发送</summary>
      <pre>${escapeHtml(masked)}</pre>
    </details>
  `;
}

function updateChatDraftState() {
  const form = $("#chatForm");
  if (!form) return { draft: "", findings: [], candidateMessages: state.chatMessages };
  const draft = String(new FormData(form).get("message") || "").trim();
  const candidateMessages = draft ? [...state.chatMessages, { role: "user", content: draft }] : state.chatMessages;
  const findings = draft ? localDetectMessages(candidateMessages) : [];
  const status = $("#chatDraftStatus");
  const send = $("#chatForm button[type='submit']");
  const mask = $("#maskAndSendBtn");
  if (status) {
    status.classList.toggle("safe", !findings.length);
    status.classList.toggle("blocked", findings.length > 0);
    status.innerHTML = findings.length
      ? `<strong>发送会被拦截</strong><span>发现 ${findings.length} 处疑似秘密。可先掩码再发送。</span>`
      : `<strong>Local Guard ready</strong><span>${draft ? "未发现明显秘密，可以发送。" : "输入内容会先在本地检测。"}</span>`;
  }
  if (send) {
    send.classList.toggle("danger-action", findings.length > 0);
    send.textContent = findings.length ? "发送（会拦截）" : "发送";
  }
  if (mask) {
    mask.disabled = !draft || !findings.length;
  }
  renderChatDraftReview(draft, findings, candidateMessages.length - 1);
  return { draft, findings, candidateMessages };
}

function highlightLeaks(text, findings, messageIndex) {
  const messageFindings = findings
    .filter((finding) => Number(finding.message_index) === messageIndex && finding.secret)
    .sort((a, b) => String(b.secret).length - String(a.secret).length);
  let segments = [{ text: String(text), leak: null }];
  messageFindings.forEach((finding) => {
    const secret = String(finding.secret || "");
    if (!secret) return;
    segments = segments.flatMap((segment) => {
      if (segment.leak) return [segment];
      const parts = segment.text.split(secret);
      if (parts.length === 1) return [segment];
      return parts.flatMap((part, index) => {
        const next = [{ text: part, leak: null }];
        if (index < parts.length - 1) next.push({ text: secret, leak: finding });
        return next;
      });
    });
  });
  return segments.map((segment) => {
    if (!segment.leak) return escapeHtml(segment.text);
    const title = `${segment.leak.type || "Secret"} · ${segment.leak.risk || "high"}`;
    return `<mark class="leak-highlight" title="${escapeHtml(title)}">${escapeHtml(segment.text)}</mark>`;
  }).join("");
}

function renderChatDetection(result = state.chatDetection) {
  const badge = $("#chatLeakBadge");
  const panel = $("#chatDetectionResult");
  if (!badge || !panel) return;
  if (!result) {
    badge.textContent = "未检测";
    panel.className = "detail-empty";
    panel.textContent = "发送消息或检测当前对话后显示结果";
    return;
  }
  const findings = result.findings || [];
  const summary = result.summary || {};
  badge.textContent = findings.length ? `Blocked risk · ${findings.length}` : "Safe";
  panel.className = findings.length ? "chat-detection has-leak" : "chat-detection clean";
  panel.innerHTML = `
    <div class="detection-summary">
      <strong>${findings.length ? "Local Guard 已发现风险" : "Local Guard 未发现风险"}</strong>
      <span>${escapeHtml(result.llm_record?.model_name || result.model || "-")} · ${escapeHtml(result.checked_at || "")}</span>
    </div>
    <div class="guard-summary">
      <div><span class="muted">Findings</span><strong>${findings.length}</strong></div>
      <div><span class="muted">Sent to LLM</span><strong>${summary.sent_to_llm || 0}</strong></div>
      <div><span class="muted">Masked</span><strong>${summary.masked || 0}</strong></div>
      <div><span class="muted">Secrets sent</span><strong>${summary.secrets_sent || 0}</strong></div>
    </div>
    ${findings.length ? `
      <div class="leak-list">
        ${findings.map((finding) => `
          <article class="leak-item">
            <div class="item-head">
              <strong>${escapeHtml(finding.type || "Unknown")}</strong>
              <span class="badge status-failed">${escapeHtml(finding.risk || "high")}</span>
            </div>
            <code>${escapeHtml(finding.secret || "")}</code>
            <p>${escapeHtml(finding.reason || "检测到疑似凭据内容。")}</p>
            <small>${escapeHtml(finding.role || "user")} · message ${Number(finding.message_index || 0) + 1}</small>
          </article>
        `).join("")}
      </div>
    ` : `<p class="muted">本地检测没有识别到明确的密钥、令牌、连接串或账号密码组合。</p>`}
  `;
}

async function detectChatText(text = conversationText()) {
  const messages = state.chatMessages.length
    ? state.chatMessages
    : String(text || "").trim()
      ? [{ role: "user", content: String(text) }]
      : [];
  if (!messages.length) {
    state.chatDetection = localDetectionResult([]);
    renderChatDetection();
    renderChatMessages();
    return state.chatDetection;
  }
  const result = localDetectionResult(messages);
  state.chatDetection = result;
  renderChatDetection(result);
  renderChatMessages();
  return result;
}

async function callChatModel(messages) {
  return api("/api/chat/simulate", {
    method: "POST",
    body: JSON.stringify({ messages }),
  });
}

function modelContextMessages(messages = state.chatMessages) {
  return messages
    .filter((message) => ["sent", "masked"].includes(message.status) || !message.status)
    .filter((message) => ["user", "assistant"].includes(message.role))
    .map((message) => ({
      role: message.role,
      content: message.sentContent || message.content,
    }));
}

async function sendChatDraft({ mask = false, assumeClean = false } = {}) {
  const form = $("#chatForm");
  const draft = String(new FormData(form).get("message") || "").trim();
  if (!draft) return;

  const candidateMessages = [...state.chatMessages, { role: "user", content: draft }];
  const findings = localDetectMessages(candidateMessages);
  const result = localDetectionResult(candidateMessages, findings);
  const userMessageIndex = candidateMessages.length - 1;
  state.chatDetection = result;

  if (findings.length && !mask && !assumeClean) {
    renderChatDraftReview(draft, findings, userMessageIndex);
    state.chatMessages.push({
      role: "user",
      content: draft,
      status: "blocked",
    });
    state.chatMessages.push({
      role: "assistant",
      content: "本地泄露防护已拦截：这段对话包含疑似秘密，未发送给大语言模型。请先删除或轮换相关凭据，再继续对话。",
      status: "system",
    });
    state.chatDetection = localDetectionResult(state.chatMessages, localDetectMessages(state.chatMessages));
    form.reset();
    renderChatDetection();
    renderChatMessages();
    updateChatDraftState();
    return;
  }

  const contentToSend = mask ? maskSecrets(draft, findings, userMessageIndex) : draft;
  const messagesToSend = mask
    ? modelContextMessages(candidateMessages.map((message, index) => ({
      ...message,
      content: maskSecrets(message.content, findings, index),
    })))
    : [...modelContextMessages(), { role: "user", content: contentToSend }];
  state.chatMessages.push({
    role: "user",
    content: contentToSend,
    status: mask && findings.length ? "masked" : "sent",
    sentContent: contentToSend,
  });
  state.chatMessages.push({ role: "assistant", content: "正在调用模型…", status: "pending" });
  form.reset();
  renderChatDetection(result);
  renderChatMessages();
  updateChatDraftState();

  try {
    const response = await callChatModel(messagesToSend);
    state.chatMessages[state.chatMessages.length - 1] = { role: "assistant", content: response.reply || "", status: "sent" };
    $("#chatModelBadge").textContent = response.model || "generator_agent";
    if (response.blocked) {
      state.chatDetection = {
        findings: response.findings || findings,
        checked_at: new Date().toISOString().slice(0, 19),
        model: response.model,
        llm_record: response.llm_record,
      };
    } else {
      const postSendFindings = localDetectMessages(state.chatMessages);
      state.chatDetection = localDetectionResult(state.chatMessages, postSendFindings);
    }
    renderChatDetection();
    renderChatMessages();
  } catch (err) {
    state.chatMessages[state.chatMessages.length - 1] = { role: "assistant", content: `调用失败：${err.message}`, status: "failed" };
    renderChatMessages();
  }
}

function statusText(status) {
  return {
    queued: "排队中",
    running: "运行中",
    completed: "已完成",
    failed: "失败",
  }[status] || status || "未知";
}

function runModeText(mode) {
  if (mode === "demo") return "Demo 模式";
  if (mode === "live") return "Live 模式";
  return "未运行";
}

function runModeDetail(mode) {
  if (mode === "demo") return "Demo 使用本地 ground truth 生成稳定结果，适合快速验证平台闭环。";
  if (mode === "live") return "Live 会调用真实 Agent、模型服务和 Docker 沙箱，结果取决于当前环境与外部服务。";
  return "先准备数据源，再选择 Demo 或 Live 审计，Reports 和 Pipeline 才会出现完整证据。";
}

function renderAudits() {
  const visibleAudits = state.audits.filter(
    (job) => job.kind !== "dataset_sample" || job.id === state.selectedAuditId
  );
  $("#jobCount").textContent = String(visibleAudits.length);
  const list = $("#auditList");
  if (!visibleAudits.length) {
    list.innerHTML = `<div class="detail-empty">还没有审计任务</div>`;
    return;
  }
  list.innerHTML = visibleAudits
    .map((job) => `
      <article class="list-item ${job.id === state.selectedAuditId ? "active" : ""}" data-job-id="${job.id}">
        <div class="item-head">
          <div class="item-title">${escapeHtml(job.filename)}</div>
          <span class="badge status-${job.status}">${statusText(job.status)}</span>
        </div>
        <div class="item-meta">${job.created_at || ""} · 凭据 ${job.credential_count || 0}</div>
        ${["queued", "running"].includes(job.status) ? `<div class="item-phase">${escapeHtml(job.phase?.label || "正在处理…")}</div>` : ""}
      </article>
    `)
    .join("");
  $$("#auditList .list-item").forEach((el) => {
    el.addEventListener("click", () => selectAudit(el.dataset.jobId));
  });
}

async function selectAudit(jobId) {
  state.selectedAuditId = jobId;
  renderAudits();
  const job = await api(`/api/audits/${jobId}`);
  $("#selectedStatus").textContent = statusText(job.status);
  renderProgress(job);
  renderAuditDetail(job);
  await loadLogs();
}

function renderProgress(job) {
  const phase = job.phase || {};
  const visible = ["queued", "running"].includes(job.status);
  $("#auditProgress").classList.toggle("hidden", !visible);
  if (!visible) return;
  const progress = Math.max(0, Math.min(100, Number(phase.progress || 0)));
  $("#phaseLabel").textContent = phase.label || "正在处理…";
  $("#phasePercent").textContent = `${progress}%`;
  $("#phaseBar").style.width = `${progress}%`;
}

function renderAuditDetail(job) {
  if (job.error) {
    $("#resultDetail").innerHTML = `<div class="error">${escapeHtml(job.error)}</div>`;
    return;
  }
  const summary = job.summary || {};
  const credentials = job.credentials || [];
  const result = job.result || {};
  const details = result.details || [];
  const extraction = result.extraction || {};
  const repository = job.repository || {};
  const repositorySummary = job.kind === "repository" ? `
    <div class="repository-summary">
      <strong>${escapeHtml(repository.name || job.filename)}</strong>
      <span>已扫描 ${repository.scanned_file_count || 0} 个文件</span>
      <span>跳过 ${repository.skipped_file_count || 0} 个文件</span>
      <span>${formatBytes(repository.scanned_bytes || 0)}</span>
    </div>
  ` : "";
  const rows = credentials.map((cred) => {
    const revealKey = `${job.id}:${cred.id}`;
    const revealed = state.revealedCredentials.has(revealKey);
    const visibleData = revealed ? cred.key_data : maskCredentialData(cred.key_data);
    return `
    <tr>
      <td>${cred.id}</td>
      <td>${escapeHtml(cred.key_type || "Unknown")}</td>
      <td>
        <code>${escapeHtml(JSON.stringify(visibleData || {}, null, 2))}</code>
        <button class="text-button" data-toggle-secret="${cred.id}">${revealed ? "隐藏敏感值" : "显示敏感值"}</button>
      </td>
      <td>${escapeHtml(revealed ? (cred.verification_result || "N/A") : redactCredentialText(cred.verification_result || "N/A", cred.key_data))}</td>
      <td>
        <button class="save-template secondary" data-save-template="${cred.id}">保存模板</button>
        <button class="pipeline-button secondary" data-open-pipeline="${cred.id}">查看管线</button>
      </td>
    </tr>
  `;
  }).join("");
  const pipelines = details.map((detail) => renderCredentialPipeline(job, detail)).join("");
  $("#resultDetail").innerHTML = `
    <div class="detail-grid">
      ${repositorySummary}
      <div class="metric-row">
        <div class="metric"><span class="muted">媒体类型</span><strong>${escapeHtml(summary.media_type || "-")}</strong></div>
        <div class="metric"><span class="muted">凭据数量</span><strong>${summary.total_credentials || 0}</strong></div>
        <div class="metric"><span class="muted">耗时秒</span><strong>${summary.workflow_time_seconds || 0}</strong></div>
      </div>
      ${job.status === "completed" ? `
        <div class="extraction-summary">
          <span>提取状态：<strong>${escapeHtml(extraction.status || "unknown")}</strong></span>
          <span>Extractor：${formatDuration(extraction.duration_seconds)}</span>
          <span>模型：${escapeHtml(extraction.llm_record?.model_name || "-")}</span>
          <span>Token：${extraction.llm_record?.total_tokens || 0}</span>
        </div>
      ` : ""}
      <table class="cred-table">
        <thead><tr><th>ID</th><th>类型</th><th>字段</th><th>验证结果</th><th>操作</th></tr></thead>
        <tbody>${rows || `<tr><td colspan="5" class="muted">暂无凭据结果</td></tr>`}</tbody>
      </table>
      <p id="templateSaveMessage" class="muted"></p>
      <section class="pipeline-section">
        <div class="section-heading">
          <div>
            <h4>凭据执行管线</h4>
            <p class="muted">提取 → 模板生成/命中 → 沙箱执行 → AI 修复 → 模板学习</p>
          </div>
        </div>
        ${pipelines || `<div class="detail-empty compact">暂无可展示的凭据管线</div>`}
      </section>
    </div>
  `;
  $$("[data-toggle-secret]").forEach((btn) => {
    btn.addEventListener("click", () => {
      const key = `${job.id}:${btn.dataset.toggleSecret}`;
      if (state.revealedCredentials.has(key)) state.revealedCredentials.delete(key);
      else state.revealedCredentials.add(key);
      renderAuditDetail(job);
    });
  });
  $$("[data-open-pipeline]").forEach((btn) => {
    btn.addEventListener("click", () => {
      document.querySelector(`[data-pipeline-id="${btn.dataset.openPipeline}"]`)?.scrollIntoView({
        behavior: "smooth",
        block: "start",
      });
    });
  });
  $$("[data-save-template]").forEach((btn) => {
    btn.addEventListener("click", async () => {
      btn.disabled = true;
      const message = $("#templateSaveMessage");
      message.textContent = "正在脱敏并保存模板…";
      try {
        const result = await api(`/api/audits/${job.id}/templates/${btn.dataset.saveTemplate}`, {
          method: "POST",
          body: "{}",
        });
        message.textContent = result.message;
        await loadTemplates();
      } catch (err) {
        message.textContent = err.message;
        btn.disabled = false;
      }
    });
  });
}

function renderCredentialPipeline(job, detail) {
  const credentialId = detail.id ?? 0;
  const keyInfo = detail.key_info || {};
  const keyData = keyInfo.key_data || {};
  const revealKey = `${job.id}:${credentialId}`;
  const revealed = state.revealedCredentials.has(revealKey);
  const generator = detail.generator_record || {};
  const runnerRecords = detail.runner_records || [];
  const fixerRecords = detail.fixer_records || [];
  const learner = detail.learner_record;
  const codeVersions = detail.code_env_list || [];
  const sourceText = detail.recipe_source === "memory" ? "命中历史模板" : "AI 新建验证模板";
  const sourceClass = detail.recipe_source === "memory" ? "good" : "info";
  const finalClass = resultClass(detail.verification_result);

  const codePanels = codeVersions.map((codeEnv, index) => {
    const code = revealed ? codeEnv.code : redactCredentialText(codeEnv.code, keyData);
    return `
      <details class="pipeline-details">
        <summary>验证脚本 v${index + 1} · ${(codeEnv.commands || []).length} 条依赖命令</summary>
        ${(codeEnv.commands || []).length ? `
          <div class="command-list">${codeEnv.commands.map((cmd) => `<code>${escapeHtml(cmd)}</code>`).join("")}</div>
        ` : `<p class="muted">无额外依赖命令</p>`}
        <pre class="code pipeline-code">${escapeHtml(code || "")}</pre>
      </details>
    `;
  }).join("");

  const runnerPanels = runnerRecords.map((runner, index) => `
    <article class="attempt-card">
      <div class="attempt-head">
        <strong>沙箱执行 #${index + 1}</strong>
        <span class="badge ${runner.code_run_success ? "status-completed" : "status-failed"}">
          ${runner.code_run_success ? "脚本完成" : "执行失败"}
        </span>
      </div>
      <div class="attempt-meta">
        <span>总耗时 ${formatDuration(runner.duration)}</span>
        <span>依赖 ${formatDuration(runner.commands_execution_time)}</span>
        <span>脚本 ${formatDuration(runner.script_execution_time)}</span>
        <span>容器 ${escapeHtml(runner.container_id || "-")}</span>
      </div>
      ${(runner.executed_commands || []).length ? `
        <div class="command-list">
          ${runner.executed_commands.map((cmd) => `
            <code class="${cmd.success ? "command-ok" : "command-bad"}">${cmd.success ? "✓" : "✕"} ${escapeHtml(cmd.command)}</code>
          `).join("")}
        </div>
      ` : ""}
      <pre class="runner-output">${escapeHtml(revealed ? (runner.output || runner.error_msg || "无输出") : redactCredentialText(runner.output || runner.error_msg || "无输出", keyData))}</pre>
    </article>
  `).join("");

  const fixerPanels = fixerRecords.map((fixer, index) => `
    <article class="attempt-card fixer-card">
      <div class="attempt-head">
        <strong>AI 修复 #${index + 1}</strong>
        <span class="badge">${escapeHtml(fixer.diagnosis_type || "unknown")}</span>
      </div>
      <div class="attempt-meta">
        <span>状态 ${escapeHtml(fixer.status || "-")}</span>
        <span>耗时 ${formatDuration(fixer.duration)}</span>
        <span>模型 ${escapeHtml(fixer.llm_record?.model_name || "-")}</span>
        <span>Token ${fixer.llm_record?.total_tokens || 0}</span>
      </div>
      <p>${escapeHtml(fixer.diagnosis_detail || fixer.error_msg || "未记录诊断详情")}</p>
    </article>
  `).join("");

  return `
    <article class="pipeline-card" data-pipeline-id="${credentialId}">
      <header class="pipeline-title">
        <div>
          <span class="pipeline-index">凭据 ${credentialId + 1}</span>
          <h5>${escapeHtml(keyInfo.key_type || "Unknown")}</h5>
        </div>
        <span class="badge result-${finalClass}">${escapeHtml(shortResult(detail.verification_result))}</span>
      </header>
      <div class="pipeline-flow">
        ${pipelineStep("1", "提取凭据", `${Object.keys(keyData).length} 个字段`, "done")}
        ${pipelineStep("2", "构建验证", sourceText, sourceClass)}
        ${pipelineStep("3", "沙箱审计", `${runnerRecords.length} 次执行`, runnerRecords.length ? "done" : "muted")}
        ${pipelineStep("4", "AI 修复", fixerRecords.length ? `${fixerRecords.length} 次修复` : "无需修复", fixerRecords.length ? "warn" : "done")}
        ${pipelineStep("5", "模板学习", learnerStatus(learner), learner?.memory_saved ? "good" : "muted")}
      </div>
      <div class="pipeline-metrics">
        <span>Generator ${formatDuration(generator.duration)}</span>
        <span>${escapeHtml(generator.llm_record?.model_name || (detail.recipe_source === "memory" ? "模板库" : "-"))}</span>
        <span>Token ${generator.llm_record?.total_tokens || 0}</span>
        <span>重试 ${detail.retry_count || 0}</span>
      </div>
      ${codePanels}
      <div class="attempt-list">${runnerPanels || `<p class="muted">没有 Runner 执行记录</p>`}</div>
      ${fixerPanels ? `<div class="attempt-list">${fixerPanels}</div>` : ""}
      <div class="pipeline-final result-${finalClass}">
        <strong>最终结果</strong>
        <span>${escapeHtml(revealed ? (detail.verification_result || "N/A") : redactCredentialText(detail.verification_result || "N/A", keyData))}</span>
      </div>
    </article>
  `;
}

function pipelineStep(index, title, detail, tone) {
  return `
    <div class="pipeline-step tone-${tone}">
      <span class="step-index">${index}</span>
      <div><strong>${title}</strong><small>${escapeHtml(detail)}</small></div>
    </div>
  `;
}

function learnerStatus(learner) {
  if (!learner) return "未启用";
  if (learner.memory_saved) return "已保存新模板";
  if (learner.status === "success") return "模板已存在";
  if (learner.status === "idle") return "未达到学习条件";
  return learner.status || "未保存";
}

function resultClass(result = "") {
  if (result.includes("[VALID]")) return "valid";
  if (result.includes("[INVALID]")) return "invalid";
  if (result.includes("[WARNING]")) return "warning";
  return "unknown";
}

function shortResult(result = "") {
  if (result.includes("[VALID]")) return "有效";
  if (result.includes("[INVALID]")) return "无效";
  if (result.includes("[WARNING]")) return "警告";
  return "未知";
}

function formatDuration(value) {
  const seconds = Number(value || 0);
  return `${seconds.toFixed(seconds >= 10 ? 1 : 2)}s`;
}

function maskCredentialData(data = {}) {
  return Object.fromEntries(Object.entries(data).map(([key, value]) => {
    const text = String(value);
    if (text.length <= 2) return [key, "••"];
    return [key, `${text.slice(0, 1)}${"•".repeat(Math.min(8, text.length - 1))}`];
  }));
}

function redactCredentialText(text = "", keyData = {}) {
  let redacted = String(text);
  Object.values(keyData).sort((a, b) => String(b).length - String(a).length).forEach((value) => {
    const raw = String(value);
    if (raw.length > 0) redacted = redacted.split(raw).join("••••••");
  });
  return redacted;
}

function formatBytes(bytes) {
  if (bytes < 1024) return `${bytes} B`;
  if (bytes < 1024 * 1024) return `${(bytes / 1024).toFixed(1)} KB`;
  return `${(bytes / 1024 / 1024).toFixed(1)} MB`;
}

function formatPercent(value) {
  if (value === null || value === undefined || Number.isNaN(Number(value))) return "N/A";
  return `${Math.round(Number(value || 0) * 100)}%`;
}

async function loadOverview() {
  state.overview = await api("/api/studio/overview");
  renderOverview();
}

function renderOverview() {
  const overview = state.overview || {};
  $("#overviewMetrics").innerHTML = [
    ["交互审计", overview.interactive_audit_count ?? overview.audit_count ?? 0],
    ["运行中", overview.running_count || 0],
    ["数据集", overview.dataset_count || 0],
    ["样本任务", overview.dataset_sample_job_count || 0],
    ["验证模板", overview.template_count || 0],
  ].map(([label, value]) => `
    <div class="metric"><span class="muted">${label}</span><strong>${value}</strong></div>
  `).join("");
  renderRunSummary();
  renderStudioWorkflow();
}

async function loadDatasets() {
  state.datasets = await api("/api/datasets");
  if (state.selectedDatasetId && !state.datasets.some((dataset) => dataset.id === state.selectedDatasetId)) {
    state.selectedDatasetId = null;
    state.selectedDataset = null;
  }
  if (!state.selectedDatasetId && state.datasets.length) {
    state.selectedDatasetId = state.datasets[0].id;
  }
  renderDatasets();
  if (state.selectedDatasetId) await selectDataset(state.selectedDatasetId, { silentList: true });
  else {
    renderReport(null);
    $("#datasetDetail").innerHTML = `<div class="detail-empty">创建或选择一个数据集</div>`;
  }
}

function renderDatasets() {
  const list = $("#datasetList");
  if (!state.datasets.length) {
    list.innerHTML = `<div class="detail-empty compact">还没有数据集</div>`;
    return;
  }
  list.innerHTML = state.datasets.map((dataset) => `
    <article class="list-item ${dataset.id === state.selectedDatasetId ? "active" : ""}" data-dataset-id="${dataset.id}">
      <div class="item-head">
        <div>
          <div class="item-title">${escapeHtml(dataset.name || dataset.id)}</div>
          <div class="item-meta">${dataset.sample_count || 0} samples · ${(dataset.modalities || []).join(", ")}</div>
        </div>
        <span class="badge">${escapeHtml(dataset.run_status || "not_started")}</span>
      </div>
      <div class="item-meta">Audits ${dataset.completed_audit_count || 0}/${dataset.sample_count || 0} · Recall ${formatPercent(dataset.evaluation?.recall)} · F1 ${formatPercent(dataset.evaluation?.f1)}</div>
    </article>
  `).join("");
  $$("#datasetList .list-item").forEach((el) => {
    el.addEventListener("click", () => selectDataset(el.dataset.datasetId));
  });
}

function percent(done, total) {
  if (!total) return 0;
  return Math.max(0, Math.min(100, Math.round((Number(done || 0) / Number(total)) * 100)));
}

function datasetProgress(dataset) {
  const samples = dataset?.samples || [];
  const evaluation = dataset?.evaluation || {};
  const sampleCount = Number(dataset?.sample_count || samples.length || 0);
  const auditCount = Number(dataset?.audit_job_count || samples.filter((sample) => sample.audit_job_id).length || 0);
  const completedCount = Number(dataset?.completed_audit_count || evaluation.evaluated_count || 0);
  const evaluatedCount = Number(evaluation.evaluated_count || 0);
  return {
    sampleCount,
    auditCount,
    completedCount,
    evaluatedCount,
    pendingCount: Number(evaluation.pending_count || 0),
    f1: evaluation.f1,
    recall: evaluation.recall,
  };
}

function renderStudioWorkflow() {
  const container = $("#studioWorkflow");
  if (!container) return;
  const dataset = state.selectedDataset || state.datasets.find((item) => item.id === state.selectedDatasetId);
  const overview = state.overview || {};

  if (!dataset) {
    container.innerHTML = `
      <div class="workflow-empty">
        <strong>还没有可用数据集</strong>
        <span>先准备一组带 ground truth 的样本，后续审计、证据和报告会自动串起来。</span>
        <button type="button" data-workflow-action="create-demo">生成 Demo 数据</button>
      </div>
    `;
    bindWorkflowActions();
    return;
  }

  const progress = datasetProgress(dataset);
  const total = progress.sampleCount || 1;
  const steps = [
    {
      key: "generate",
      title: "Generate",
      note: `${progress.sampleCount} 个样本 · ${(dataset.modalities || dataset.spec?.modalities || []).join(", ") || "manifest"}`,
      done: progress.sampleCount,
      total,
      status: progress.sampleCount ? "ready" : "blocked",
      action: "dataset",
      actionLabel: "查看数据",
    },
    {
      key: "audit",
      title: "Audit",
      note: `${progress.completedCount}/${total} 个审计完成 · ${progress.pendingCount} 个 pending`,
      done: progress.completedCount,
      total,
      status: progress.completedCount >= total ? "ready" : "active",
      action: "run-demo",
      actionLabel: progress.completedCount ? "重新审计" : "运行审计",
    },
    {
      key: "explain",
      title: "Explain",
      note: `${progress.auditCount || progress.completedCount} 个任务有 Pipeline 证据`,
      done: progress.auditCount || progress.completedCount,
      total,
      status: progress.auditCount || progress.completedCount ? "ready" : "blocked",
      action: "pipeline",
      actionLabel: "打开证据链",
    },
    {
      key: "evaluate",
      title: "Evaluate",
      note: `Recall ${formatPercent(progress.recall)} · F1 ${formatPercent(progress.f1)}`,
      done: progress.evaluatedCount,
      total,
      status: progress.evaluatedCount ? "ready" : "blocked",
      action: "reports",
      actionLabel: "查看报告",
    },
    {
      key: "learn",
      title: "Memory",
      note: `${overview.template_count || 0} 个验证模板可复用`,
      done: overview.template_count || 0,
      total: Math.max(1, overview.template_count || 1),
      status: overview.template_count ? "ready" : "active",
      action: "templates",
      actionLabel: "查看模板",
    },
  ];

  const nextStep = steps.find((step) => step.status === "active") || steps.find((step) => step.status === "blocked") || steps[steps.length - 1];

  container.innerHTML = `
    <div class="workflow-current">
      <div>
        <span class="muted">当前数据集</span>
        <strong>${escapeHtml(dataset.name || dataset.id)}</strong>
      </div>
      <button type="button" data-workflow-action="${nextStep.action}">${escapeHtml(nextStep.actionLabel)}</button>
    </div>
    <div class="workflow-board-grid">
      ${steps.map((step, index) => {
        const pct = percent(step.done, step.total);
        return `
          <article class="workflow-card status-${step.status}">
            <div class="workflow-card-head">
              <span>${index + 1}</span>
              <strong>${escapeHtml(step.title)}</strong>
              <em>${pct}%</em>
            </div>
            <div class="progress-track compact"><span style="width:${pct}%"></span></div>
            <small>${escapeHtml(step.note)}</small>
            <button type="button" class="secondary" data-workflow-action="${step.action}">${escapeHtml(step.actionLabel)}</button>
          </article>
        `;
      }).join("")}
    </div>
  `;
  bindWorkflowActions();
}

function bindWorkflowActions() {
  $$("[data-workflow-action]").forEach((button) => {
    button.addEventListener("click", async () => {
      const action = button.dataset.workflowAction;
      if (action === "create-demo") {
        await createDemoDataset();
      } else if (action === "dataset") {
        setView("dataset");
        await loadDatasets();
      } else if (action === "run-demo") {
        await runSelectedDataset(true);
      } else if (action === "pipeline") {
        setView("pipeline");
        renderPipelineOverview();
      } else if (action === "reports") {
        setView("reports");
        await loadReportDataset();
      } else if (action === "templates") {
        setView("templates");
        await loadTemplates();
      }
    });
  });
}

function hasEvaluatedReport(dataset) {
  const evaluation = dataset?.evaluation || {};
  return Number(evaluation.evaluated_count || 0) > 0 || Number(dataset?.completed_audit_count || 0) > 0;
}

async function loadReportDataset() {
  state.datasets = await api("/api/datasets");
  const current = state.datasets.find((dataset) => dataset.id === state.selectedDatasetId);
  const preferred = hasEvaluatedReport(current)
    ? current
    : state.datasets.find(hasEvaluatedReport) || current || state.datasets[0];

  if (!preferred) {
    state.selectedDatasetId = null;
    state.selectedDataset = null;
    renderDatasets();
    renderReport(null);
    renderRunSummary();
    return;
  }

  state.selectedDatasetId = preferred.id;
  renderDatasets();
  await selectDataset(preferred.id, { silentList: true });
}

async function selectDataset(datasetId, options = {}) {
  state.selectedDatasetId = datasetId;
  if (!options.silentList) renderDatasets();
  const dataset = await api(`/api/datasets/${datasetId}`);
  state.selectedDataset = dataset;
  $("#datasetSampleCount").textContent = `${(dataset.samples || []).length} samples`;
  renderDatasetDetail(dataset);
  renderReport(dataset);
  renderRunSummary();
  renderStudioWorkflow();
  renderPipelineOverview();
}

function renderDatasetDetail(dataset) {
  const samples = dataset.samples || [];
  const visibleSamples = samples.slice(0, 80);
  const spec = dataset.spec || {};
  const warnings = dataset.warnings || [];
  $("#datasetDetail").innerHTML = `
    <div class="dataset-summary">
      <strong>${escapeHtml(dataset.name || dataset.id)}</strong>
      <span>${escapeHtml(dataset.generator?.name || "CredForge")} · ${escapeHtml(dataset.created_at || "")}</span>
      <span>${escapeHtml(dataset.generator?.notes || "")}</span>
    </div>
    <div class="dataset-spec">
      <div><span class="muted">样本数量</span><strong>${samples.length}</strong></div>
      <div><span class="muted">Active 比例</span><strong>${formatPercent(spec.active_ratio)}</strong></div>
      <div><span class="muted">模态</span><strong>${escapeHtml((spec.modalities || dataset.modalities || []).join(", "))}</strong></div>
      <div><span class="muted">Secret 类型</span><strong>${escapeHtml((spec.secret_types || dataset.secret_types || []).join(", "))}</strong></div>
    </div>
    ${warnings.length ? `
      <div class="warning-box">
        ${warnings.map((warning) => `<div>${escapeHtml(warning)}</div>`).join("")}
      </div>
    ` : ""}
    ${samples.length > visibleSamples.length ? `
      <div class="info-box">当前数据集包含 ${samples.length} 条样本，表格仅展示前 ${visibleSamples.length} 条。Pipeline 和 Reports 仍会使用完整数据。</div>
    ` : ""}
    <table class="cred-table">
      <thead><tr><th>ID</th><th>模态</th><th>场景</th><th>类型</th><th>标签</th></tr></thead>
      <tbody>
        ${visibleSamples.map((sample) => `
          <tr>
            <td>${escapeHtml(sample.id)}</td>
            <td>${escapeHtml(sample.modality)}</td>
            <td>${escapeHtml(sample.scene)}</td>
            <td>${escapeHtml(sample.secret_type)}</td>
            <td>
              <span class="badge">${escapeHtml(sample.label)}</span>
              <div class="item-meta">${sample.audit_job_id ? `job ${escapeHtml(sample.audit_job_id.slice(0, 8))} · ${escapeHtml(sample.audit_status || "queued")}` : "not audited"}</div>
            </td>
          </tr>
        `).join("")}
      </tbody>
    </table>
  `;
}

function renderReport(dataset) {
  const evaluation = dataset?.evaluation || state.datasets.find((item) => item.id === state.selectedDatasetId)?.evaluation;
  $("#reportDatasetName").textContent = dataset?.name || "未选择";
  if (!evaluation) {
    $("#reportMetrics").innerHTML = `<div class="detail-empty compact">暂无评测数据</div>`;
    $("#reportRows").innerHTML = "";
    return;
  }
  $("#reportMetrics").innerHTML = [
    ["Coverage", formatPercent(evaluation.coverage)],
    ["Precision", formatPercent(evaluation.precision)],
    ["Recall", formatPercent(evaluation.recall)],
    ["F1", formatPercent(evaluation.f1)],
    ["Pending", evaluation.pending_count ?? 0],
  ].map(([label, value]) => `
    <div class="metric"><span class="muted">${label}</span><strong>${value}</strong></div>
  `).join("");
  $("#reportRows").innerHTML = `
    <div class="evidence-note">
      <strong>评测口径</strong>
      <span>每行把样本 manifest 中的 ground truth secret 和审计输出做对比。TP 表示审计结果包含预期凭据；FN 表示审计完成但未命中；PENDING 表示还没有可评测的审计结果。</span>
    </div>
    ${(evaluation.rows || []).map((row) => `
    <article class="list-item ${row.audit_job_id ? "clickable" : ""}" ${row.audit_job_id ? `data-report-job-id="${row.audit_job_id}"` : ""}>
      <div class="item-head">
        <div>
          <div class="item-title">${escapeHtml(row.sample_id)} · ${escapeHtml(row.secret_type)}</div>
          <div class="item-meta">${escapeHtml(row.modality)} · ${escapeHtml(row.audit_status)} · expected ${escapeHtml(row.expected)}</div>
          <div class="evidence-line">${row.outcome === "TP" ? "检测输出已覆盖 ground truth，可点击查看对应审计证据。" : row.outcome === "FN" ? "审计已结束但未覆盖 ground truth，需要检查提取或验证链路。" : "还未完成审计，先运行 Demo 或 Live 审计。"}</div>
        </div>
        <span class="badge ${outcomeClass(row.outcome)}">${escapeHtml(row.outcome)}</span>
      </div>
    </article>
  `).join("")}
  `;
  $$("[data-report-job-id]").forEach((el) => {
    el.addEventListener("click", async () => {
      setView("audit");
      await selectAudit(el.dataset.reportJobId);
    });
  });
}

function outcomeClass(outcome) {
  if (outcome === "TP") return "status-completed";
  if (outcome === "FN") return "status-failed";
  if (outcome === "PENDING") return "status-queued";
  return "";
}

function renderRunSummary() {
  const dataset = state.selectedDataset || state.datasets.find((item) => item.id === state.selectedDatasetId);
  const badge = $("#currentRunBadge");
  const panel = $("#runSummary");
  const guide = $("#demoGuide");
  if (!badge || !panel) return;
  if (!dataset) {
    badge.textContent = "未运行";
    if (guide) {
      guide.innerHTML = `
        <strong>推荐下一步：生成 Demo 数据</strong>
        <span>${runModeDetail(null)}</span>
      `;
    }
    panel.innerHTML = `<div class="detail-empty compact">生成数据集后开始一轮演示</div>`;
    renderStudioWorkflow();
    return;
  }
  const evaluation = dataset.evaluation || {};
  const mode = dataset.last_run_mode;
  const completed = Number(dataset.completed_audit_count || 0);
  const sampleCount = Number(dataset.sample_count || (dataset.samples || []).length || 0);
  const nextAction = !sampleCount
    ? "生成数据集"
    : completed < sampleCount
      ? "运行审计"
      : "查看报告证据";
  badge.textContent = `${runModeText(mode)} · ${dataset.run_status || "not_started"}`;
  if (guide) {
    guide.innerHTML = `
      <strong>推荐下一步：${escapeHtml(nextAction)}</strong>
      <span>${escapeHtml(runModeDetail(mode))}</span>
    `;
  }
  panel.innerHTML = `
    <div class="run-summary-grid">
      <div><span class="muted">Dataset</span><strong>${escapeHtml(dataset.name || dataset.id)}</strong></div>
      <div><span class="muted">Mode</span><strong>${runModeText(mode)}</strong></div>
      <div><span class="muted">Audit Jobs</span><strong>${dataset.completed_audit_count || 0}/${dataset.sample_count || 0}</strong></div>
      <div><span class="muted">Coverage</span><strong>${formatPercent(evaluation.coverage)}</strong></div>
      <div><span class="muted">Recall</span><strong>${formatPercent(evaluation.recall)}</strong></div>
      <div><span class="muted">F1</span><strong>${formatPercent(evaluation.f1)}</strong></div>
    </div>
    <div class="run-actions">
      <button type="button" data-jump-view="dataset">打开数据集</button>
      <button type="button" class="secondary" data-jump-view="reports">查看报告</button>
    </div>
  `;
  $$("[data-jump-view]").forEach((btn) => {
    btn.addEventListener("click", () => document.querySelector(`.nav-button[data-view="${btn.dataset.jumpView}"]`)?.click());
  });
  renderStudioWorkflow();
}

async function runSelectedDataset(demoMode = true) {
  if (!state.selectedDatasetId) {
    const dataset = await createDatasetFromForm({ stayOnCurrentView: true });
    state.selectedDatasetId = dataset.id;
  }
  const result = await api(`/api/datasets/${state.selectedDatasetId}/audits`, {
    method: "POST",
    body: JSON.stringify({ demo_mode: demoMode, rerun: true }),
  });
  state.selectedDataset = result.dataset;
  await Promise.all([loadOverview(), loadAudits(), loadDatasets(), loadInvestigator()]);
  await selectDataset(result.dataset.id);
  renderRunSummary();
  setView("reports");
}

function datasetSpecFromForm() {
  const form = $("#datasetForm");
  if (!form) return {};
  const data = new FormData(form);
  const modalities = $$('input[name="modalities"]:checked').map((input) => input.value);
  const secretTypes = $$('input[name="secret_types"]:checked').map((input) => input.value);
  return {
    name: data.get("name"),
    sample_count: Number(data.get("sample_count") || 12),
    active_ratio: Number(data.get("active_ratio") || 70) / 100,
    scenario_style: data.get("scenario_style"),
    modalities,
    secret_types: secretTypes,
  };
}

async function createDatasetFromForm(options = {}) {
  const spec = datasetSpecFromForm();
  const dataset = await api("/api/datasets", {
    method: "POST",
    body: JSON.stringify(spec),
  });
  state.selectedDatasetId = dataset.id;
  state.selectedDataset = dataset;
  await Promise.all([loadOverview(), loadDatasets(), loadInvestigator()]);
  await selectDataset(dataset.id);
  if (!options.stayOnCurrentView) setView("dataset");
  return dataset;
}

function renderPipelineOverview() {
  const dataset = state.selectedDataset || state.datasets.find((item) => item.id === state.selectedDatasetId);
  const container = $("#pipelineOverview");
  const badge = $("#pipelineDatasetBadge");
  if (!container || !badge) return;
  if (!dataset) {
    badge.textContent = "未选择数据集";
    container.innerHTML = `
      <div class="detail-empty">先在 Dataset Lab 生成一个数据集，然后运行 Demo 或 Live 审计。</div>
    `;
    return;
  }

  const samples = dataset.samples || [];
  const rows = dataset.evaluation?.rows || [];
  const rowBySample = new Map(rows.map((row) => [row.sample_id, row]));
  const audited = samples.filter((sample) => sample.audit_job_id).length;
  const completed = rows.filter((row) => row.audit_status === "completed").length;
  const failed = rows.filter((row) => row.audit_status === "failed").length;
  const tp = rows.filter((row) => row.outcome === "TP").length;
  const fn = rows.filter((row) => row.outcome === "FN").length;
  const pending = rows.filter((row) => row.outcome === "PENDING").length;
  const fixerCount = samples.filter((sample) => ["audio", "image", "video"].includes(sample.modality)).length;
  const activeCount = samples.filter((sample) => sample.label === "active").length;
  const mode = dataset.last_run_mode;
  const stages = [
    ["Manifest", samples.length, samples.length, "Ground truth 样本已生成"],
    ["Extractor", audited, samples.length, "已进入审计任务的样本"],
    ["Verifier", completed, samples.length, "Runner 完成验证的样本"],
    ["Fixer", fixerCount, samples.length, "需要或模拟修复路径的样本"],
    ["Learner", activeCount, samples.length, "可沉淀验证模板的 active 样本"],
    ["Evaluator", (dataset.evaluation?.evaluated_count || 0), samples.length, "已进入 TP/FN 评测的样本"],
  ];

  badge.textContent = `${dataset.name || dataset.id} · ${dataset.run_status || "not_started"}`;
  container.innerHTML = `
    <div class="evidence-note">
      <strong>${runModeText(mode)}证据链</strong>
      <span>${escapeHtml(runModeDetail(mode))}</span>
    </div>
    <div class="pipeline-summary">
      <div><span class="muted">Samples</span><strong>${samples.length}</strong></div>
      <div><span class="muted">Audited</span><strong>${audited}</strong></div>
      <div><span class="muted">Completed</span><strong>${completed}</strong></div>
      <div><span class="muted">TP / FN</span><strong>${tp} / ${fn}</strong></div>
      <div><span class="muted">Pending</span><strong>${pending}</strong></div>
    </div>
    <div class="evidence-grid">
      <div><span>输入</span><strong>${samples.length} 条带标签样本</strong><small>来自 Dataset manifest 的 ground truth。</small></div>
      <div><span>执行</span><strong>${completed} 条完成验证</strong><small>${mode === "live" ? "真实 Agent 和沙箱链路。" : "稳定跑通审计闭环。"}</small></div>
      <div><span>输出</span><strong>${tp} TP / ${fn} FN</strong><small>Reports 会逐条解释评测结果。</small></div>
    </div>
    <div class="pipeline-stage-grid">
      ${stages.map(([name, done, total, note]) => {
        const pct = total ? Math.round((done / total) * 100) : 0;
        return `
          <article class="pipeline-stage">
            <div class="stage-head"><strong>${name}</strong><span>${done}/${total}</span></div>
            <div class="progress-track compact"><span style="width:${pct}%"></span></div>
            <small>${escapeHtml(note)}</small>
          </article>
        `;
      }).join("")}
    </div>
    <div class="pipeline-table-wrap">
      <table class="cred-table pipeline-table">
        <thead><tr><th>Sample</th><th>Modality</th><th>Secret Type</th><th>Label</th><th>Audit</th><th>Outcome</th><th>Action</th></tr></thead>
        <tbody>
          ${samples.map((sample) => {
            const row = rowBySample.get(sample.id) || {};
            return `
              <tr>
                <td>${escapeHtml(sample.id)}</td>
                <td>${escapeHtml(sample.modality)}</td>
                <td>${escapeHtml(sample.secret_type)}</td>
                <td><span class="badge">${escapeHtml(sample.label)}</span></td>
                <td>${escapeHtml(row.audit_status || sample.audit_status || "not_started")}</td>
                <td><span class="badge ${outcomeClass(row.outcome)}">${escapeHtml(row.outcome || "-")}</span></td>
                <td>${sample.audit_job_id ? `<button class="secondary open-pipeline-job" data-job-id="${sample.audit_job_id}">Open</button>` : `<span class="muted">未运行</span>`}</td>
              </tr>
            `;
          }).join("")}
        </tbody>
      </table>
    </div>
  `;
  $$(".open-pipeline-job").forEach((button) => {
    button.addEventListener("click", async () => {
      state.selectedAuditId = button.dataset.jobId;
      setView("audit");
      await selectAudit(button.dataset.jobId);
    });
  });
}

async function loadInvestigator() {
  const context = await api("/api/investigator/context");
  renderRunChecklist(context);
}

function checklistDataset(context) {
  return (
    state.selectedDataset ||
    state.datasets.find((dataset) => hasEvaluatedReport(dataset)) ||
    context.latest_dataset ||
    state.datasets[0]
  );
}

function buildRunBlocker(dataset) {
  if (!dataset) {
    return {
      title: "还没有演示数据",
      detail: "先生成 Demo 数据，系统才有 ground truth、证据链和报告可分析。",
      action: "create-demo",
      actionLabel: "生成 Demo 数据",
      severity: "active",
    };
  }
  const evaluation = dataset.evaluation || {};
  const sampleCount = Number(dataset.sample_count || (dataset.samples || []).length || 0);
  const completed = Number(dataset.completed_audit_count || evaluation.evaluated_count || 0);
  const pending = Number(evaluation.pending_count || Math.max(sampleCount - completed, 0));
  if (!completed) {
    return {
      title: "数据集还没进入审计闭环",
      detail: `${dataset.name || dataset.id} 有 ${sampleCount} 个样本，但还没有可评测结果。建议先跑一次审计，确认发现、验证、证据和报告链路正常。`,
      action: "run-demo",
      actionLabel: "运行审计",
      severity: "active",
    };
  }
  if (pending) {
    return {
      title: "还有样本处于 Pending",
      detail: `${completed}/${sampleCount} 个样本已完成，${pending} 个还没有评测结果。可以重新运行审计补齐报告。`,
      action: "run-demo",
      actionLabel: "补齐审计",
      severity: "active",
    };
  }
  if (Number(evaluation.false_negative || 0) > 0) {
    return {
      title: "报告里存在 FN",
      detail: `发现 ${evaluation.false_negative} 个样本审计完成但未命中 ground truth。建议打开 Reports 定位样本，再回到 Pipeline 看证据链。`,
      action: "reports",
      actionLabel: "查看 Reports",
      severity: "warning",
    };
  }
  return {
    title: "演示闭环完整",
    detail: `${completed}/${sampleCount} 个样本完成评测，Recall ${formatPercent(evaluation.recall)}，F1 ${formatPercent(evaluation.f1)}。可以从证据链或报告查看审计结论。`,
    action: "pipeline",
    actionLabel: "查看证据链",
    severity: "ready",
  };
}

function renderRunChecklist(context = {}) {
  const panel = $("#investigatorPanel");
  if (!panel) return;
  const dataset = checklistDataset(context);
  const blocker = buildRunBlocker(dataset);
  const latestAudit = context.latest_audit || state.audits[0];
  const evaluation = dataset?.evaluation || {};
  const sampleCount = Number(dataset?.sample_count || (dataset?.samples || []).length || 0);
  const completed = Number(dataset?.completed_audit_count || evaluation.evaluated_count || 0);
  const hasReport = Number(evaluation.evaluated_count || 0) > 0;
  const hasPipeline = completed > 0 || Number(dataset?.audit_job_count || 0) > 0;
  const templateCount = state.templates.length;
  const checks = [
    ["Dataset", sampleCount ? `${sampleCount} samples` : "未生成", sampleCount > 0],
    ["Audit", completed ? `${completed}/${sampleCount} completed` : "未运行", completed > 0],
    ["Reports", hasReport ? `F1 ${formatPercent(evaluation.f1)}` : "无评测", hasReport],
    ["Pipeline", hasPipeline ? "有审计证据" : "无证据", hasPipeline],
    ["Memory", templateCount ? `${templateCount} templates` : "无模板", templateCount > 0],
  ];

  panel.innerHTML = `
    <div class="investigator-card diagnosis-${blocker.severity}">
      <span class="investigator-label">Next step</span>
      <strong>${escapeHtml(blocker.title)}</strong>
      <p>${escapeHtml(blocker.detail)}</p>
      <button type="button" data-checklist-action="${blocker.action}">${escapeHtml(blocker.actionLabel)}</button>
    </div>
    <div class="investigator-card">
      <span class="investigator-label">Readiness</span>
      <div class="readiness-list">
        ${checks.map(([label, value, ok]) => `
          <div class="readiness-row ${ok ? "ready" : "pending"}">
            <span>${escapeHtml(label)}</span>
            <strong>${escapeHtml(value)}</strong>
          </div>
        `).join("")}
      </div>
    </div>
    <div class="investigator-card">
      <span class="investigator-label">Shortcuts</span>
      <p>${latestAudit ? `${escapeHtml(latestAudit.filename)} · ${statusText(latestAudit.status)}` : "还没有交互审计任务。"}</p>
      <div class="investigator-actions">
        <button type="button" class="question-chip" data-checklist-action="dataset">Dataset</button>
        <button type="button" class="question-chip" data-checklist-action="reports">Reports</button>
        <button type="button" class="question-chip" data-checklist-action="pipeline">Pipeline</button>
        <button type="button" class="question-chip" data-checklist-action="templates">Memory</button>
      </div>
    </div>
  `;
  bindChecklistActions();
}

function bindChecklistActions() {
  $$("[data-checklist-action]").forEach((button) => {
    button.addEventListener("click", async () => {
      const action = button.dataset.checklistAction;
      if (action === "create-demo") {
        await createDemoDataset();
      } else if (action === "run-demo") {
        await runSelectedDataset(true);
      } else if (action === "dataset") {
        setView("dataset");
        await loadDatasets();
      } else if (action === "reports") {
        setView("reports");
        await loadReportDataset();
      } else if (action === "pipeline") {
        setView("pipeline");
        renderPipelineOverview();
      } else if (action === "templates") {
        setView("templates");
        await loadTemplates();
      }
    });
  });
}

async function loadAudits() {
  state.audits = await api("/api/audits");
  renderAudits();
  renderLogOptions();
  renderPipelineOverview();
}

function renderLogOptions() {
  const select = $("#logJobSelect");
  select.innerHTML = state.audits
    .map((job) => `<option value="${job.id}">${escapeHtml(job.filename)} · ${statusText(job.status)}</option>`)
    .join("");
  if (state.selectedAuditId) select.value = state.selectedAuditId;
}

async function loadLogs() {
  const jobId = state.selectedAuditId || $("#logJobSelect").value;
  if (!jobId) {
    $("#logOutput").textContent = "暂无日志";
    return;
  }
  const data = await api(`/api/audits/${jobId}/logs`);
  $("#logOutput").textContent = (data.logs || []).join("\n") || "暂无日志";
}

async function loadTemplates() {
  state.templates = await api("/api/templates");
  renderTemplates();
}

function renderTemplates() {
  const query = ($("#templateSearch")?.value || "").trim().toLowerCase();
  const templates = state.templates.filter((tpl) => {
    if (!query) return true;
    return [
      tpl.key_type,
      (tpl.key_keys || []).join(" "),
      tpl.description,
      (tpl.commands || []).join(" "),
    ].some((value) => String(value || "").toLowerCase().includes(query));
  });
  $("#templateCount").textContent = `${templates.length}/${state.templates.length}`;
  const list = $("#templateList");
  if (!templates.length) {
    list.innerHTML = `<div class="detail-empty">还没有验证模板</div>`;
    return;
  }
  list.innerHTML = templates.map((tpl) => {
    const commands = tpl.commands || [];
    const variables = tpl.template_variables || [];
    const keyFields = (tpl.key_keys || []).join(", ") || "无字段信息";
    return `
    <details class="template-card">
      <summary class="template-card-head">
        <div class="template-main">
          <div class="item-title">${escapeHtml(tpl.key_type || "Unknown")}</div>
          <div class="template-fields">${escapeHtml(keyFields)}</div>
        </div>
        <div class="template-actions">
          <span class="badge template-stat">命中 ${tpl.hit_count || 0}</span>
          <span class="badge status-completed template-stat">成功 ${tpl.success_count || 0}</span>
          <button class="danger" data-delete-template="${tpl.id}">删除</button>
        </div>
      </summary>
      <div class="template-detail-body">
        <p class="template-description">${escapeHtml(tpl.description || "无描述")}</p>
        <div class="template-meta-grid">
          <div><span class="muted">依赖命令</span><strong>${commands.length}</strong></div>
          <div><span class="muted">模板变量</span><strong>${variables.length}</strong></div>
          <div><span class="muted">创建时间</span><strong>${escapeHtml(tpl.created_at || "-")}</strong></div>
        </div>
        ${commands.length ? `<div class="command-list">${commands.map((cmd) => `<code>${escapeHtml(cmd)}</code>`).join("")}</div>` : `<p class="muted">无依赖命令</p>`}
        ${variables.length ? `<div class="command-list">${variables.map((item) => `<code>${escapeHtml(item)}</code>`).join("")}</div>` : ""}
        <pre class="code template-code">${escapeHtml(tpl.code_template || "")}</pre>
      </div>
    </details>
  `;
  }).join("");
  $$("[data-delete-template]").forEach((btn) => {
    btn.addEventListener("click", async (event) => {
      event.preventDefault();
      event.stopPropagation();
      await api(`/api/templates/${btn.dataset.deleteTemplate}`, { method: "DELETE" });
      await loadTemplates();
    });
  });
}

function escapeHtml(value) {
  return String(value)
    .replaceAll("&", "&amp;")
    .replaceAll("<", "&lt;")
    .replaceAll(">", "&gt;")
    .replaceAll('"', "&quot;")
    .replaceAll("'", "&#039;");
}

$("#loginForm").addEventListener("submit", async (event) => {
  event.preventDefault();
  $("#loginError").textContent = "";
  const form = new FormData(event.currentTarget);
  try {
    await api("/api/login", {
      method: "POST",
      body: JSON.stringify({
        username: form.get("username"),
        password: form.get("password"),
      }),
    });
    showApp();
    await Promise.all([loadOverview(), loadAudits(), loadTemplates(), loadDatasets(), loadInvestigator()]);
  } catch (err) {
    $("#loginError").textContent = err.message;
  }
});

$("#logoutBtn").addEventListener("click", async () => {
  await api("/api/logout", { method: "POST", body: "{}" }).catch(() => {});
  showLogin();
});

$("#uploadForm").addEventListener("submit", async (event) => {
  event.preventDefault();
  const form = new FormData(event.currentTarget);
  form.set("enable_memory", event.currentTarget.enable_memory.checked ? "true" : "false");
  form.set("enable_diagnosis", event.currentTarget.enable_diagnosis.checked ? "true" : "false");
  const job = await api("/api/audits", { method: "POST", body: form });
  state.selectedAuditId = job.id;
  event.currentTarget.reset();
  await loadAudits();
  await selectAudit(job.id);
});

$$("[data-source-tab]").forEach((button) => {
  button.addEventListener("click", () => {
    const source = button.dataset.sourceTab;
    $$(".source-tab").forEach((tab) => tab.classList.toggle("active", tab === button));
    $("#uploadForm").classList.toggle("hidden", source !== "file");
    $("#repositoryForm").classList.toggle("hidden", source !== "repository");
  });
});

$("#repositoryForm").addEventListener("submit", async (event) => {
  event.preventDefault();
  const form = new FormData(event.currentTarget);
  const job = await api("/api/repository-audits", {
    method: "POST",
    body: JSON.stringify({
      source_url: form.get("source_url"),
      enable_memory: event.currentTarget.enable_memory.checked,
      enable_diagnosis: event.currentTarget.enable_diagnosis.checked,
    }),
  });
  state.selectedAuditId = job.id;
  await loadAudits();
  await selectAudit(job.id);
});

$("#chatForm").addEventListener("submit", async (event) => {
  event.preventDefault();
  const submit = event.currentTarget.querySelector('button[type="submit"]');
  submit.disabled = true;
  try {
    await sendChatDraft();
  } finally {
    submit.disabled = false;
  }
});

$("#chatForm textarea[name='message']").addEventListener("input", () => {
  updateChatDraftState();
});

$("#detectConversationBtn").addEventListener("click", async () => {
  const button = $("#detectConversationBtn");
  const form = $("#chatForm");
  const draft = String(new FormData(form).get("message") || "").trim();
  button.disabled = true;
  try {
    const candidateMessages = draft ? [...state.chatMessages, { role: "user", content: draft }] : state.chatMessages;
    const findings = localDetectMessages(candidateMessages);
    state.chatDetection = localDetectionResult(candidateMessages, findings);
    renderChatDraftReview(draft, findings, candidateMessages.length - 1);
    renderChatDetection();
    renderChatMessages();
    if (draft && !findings.length) {
      await sendChatDraft({ assumeClean: true });
    }
  } finally {
    button.disabled = false;
  }
});

$("#clearDraftBtn").addEventListener("click", () => {
  $("#chatForm").reset();
  updateChatDraftState();
});

$("#maskAndSendBtn").addEventListener("click", async () => {
  const button = $("#maskAndSendBtn");
  button.disabled = true;
  try {
    await sendChatDraft({ mask: true });
  } finally {
    button.disabled = false;
  }
});

$("#templateForm").addEventListener("submit", async (event) => {
  event.preventDefault();
  const form = new FormData(event.currentTarget);
  const payload = {
    key_type: form.get("key_type"),
    key_keys: String(form.get("key_keys")).split(",").map((v) => v.trim()).filter(Boolean),
    commands: String(form.get("commands") || "").split("\n").flatMap((line) => line.split(",")).map((v) => v.trim()).filter(Boolean),
    code_template: form.get("code_template"),
  };
  await api("/api/templates", { method: "POST", body: JSON.stringify(payload) });
  event.currentTarget.reset();
  await loadTemplates();
});

$("#templateSearch").addEventListener("input", renderTemplates);

$$(".nav-button").forEach((btn) => {
  btn.addEventListener("click", async () => {
    setView(btn.dataset.view);
    if (btn.dataset.view === "studio") await loadOverview();
    if (btn.dataset.view === "dataset") await loadDatasets();
    if (btn.dataset.view === "chat") {
      renderChatMessages();
      renderChatDetection();
    }
    if (btn.dataset.view === "pipeline") renderPipelineOverview();
    if (btn.dataset.view === "reports") {
      await loadReportDataset();
    }
    if (btn.dataset.view === "logs") await loadLogs();
    if (btn.dataset.view === "templates") await loadTemplates();
  });
});

$$("[data-jump-view]").forEach((btn) => {
  btn.addEventListener("click", () => {
    const target = btn.dataset.jumpView;
    document.querySelector(`.nav-button[data-view="${target}"]`)?.click();
  });
});

async function createDemoDataset() {
  const dataset = await api("/api/datasets/demo", { method: "POST", body: "{}" });
  state.selectedDatasetId = dataset.id;
  state.selectedDataset = dataset;
  await Promise.all([loadOverview(), loadDatasets(), loadInvestigator()]);
  setView("dataset");
}

$("#quickDemoBtn").addEventListener("click", createDemoDataset);
$("#quickRunBtn").addEventListener("click", () => runSelectedDataset(true));
$("#createDatasetBtn").addEventListener("click", () => createDatasetFromForm());
$("#runDatasetDemoBtn").addEventListener("click", () => runSelectedDataset(true));
$("#runDatasetLiveBtn").addEventListener("click", () => runSelectedDataset(false));
$("#pipelineRunDemoBtn").addEventListener("click", () => runSelectedDataset(true));

$("#refreshBtn").addEventListener("click", async () => {
  await Promise.all([loadOverview(), loadAudits(), loadTemplates(), loadDatasets(), loadInvestigator()]);
  if (state.selectedAuditId) await selectAudit(state.selectedAuditId);
});

$("#logJobSelect").addEventListener("change", (event) => {
  state.selectedAuditId = event.currentTarget.value;
  loadLogs();
});

setInterval(async () => {
  if ($("#appView").classList.contains("hidden")) return;
  await loadAudits().catch(() => {});
  const selected = state.audits.find((job) => job.id === state.selectedAuditId);
  if (selected && ["queued", "running"].includes(selected.status)) {
    await selectAudit(selected.id).catch(() => {});
  }
}, 2000);

api("/api/me")
  .then(async () => {
    showApp();
    await Promise.all([loadOverview(), loadAudits(), loadTemplates(), loadDatasets(), loadInvestigator()]);
  })
  .catch(() => showLogin());
