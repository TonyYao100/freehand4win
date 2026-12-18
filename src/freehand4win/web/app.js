(function () {
  const TOKEN = document.querySelector('meta[name="fh4w-token"]')?.content || "";
  const $ = (id) => document.getElementById(id);
  const MD = window.FH4W_MD;

  const I18N = {
    zh: {
      new_chat: "新建会话", search: "搜索", sessions: "会话列表", settings: "设置与密钥",
      welcome_short: "新会话", export_md: "导出 MD", terminal: "终端", workbench: "工作台",
      tagline: "给模型一个 Windows Shell、它自己的记忆和一块计量表，其余一切由它自己决定。",
      workdir_label: "工作目录", start_here: "在此目录新建",
      missing_key_hint: "尚未检测到当前服务商的 API Key，请先在设置中配置（Windows DPAPI 加密存储）。",
      configure_now: "立即配置",
      s1_title: "项目速览", s1_desc: "分析目录结构、依赖与 Git 状态",
      s2_title: "运行并修复测试", s2_desc: "执行测试并自动排查报错",
      s3_title: "审查最近改动", s3_desc: "基于 Git Diff 做深度 Code Review",
      stop: "停止", no_sandbox_note: "无沙箱模式：模型执行的命令拥有当前 Windows 用户权限",
      term_isolated: "仅用户可见，不自动发给模型", quote_to_chat: "引用最后输出到对话框",
      clear: "清空", run: "运行", tab_files: "文件", tab_git: "变更", tab_context: "记忆",
      back: "返回", reload: "重载", save: "保存修改",
      context_tip: "这是模型下一轮将收到的真实上下文。你和模型都可以直接删减、精简或重组它。",
      settings_title: "设置与凭据", sec_model: "模型与服务商", lbl_preset: "服务商预设",
      lbl_channels: "已保存渠道（点击切换 / 编辑）", new_channel: "+ 新增渠道", lbl_channel_name: "渠道名称",
      lbl_protocol: "API 协议", lbl_model: "选择模型", lbl_model_custom: "或手动输入模型", fetch_models: "获取模型",
      lbl_key_env: "密钥环境变量名", lbl_save_key: "API Key（DPAPI 加密）", save_key: "加密保存",
      sec_windows: "Windows 运行环境与外观", lbl_shell: "默认 Shell", lbl_effort: "默认推理强度",
      lbl_timeout: "默认命令超时（秒）", lbl_theme: "界面主题", lbl_lang: "界面语言",
      save_settings: "保存并应用", trusted: "已信任目录", untrusted: "未信任目录（点此信任）",
      working: "正在执行…", no_git: "当前目录不是 Git 仓库。", clean_git: "工作区干净，暂无未提交改动。",
      no_session_panel: "请先选择或新建一个会话。",
    },
    en: {
      new_chat: "New conversation", search: "Search", sessions: "Sessions", settings: "Settings & Keys",
      welcome_short: "New session", export_md: "Export MD", terminal: "Terminal", workbench: "Workbench",
      tagline: "Give the model a Windows shell, its own memory, and a meter. Everything else is up to it.",
      workdir_label: "Working directory", start_here: "New here",
      missing_key_hint: "No API key detected for the current provider. Configure one (encrypted with Windows DPAPI).",
      configure_now: "Configure",
      s1_title: "Project overview", s1_desc: "Inspect structure, stack, and git status",
      s2_title: "Run & fix tests", s2_desc: "Execute test suite and diagnose failures",
      s3_title: "Review git diff", s3_desc: "Audit recent changes for bugs & edge cases",
      stop: "Stop", no_sandbox_note: "No sandbox: commands run with your Windows user privileges",
      term_isolated: "Private to you — never sent to model automatically", quote_to_chat: "Quote last output",
      clear: "Clear", run: "Run", tab_files: "Files", tab_git: "Changes", tab_context: "Memory",
      back: "Back", reload: "Reload", save: "Save",
      context_tip: "This is the exact context sent on the next call. Both you and the model can edit or trim it.",
      settings_title: "Settings & Credentials", sec_model: "Model & Provider", lbl_preset: "Provider preset",
      lbl_channels: "Saved channels (click to switch / edit)", new_channel: "+ New channel", lbl_channel_name: "Channel name",
      lbl_protocol: "API protocol", lbl_model: "Select model", lbl_model_custom: "Or custom model ID", fetch_models: "Fetch models",
      lbl_key_env: "API key env var", lbl_save_key: "API key (DPAPI)", save_key: "Encrypt & Save",
      sec_windows: "Windows Runtime & Appearance", lbl_shell: "Default shell", lbl_effort: "Default effort",
      lbl_timeout: "Default timeout (s)", lbl_theme: "Theme", lbl_lang: "Language",
      save_settings: "Save & Apply", trusted: "Trusted folder", untrusted: "Untrusted (click to trust)",
      working: "Working…", no_git: "Not a Git repository.", clean_git: "Working tree clean.",
      no_session_panel: "Select or start a session first.",
    },
  };

  const state = {
    app: null,
    sessions: [],
    models: [],
    editingChannelId: null,
    fetchModelsSeq: 0,
    fetchModelsCtrl: null,
    activeId: null,
    session: null,
    confirmDeleteSid: null,
    confirmDeleteTimer: null,
    es: null,
    attachments: [],
    activeTab: "files",
    fileDir: "",
    previewFile: null,
    previewMdRendered: true,
    termHistory: [],
    termHistIdx: -1,
    lastTermOutput: "",
    lang: localStorage.getItem("fh4w_lang") || "zh",
    theme: localStorage.getItem("fh4w_theme") || "dark",
    // Live turn UI nodes
    liveStreamText: "",
    liveStreamEl: null,
    liveReasonText: "",
    liveReasonEl: null,
    liveWorkingEl: null,
    liveToolEl: null,
    liveStartTs: 0,
    liveTimer: null,
  };

  function t(key) { return (I18N[state.lang] || I18N.zh)[key] || key; }

  function applyI18n() {
    document.querySelectorAll("[data-i18n]").forEach((el) => {
      const k = el.getAttribute("data-i18n");
      if (k) el.textContent = t(k);
    });
    $("setLang").value = state.lang;
  }

  function applyTheme(theme) {
    state.theme = theme;
    document.documentElement.setAttribute("data-theme", theme);
    localStorage.setItem("fh4w_theme", theme);
    $("setTheme").value = theme;
  }

  let toastTimer = null;
  function toast(msg) {
    const el = $("toast");
    el.textContent = msg;
    el.classList.remove("hidden");
    clearTimeout(toastTimer);
    toastTimer = setTimeout(() => el.classList.add("hidden"), 2600);
  }

  async function api(method, url, body, extraOpts = {}) {
    const opts = { method, headers: { "X-FH4W-Token": TOKEN }, ...extraOpts };
    if (body !== undefined) {
      opts.headers["Content-Type"] = "application/json";
      opts.body = JSON.stringify(body);
    }
    const resp = await fetch(url, opts);
    const data = await resp.json().catch(() => ({}));
    if (!resp.ok) {
      const err = new Error(data.error || `HTTP ${resp.status}`);
      err.status = resp.status;
      throw err;
    }
    return data;
  }

  function getChannels() {
    return state.app?.channels || state.app?.settings?.channels || [];
  }

  function findChannelById(id) {
    if (!id) return null;
    return getChannels().find((c) => c.id === id) || null;
  }

  function findMatchingChannel(cfg) {
    if (!cfg) return null;
    const channels = getChannels();
    if (cfg.channel) {
      const byId = channels.find((c) => c.id === cfg.channel);
      if (byId) return byId;
    }
    const base = (cfg.api_base || "").trim().replace(/\/+$/, "").toLowerCase();
    if (base) {
      const byUrl = channels.find(
        (c) => (c.api_base || "").trim().replace(/\/+$/, "").toLowerCase() === base && c.provider === cfg.provider
      );
      if (byUrl) return byUrl;
    }
    return null;
  }

  function fillComposerChannelSelect() {
    const sel = $("pillPreset");
    const presets = state.app?.presets || {};
    const channels = getChannels();
    const parts = [];
    if (channels.length) {
      const chLbl = state.lang === "zh" ? "已保存渠道" : "Saved channels";
      const chOpts = channels
        .map((c) => `<option value="ch:${MD.esc(c.id)}" title="${MD.esc(c.api_base || "")}">★ ${MD.esc(c.name)}</option>`)
        .join("");
      parts.push(`<optgroup label="${MD.esc(chLbl)}">${chOpts}</optgroup>`);
    }
    const prLbl = state.lang === "zh" ? "内置预设" : "Built-in presets";
    const prOpts = Object.keys(presets)
      .map((k) => `<option value="preset:${MD.esc(k)}">${MD.esc(k)}</option>`)
      .join("");
    parts.push(`<optgroup label="${MD.esc(prLbl)}">${prOpts}</optgroup>`);
    sel.innerHTML = parts.join("");
  }

  function effectiveKeyEnvForCfg(cfg) {
    const raw = (cfg?.api_key_env || "").trim().toUpperCase();
    if (raw) return raw;
    if (cfg?.preset && cfg.preset !== "ollama") {
      const pEnv = (state.app?.presets?.[cfg.preset]?.api_key_env || "").trim().toUpperCase();
      if (pEnv && state.app?.key_status?.[pEnv] && state.app.key_status[pEnv] !== "missing") {
        return pEnv;
      }
    }
    return "";
  }

  // ---- Bootstrap ----
  async function loadState({ refreshForm = true } = {}) {
    state.app = await api("GET", "/api/state");
    const presets = state.app.presets || {};
    $("setPreset").innerHTML = Object.keys(presets)
      .map((k) => `<option value="${MD.esc(k)}">${MD.esc(k)}</option>`)
      .join("");
    fillComposerChannelSelect();

    if (!$("welcomeWorkdir").value) {
      $("welcomeWorkdir").value = state.app.default_cwd || "";
    }
    const activeCfg = state.session?.cfg || state.app.settings;
    syncComposerFromCfg(activeCfg);
    updateMissingKeyBanner(activeCfg);
    if (refreshForm) {
      populateSettingsForm();
    } else {
      renderChannelChips();
      renderKeyStatusChips();
    }
  }

  function updateMissingKeyBanner(cfg) {
    const env = effectiveKeyEnvForCfg(cfg) || (cfg?.api_key_env || "").trim().toUpperCase();
    const status = env ? state.app?.key_status?.[env] : "none";
    const missing = Boolean(env && status === "missing");
    $("missingKeyBanner").classList.toggle("hidden", !missing);
  }

  function renderModelSelects(currentModel) {
    const cur = (currentModel || "").trim();
    const list = [...state.models];
    if (cur && !list.includes(cur)) list.unshift(cur);
    const opts = list.length
      ? list.map((m) => `<option value="${MD.esc(m)}">${MD.esc(m)}</option>`).join("")
      : `<option value="">${state.lang === "zh" ? "（请点击获取模型或手动输入）" : "(Click Fetch models or type below)"}</option>`;
    $("pillModel").innerHTML = opts;
    $("setModelSelect").innerHTML = opts;
    if (cur) {
      $("pillModel").value = cur;
      $("setModelSelect").value = cur;
    }
  }

  async function fetchModels({ channel, preset, api_base, provider, api_key_env, api_key, silent = false, autoSelect = false } = {}) {
    const st = $("modelFetchStatus");
    const seq = ++state.fetchModelsSeq;
    if (state.fetchModelsCtrl) {
      try { state.fetchModelsCtrl.abort(); } catch (_) {}
    }
    const ctrl = new AbortController();
    state.fetchModelsCtrl = ctrl;

    if (!silent) {
      st.className = "model-fetch-status";
      st.textContent = state.lang === "zh" ? "正在拉取模型列表…" : "Fetching models…";
    }
    try {
      const res = await api(
        "POST",
        "/api/models",
        { channel, preset, api_base, provider, api_key_env, api_key },
        { signal: ctrl.signal }
      );
      if (seq !== state.fetchModelsSeq) return state.models;
      state.models = res.models || [];
      if (res.key_env_used && !$("settingsModal").classList.contains("hidden") && !$("setKeyEnv").value.trim()) {
        $("setKeyEnv").value = res.key_env_used;
        renderKeyStatusChips();
      }
      let chosen = !$("settingsModal").classList.contains("hidden")
        ? ($("setModel").value.trim() || $("setModelSelect").value.trim())
        : ($("pillModel").value.trim() || $("setModel").value.trim());
      if (state.models.length && (!chosen || (autoSelect && !state.models.includes(chosen)))) {
        chosen = state.models[0];
      }
      renderModelSelects(chosen);
      if (autoSelect && chosen && !$("settingsModal").classList.contains("hidden")) {
        $("setModel").value = chosen;
      }
      if (!silent) {
        st.className = "model-fetch-status ok";
        st.textContent = state.lang === "zh"
          ? `✓ 已获取 ${state.models.length} 个可用模型 (${res.endpoint})`
          : `✓ Loaded ${state.models.length} models (${res.endpoint})`;
      }
      return state.models;
    } catch (err) {
      if (err?.name === "AbortError" || seq !== state.fetchModelsSeq) return [];
      if (!silent) {
        st.className = "model-fetch-status err";
        st.textContent = `✕ ${err.message}`;
      }
      return [];
    } finally {
      if (state.fetchModelsCtrl === ctrl) {
        state.fetchModelsCtrl = null;
      }
    }
  }

  function syncComposerFromCfg(cfg) {
    if (!cfg) return;
    fillComposerChannelSelect();
    const sel = $("pillPreset");
    const matchedCh = findMatchingChannel(cfg);
    if (matchedCh) {
      sel.value = `ch:${matchedCh.id}`;
    } else if (cfg.preset && state.app?.presets?.[cfg.preset]) {
      sel.value = `preset:${cfg.preset}`;
    }
    renderModelSelects(cfg.model || "");
    $("pillEffort").value = cfg.reasoning_effort || "";
    $("pillShell").value = cfg.shell || "auto";
  }

  async function loadSessions() {
    const res = await api("GET", "/api/sessions");
    state.sessions = res.sessions || [];
    $("sessionCount").textContent = String(state.sessions.length);
    renderSessionList();
  }

  function renderSessionList() {
    const box = $("sessionList");
    if (!state.sessions.length) {
      box.innerHTML = `<div style="padding:14px;color:var(--text-muted);font-size:12px;text-align:center">—</div>`;
      return;
    }
    box.innerHTML = state.sessions
      .map((s) => {
        const active = s.id === state.activeId ? "active" : "";
        const dot = s.running ? `<span class="pulse-dot"></span>` : "";
        const dirName = (s.workdir || "").split(/[\\/]/).filter(Boolean).pop() || "";
        const confirming = state.confirmDeleteSid === s.id;
        const delText = confirming ? (state.lang === "zh" ? "确认删除" : "Confirm") : "✕";
        return (
          `<div class="session-item ${active}" data-sid="${MD.esc(s.id)}">` +
            `<div class="session-item-top">` +
              dot +
              `<span class="session-item-title">${MD.esc(s.title)}</span>` +
              `<button type="button" class="session-del${confirming ? " confirming" : ""}" data-del-sid="${MD.esc(s.id)}" title="Delete">${delText}</button>` +
            `</div>` +
            `<div class="session-item-meta">${MD.esc(dirName)} · ${MD.esc(s.model)} · $${Number(s.cost_usd || 0).toFixed(2)}</div>` +
          `</div>`
        );
      })
      .join("");
  }

  // ---- Session lifecycle ----
  function showWelcome() {
    closeSSE();
    state.activeId = null;
    state.session = null;
    $("chatTitle").textContent = t("welcome_short");
    $("chatWorkdir").textContent = $("welcomeWorkdir").value || state.app?.default_cwd || "";
    $("btnTrustBadge").classList.add("hidden");
    $("btnExport").classList.add("hidden");
    $("welcomeView").classList.remove("hidden");
    $("messages").classList.add("hidden");
    $("meterBar").classList.add("hidden");
    setRunningUI(false);
    renderSessionList();
    syncComposerFromCfg(state.app?.settings);
    updateMissingKeyBanner(state.app?.settings);
    renderEmptyPanel();
  }

  async function createSession(workdir) {
    const pickedVal = $("pillPreset").value || "";
    const body = {
      workdir: workdir || $("welcomeWorkdir").value.trim() || state.app?.default_cwd,
      model: $("pillModel").value.trim() || undefined,
      reasoning_effort: $("pillEffort").value || null,
      shell: $("pillShell").value || "auto",
    };
    if (pickedVal.startsWith("ch:")) {
      body.channel = pickedVal.slice(3);
    } else if (pickedVal.startsWith("preset:")) {
      const pname = pickedVal.slice(7);
      const savedPreset = state.app?.settings?.preset || "";
      const savedChannel = state.app?.settings?.channel || null;
      if (pname && (pname !== savedPreset || savedChannel)) {
        body.preset = pname;
        body.force_preset = true;
      }
    }
    const res = await api("POST", "/api/sessions", body);
    await loadSessions();
    await openSession(res.id);
    return res.id;
  }

  async function openSession(sid) {
    closeSSE();
    state.activeId = sid;
    const data = await api("GET", `/api/sessions/${encodeURIComponent(sid)}`);
    state.session = data;
    state.fileDir = "";
    state.previewFile = null;

    $("chatTitle").textContent = data.title || data.id;
    $("chatWorkdir").textContent = data.workdir;
    $("termShellLabel").textContent = data.shell?.label || "PowerShell";
    $("btnExport").classList.remove("hidden");

    const trustBtn = $("btnTrustBadge");
    trustBtn.classList.remove("hidden");
    trustBtn.classList.toggle("trusted", Boolean(data.trusted));
    trustBtn.textContent = data.trusted ? t("trusted") : t("untrusted");

    syncComposerFromCfg(data.cfg);
    updateMissingKeyBanner(data.cfg);
    renderTimeline(data.timeline || []);
    updateMeter(data.meta, data.context_window);
    setRunningUI(Boolean(data.running));

    const empty = !(data.timeline && data.timeline.length) && !data.running;
    $("welcomeView").classList.toggle("hidden", !empty);
    $("messages").classList.toggle("hidden", empty);
    $("meterBar").classList.toggle("hidden", empty);

    renderSessionList();
    connectSSE(sid);
    refreshSidePanel();
    scrollChatBottom();
  }

  function closeSSE() {
    if (state.es) {
      state.es.close();
      state.es = null;
    }
    clearInterval(state.liveTimer);
    state.liveTimer = null;
  }

  function connectSSE(sid) {
    closeSSE();
    const es = new EventSource(`/api/sessions/${encodeURIComponent(sid)}/events`);
    state.es = es;

    es.addEventListener("turn_start", (e) => {
      const d = JSON.parse(e.data);
      $("welcomeView").classList.add("hidden");
      $("messages").classList.remove("hidden");
      $("meterBar").classList.remove("hidden");
      appendUserBubble(d.text, d.images || 0);
      beginWorkingIndicator();
      setRunningUI(true);
      scrollChatBottom();
    });

    es.addEventListener("stream", (e) => {
      const d = JSON.parse(e.data);
      if (d.event === "reasoning") {
        if (!state.liveReasonEl) {
          state.liveReasonText = "";
          state.liveReasonEl = document.createElement("div");
          state.liveReasonEl.className = "reasoning-box";
          insertBeforeWorking(state.liveReasonEl);
        }
        state.liveReasonText += d.delta || "";
        state.liveReasonEl.textContent = state.liveReasonText;
        scrollChatBottom();
      } else if (d.event === "reasoning_end") {
        state.liveReasonEl = null;
        state.liveReasonText = "";
      } else if (d.event === "text") {
        if (!state.liveStreamEl) {
          state.liveStreamText = "";
          state.liveStreamEl = document.createElement("div");
          state.liveStreamEl.className = "msg-assistant md";
          insertBeforeWorking(state.liveStreamEl);
        }
        state.liveStreamText += d.delta || "";
        state.liveStreamEl.innerHTML = MD.render(state.liveStreamText);
        scrollChatBottom();
      }
    });

    es.addEventListener("tool_start", (e) => {
      const d = JSON.parse(e.data);
      state.liveStreamEl = null;
      state.liveStreamText = "";
      state.liveReasonEl = null;
      state.liveReasonText = "";
      const args = d.args || {};
      const el = createToolCard({
        description: args.description || "",
        command: args.command || "",
        running: true,
      });
      state.liveToolEl = el;
      insertBeforeWorking(el);
      if (args.description && state.liveWorkingEl) {
        state.liveWorkingEl.querySelector(".wk-label").textContent = args.description;
      }
      scrollChatBottom();
    });

    es.addEventListener("tool_end", (e) => {
      const d = JSON.parse(e.data);
      const res = String(d.result || "");
      const lines = res.split("\n");
      const tail = lines[lines.length - 1] || "";
      const outText = lines.slice(0, -1).join("\n");
      const ok = tail.startsWith("[exit 0,");
      if (state.liveToolEl) {
        const badge = state.liveToolEl.querySelector(".work-badge");
        badge.className = `work-badge ${ok ? "ok" : "err"}`;
        badge.textContent = tail.replace(/^\[|\]$/g, "");
        state.liveToolEl.querySelector(".work-out").textContent = outText || "(no output)";
        if (!ok) {
          state.liveToolEl.classList.add("failed", "open");
        }
        state.liveToolEl = null;
      }
      scrollChatBottom();
    });

    es.addEventListener("transcript_edit", (e) => {
      const d = JSON.parse(e.data);
      const pill = document.createElement("div");
      pill.className = "event-pill";
      pill.textContent = `✂ transcript.json edited (${d.before} → ${d.after} items)`;
      insertBeforeWorking(pill);
      if (state.activeTab === "context") loadTranscript();
      scrollChatBottom();
    });

    es.addEventListener("transcript_revert", (e) => {
      const d = JSON.parse(e.data);
      const pill = document.createElement("div");
      pill.className = "event-pill warn";
      pill.textContent = `↩ transcript.json reverted: ${d.error || ""}`;
      insertBeforeWorking(pill);
      scrollChatBottom();
    });

    es.addEventListener("retry", (e) => {
      const d = JSON.parse(e.data);
      const pill = document.createElement("div");
      pill.className = "event-pill warn";
      pill.textContent = `↻ retry ${d.attempt}/${d.max_retries} in ${Number(d.wait_s || 0).toFixed(1)}s: ${d.detail || ""}`;
      insertBeforeWorking(pill);
      scrollChatBottom();
    });

    es.addEventListener("turn_done", (e) => {
      const d = JSON.parse(e.data);
      endWorkingIndicator();
      if (d.status && !["replied", "done"].includes(d.status)) {
        const pill = document.createElement("div");
        pill.className = `event-pill ${d.status === "interrupted" ? "warn" : "err"}`;
        pill.textContent = `[${d.status}] ${d.summary || ""}`;
        $("messages").appendChild(pill);
      } else if (!state.liveStreamEl && d.summary) {
        const el = document.createElement("div");
        el.className = "msg-assistant md";
        el.innerHTML = MD.render(d.summary);
        $("messages").appendChild(el);
      }
      state.liveStreamEl = null;
      state.liveStreamText = "";
      state.liveReasonEl = null;
      state.liveReasonText = "";
      setRunningUI(false);
      updateMeter(d.meta, d.context_window);
      loadSessions();
      refreshSidePanel();
      scrollChatBottom();
    });
  }

  function insertBeforeWorking(node) {
    const box = $("messages");
    if (state.liveWorkingEl && state.liveWorkingEl.parentNode === box) {
      box.insertBefore(node, state.liveWorkingEl);
    } else {
      box.appendChild(node);
    }
  }

  function beginWorkingIndicator() {
    endWorkingIndicator();
    state.liveStartTs = Date.now();
    const el = document.createElement("div");
    el.className = "working-line";
    el.innerHTML = `<span class="pulse-dot"></span><span class="wk-label">${MD.esc(t("working"))}</span><span class="wk-time badge-muted">0s</span>`;
    $("messages").appendChild(el);
    state.liveWorkingEl = el;
    state.liveTimer = setInterval(() => {
      const sec = Math.floor((Date.now() - state.liveStartTs) / 1000);
      const tm = state.liveWorkingEl?.querySelector(".wk-time");
      if (tm) tm.textContent = `${sec}s`;
    }, 500);
  }

  function endWorkingIndicator() {
    clearInterval(state.liveTimer);
    state.liveTimer = null;
    if (state.liveWorkingEl) {
      state.liveWorkingEl.remove();
      state.liveWorkingEl = null;
    }
  }

  function setRunningUI(running) {
    $("btnStop").classList.toggle("hidden", !running);
    $("btnSend").classList.toggle("hidden", running);
  }

  // ---- Timeline rendering ----
  function appendUserBubble(text, imgCount) {
    const el = document.createElement("div");
    el.className = "msg-user";
    el.textContent = text;
    if (imgCount > 0) {
      const meta = document.createElement("div");
      meta.className = "msg-user-meta";
      meta.textContent = `📎 ${imgCount} image(s)`;
      el.appendChild(meta);
    }
    $("messages").appendChild(el);
  }

  function createToolCard(item) {
    const failed = !item.running && (item.killed || (item.exit_code !== null && item.exit_code !== 0));
    const el = document.createElement("div");
    el.className = `work-step${failed ? " failed open" : ""}`;
    const title = item.description || (item.command || "").split("\n")[0] || "shell";
    let badgeCls = "run";
    let badgeText = "running…";
    if (!item.running) {
      badgeCls = failed ? "err" : "ok";
      badgeText = item.killed ? "timeout" : `exit ${item.exit_code ?? "?"}${item.duration_s != null ? `, ${item.duration_s}s` : ""}`;
    }
    el.innerHTML =
      `<div class="work-step-head">` +
        `<span class="work-caret">▶</span>` +
        `<span class="work-desc">${MD.esc(title)}</span>` +
        `<span class="work-badge ${badgeCls}">${MD.esc(badgeText)}</span>` +
      `</div>` +
      `<div class="work-step-body">` +
        `<pre class="work-cmd">$ ${MD.esc(item.command || "")}</pre>` +
        `<pre class="work-out">${MD.esc(item.output || (item.running ? "…" : "(no output)"))}</pre>` +
      `</div>`;
    el.querySelector(".work-step-head").addEventListener("click", () => el.classList.toggle("open"));
    return el;
  }

  function renderTimeline(timeline) {
    const box = $("messages");
    box.innerHTML = "";
    for (const ev of timeline) {
      if (ev.kind === "user") {
        appendUserBubble(ev.text, ev.images || 0);
      } else if (ev.kind === "assistant") {
        const el = document.createElement("div");
        el.className = "msg-assistant md";
        el.innerHTML = MD.render(ev.text);
        box.appendChild(el);
      } else if (ev.kind === "tool") {
        box.appendChild(createToolCard(ev));
      } else if (ev.kind === "transcript_edit") {
        const pill = document.createElement("div");
        pill.className = "event-pill";
        pill.textContent = `✂ transcript.json edited (${ev.before} → ${ev.after} items)`;
        box.appendChild(pill);
      } else if (ev.kind === "transcript_revert") {
        const pill = document.createElement("div");
        pill.className = "event-pill warn";
        pill.textContent = `↩ transcript.json reverted: ${ev.error || ""}`;
        box.appendChild(pill);
      } else if (ev.kind === "interrupt") {
        const pill = document.createElement("div");
        pill.className = "event-pill warn";
        pill.textContent = "■ Interrupted by user";
        box.appendChild(pill);
      }
    }
  }

  function updateMeter(meta, win) {
    if (!meta) return;
    const ctx = Number(meta.last_context_tokens || 0);
    $("meterTurn").textContent = `turn ${meta.turn || 0}`;
    $("meterTokens").textContent = win ? `${ctx.toLocaleString()} / ${Number(win).toLocaleString()} tok` : `${ctx.toLocaleString()} tok`;
    const pct = win ? Math.min(100, Math.round((ctx / win) * 100)) : 0;
    $("meterFill").style.width = `${pct}%`;
    $("meterCached").textContent = `cached ${Number(meta.cached_tokens || 0).toLocaleString()}`;
    $("meterCost").textContent = meta.cost_known === false ? "cost —" : `$${Number(meta.cost_usd || 0).toFixed(3)}`;
    const mins = (Number(meta.elapsed_s || 0) / 60).toFixed(1);
    $("meterElapsed").textContent = `${mins} min`;
  }

  function scrollChatBottom() {
    const sc = $("chatScroll");
    sc.scrollTop = sc.scrollHeight;
  }

  // ---- Sending messages & attachments ----
  async function handleSend(overrideText) {
    const input = $("composerInput");
    const text = (overrideText !== undefined ? overrideText : input.value).trim();
    if (!text && !state.attachments.length) return;

    try {
      if (!state.activeId) {
        await createSession();
      }
      const imgs = state.attachments.map((a) => ({ name: a.name, data_url: a.data_url }));
      if (overrideText === undefined) input.value = "";
      autoResizeComposer();
      state.attachments = [];
      renderAttachments();
      await api("POST", `/api/sessions/${encodeURIComponent(state.activeId)}/send`, { text, images: imgs });
    } catch (err) {
      toast(err.message);
    }
  }

  function addImageFiles(fileList) {
    for (const file of Array.from(fileList || [])) {
      if (!file.type.startsWith("image/")) continue;
      if (state.attachments.length >= 8) { toast("Max 8 images"); break; }
      const reader = new FileReader();
      reader.onload = () => {
        state.attachments.push({ name: file.name, data_url: reader.result });
        renderAttachments();
      };
      reader.readAsDataURL(file);
    }
  }

  function renderAttachments() {
    const box = $("attachPreview");
    box.classList.toggle("hidden", !state.attachments.length);
    box.innerHTML = state.attachments
      .map((a, i) =>
        `<div class="attach-chip"><img src="${a.data_url}" alt=""><span>${MD.esc(a.name)}</span>` +
        `<button type="button" data-rm-att="${i}">✕</button></div>`
      )
      .join("");
  }

  function autoResizeComposer() {
    const el = $("composerInput");
    el.style.height = "auto";
    el.style.height = Math.min(180, Math.max(44, el.scrollHeight)) + "px";
  }

  // ---- Workbench Side Panel ----
  function renderEmptyPanel() {
    $("fileBreadcrumb").textContent = "";
    $("fileListView").innerHTML = `<div style="padding:16px;color:var(--text-muted);font-size:12.5px">${MD.esc(t("no_session_panel"))}</div>`;
    $("filePreviewView").classList.add("hidden");
    $("fileListView").classList.remove("hidden");
    $("gitSummary").textContent = t("no_session_panel");
    $("gitFiles").innerHTML = "";
    $("gitDiff").innerHTML = "";
    $("gitCount").classList.add("hidden");
    $("transcriptEditor").value = "";
    $("contextMeta").textContent = "—";
  }

  function switchTab(tab) {
    state.activeTab = tab;
    document.querySelectorAll(".seg-btn").forEach((b) => b.classList.toggle("active", b.dataset.tab === tab));
    $("paneFiles").classList.toggle("hidden", tab !== "files");
    $("paneGit").classList.toggle("hidden", tab !== "git");
    $("paneContext").classList.toggle("hidden", tab !== "context");
    refreshSidePanel();
  }

  async function refreshSidePanel() {
    if (!state.activeId) { renderEmptyPanel(); return; }
    if (state.activeTab === "files") {
      if (state.previewFile) await openFilePreview(state.previewFile);
      else await loadFiles(state.fileDir);
    } else if (state.activeTab === "git") {
      await loadGit();
    } else if (state.activeTab === "context") {
      await loadTranscript();
    }
  }

  async function loadFiles(rel) {
    if (!state.activeId) return;
    state.fileDir = rel || "";
    state.previewFile = null;
    $("filePreviewView").classList.add("hidden");
    $("fileListView").classList.remove("hidden");
    const data = await api("GET", `/api/sessions/${encodeURIComponent(state.activeId)}/files?path=${encodeURIComponent(state.fileDir)}`);

    // Breadcrumb
    const parts = data.path ? data.path.split("/") : [];
    let acc = "";
    const crumbs = [`<span class="crumb" data-dir="">📁 root</span>`];
    for (const p of parts) {
      acc = acc ? `${acc}/${p}` : p;
      crumbs.push(`<span>/</span><span class="crumb" data-dir="${MD.esc(acc)}">${MD.esc(p)}</span>`);
    }
    $("fileBreadcrumb").innerHTML = crumbs.join("");

    const list = $("fileListView");
    if (!data.entries.length) {
      list.innerHTML = `<div style="padding:14px;color:var(--text-muted);font-size:12px">(empty)</div>`;
      return;
    }
    list.innerHTML = data.entries
      .map((e) => {
        const icon = e.is_dir ? "📁" : "📄";
        const size = e.is_dir ? "" : formatBytes(e.size);
        return (
          `<div class="file-row" data-path="${MD.esc(e.path)}" data-dir="${e.is_dir ? "1" : "0"}">` +
            `<span>${icon}</span><span class="file-name">${MD.esc(e.name)}</span><span class="file-size">${size}</span>` +
          `</div>`
        );
      })
      .join("");
  }

  async function openFilePreview(rel) {
    state.previewFile = rel;
    const data = await api("GET", `/api/sessions/${encodeURIComponent(state.activeId)}/file?path=${encodeURIComponent(rel)}`);
    $("fileListView").classList.add("hidden");
    $("filePreviewView").classList.remove("hidden");
    $("previewPath").textContent = rel;
    $("previewPath").title = data.abs_path || rel;
    $("btnToggleMdRender").classList.toggle("hidden", data.kind !== "markdown");

    const box = $("previewContent");
    if (data.kind === "image") {
      box.innerHTML = `<img src="${data.data_url}" alt="${MD.esc(rel)}">`;
    } else if (data.kind === "markdown") {
      box.dataset.rawMd = data.text || "";
      renderMdPreview();
    } else if (data.kind === "text") {
      box.innerHTML = `<pre><code>${MD.esc(data.text || "")}</code></pre>`;
    } else {
      box.innerHTML = `<div style="color:var(--text-muted)">Cannot preview (${MD.esc(data.kind)}, ${formatBytes(data.size || 0)}).</div>`;
    }
  }

  function renderMdPreview() {
    const box = $("previewContent");
    const raw = box.dataset.rawMd || "";
    if (state.previewMdRendered) {
      box.innerHTML = `<div class="md">${MD.render(raw)}</div>`;
    } else {
      box.innerHTML = `<pre><code>${MD.esc(raw)}</code></pre>`;
    }
  }

  async function loadGit() {
    if (!state.activeId) return;
    const data = await api("GET", `/api/sessions/${encodeURIComponent(state.activeId)}/git`);
    const cnt = $("gitCount");
    if (!data.is_repo) {
      cnt.classList.add("hidden");
      $("gitSummary").textContent = t("no_git");
      $("gitFiles").innerHTML = "";
      $("gitDiff").innerHTML = "";
      return;
    }
    const n = (data.files || []).length;
    cnt.textContent = String(n);
    cnt.classList.toggle("hidden", n === 0);
    $("gitSummary").innerHTML = `Branch: <strong>${MD.esc(data.branch)}</strong> · ${n} changed file(s)`;
    if (!n) {
      $("gitFiles").innerHTML = `<div style="padding:10px;color:var(--text-muted);font-size:12px">${MD.esc(t("clean_git"))}</div>`;
      $("gitDiff").innerHTML = "";
      return;
    }
    $("gitFiles").innerHTML = data.files
      .map((f) => {
        const ch = (f.status || "M")[0];
        const cls = ch === "?" ? "U" : ch;
        return `<div class="git-file-row" data-git-file="${MD.esc(f.path)}"><span class="git-st ${cls}">${MD.esc(f.status)}</span><span>${MD.esc(f.path)}</span></div>`;
      })
      .join("");
    $("gitDiff").innerHTML = MD.renderDiff(data.diff) || `<div style="color:var(--text-muted)">(untracked files only)</div>`;
  }

  async function loadTranscript() {
    if (!state.activeId) return;
    const data = await api("GET", `/api/sessions/${encodeURIComponent(state.activeId)}/transcript`);
    $("transcriptEditor").value = data.text || "";
    $("contextMeta").textContent = `${formatBytes(data.bytes || 0)} · ${data.path}`;
    $("transcriptStatus").textContent = "";
  }

  async function saveTranscript() {
    if (!state.activeId) return;
    try {
      const res = await api("PUT", `/api/sessions/${encodeURIComponent(state.activeId)}/transcript`, {
        text: $("transcriptEditor").value,
      });
      $("transcriptStatus").textContent = `✓ Saved (${res.items_count} items). Next turn will use this context.`;
      toast("transcript.json saved");
    } catch (err) {
      $("transcriptStatus").textContent = `✕ ${err.message}`;
    }
  }

  // ---- Integrated Terminal Drawer ----
  function toggleTerminal(force) {
    const dr = $("terminalDrawer");
    const open = force !== undefined ? force : dr.classList.contains("hidden");
    dr.classList.toggle("hidden", !open);
    $("btnToggleTerminal").classList.toggle("active", open);
    if (open) $("termInput").focus();
  }

  async function runTerminalCommand(cmd) {
    if (!cmd.trim()) return;
    if (!state.activeId) await createSession();
    state.termHistory.unshift(cmd);
    state.termHistIdx = -1;
    const out = $("termOutput");
    const entry = document.createElement("div");
    entry.innerHTML = `<div class="term-entry-cmd">PS&gt; ${MD.esc(cmd)}</div><div class="term-entry-meta">running…</div>`;
    out.appendChild(entry);
    out.scrollTop = out.scrollHeight;
    try {
      const res = await api("POST", `/api/sessions/${encodeURIComponent(state.activeId)}/terminal`, { command: cmd });
      state.lastTermOutput = `Command: \`${cmd}\`\n\`\`\`\n${res.output || ""}\n\`\`\`\n[exit ${res.exit_code}, ${res.duration_s}s]`;
      entry.innerHTML =
        `<div class="term-entry-cmd">PS&gt; ${MD.esc(cmd)}</div>` +
        `<div>${MD.esc(res.output || "")}</div>` +
        `<div class="term-entry-meta">[exit ${res.exit_code}, ${res.duration_s}s]</div>`;
    } catch (err) {
      entry.innerHTML = `<div class="term-entry-cmd">PS&gt; ${MD.esc(cmd)}</div><div style="color:var(--red)">${MD.esc(err.message)}</div>`;
    }
    out.scrollTop = out.scrollHeight;
  }

  // ---- Settings Modal ----
  function renderChannelChips() {
    const box = $("channelChipList");
    if (!box) return;
    const channels = getChannels();
    if (!channels.length) {
      box.innerHTML = `<span class="channel-empty-hint">${MD.esc(
        state.lang === "zh"
          ? "暂无已保存渠道：修改下方 API Base URL 并点「保存并应用」后，即可在主界面直接切换不同渠道。"
          : "No saved channels yet. Edit API Base URL below and save to switch channels from the main toolbar."
      )}</span>`;
      return;
    }
    box.innerHTML = channels
      .map((c) => {
        const active = c.id === state.editingChannelId ? " active" : "";
        return (
          `<span class="channel-chip${active}" data-ch-id="${MD.esc(c.id)}" title="${MD.esc(c.api_base || "")}">` +
            `<span>${MD.esc(c.name)}</span>` +
            `<button type="button" class="channel-chip-del" data-del-ch="${MD.esc(c.id)}" title="Delete">✕</button>` +
          `</span>`
        );
      })
      .join("");
  }

  function renderKeyStatusChips() {
    const ks = state.app?.key_status || {};
    const curEnv = ($("setKeyEnv").value || "").trim().toUpperCase();
    $("keyStatusList").innerHTML = Object.entries(ks)
      .map(([env, st]) => {
        const ok = st === "env" || st === "dpapi";
        const sel = curEnv && env.toUpperCase() === curEnv ? " selected" : "";
        const label = st === "env" ? "env" : st === "dpapi" ? "DPAPI" : "missing";
        const del = st === "dpapi" ? `<button type="button" data-del-key="${MD.esc(env)}" title="Remove">✕</button>` : "";
        return `<span class="key-chip ${ok ? "ok" : ""}${sel}" data-use-key="${MD.esc(env)}" title="${MD.esc(
          state.lang === "zh" ? `点击使用 ${env}` : `Click to use ${env}`
        )}">${MD.esc(env)}: ${label}${del}</span>`;
      })
      .join("");
  }

  function loadChannelIntoForm(ch) {
    state.editingChannelId = ch.id;
    $("setChannelName").value = ch.name || "";
    $("setPreset").value = ch.preset && state.app?.presets?.[ch.preset] ? ch.preset : "openai";
    $("setProvider").value = ch.provider || "openai-chat";
    $("setApiBase").value = ch.api_base || "";
    $("setModel").value = ch.model || "";
    renderModelSelects(ch.model || "");
    $("setKeyEnv").value = ch.api_key_env || "";
    $("setApiKeyVal").value = "";
    $("modelFetchStatus").textContent = "";
    $("settingsMsg").textContent = "";
    renderChannelChips();
    renderKeyStatusChips();
  }

  function populateSettingsForm() {
    const s = state.app?.settings || {};
    const matchedCh = findMatchingChannel(s);
    state.editingChannelId = matchedCh ? matchedCh.id : null;
    $("setChannelName").value = matchedCh ? (matchedCh.name || "") : "";
    $("setPreset").value = s.preset && state.app?.presets?.[s.preset] ? s.preset : "openai";
    $("setProvider").value = s.provider || "openai-chat";
    $("setApiBase").value = s.api_base || "";
    $("setModel").value = s.model || "";
    renderModelSelects(s.model || "");
    const resolvedEnv = effectiveKeyEnvForCfg(s) || s.api_key_env || "";
    $("setKeyEnv").value = resolvedEnv;
    $("setApiKeyVal").value = "";
    $("setShell").value = s.shell || "auto";
    $("setEffort").value = s.reasoning_effort || "";
    $("setTimeout").value = s.shell_timeout_s || 120;
    $("setTheme").value = state.theme;
    $("setLang").value = state.lang;
    $("modelFetchStatus").textContent = "";
    $("settingsMsg").textContent = "";
    renderChannelChips();
    renderKeyStatusChips();
  }

  function openSettings() {
    populateSettingsForm();
    $("settingsModal").classList.remove("hidden");
    if ($("setApiBase").value.trim()) {
      fetchModels({
        channel: state.editingChannelId || undefined,
        preset: $("setPreset").value,
        api_base: $("setApiBase").value.trim(),
        provider: $("setProvider").value,
        api_key_env: $("setKeyEnv").value.trim() || null,
        api_key: $("setApiKeyVal").value.trim(),
      });
    }
  }

  // ---- Command Palette (Ctrl+K) ----
  function openPalette() {
    $("searchModal").classList.remove("hidden");
    $("paletteInput").value = "";
    renderPalette("");
    $("paletteInput").focus();
  }

  function renderPalette(q) {
    const low = q.trim().toLowerCase();
    const rows = [
      { label: `+ ${t("new_chat")}`, sub: "Action", run: () => showWelcome() },
      { label: `⚙ ${t("settings")}`, sub: "Action", run: () => openSettings() },
      { label: `>_ ${t("terminal")}`, sub: "Ctrl+J", run: () => toggleTerminal() },
    ];
    for (const s of state.sessions) {
      if (!low || (s.title || "").toLowerCase().includes(low) || (s.workdir || "").toLowerCase().includes(low)) {
        rows.push({ label: s.title || s.id, sub: `${s.model} · ${s.workdir}`, run: () => openSession(s.id) });
      }
    }
    const list = $("paletteList");
    list.innerHTML = rows
      .map((r, i) => `<div class="palette-row${i === 0 ? " sel" : ""}" data-pi="${i}"><span>${MD.esc(r.label)}</span><span class="palette-sub">${MD.esc(r.sub)}</span></div>`)
      .join("");
    list._rows = rows;
  }

  function formatBytes(n) {
    if (n < 1024) return `${n} B`;
    if (n < 1024 * 1024) return `${(n / 1024).toFixed(1)} KB`;
    return `${(n / (1024 * 1024)).toFixed(1)} MB`;
  }

  // ---- Event Wiring ----
  function bindEvents() {
    $("btnNewChat").onclick = showWelcome;
    $("brandHome").onclick = showWelcome;
    $("btnApplyWorkdir").onclick = () => createSession($("welcomeWorkdir").value.trim()).catch((e) => toast(e.message));
    $("btnSettings").onclick = openSettings;
    $("btnOpenKeySettings").onclick = openSettings;
    $("btnCloseSettings").onclick = () => $("settingsModal").classList.add("hidden");
    $("settingsModal").onclick = (e) => { if (e.target === $("settingsModal")) $("settingsModal").classList.add("hidden"); };
    $("btnSearch").onclick = openPalette;
    $("searchModal").onclick = (e) => { if (e.target === $("searchModal")) $("searchModal").classList.add("hidden"); };

    $("btnTheme").onclick = () => applyTheme(state.theme === "dark" ? "light" : "dark");
    $("btnCollapseSidebar").onclick = () => {
      $("app").classList.add("sidebar-collapsed");
      $("btnOpenSidebar").classList.remove("hidden");
    };
    $("btnOpenSidebar").onclick = () => {
      $("app").classList.remove("sidebar-collapsed");
      $("btnOpenSidebar").classList.add("hidden");
    };
    $("btnTogglePanel").onclick = () => {
      const collapsed = $("app").classList.toggle("panel-collapsed");
      $("btnTogglePanel").classList.toggle("active", !collapsed);
    };
    $("btnToggleTerminal").onclick = () => toggleTerminal();
    $("btnTermClose").onclick = () => toggleTerminal(false);
    $("btnTermClear").onclick = () => { $("termOutput").innerHTML = ""; };
    $("btnTermQuote").onclick = () => {
      if (!state.lastTermOutput) return;
      const inp = $("composerInput");
      inp.value = (inp.value ? inp.value + "\n\n" : "") + state.lastTermOutput;
      autoResizeComposer();
      inp.focus();
    };
    $("btnExport").onclick = () => {
      if (state.activeId) window.open(`/api/sessions/${encodeURIComponent(state.activeId)}/export`, "_blank");
    };

    $("btnTrustBadge").onclick = async () => {
      if (!state.session || state.session.trusted) return;
      try {
        await api("POST", "/api/trust", { workdir: state.session.workdir });
        state.session.trusted = true;
        $("btnTrustBadge").classList.add("trusted");
        $("btnTrustBadge").textContent = t("trusted");
        toast("Workspace trusted");
      } catch (err) { toast(err.message); }
    };

    // Session list click & two-step inline delete
    $("sessionList").onclick = async (e) => {
      const del = e.target.closest("[data-del-sid]");
      if (del) {
        e.stopPropagation();
        const sid = del.dataset.delSid;
        if (state.confirmDeleteSid !== sid) {
          state.confirmDeleteSid = sid;
          clearTimeout(state.confirmDeleteTimer);
          state.confirmDeleteTimer = setTimeout(() => {
            state.confirmDeleteSid = null;
            renderSessionList();
          }, 3500);
          renderSessionList();
          return;
        }
        state.confirmDeleteSid = null;
        clearTimeout(state.confirmDeleteTimer);
        try {
          if (state.activeId === sid) closeSSE();
          await api("DELETE", `/api/sessions/${encodeURIComponent(sid)}`);
          if (state.activeId === sid) showWelcome();
          state.sessions = state.sessions.filter((s) => s.id !== sid);
          renderSessionList();
          await loadSessions();
          toast(state.lang === "zh" ? "会话已删除" : "Session deleted");
        } catch (err) {
          toast(err.message);
          await loadSessions();
        }
        return;
      }
      const row = e.target.closest("[data-sid]");
      if (row) openSession(row.dataset.sid).catch((err) => toast(err.message));
    };

    // Starter cards
    document.querySelectorAll(".starter-card").forEach((card) => {
      card.onclick = () => handleSend(card.dataset.prompt);
    });

    // Composer events
    const inp = $("composerInput");
    inp.addEventListener("input", autoResizeComposer);
    inp.addEventListener("keydown", (e) => {
      if (e.key === "Enter" && !e.shiftKey && !e.isComposing) {
        e.preventDefault();
        handleSend();
      }
    });
    inp.addEventListener("paste", (e) => {
      const files = e.clipboardData?.files;
      if (files && files.length) addImageFiles(files);
    });
    const cbox = $("composerBox");
    cbox.addEventListener("dragover", (e) => { e.preventDefault(); cbox.classList.add("drag-over"); });
    cbox.addEventListener("dragleave", () => cbox.classList.remove("drag-over"));
    cbox.addEventListener("drop", (e) => {
      e.preventDefault(); cbox.classList.remove("drag-over");
      if (e.dataTransfer?.files?.length) addImageFiles(e.dataTransfer.files);
    });
    $("fileAttach").onchange = (e) => { addImageFiles(e.target.files); e.target.value = ""; };
    $("attachPreview").onclick = (e) => {
      const rm = e.target.closest("[data-rm-att]");
      if (rm) { state.attachments.splice(Number(rm.dataset.rmAtt), 1); renderAttachments(); }
    };
    $("btnSend").onclick = () => handleSend();
    $("btnStop").onclick = () => {
      if (state.activeId) api("POST", `/api/sessions/${encodeURIComponent(state.activeId)}/stop`, {}).catch(() => {});
    };

    // Inline session config pills
    const patchSessionCfg = async (patch, { quiet = false } = {}) => {
      if (!state.activeId) return { ok: false, status: 0 };
      try {
        const res = await api("PATCH", `/api/sessions/${encodeURIComponent(state.activeId)}/config`, patch);
        state.session.cfg = res.cfg;
        state.session.shell = res.shell;
        $("termShellLabel").textContent = res.shell?.label || "PowerShell";
        syncComposerFromCfg(res.cfg);
        updateMissingKeyBanner(res.cfg);
        if (!quiet) toast(state.lang === "zh" ? "当前会话配置已更新" : "Session updated");
        return { ok: true, res };
      } catch (err) {
        if (!quiet) toast(err.message);
        if (state.session) syncComposerFromCfg(state.session.cfg);
        return { ok: false, status: err.status || 0, error: err };
      }
    };
    $("pillPreset").onchange = async () => {
      const val = $("pillPreset").value || "";
      if (val.startsWith("ch:")) {
        const cid = val.slice(3);
        const ch = findChannelById(cid);
        if (!ch) return;
        renderModelSelects(ch.model || "");
        updateMissingKeyBanner(ch);
        if (state.activeId) {
          const r = await patchSessionCfg({ channel: ch.id }, { quiet: true });
          if (r.ok) {
            await api("PUT", "/api/settings", { channel: ch.id }).catch(() => {});
            await loadState({ refreshForm: false });
            toast(state.lang === "zh" ? `已切换渠道：${ch.name}` : `Switched channel: ${ch.name}`);
          } else if (r.status === 409) {
            await api("PUT", "/api/settings", { channel: ch.id }).catch(() => {});
            await loadState({ refreshForm: false });
            toast(state.lang === "zh"
              ? `已设为默认渠道「${ch.name}」；当前会话协议不同，请点「新建会话」使用`
              : `Default channel set to ${ch.name}; start a new chat to switch API protocol`);
            return;
          } else {
            toast(r.error?.message || "Failed to switch channel");
            return;
          }
        } else {
          await api("PUT", "/api/settings", { channel: ch.id }).catch((e) => toast(e.message));
          await loadState({ refreshForm: false });
          toast(state.lang === "zh" ? `已切换渠道：${ch.name}` : `Switched channel: ${ch.name}`);
        }
        fetchModels({
          channel: ch.id,
          preset: ch.preset || undefined,
          api_base: ch.api_base,
          provider: ch.provider,
          api_key_env: ch.api_key_env || null,
          silent: true,
        });
      } else if (val.startsWith("preset:")) {
        const pname = val.slice(7);
        const p = state.app?.presets?.[pname];
        if (!p) return;
        renderModelSelects(p.model);
        updateMissingKeyBanner(p);
        if (state.activeId) {
          const r = await patchSessionCfg({ preset: pname }, { quiet: true });
          if (r.ok) {
            await api("PUT", "/api/settings", { preset: pname, channel: null }).catch(() => {});
            await loadState({ refreshForm: false });
            toast(state.lang === "zh" ? `已切换预设：${pname}` : `Switched preset: ${pname}`);
          } else if (r.status === 409) {
            await api("PUT", "/api/settings", { preset: pname, channel: null }).catch(() => {});
            await loadState({ refreshForm: false });
            toast(state.lang === "zh"
              ? `已设为默认预设「${pname}」；当前会话协议不同，请点「新建会话」使用`
              : `Default preset set to ${pname}; start a new chat to switch API protocol`);
            return;
          } else {
            toast(r.error?.message || "Failed to switch preset");
            return;
          }
        } else {
          await api("PUT", "/api/settings", { preset: pname, channel: null }).catch((e) => toast(e.message));
          await loadState({ refreshForm: false });
          toast(state.lang === "zh" ? `已切换预设：${pname}` : `Switched preset: ${pname}`);
        }
        fetchModels({
          preset: pname,
          api_base: p.api_base,
          provider: p.provider,
          api_key_env: p.api_key_env,
          silent: true,
        });
      }
    };
    $("pillModel").onchange = () => {
      const m = $("pillModel").value.trim();
      if (state.activeId) patchSessionCfg({ model: m });
      else if (m) api("PUT", "/api/settings", { model: m }).then(() => loadState({ refreshForm: false })).catch(() => {});
    };
    $("btnRefreshModels").onclick = async () => {
      const cfg = state.session?.cfg || state.app?.settings || {};
      const models = await fetchModels({
        channel: cfg.channel || undefined,
        preset: cfg.preset || undefined,
        api_base: cfg.api_base,
        provider: cfg.provider,
        api_key_env: cfg.api_key_env,
        silent: true,
      });
      toast(models.length
        ? (state.lang === "zh" ? `已拉取 ${models.length} 个模型` : `Loaded ${models.length} models`)
        : (state.lang === "zh" ? "拉取模型失败，请检查地址与 API Key" : "Failed to fetch models"));
    };
    $("pillEffort").onchange = () => patchSessionCfg({ reasoning_effort: $("pillEffort").value || null });
    $("pillShell").onchange = () => patchSessionCfg({ shell: $("pillShell").value });

    // Workbench tabs & file actions
    document.querySelectorAll(".seg-btn").forEach((b) => { b.onclick = () => switchTab(b.dataset.tab); });
    $("btnRefreshPanel").onclick = () => refreshSidePanel();
    $("fileBreadcrumb").onclick = (e) => {
      const c = e.target.closest("[data-dir]");
      if (c) loadFiles(c.dataset.dir);
    };
    $("fileListView").onclick = (e) => {
      const r = e.target.closest(".file-row");
      if (!r) return;
      if (r.dataset.dir === "1") loadFiles(r.dataset.path);
      else openFilePreview(r.dataset.path);
    };
    $("btnBackFiles").onclick = () => loadFiles(state.fileDir);
    $("btnToggleMdRender").onclick = () => { state.previewMdRendered = !state.previewMdRendered; renderMdPreview(); };
    $("btnMentionFile").onclick = () => {
      if (!state.previewFile) return;
      const inp = $("composerInput");
      inp.value = (inp.value ? inp.value + " " : "") + `@${state.previewFile} `;
      inp.focus();
    };
    $("btnRevealFile").onclick = () => {
      if (!state.activeId || !state.previewFile) return;
      api("POST", `/api/sessions/${encodeURIComponent(state.activeId)}/reveal`, { path: state.previewFile, action: "reveal" })
        .catch((err) => toast(err.message));
    };
    $("gitFiles").onclick = (e) => {
      const r = e.target.closest("[data-git-file]");
      if (r) { switchTab("files"); openFilePreview(r.dataset.gitFile); }
    };
    $("btnReloadTranscript").onclick = loadTranscript;
    $("btnSaveTranscript").onclick = saveTranscript;

    // Terminal form
    $("termForm").onsubmit = (e) => {
      e.preventDefault();
      const val = $("termInput").value;
      $("termInput").value = "";
      runTerminalCommand(val);
    };
    $("termInput").addEventListener("keydown", (e) => {
      if (e.key === "ArrowUp" && state.termHistory.length) {
        e.preventDefault();
        state.termHistIdx = Math.min(state.termHistory.length - 1, state.termHistIdx + 1);
        $("termInput").value = state.termHistory[state.termHistIdx];
      } else if (e.key === "ArrowDown") {
        e.preventDefault();
        state.termHistIdx = Math.max(-1, state.termHistIdx - 1);
        $("termInput").value = state.termHistIdx >= 0 ? state.termHistory[state.termHistIdx] : "";
      }
    });

    // Settings controls
    const suggestKeyEnv = () => {
      const cur = $("setKeyEnv").value.trim().toUpperCase();
      if (cur) return cur;
      const preset = $("setPreset").value;
      const pDef = state.app?.presets?.[preset];
      const base = $("setApiBase").value.trim().replace(/\/+$/, "");
      const chName = $("setChannelName").value.trim();
      const isCustom = Boolean(
        state.editingChannelId || chName || (base && pDef && base !== (pDef.api_base || "").replace(/\/+$/, ""))
      );
      if (isCustom && chName) {
        const slug = chName.toUpperCase().replace(/[^A-Z0-9]+/g, "_").replace(/^_+|_+$/g, "");
        if (slug) return `CH_${slug}_API_KEY`;
      }
      if (pDef && pDef.api_key_env) return pDef.api_key_env;
      return "OPENAI_API_KEY";
    };

    const triggerSettingsFetch = (autoSelect = false) => {
      const base = $("setApiBase").value.trim();
      if (!base) return Promise.resolve([]);
      return fetchModels({
        channel: state.editingChannelId || undefined,
        preset: $("setPreset").value,
        api_base: base,
        provider: $("setProvider").value,
        api_key_env: $("setKeyEnv").value.trim() || null,
        api_key: $("setApiKeyVal").value.trim(),
        autoSelect,
      });
    };

    $("btnNewChannel").onclick = () => {
      state.editingChannelId = null;
      $("setChannelName").value = "";
      $("setProvider").value = "openai-chat";
      $("setApiBase").value = "";
      $("setKeyEnv").value = "";
      $("setApiKeyVal").value = "";
      $("setModel").value = "";
      state.models = [];
      renderModelSelects("");
      $("modelFetchStatus").textContent = "";
      $("settingsMsg").textContent = "";
      renderChannelChips();
      renderKeyStatusChips();
      $("setChannelName").focus();
    };

    $("channelChipList").onclick = async (e) => {
      const del = e.target.closest("[data-del-ch]");
      if (del) {
        e.stopPropagation();
        const cid = del.dataset.delCh;
        try {
          await api("DELETE", `/api/channels/${encodeURIComponent(cid)}`);
          if (state.editingChannelId === cid) state.editingChannelId = null;
          await loadState({ refreshForm: false });
          renderChannelChips();
          toast(state.lang === "zh" ? "渠道已删除" : "Channel deleted");
        } catch (err) { toast(err.message); }
        return;
      }
      const chip = e.target.closest("[data-ch-id]");
      if (!chip) return;
      const ch = findChannelById(chip.dataset.chId);
      if (!ch) return;
      loadChannelIntoForm(ch);
      triggerSettingsFetch(false);
    };

    $("setPreset").onchange = () => {
      const p = state.app?.presets?.[$("setPreset").value];
      if (!p) return;
      state.editingChannelId = null;
      $("setChannelName").value = "";
      $("setProvider").value = p.provider;
      $("setApiBase").value = p.api_base;
      $("setModel").value = p.model;
      renderModelSelects(p.model);
      $("setKeyEnv").value = p.api_key_env || "";
      renderChannelChips();
      renderKeyStatusChips();
      triggerSettingsFetch(false);
    };
    $("setApiBase").onchange = () => triggerSettingsFetch(true);
    $("setProvider").onchange = () => triggerSettingsFetch(false);
    $("setKeyEnv").oninput = () => renderKeyStatusChips();
    $("btnFetchModels").onclick = () => triggerSettingsFetch(false);
    $("setModelSelect").onchange = () => {
      if ($("setModelSelect").value) $("setModel").value = $("setModelSelect").value;
    };
    $("setModel").oninput = () => {
      const v = $("setModel").value.trim();
      if (v && state.models.includes(v)) $("setModelSelect").value = v;
    };
    $("btnSaveKey").onclick = async () => {
      const key = $("setApiKeyVal").value.trim();
      if (!key) { toast(state.lang === "zh" ? "请先粘贴 API Key" : "Paste an API key first"); return; }
      const env_name = suggestKeyEnv();
      $("setKeyEnv").value = env_name;
      try {
        await api("POST", "/api/keys", { env_name, key });
        $("setApiKeyVal").value = "";
        await loadState({ refreshForm: false });
        $("settingsMsg").textContent = `✓ Saved ${env_name} via Windows DPAPI`;
        await triggerSettingsFetch(false);
      } catch (err) { toast(err.message); }
    };
    $("keyStatusList").onclick = async (e) => {
      const b = e.target.closest("[data-del-key]");
      if (b) {
        e.stopPropagation();
        await api("DELETE", `/api/keys/${encodeURIComponent(b.dataset.delKey)}`);
        await loadState({ refreshForm: false });
        return;
      }
      const chip = e.target.closest("[data-use-key]");
      if (chip) {
        $("setKeyEnv").value = chip.dataset.useKey;
        renderKeyStatusChips();
        triggerSettingsFetch(false);
      }
    };
    $("btnSaveSettings").onclick = async () => {
      try {
        const preset = $("setPreset").value;
        const pDef = state.app?.presets?.[preset];
        const provider = $("setProvider").value;
        const apiBase = $("setApiBase").value.trim();
        if (!apiBase) {
          toast(state.lang === "zh" ? "请填写 API Base URL" : "API Base URL is required");
          return;
        }
        const channelName = $("setChannelName").value.trim();
        const inlineKey = $("setApiKeyVal").value.trim();
        const chosenModel = $("setModel").value.trim() || $("setModelSelect").value.trim();
        const isModifiedUrl = Boolean(pDef && apiBase.replace(/\/+$/, "") !== (pDef.api_base || "").replace(/\/+$/, ""));
        const shouldSaveChannel = Boolean(state.editingChannelId || channelName || isModifiedUrl);
        let keyEnv = $("setKeyEnv").value.trim().toUpperCase() || null;
        if (!keyEnv && inlineKey) {
          keyEnv = suggestKeyEnv();
        }
        const payload = {
          preset,
          provider,
          api_base: apiBase,
          model: chosenModel,
          api_key_env: keyEnv,
          api_key: inlineKey || undefined,
          shell: $("setShell").value,
          reasoning_effort: $("setEffort").value || null,
          shell_timeout_s: Number($("setTimeout").value) || 120,
          save_channel: shouldSaveChannel,
          channel_id: state.editingChannelId || undefined,
          channel_name: channelName || undefined,
          channel: shouldSaveChannel ? (state.editingChannelId || undefined) : null,
        };
        const savedRes = await api("PUT", "/api/settings", payload);
        if (inlineKey) $("setApiKeyVal").value = "";
        applyTheme($("setTheme").value);
        state.lang = $("setLang").value;
        localStorage.setItem("fh4w_lang", state.lang);
        applyI18n();
        await loadState({ refreshForm: false });

        let protoMismatch = false;
        if (state.activeId && state.session && !state.session.running) {
          const effModel = chosenModel || savedRes.channel?.model || "";
          const patch = savedRes.channel
            ? {
                channel: savedRes.channel.id,
                shell: $("setShell").value,
                reasoning_effort: $("setEffort").value || null,
              }
            : {
                channel: null,
                provider,
                api_base: apiBase,
                api_key_env: savedRes.settings?.api_key_env ?? keyEnv,
                shell: $("setShell").value,
                reasoning_effort: $("setEffort").value || null,
              };
          if (effModel) patch.model = effModel;
          const r = await patchSessionCfg(patch, { quiet: true });
          if (r.ok) {
            await openSession(state.activeId);
          } else if (r.status === 409) {
            protoMismatch = true;
          }
        } else {
          syncComposerFromCfg(savedRes.settings || state.app?.settings);
          updateMissingKeyBanner(savedRes.settings || state.app?.settings);
        }

        $("settingsModal").classList.add("hidden");
        const chLabel = savedRes.channel?.name;
        if (protoMismatch) {
          toast(state.lang === "zh"
            ? `已保存${chLabel ? `渠道「${chLabel}」` : "设置"}；当前会话协议不同，点「新建会话」即可生效`
            : `Saved${chLabel ? ` channel "${chLabel}"` : ""}; start a new chat to switch protocol`);
        } else if (chLabel) {
          toast(state.lang === "zh" ? `已保存并切换到渠道「${chLabel}」` : `Saved & switched to "${chLabel}"`);
        } else {
          toast(state.lang === "zh" ? "设置已保存" : "Settings saved");
        }

        const eff = savedRes.settings || state.app?.settings || {};
        if (eff.api_base) {
          fetchModels({
            channel: eff.channel || undefined,
            preset: eff.preset || undefined,
            api_base: eff.api_base,
            provider: eff.provider,
            api_key_env: eff.api_key_env,
            silent: true,
          });
        }
      } catch (err) { toast(err.message); }
    };

    // Command Palette
    $("paletteInput").oninput = (e) => renderPalette(e.target.value);
    $("paletteInput").onkeydown = (e) => {
      if (e.key === "Escape") $("searchModal").classList.add("hidden");
      if (e.key === "Enter") {
        const first = $("paletteList")._rows?.[0];
        if (first) { $("searchModal").classList.add("hidden"); first.run(); }
      }
    };
    $("paletteList").onclick = (e) => {
      const row = e.target.closest("[data-pi]");
      if (!row) return;
      const item = $("paletteList")._rows?.[Number(row.dataset.pi)];
      if (item) { $("searchModal").classList.add("hidden"); item.run(); }
    };

    // Global keyboard shortcuts
    document.addEventListener("keydown", (e) => {
      if ((e.ctrlKey || e.metaKey) && e.key.toLowerCase() === "k") {
        e.preventDefault(); openPalette();
      } else if ((e.ctrlKey || e.metaKey) && e.key.toLowerCase() === "j") {
        e.preventDefault(); toggleTerminal();
      } else if (e.key === "Escape") {
        if (!$("searchModal").classList.contains("hidden")) $("searchModal").classList.add("hidden");
        else if (!$("settingsModal").classList.contains("hidden")) $("settingsModal").classList.add("hidden");
        else if (state.session?.running && state.activeId) {
          api("POST", `/api/sessions/${encodeURIComponent(state.activeId)}/stop`, {}).catch(() => {});
        }
      }
    });
  }

  async function init() {
    applyTheme(state.theme);
    applyI18n();
    bindEvents();
    await loadState();
    await loadSessions();
    showWelcome();
    // Silently fetch models from configured endpoint so the composer dropdown is ready immediately.
    const s = state.app?.settings || {};
    if (s.api_base) {
      fetchModels({
        channel: s.channel || undefined,
        preset: s.preset || undefined,
        api_base: s.api_base,
        provider: s.provider,
        api_key_env: s.api_key_env,
        silent: true,
      });
    }
  }

  init().catch((err) => toast(`Init error: ${err.message}`));
})();
