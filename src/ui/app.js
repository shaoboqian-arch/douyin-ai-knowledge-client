(function () {
  "use strict";

  const TOKEN = window.__APP_TOKEN__ || "";
  const wv = window.chrome && window.chrome.webview;
  const $ = (id) => document.getElementById(id);

  const state = {
    view: "main",
    data: null,
    dirtyFields: false,
    rangeTimer: null,
    calTarget: null,
    calYear: new Date().getFullYear(),
    calMonth: new Date().getMonth(),
    pickCallbacks: new Map(),
    pickSeq: 0,
    lastHeight: 0,
    modalConfirmCb: null,
    settingsData: null,
    gapsCache: null,
    mcpOpen: false,
    editingTargetId: "",
    reportMarkdown: "",
  };

  function postHost(msg) {
    if (!wv) return;
    try { wv.postMessage(JSON.stringify(msg)); } catch (_) {}
  }

  async function api(path, body) {
    const opts = {
      method: body === undefined ? "GET" : "POST",
      headers: { "X-Auth-Token": TOKEN },
    };
    if (body !== undefined) {
      opts.headers["Content-Type"] = "application/json";
      opts.body = JSON.stringify(body);
    }
    const resp = await fetch(path, opts);
    return resp.json();
  }

  function hideSurface(el) {
    if (!el) return;
    if (document.activeElement && el.contains(document.activeElement)) {
      try { document.activeElement.blur(); } catch (_) {}
    }
    el.hidden = true;
  }

  function showModal(title, body, onConfirm) {
    $("modal-title").textContent = title || "详情";
    $("modal-body").textContent = body || "";
    state.modalConfirmCb = onConfirm || null;
    $("modal-cancel").hidden = !onConfirm;
    $("modal-ok").textContent = onConfirm ? "确定" : "知道了";
    $("modal-mask").hidden = false;
  }

  function syncHeight(force) {
    requestAnimationFrame(() => {
      const active = document.querySelector(".view:not([hidden])");
      if (!active) return;
      const h = Math.ceil(48 + active.scrollHeight + 22);
      const clamped = Math.max(296, Math.min(h, 860));
      if (force || Math.abs(clamped - state.lastHeight) > 4) {
        state.lastHeight = clamped;
        postHost({ type: "resize", width: 760, height: clamped, minWidth: 700, minHeight: 296 });
      }
    });
  }

  function switchView(name) {
    state.view = name;
    for (const [id, key] of [["view-main", "main"], ["view-homepage", "homepage"], ["view-settings", "settings"]]) {
      if (key === name) {
        const el = $(id);
        el.hidden = false;
        el.scrollTop = 0;
      } else {
        hideSurface($(id));
      }
    }
    hideSurface($("calendar-pop"));

    const isFav = name === "main";
    const isHp = name === "homepage";
    $("tab-fav").classList.toggle("is-active", isFav);
    $("tab-fav").setAttribute("aria-selected", String(isFav));
    $("tab-hp").classList.toggle("is-active", isHp);
    $("tab-hp").setAttribute("aria-selected", String(isHp));

    if (name === "settings") loadSettings();
    if (name === "homepage" && state.data && state.data.homepage) renderHomepage(state.data.homepage);
    syncHeight(true);
  }

  function fmt(n) {
    return Number(n || 0).toLocaleString("en-US");
  }

  function renderMain(d) {
    state.data = d;
    $("version-badge").textContent = `V${d.version || "0.2.2"}`;
    $("summary-line").textContent = d.summary_text || "";

    if (!state.dirtyFields) {
      if (document.activeElement !== $("input-dest")) $("input-dest").value = d.dest || "";
      if (document.activeElement !== $("input-from")) $("input-from").value = d.frm || "";
      if (document.activeElement !== $("input-to")) $("input-to").value = d.to || "";
    }

    const rh = $("range-hint");
    rh.textContent = d.range_hint || "";
    rh.className = "range-hint num-hero" + (d.range_level ? ` tone-${d.range_level}` : "");

    const incBtn = $("btn-inc-sync");
    const syncBtn = $("btn-sync");
    const refreshBtn = $("btn-refresh");
    const exportBtn = $("btn-export");
    if (d.busy) {
      incBtn.hidden = true;
      syncBtn.textContent = "停止";
      syncBtn.classList.remove("btn-key");
      syncBtn.classList.add("danger-pill");
      syncBtn.title = "停止当前任务";
      syncBtn.disabled = false;
      refreshBtn.disabled = true;
      exportBtn.disabled = true;
    } else if (d.env_ready && d.rows_ok) {
      incBtn.hidden = false;
      incBtn.disabled = false;
      syncBtn.textContent = "全仓同步";
      syncBtn.classList.remove("danger-pill", "btn-key");
      syncBtn.title = "全量扫描全部收藏并清理已取消收藏的旧条目（耗时较长，建议低频校准使用）";
      syncBtn.disabled = false;
      refreshBtn.disabled = Boolean(d.refreshing);
      exportBtn.disabled = Boolean(d.refreshing);
    } else if (d.env_ready) {
      incBtn.hidden = true;
      syncBtn.textContent = "全仓同步";
      syncBtn.classList.remove("danger-pill");
      syncBtn.classList.add("btn-key");
      syncBtn.title = "首次使用需全量扫描全部收藏";
      syncBtn.disabled = false;
      refreshBtn.disabled = Boolean(d.refreshing);
      exportBtn.disabled = true;
    } else {
      incBtn.hidden = true;
      syncBtn.textContent = "设置环境";
      syncBtn.classList.remove("danger-pill", "btn-key");
      syncBtn.title = "初始化本机环境";
      syncBtn.disabled = false;
      refreshBtn.disabled = Boolean(d.refreshing);
      exportBtn.disabled = true;
    }

    $("first-hint").hidden = !(d.env_ready && !d.rows_ok);
    $("prog-wrap").hidden = !d.busy;
    if (d.busy) {
      const p = d.progress || {};
      const bar = $("prog-bar");
      const fill = $("prog-fill");
      const rest = $("prog-rest");
      if (p.indeterminate || !p.max) {
        bar.classList.add("is-indeterminate");
        fill.style.width = "36%";
        rest.style.display = "none";
      } else {
        bar.classList.remove("is-indeterminate");
        const pct = Math.max(0, Math.min(100, Math.round((p.value / p.max) * 100)));
        fill.style.width = `${pct}%`;
        rest.style.display = pct >= 100 ? "none" : "block";
      }
    }

    const stEl = $("state-btn");
    stEl.textContent = d.state_text || "";
    stEl.className = "state-text num-hero" + (d.state_level ? ` tone-${d.state_level}` : "");
    $("info-btn").hidden = !d.env_message;
    $("btn-report").hidden = !d.has_report;
    $("btn-retry").hidden = !(d.retry_visible && d.has_folder && !d.busy);
    $("btn-open").hidden = !d.has_folder;

    $("panel").hidden = !d.panel_visible;
    if (d.panel_visible) {
      const modes = d.phase_modes || {};
      document.querySelectorAll(".phase-pill").forEach((el) => {
        const m = modes[el.dataset.phase] || "pending";
        el.classList.toggle("is-done", m === "done");
        el.classList.toggle("is-now", m === "now");
        el.classList.toggle("is-failed", m === "failed");
      });

      const stats = d.stats || {};
      for (const g of ["video", "album", "ai"]) {
        const row = stats[g] || { total: 0, ok: 0, gap: 0 };
        $(`kpi-${g}-total`).textContent = fmt(row.total);
        $(`kpi-${g}-ok`).textContent = fmt(row.ok);
        const ge = $(`kpi-${g}-gap`);
        ge.textContent = fmt(row.gap);
        ge.classList.toggle("tone-err", Number(row.gap || 0) > 0);
      }

      const gt = $("gap-title");
      gt.textContent = d.gap_heading || `待加工 ${d.gap_count || 0}`;
      gt.classList.toggle("tone-err", Number(d.gap_count || 0) > 0);
      const list = d.gaps || [];
      $("btn-patch").hidden = list.length === 0;
      if (list.length > 0) {
        $("gap-empty").hidden = true;
        const gl = $("gap-list");
        gl.hidden = false;
        gl.innerHTML = "";
        for (const it of list) {
          const b = document.createElement("button");
          b.type = "button";
          b.className = "gap-item";
          const n = document.createElement("span");
          n.className = "gap-item-name";
          n.textContent = it.title || "";
          const r = document.createElement("span");
          r.className = "gap-item-reason";
          r.textContent = it.reason || "";
          b.appendChild(n);
          b.appendChild(r);
          b.addEventListener("click", () => showModal("条目详情", it.full || it.title));
          gl.appendChild(b);
        }
      } else {
        $("gap-list").hidden = true;
        const ge = $("gap-empty");
        ge.hidden = false;
        ge.textContent = d.busy ? "整理进行中，完成后更新待加工清单" : "全部条目已就绪，无待加工项";
        ge.classList.toggle("tone-ok", !d.busy);
      }
      const hb = $("hint-banner");
      hb.hidden = !d.hint_text;
      hb.textContent = d.hint_text || "";
    }

    if (!$("gaps-mask").hidden && d.tr_status) {
      $("gaps-tr-status").textContent = d.tr_status;
      $("btn-gaps-tr").disabled = Boolean(d.tr_busy);
    }

    const hp = d.homepage || {};
    $("tab-seg").hidden = !hp.enabled;
    const dot = $("tab-hp-dot");
    if (hp.busy) {
      dot.hidden = false;
      dot.className = "seg-dot is-warn";
    } else if (hp.any_error) {
      dot.hidden = false;
      dot.className = "seg-dot is-err";
    } else if ((hp.total_new || 0) > 0) {
      dot.hidden = false;
      dot.className = "seg-dot";
    } else {
      dot.hidden = true;
    }
    if (!hp.enabled && state.view === "homepage") {
      switchView("main");
      return;
    }
    renderHomepage(hp);

    if (state.view === "main" || state.view === "homepage") syncHeight(false);
  }

  function renderHomepage(hp) {
    const targets = hp.targets || [];
    $("hp-kpi-targets").textContent = `${hp.enabled_count || 0} / ${hp.target_count || 0}`;
    $("hp-kpi-files").textContent = fmt(hp.total_files || 0);
    const shaOk = hp.settings_sha_ok;
    const shaEl = $("hp-kpi-sha");
    if (shaOk === true) {
      shaEl.textContent = "settings.json 校验通过";
      shaEl.className = "kpi-sub tone-ok";
    } else if (shaOk === false) {
      shaEl.textContent = "settings.json 校验异常";
      shaEl.className = "kpi-sub tone-err";
    } else {
      shaEl.textContent = "配置校验 · 待运行";
      shaEl.className = "kpi-sub";
    }
    const newEl = $("hp-kpi-new");
    const newCount = Number(hp.total_new || 0);
    newEl.textContent = newCount > 0 ? `+${fmt(newCount)}` : "0";
    newEl.classList.toggle("tone-ok", newCount > 0);
    $("hp-kpi-time").textContent = hp.last_run_at ? `上次 ${hp.last_run_at.slice(5, 16)}` : "尚未巡检";

    $("hp-cookie-warn").hidden = Boolean(hp.cookie_ok) || !hp.enabled;
    $("hp-prog-wrap").hidden = !hp.busy;

    const runBtn = $("btn-hp-run-all");
    const runDot = $("btn-hp-run-dot");
    const runLabel = $("btn-hp-run-label");
    const dueCount = Number(hp.due_count || 0);
    runLabel.textContent = hp.busy ? "停止" : (dueCount > 0 ? `巡检到期 (${dueCount})` : "全量巡检");
    runDot.hidden = Boolean(hp.busy);
    runBtn.classList.toggle("danger-pill", Boolean(hp.busy));
    runBtn.classList.toggle("btn-key", !hp.busy);
    runBtn.disabled = false;
    $("btn-hp-refresh").disabled = Boolean(hp.busy);

    const stEl = $("hp-status-text");
    const stText = hp.relogin_busy
      ? (hp.relogin_msg || "正在续登主页 Cookie…")
      : (hp.progress_text || hp.last_summary || hp.relogin_msg || "就绪");
    stEl.textContent = stText;
    stEl.className = "state-text num-hero" + (hp.any_error && !hp.busy ? " tone-err" : (newCount > 0 && !hp.busy ? " tone-ok" : ""));

    const lockEl = $("hp-lock-pill");
    if (hp.lock_holder) {
      lockEl.hidden = false;
      lockEl.textContent = hp.lock_holder === "weekly" ? "正在被占用：每周增量" : "正在被占用：项目运行中";
    } else {
      lockEl.hidden = true;
    }

    const listEl = $("hp-list");
    const emptyEl = $("hp-empty");
    if (!targets.length) {
      emptyEl.hidden = false;
      listEl.hidden = true;
      return;
    }
    emptyEl.hidden = true;
    listEl.hidden = false;
    listEl.innerHTML = "";
    for (const t of targets) {
      const last = t.last_run || {};
      const row = document.createElement("div");
      row.className = "hp-row";

      const main = document.createElement("div");
      main.className = "hp-row-main";

      const swWrap = document.createElement("label");
      swWrap.className = "toggle-row sm";
      swWrap.title = t.enabled ? "已启用（点击停用）" : "已停用（点击启用）";
      const sw = document.createElement("input");
      sw.type = "checkbox";
      sw.checked = Boolean(t.enabled);
      sw.addEventListener("change", async () => {
        await api("/api/homepage/target/toggle", { id: t.id, enabled: sw.checked });
        pollOnce();
      });
      const track = document.createElement("span");
      track.className = "toggle-track sm";
      const thumb = document.createElement("span");
      thumb.className = "toggle-thumb";
      track.appendChild(thumb);
      swWrap.appendChild(sw);
      swWrap.appendChild(track);

      const info = document.createElement("div");
      info.className = "hp-row-info";
      const titleLine = document.createElement("div");
      titleLine.className = "hp-row-title-line";
      const nameEl = document.createElement("span");
      nameEl.className = "hp-name";
      nameEl.textContent = t.name || t.id;
      titleLine.appendChild(nameEl);

      const badge = document.createElement("span");
      if (hp.busy && hp.current_target_id === t.id) {
        badge.className = "hp-badge run";
        badge.textContent = "巡检中";
      } else if (last.ok === false) {
        badge.className = "hp-badge err";
        badge.textContent = last.error_code === "cookie" ? "Cookie失效" : "失败";
      } else if (last.ok === true && t.in_last_run) {
        const curNew = Number(t.current_new_count || 0);
        badge.className = "hp-badge ok";
        badge.textContent = curNew > 0 ? `新增 ${curNew}` : "无新增";
      } else if (last.ok === true) {
        badge.className = "hp-badge";
        badge.textContent = !t.enabled ? "已停用" : (t.due ? "待巡检" : "冷却中");
      } else {
        badge.className = "hp-badge";
        badge.textContent = t.enabled ? "待巡检" : "已停用";
      }
      titleLine.appendChild(badge);

      const meta = document.createElement("div");
      meta.className = "hp-meta num-hero";
      const parts = [`${fmt(t.file_count || 0)} 文件`];
      if (t.interval_label) parts.push(t.interval_label);
      if (t.next_due_at && t.enabled) parts.push(t.due ? "已到期" : `下次 ${t.next_due_at}`);
      if (last.ok === false && last.error) parts.push(last.error);
      else if (t.dest) parts.push(t.dest);
      meta.textContent = parts.join(" · ");
      info.appendChild(titleLine);
      info.appendChild(meta);

      const actions = document.createElement("div");
      actions.className = "hp-row-actions";
      const btnRun = document.createElement("button");
      btnRun.type = "button";
      btnRun.className = "pill-btn lg-pill tiny-pill";
      btnRun.textContent = "巡检";
      btnRun.disabled = Boolean(hp.busy);
      btnRun.addEventListener("click", async () => {
        const res = await api("/api/homepage/run", { target_id: t.id });
        if (!res.ok) showModal("无法巡检", res.error || "");
        else pollOnce();
      });
      const btnOpen = document.createElement("button");
      btnOpen.type = "button";
      btnOpen.className = "pill-btn lg-pill tiny-pill";
      btnOpen.textContent = "打开";
      btnOpen.disabled = !t.dest_exists;
      btnOpen.addEventListener("click", () => api("/api/homepage/open-folder", { dest: t.target_dir || t.dest || "" }));
      const btnEdit = document.createElement("button");
      btnEdit.type = "button";
      btnEdit.className = "pill-btn lg-pill tiny-pill";
      btnEdit.textContent = "编辑";
      btnEdit.addEventListener("click", () => openTargetModal(t));
      actions.appendChild(btnRun);
      actions.appendChild(btnOpen);
      actions.appendChild(btnEdit);

      main.appendChild(swWrap);
      main.appendChild(info);
      main.appendChild(actions);
      row.appendChild(main);
      listEl.appendChild(row);
    }
  }

  function openTargetModal(t) {
    state.editingTargetId = t ? (t.id || "") : "";
    $("hp-modal-title").textContent = t ? "编辑追踪目标" : "添加追踪目标";
    $("hp-f-name").value = t ? (t.name || "") : "";
    $("hp-f-url").value = t ? (t.url || "") : "";
    $("hp-f-mark").value = t ? (t.mark || "") : "";
    $("hp-f-dest").value = t ? (t.dest || "") : "";
    $("hp-f-schedule").value = t ? (t.schedule || "auto") : "auto";
    $("hp-f-inplace").checked = t ? Boolean(t.in_place) : false;
    $("btn-hp-del").hidden = !t;
    $("hp-modal-err").hidden = true;
    $("hp-modal-mask").hidden = false;
  }

  async function poll() {
    try { renderMain(await api("/api/state")); } catch (_) {}
    const busy = state.data && (state.data.busy || state.data.refreshing || state.data.tr_busy || (state.data.homepage && (state.data.homepage.busy || state.data.homepage.relogin_busy)));
    const delay = busy ? 250 : 700;
    setTimeout(poll, delay);
  }

  function scheduleRangeCheck() {
    state.dirtyFields = true;
    clearTimeout(state.rangeTimer);
    state.rangeTimer = setTimeout(async () => {
      await api("/api/range-check", {
        frm: $("input-from").value.trim(),
        to: $("input-to").value.trim(),
      });
      state.dirtyFields = false;
      pollOnce();
    }, 350);
  }

  async function loadSettings() {
    const res = await api("/api/settings/status");
    if (!res || !res.ok) return;
    state.settingsData = res;
    $("set-project").value = res.project_dir || "";
    $("set-kb").value = res.kb_dir || "";
    $("set-kb-enabled").checked = Boolean(res.kb_enabled);
    $("set-account").value = res.account_display || "";
    $("set-obs-state").textContent = res.obsidian_installed
      ? `Obsidian 已安装 · 库 ${res.obsidian_vault_count || 0} 个`
      : "未检测到 Obsidian";
    const ks = res.kb_stats || {};
    $("set-kb-stats").textContent = Object.keys(ks).length
      ? `库现状：${fmt(ks.total)} 收藏 · ${fmt(ks.ai)} AI 笔记 · ${fmt(ks.concepts)} 概念 · ${fmt(ks.pairs)} 共现`
      : "库现状：尚未生成（同步一次后出现）";
    $("set-mcp-path").textContent = res.mcp_path || "";
    $("set-mcp-frag").textContent = res.mcp_fragment || "";
    $("set-auto-refresh").checked = res.auto_refresh_on_start !== false;
    const hp = res.homepage_monitor || {};
    $("set-hp-enabled").checked = Boolean(hp.enabled);
    $("set-hp-auto-sync").checked = hp.auto_sync_on_start !== false;
    $("set-hp-cookie").value = hp.cookie_file || "Volume/cookie_zhishiku.txt";
    const curHp = (state.data && state.data.homepage) || {};
    const cState = $("set-hp-cookie-state");
    cState.textContent = curHp.cookie_ok ? "独立 Cookie 已存在" : "未检测到独立 Cookie";
    cState.className = "obs-state " + (curHp.cookie_ok ? "tone-ok" : "tone-err");
    if (res.relogin_msg) $("set-relogin-msg").textContent = res.relogin_msg;
    $("set-state").textContent = "";
    syncHeight(true);
  }

  function pickFolder(title, initial) {
    if (!wv) return Promise.resolve("");
    const id = `pick-${++state.pickSeq}`;
    return new Promise((resolve) => {
      state.pickCallbacks.set(id, resolve);
      postHost({ type: "pick-folder", id, title, initial });
    });
  }

  if (wv) {
    wv.addEventListener("message", (ev) => {
      let msg = ev.data;
      if (typeof msg === "string") {
        try { msg = JSON.parse(msg); } catch (_) { return; }
      }
      if (msg && msg.type === "pick-folder-result") {
        const cb = state.pickCallbacks.get(msg.id);
        if (cb) { state.pickCallbacks.delete(msg.id); cb(msg.path || ""); }
      }
    });
  }

  function renderCalendar() {
    const y = state.calYear;
    const m = state.calMonth;
    $("cal-title").textContent = `${y} 年 ${m + 1} 月`;
    const grid = $("cal-grid");
    grid.innerHTML = "";
    const first = new Date(y, m, 1);
    const startOffset = (first.getDay() + 6) % 7;
    const daysInMonth = new Date(y, m + 1, 0).getDate();
    const prevDays = new Date(y, m, 0).getDate();
    const curVal = state.calTarget ? $(state.calTarget).value.trim() : "";
    const cells = [];
    for (let i = startOffset - 1; i >= 0; i--) cells.push({ d: new Date(y, m - 1, prevDays - i), dim: true });
    for (let i = 1; i <= daysInMonth; i++) cells.push({ d: new Date(y, m, i), dim: false });
    while (cells.length % 7 !== 0) cells.push({ d: new Date(y, m + 1, cells.length - startOffset - daysInMonth + 1), dim: true });
    for (const c of cells) {
      const iso = `${c.d.getFullYear()}-${String(c.d.getMonth() + 1).padStart(2, "0")}-${String(c.d.getDate()).padStart(2, "0")}`;
      const b = document.createElement("button");
      b.type = "button";
      b.className = "cal-day" + (c.dim ? " is-dim" : "") + (iso === curVal ? " is-selected" : "");
      b.textContent = String(c.d.getDate());
      b.addEventListener("click", () => {
        if (state.calTarget) { $(state.calTarget).value = iso; scheduleRangeCheck(); }
        hideSurface($("calendar-pop"));
      });
      grid.appendChild(b);
    }
  }

  function openCalendar(targetId, anchor) {
    const pop = $("calendar-pop");
    if (!pop.hidden && state.calTarget === targetId) { hideSurface(pop); return; }
    state.calTarget = targetId;
    const val = $(targetId).value.trim();
    const match = /^(\d{4})-(\d{2})-(\d{2})$/.exec(val);
    const base = match ? new Date(Number(match[1]), Number(match[2]) - 1, Number(match[3])) : new Date();
    state.calYear = base.getFullYear();
    state.calMonth = base.getMonth();
    renderCalendar();
    const rect = anchor.getBoundingClientRect();
    pop.style.left = `${Math.max(12, Math.min(window.innerWidth - 260, rect.right - 240))}px`;
    pop.style.top = `${Math.min(window.innerHeight - 250, rect.bottom + 6)}px`;
    pop.hidden = false;
  }

  async function copyText(text, targetEl, msg) {
    try { await navigator.clipboard.writeText(text); } catch (_) { postHost({ type: "copy-text", text }); }
    if (targetEl) {
      targetEl.textContent = msg;
      targetEl.classList.add("tone-ok");
    }
  }

  // 事件绑定
  $("titlebar").addEventListener("mousedown", (e) => {
    if (e.target.closest("button")) return;
    postHost({ type: "drag" });
  });
  $("btn-min").addEventListener("click", () => postHost({ type: "minimize" }));
  $("btn-close").addEventListener("click", () => postHost({ type: "request-close" }));
  $("modal-cancel").addEventListener("click", () => { hideSurface($("modal-mask")); state.modalConfirmCb = null; });
  $("modal-ok").addEventListener("click", () => {
    const cb = state.modalConfirmCb;
    state.modalConfirmCb = null;
    hideSurface($("modal-mask"));
    if (cb) cb();
  });

  $("input-dest").addEventListener("input", () => { state.dirtyFields = true; });
  $("input-from").addEventListener("input", scheduleRangeCheck);
  $("input-to").addEventListener("input", scheduleRangeCheck);
  $("btn-browse").addEventListener("click", async () => {
    const p = await pickFolder("选择导出目录", $("input-dest").value.trim());
    if (p) { $("input-dest").value = p; state.dirtyFields = true; }
  });

  async function triggerSync(incremental) {
    if (state.data && state.data.busy) {
      showModal("停止本轮？", "已采集的原始数据会保留，但不会生成交付。", async () => {
        await api("/api/stop", {});
        pollOnce();
      });
      return;
    }
    if (state.data && !state.data.env_ready) { switchView("settings"); return; }
    const payload = {
      dest: $("input-dest").value.trim(),
      frm: $("input-from").value.trim(),
      to: $("input-to").value.trim(),
      incremental: Boolean(incremental),
    };
    const res = await api("/api/sync", payload);
    if (res.needs_confirm) {
      showModal("范围内没有条目", res.error, async () => {
        await api("/api/sync", Object.assign({}, payload, { confirm_empty: true }));
        state.dirtyFields = false;
        pollOnce();
      });
      return;
    }
    if (!res.ok) showModal("无法同步", res.error || "");
    else { state.dirtyFields = false; pollOnce(); }
  }

  $("btn-inc-sync").addEventListener("click", () => triggerSync(true));
  $("btn-sync").addEventListener("click", () => triggerSync(false));

  $("btn-export").addEventListener("click", async () => {
    const res = await api("/api/export", {
      dest: $("input-dest").value.trim(),
      frm: $("input-from").value.trim(),
      to: $("input-to").value.trim(),
    });
    if (!res.ok) showModal("无法导出", res.error || "");
    else { state.dirtyFields = false; pollOnce(); }
  });
  $("btn-refresh").addEventListener("click", async () => {
    await api("/api/refresh", { frm: $("input-from").value.trim(), to: $("input-to").value.trim() });
    pollOnce();
  });
  $("btn-retry").addEventListener("click", async () => {
    const res = await api("/api/retry", {});
    if (!res.ok) showModal("无法续跑", res.error || "");
    else pollOnce();
  });
  $("btn-open").addEventListener("click", () => api("/api/open-folder", {}));
  function closeReportModal() {
    hideSurface($("report-mask"));
    $("report-copy-hint").textContent = "";
    $("report-copy-hint").className = "form-hint report-copy-hint";
  }

  function openReportModal(report, markdown) {
    const rep = report || {};
    const rows = Array.isArray(rep.rows) ? rep.rows : [];
    const scope = rep.scope || {};
    const scopeText = (scope.from || scope.to)
      ? `${scope.from || "最早"} ~ ${scope.to || "最新"}`
      : "全部收藏";
    const acctNick = (rep.account && rep.account.nickname) ? rep.account.nickname : "";
    const metaParts = [];
    if (rep.generated_at) metaParts.push(rep.generated_at);
    metaParts.push(scopeText);
    if (acctNick) metaParts.push(acctNick);
    if (rep.version) metaParts.push(`V${rep.version}`);
    $("report-meta").textContent = metaParts.join(" · ");

    const pill = $("report-mode-pill");
    const isRetry = rep.mode === "retry";
    const isInc = rows.some((r) => String(r["结果"] || "").includes("快速增量"));
    if (isRetry) {
      pill.textContent = "续跑";
      pill.className = "report-mode-pill is-retry";
      pill.hidden = false;
    } else if (isInc) {
      pill.textContent = "快速增量";
      pill.className = "report-mode-pill";
      pill.hidden = false;
    } else if (rep.mode === "sync") {
      pill.textContent = "全仓同步";
      pill.className = "report-mode-pill is-full";
      pill.hidden = false;
    } else {
      pill.hidden = true;
    }

    const kpiBox = $("report-kpis");
    kpiBox.textContent = "";
    const m = rep.metrics || null;
    if (m && typeof m === "object") {
      const kpis = [
        { label: "总收藏", num: fmt(m.total || 0), cls: "", sub: "" },
        {
          label: "本次新增",
          num: Number(m.new || 0) > 0 ? `+${fmt(m.new)}` : "0",
          cls: Number(m.new || 0) > 0 ? (Number(m.new_pending || 0) > 0 ? "is-warn" : "is-ok") : "",
          sub: Number(m.new_pending || 0) > 0 ? `含 ${fmt(m.new_pending)} 待判定` : "",
        },
        { label: "本次取消", num: fmt(m.removed || 0), cls: "", sub: "" },
        {
          label: "AI 笔记",
          num: fmt(m.ai || 0),
          cls: "",
          sub: Number(m.concepts || 0) > 0 ? `${fmt(m.concepts)} 概念` : "",
        },
      ];
      for (const k of kpis) {
        const card = document.createElement("div");
        card.className = "report-kpi";
        const lbl = document.createElement("span");
        lbl.className = "report-kpi-label";
        lbl.textContent = k.label;
        const val = document.createElement("span");
        val.className = `report-kpi-num num-hero${k.cls ? ` ${k.cls}` : ""}`;
        val.textContent = k.num;
        card.appendChild(lbl);
        card.appendChild(val);
        if (k.sub) {
          const sub = document.createElement("span");
          sub.className = "report-kpi-sub num-hero";
          sub.textContent = k.sub;
          card.appendChild(sub);
        }
        kpiBox.appendChild(card);
      }
      kpiBox.hidden = false;
    } else {
      kpiBox.hidden = true;
    }

    const listEl = $("report-rows");
    listEl.textContent = "";
    if (!rows.length) {
      const empty = document.createElement("div");
      empty.className = "gap-empty";
      empty.textContent = "暂无环节明细";
      listEl.appendChild(empty);
    } else {
      for (const r of rows) {
        const stRaw = String((r && r["状态"]) || "ok").toLowerCase();
        const stCls = stRaw === "warn" ? "is-warn" : stRaw === "skip" ? "is-skip" : "is-ok";
        const stageText = String((r && (r["环节"] || r.title || r.name)) || "步骤");
        const resultText = String((r && (r["结果"] || r.result || r.message)) || "—");

        const rowEl = document.createElement("div");
        rowEl.className = `report-row ${stCls}`;
        const dot = document.createElement("span");
        dot.className = `report-dot ${stCls}`;
        dot.setAttribute("aria-hidden", "true");
        const stage = document.createElement("span");
        stage.className = "report-stage";
        stage.textContent = stageText;
        const result = document.createElement("span");
        result.className = "report-result num-hero";
        result.textContent = resultText;
        rowEl.appendChild(dot);
        rowEl.appendChild(stage);
        rowEl.appendChild(result);
        listEl.appendChild(rowEl);
      }
    }

    state.reportMarkdown = markdown || rows.map((r) => `- ${r["环节"] || ""}：${r["结果"] || ""}`).join("\n");
    $("report-copy-hint").textContent = "";
    $("report-copy-hint").className = "form-hint report-copy-hint";
    $("report-mask").hidden = false;
  }

  $("btn-report").addEventListener("click", async () => {
    const res = await api("/api/report");
    if (res && res.ok && res.report) {
      openReportModal(res.report, res.markdown || "");
    } else {
      showModal("入库报告", "本批次暂无入库报告。");
    }
  });
  $("btn-report-close").addEventListener("click", closeReportModal);
  $("btn-report-copy").addEventListener("click", () => {
    if (!state.reportMarkdown) return;
    copyText(state.reportMarkdown, $("report-copy-hint"), "已复制 Markdown 报告");
  });
  $("report-mask").addEventListener("click", (e) => {
    if (e.target === $("report-mask")) closeReportModal();
  });
  window.addEventListener("keydown", (e) => {
    if (e.key === "Escape" && !$("report-mask").hidden) closeReportModal();
  });
  $("state-btn").addEventListener("click", () => {
    if (state.data && state.data.full_state) showModal("状态详情", state.data.full_state);
  });
  $("info-btn").addEventListener("click", () => {
    if (state.data && state.data.env_message) showModal("环境提示", state.data.env_message);
  });

  $("btn-patch").addEventListener("click", async () => {
    const res = await api("/api/gaps");
    if (!res || !res.ok) return;
    state.gapsCache = res;
    $("gaps-modal-title").textContent = `待加工 ${res.count || 0} 条`;
    $("gaps-modal-text").textContent = res.text || "";
    $("btn-gaps-tr").hidden = !res.has_tr;
    $("btn-gaps-tr").disabled = Boolean(res.tr_busy);
    $("gaps-tr-status").textContent = res.tr_status || "";
    $("gaps-mask").hidden = false;
  });
  $("btn-gaps-close").addEventListener("click", () => { hideSurface($("gaps-mask")); });
  $("btn-gaps-ai").addEventListener("click", () => copyText((state.gapsCache && state.gapsCache.ai_prompt) || "", $("gaps-tr-status"), "已复制 AI 补齐指令"));
  $("btn-gaps-copy").addEventListener("click", () => copyText((state.gapsCache && state.gapsCache.text) || "", $("gaps-tr-status"), "已复制待加工清单"));
  $("btn-gaps-work").addEventListener("click", () => api("/api/open-work", {}));
  $("btn-gaps-tr").addEventListener("click", async () => {
    const res = await api("/api/transcribe", {});
    $("gaps-tr-status").textContent = res.ok ? "已启动缺失视频转写…" : (res.error || "");
  });

  $("btn-settings").addEventListener("click", () => switchView("settings"));
  $("btn-settings-back").addEventListener("click", () => switchView("main"));
  $("btn-set-cancel").addEventListener("click", () => switchView("main"));
  $("btn-set-auto").addEventListener("click", async () => {
    const res = await api("/api/settings/autodetect", { project_dir: $("set-project").value.trim() });
    if (res.ok) {
      $("set-project").value = res.project_dir || "";
      if (res.kb_dir) $("set-kb").value = res.kb_dir;
      $("set-state").textContent = "已发现项目目录";
    } else {
      $("set-state").textContent = res.error || "未发现项目";
    }
  });
  $("btn-set-pick-proj").addEventListener("click", async () => {
    const p = await pickFolder("选择抖音采集项目目录", $("set-project").value.trim());
    if (p) $("set-project").value = p;
  });
  $("btn-set-pick-kb").addEventListener("click", async () => {
    const p = await pickFolder("选择 Obsidian 知识库目录", $("set-kb").value.trim());
    if (p) $("set-kb").value = p;
  });
  $("btn-set-open-kb").addEventListener("click", () => api("/api/settings/open-kb", { kb_dir: $("set-kb").value.trim() }));
  $("btn-set-acct").addEventListener("click", () => {
    const s = state.settingsData || {};
    showModal("当前账号", `昵称：${s.expect_nickname || "未设置"}\n\nsec_uid：\n${s.expect_sec_uid || "（未设置）"}`);
  });
  $("btn-set-relogin").addEventListener("click", async () => {
    const res = await api("/api/settings/refresh-cookie", { project_dir: $("set-project").value.trim() });
    $("set-relogin-msg").textContent = res.ok ? "正在打开独立浏览器窗口，请扫码登录…" : (res.error || "");
  });
  $("btn-mcp-toggle").addEventListener("click", () => {
    state.mcpOpen = !state.mcpOpen;
    $("set-mcp-body").hidden = !state.mcpOpen;
    $("btn-mcp-toggle").textContent = state.mcpOpen ? "收起" : "展开";
    syncHeight(true);
    if (state.mcpOpen) {
      requestAnimationFrame(() => {
        const v = $("view-settings");
        if (v) v.scrollTop = v.scrollHeight;
      });
    }
  });
  $("btn-mcp-copy").addEventListener("click", () => copyText($("set-mcp-frag").textContent || "", $("set-state"), "已复制配置片段"));
  $("btn-mcp-write").addEventListener("click", async () => {
    const res = await api("/api/settings/write-mcp", {});
    $("set-state").textContent = res.ok ? "MCP 配置写入成功" : `写入失败：${res.error || ""}`;
  });
  $("btn-mcp-test").addEventListener("click", async () => {
    $("set-state").textContent = "正在测试连接…";
    const res = await api("/api/settings/test-mcp", {});
    $("set-state").textContent = res.ok ? `连接正常 · ${(res.tools || []).length} 个工具` : `连接失败：${res.error || ""}`;
  });
  $("btn-set-save").addEventListener("click", async () => {
    const res = await api("/api/settings/save", {
      project_dir: $("set-project").value.trim(),
      kb_dir: $("set-kb").value.trim(),
      kb_enabled: $("set-kb-enabled").checked,
      auto_refresh_on_start: $("set-auto-refresh").checked,
      hp_enabled: $("set-hp-enabled").checked,
      hp_auto_sync: $("set-hp-auto-sync").checked,
      hp_cookie_file: $("set-hp-cookie").value.trim(),
    });
    if (res.ok) {
      await pollOnce();
      switchView("main");
    }
  });
  $("btn-set-hp-relogin").addEventListener("click", async () => {
    const res = await api("/api/homepage/relogin", {});
    $("set-state").textContent = res.ok ? "正在打开独立浏览器窗口，请扫码登录…" : (res.error || "");
  });

  // 主页日更事件
  $("tab-fav").addEventListener("click", () => switchView("main"));
  $("tab-hp").addEventListener("click", () => switchView("homepage"));
  $("btn-hp-refresh").addEventListener("click", async () => {
    await api("/api/homepage/refresh", {});
    pollOnce();
  });
  $("btn-hp-run-all").addEventListener("click", async () => {
    const hp = (state.data && state.data.homepage) || {};
    if (hp.busy) {
      await api("/api/homepage/stop", {});
      pollOnce();
      return;
    }
    const onlyDue = Number(hp.due_count || 0) > 0;
    const res = await api("/api/homepage/run", { only_due: onlyDue });
    if (!res.ok) showModal("无法巡检", res.error || "");
    else pollOnce();
  });
  $("btn-hp-relogin").addEventListener("click", async () => {
    const res = await api("/api/homepage/relogin", {});
    if (!res.ok) showModal("无法续登", res.error || "");
    else pollOnce();
  });
  $("btn-hp-add").addEventListener("click", () => openTargetModal(null));
  $("btn-hp-pick-dest").addEventListener("click", async () => {
    const p = await pickFolder("选择主页日更输出目录", $("hp-f-dest").value.trim());
    if (p) $("hp-f-dest").value = p;
  });
  $("btn-hp-modal-cancel").addEventListener("click", () => { hideSurface($("hp-modal-mask")); });
  $("btn-hp-del").addEventListener("click", async () => {
    if (!state.editingTargetId) return;
    await api("/api/homepage/target/delete", { id: state.editingTargetId });
    hideSurface($("hp-modal-mask"));
    pollOnce();
  });
  $("btn-hp-modal-save").addEventListener("click", async () => {
    const res = await api("/api/homepage/target/save", {
      id: state.editingTargetId,
      name: $("hp-f-name").value.trim(),
      url: $("hp-f-url").value.trim(),
      mark: $("hp-f-mark").value.trim(),
      dest: $("hp-f-dest").value.trim(),
      enabled: true,
      in_place: $("hp-f-inplace").checked,
      schedule: $("hp-f-schedule").value || "auto",
    });
    if (!res.ok) {
      $("hp-modal-err").textContent = res.error || "保存失败";
      $("hp-modal-err").hidden = false;
      return;
    }
    hideSurface($("hp-modal-mask"));
    pollOnce();
  });

  document.querySelectorAll(".cal-trigger").forEach((btn) => {
    btn.addEventListener("click", (e) => { e.stopPropagation(); openCalendar(btn.dataset.target, btn); });
  });
  $("cal-prev").addEventListener("click", () => {
    state.calMonth -= 1;
    if (state.calMonth < 0) { state.calMonth = 11; state.calYear -= 1; }
    renderCalendar();
  });
  $("cal-next").addEventListener("click", () => {
    state.calMonth += 1;
    if (state.calMonth > 11) { state.calMonth = 0; state.calYear += 1; }
    renderCalendar();
  });
  $("cal-clear").addEventListener("click", () => {
    if (state.calTarget) { $(state.calTarget).value = ""; scheduleRangeCheck(); }
    hideSurface($("calendar-pop"));
  });
  $("cal-today").addEventListener("click", () => {
    const d = new Date();
    const iso = `${d.getFullYear()}-${String(d.getMonth() + 1).padStart(2, "0")}-${String(d.getDate()).padStart(2, "0")}`;
    if (state.calTarget) { $(state.calTarget).value = iso; scheduleRangeCheck(); }
    hideSurface($("calendar-pop"));
  });
  document.addEventListener("click", (e) => {
    const pop = $("calendar-pop");
    if (!pop.hidden && !pop.contains(e.target) && !e.target.closest(".cal-trigger")) hideSurface(pop);
  });
  document.addEventListener("keydown", (e) => {
    if (e.key === "Escape") {
      if (!$("hp-modal-mask").hidden) hideSurface($("hp-modal-mask"));
      else if (!$("modal-mask").hidden) hideSurface($("modal-mask"));
      else if (!$("gaps-mask").hidden) hideSurface($("gaps-mask"));
      else if (!$("calendar-pop").hidden) hideSurface($("calendar-pop"));
      else if (state.view === "settings") switchView("main");
    }
  });

  async function pollOnce() {
    try { renderMain(await api("/api/state")); } catch (_) {}
  }

  poll();
})();
