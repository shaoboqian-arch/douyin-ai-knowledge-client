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
    reportModalOpen: false,
    catTab: "all",
    filterCategories: [],
    lastCatSig: "",
    lastAuthorSig: "",
    lastHpSig: "",
    transientId: "",
    transientTimer: null,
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

  function showModal(title, body, onConfirm, opts) {
    const danger = Boolean(opts && opts.danger);
    $("modal-title").textContent = title || "详情";
    $("modal-body").textContent = body || "";
    state.modalConfirmCb = onConfirm || null;
    $("modal-cancel").hidden = !onConfirm;
    $("modal-ok").textContent = (opts && opts.okText) || (onConfirm ? "确定" : "知道了");
    $("modal-ok").classList.toggle("danger-pill", danger);
    $("modal-ok").classList.toggle("primary-inline", !danger);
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
    hideSurface($("cat-filter-pop"));
    const cbtn = $("btn-cat-filter");
    if (cbtn) cbtn.setAttribute("aria-expanded", "false");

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
      if (document.activeElement !== $("input-keyword")) $("input-keyword").value = d.keyword || "";
      if ($("cat-filter-pop").hidden) {
        state.filterCategories = Array.isArray(d.categories) ? d.categories.slice() : [];
      }
    }
    renderCatFilterTrigger();
    const kwClear = $("btn-keyword-clear");
    if (kwClear) kwClear.hidden = !$("input-keyword").value.trim();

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
    const cdWrap = $("state-countdown");
    const cdArc = $("state-countdown-arc");
    const tn = d.transient_notice;
    if (tn && Number(tn.remaining_ms || 0) > 0) {
      stEl.textContent = tn.text || "";
      stEl.className = "state-text num-hero" + (tn.level ? ` tone-${tn.level}` : " tone-err");
      if (cdWrap && cdArc) {
        cdWrap.hidden = false;
        if (tn.id !== state.transientId) {
          state.transientId = tn.id;
          clearTimeout(state.transientTimer);
          const dur = Math.max(200, Number(tn.duration_ms || 5000));
          const rem = Math.max(0, Math.min(dur, Number(tn.remaining_ms || dur)));
          cdArc.classList.remove("is-draining");
          cdArc.style.animationDuration = `${dur}ms`;
          cdArc.style.animationDelay = `-${dur - rem}ms`;
          void cdArc.getBoundingClientRect();
          cdArc.classList.add("is-draining");
          state.transientTimer = setTimeout(() => {
            state.transientId = "";
            pollOnce();
          }, rem + 60);
        }
      }
    } else {
      if (state.transientId) {
        state.transientId = "";
        clearTimeout(state.transientTimer);
        state.transientTimer = null;
      }
      if (cdWrap) cdWrap.hidden = true;
      if (cdArc) cdArc.classList.remove("is-draining");
      stEl.textContent = d.state_text || "";
      stEl.className = "state-text num-hero" + (d.state_level ? ` tone-${d.state_level}` : "");
    }
    $("info-btn").hidden = !d.env_message;
    $("btn-report").hidden = !d.has_report;
    $("btn-retry").hidden = !(d.retry_visible && d.has_folder && !d.busy);
    $("btn-open").hidden = !d.has_folder;
    $("btn-open-folder").hidden = !d.has_folder;

    $("panel").hidden = !d.panel_visible;
    if (d.panel_visible) {
      const modes = d.phase_modes || {};
      const hasFailedPhase = Object.values(modes).some((m) => m === "failed");
      const phaseRow = $("phase-row");
      if (phaseRow) phaseRow.hidden = !(d.busy || hasFailedPhase);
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
        const gapNum = Number(row.gap || 0);
        const gw = $(`kpi-${g}-gap-wrap`);
        if (gw) gw.hidden = gapNum <= 0;
        const ge = $(`kpi-${g}-gap`);
        ge.textContent = fmt(gapNum);
        ge.classList.toggle("tone-err", gapNum > 0);
      }

      const list = d.gaps || [];
      const gapWrap = $("gap-wrap");
      const gapHead = $("gap-head");
      const gt = $("gap-title");
      gt.textContent = d.gap_heading || `待加工 ${d.gap_count || 0}`;
      gt.classList.toggle("tone-err", Number(d.gap_count || 0) > 0);
      $("btn-patch").hidden = list.length === 0;
      if (list.length > 0) {
        gapWrap.hidden = false;
        gapHead.hidden = false;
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
      } else if (d.busy) {
        gapWrap.hidden = false;
        gapHead.hidden = true;
        $("gap-list").hidden = true;
        const ge = $("gap-empty");
        ge.hidden = false;
        ge.textContent = "整理进行中，完成后更新待加工清单";
        ge.classList.toggle("tone-ok", false);
      } else {
        gapWrap.hidden = true;
        gapHead.hidden = true;
        $("gap-list").hidden = true;
        $("gap-empty").hidden = true;
      }

      renderCategoryDist(d.category_tree || null);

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

  function pctText(part, total) {
    if (!total || total <= 0) return "0%";
    const p = (part / total) * 100;
    return p > 0 && p < 1 ? "<1%" : `${Math.round(p)}%`;
  }

  function renderCategoryGroupBlock(opts) {
    const title = opts.title || "";
    const isAi = Boolean(opts.isAi);
    const total = Number(opts.total || 0);
    const grandTotal = Number(opts.grandTotal || 0);
    const groups = Array.isArray(opts.groups) ? opts.groups : [];
    const hasExpandable = groups.some((g) => Array.isArray(g.subs) && g.subs.length > 0);

    const group = document.createElement("div");
    group.className = "cat-group";
    const head = document.createElement("div");
    head.className = "cat-group-head";
    const lbl = document.createElement("span");
    lbl.className = "cat-group-label" + (isAi ? " is-ai" : "");
    lbl.textContent = `${title} · ${fmt(total)} 条`;
    const sub = document.createElement("span");
    sub.className = "cat-group-sub num-hero";
    sub.textContent = `占全库 ${pctText(total, grandTotal)}` + (hasExpandable ? " · 悬停展开细分" : "");
    head.appendChild(lbl);
    head.appendChild(sub);
    group.appendChild(head);

    const grid = document.createElement("div");
    grid.className = "cat-grid";
    const maxCount = Math.max(1, ...groups.map((g) => Number(g.count || 0)));

    const closeOthers = (current) => {
      grid.querySelectorAll(".cat-row-wrap.is-open").forEach((el) => {
        if (el !== current) {
          el.classList.remove("is-open");
          const btn = el.querySelector(".cat-row");
          if (btn) btn.setAttribute("aria-expanded", "false");
        }
      });
    };

    for (const g of groups) {
      const subs = Array.isArray(g.subs) ? g.subs : [];
      const expandable = subs.length > 0;
      const gCount = Number(g.count || 0);

      const wrap = document.createElement("div");
      wrap.className = "cat-row-wrap" + (isAi ? " is-ai" : "");

      const rowEl = document.createElement(expandable ? "button" : "div");
      if (expandable) {
        rowEl.type = "button";
        rowEl.setAttribute("aria-expanded", "false");
      }
      rowEl.className = "cat-row" + (expandable ? " is-clickable" : "");

      const bar = document.createElement("span");
      bar.className = "cat-bar" + (isAi ? " is-ai" : "");
      bar.style.width = `${Math.max(4, Math.round((gCount / maxCount) * 100))}%`;
      rowEl.appendChild(bar);

      const nameWrap = document.createElement("span");
      nameWrap.className = "cat-name";
      if (expandable) {
        const caret = document.createElement("span");
        caret.className = "cat-caret";
        caret.textContent = "▸";
        nameWrap.appendChild(caret);
      }
      const nt = document.createElement("span");
      nt.textContent = g.name || "未分类";
      nameWrap.appendChild(nt);
      rowEl.appendChild(nameWrap);

      const cntWrap = document.createElement("span");
      cntWrap.className = "cat-count-wrap num-hero";
      const cnt = document.createElement("span");
      cnt.className = "cat-count";
      cnt.textContent = fmt(gCount);
      const pct = document.createElement("span");
      pct.className = "cat-pct";
      pct.textContent = pctText(gCount, total);
      cntWrap.appendChild(cnt);
      cntWrap.appendChild(pct);
      rowEl.appendChild(cntWrap);

      wrap.appendChild(rowEl);

      if (expandable) {
        const drawer = document.createElement("div");
        drawer.className = "cat-sub-drawer";
        const inner = document.createElement("div");
        inner.className = "cat-sub-inner";
        const list = document.createElement("div");
        list.className = "cat-sub-list";
        const maxSub = Math.max(1, ...subs.map((sc) => Number(sc.count || 0)));

        for (const sc of subs) {
          const scCount = Number(sc.count || 0);
          const item = document.createElement("div");
          item.className = "cat-sub-item";

          const sBar = document.createElement("span");
          sBar.className = "cat-sub-bar" + (isAi ? " is-ai" : "");
          sBar.style.width = `${Math.max(5, Math.round((scCount / maxSub) * 100))}%`;
          item.appendChild(sBar);

          const sn = document.createElement("span");
          sn.className = "cat-sub-name";
          sn.textContent = sc.name || "未分类";
          sn.title = sc.name || "未分类";
          item.appendChild(sn);

          const sr = document.createElement("span");
          sr.className = "cat-sub-right num-hero";
          const sv = document.createElement("span");
          sv.className = "cat-sub-num" + (isAi ? " is-ai" : "");
          sv.textContent = fmt(scCount);
          const sp = document.createElement("span");
          sp.className = "cat-sub-pct";
          sp.textContent = pctText(scCount, gCount);
          sr.appendChild(sv);
          sr.appendChild(sp);
          item.appendChild(sr);

          list.appendChild(item);
        }
        inner.appendChild(list);
        drawer.appendChild(inner);
        wrap.appendChild(drawer);

        let enterTimer = 0;
        let leaveTimer = 0;
        const setOpen = (open) => {
          if (open) closeOthers(wrap);
          wrap.classList.toggle("is-open", open);
          rowEl.setAttribute("aria-expanded", String(open));
        };
        wrap.addEventListener("mouseenter", () => {
          clearTimeout(leaveTimer);
          enterTimer = window.setTimeout(() => setOpen(true), 75);
        });
        wrap.addEventListener("mouseleave", () => {
          clearTimeout(enterTimer);
          leaveTimer = window.setTimeout(() => setOpen(false), 140);
        });
        wrap.addEventListener("focusin", () => {
          clearTimeout(leaveTimer);
          setOpen(true);
        });
        wrap.addEventListener("focusout", (ev) => {
          if (!wrap.contains(ev.relatedTarget)) setOpen(false);
        });
        rowEl.addEventListener("click", () => {
          clearTimeout(enterTimer);
          clearTimeout(leaveTimer);
          setOpen(!wrap.classList.contains("is-open"));
        });
        drawer.addEventListener("transitionend", (ev) => {
          if (ev.propertyName === "grid-template-rows") syncHeight(false);
        });
      }
      grid.appendChild(wrap);
    }
    group.appendChild(grid);
    return group;
  }

  function renderAuthorRank(authorsNode) {
    const sec = $("author-rank-section");
    if (!sec) return;
    const top = (authorsNode && Array.isArray(authorsNode.top)) ? authorsNode.top : [];
    const totalAuthors = Number((authorsNode && authorsNode.total_authors) || top.length);
    if (!top.length) {
      sec.hidden = true;
      state.lastAuthorSig = "";
      return;
    }
    sec.hidden = false;

    const sig = JSON.stringify(authorsNode);
    if (sig === state.lastAuthorSig) return;
    state.lastAuthorSig = sig;

    $("author-total-badge").textContent = `TOP ${top.length} · 共 ${fmt(totalAuthors)} 位作者`;

    const grid = $("author-grid");
    grid.textContent = "";
    const maxCnt = Math.max(1, ...top.map((a) => Number(a.count || 0)));

    top.forEach((a, idx) => {
      const rank = idx + 1;
      const cnt = Number(a.count || 0);
      const aiCnt = Number(a.ai || 0);
      const otherCnt = Number(a.other || 0);
      const vCnt = Number(a.video || 0);
      const alCnt = Number(a.album || 0);

      const btn = document.createElement("button");
      btn.type = "button";
      btn.className = "author-row";
      btn.title = `${a.name} · 共 ${cnt} 条（AI ${aiCnt} / 其他 ${otherCnt} · 视频 ${vCnt} / 图集 ${alCnt}）\n点击填入关键词筛选`;

      const bar = document.createElement("span");
      bar.className = "author-bar" + (aiCnt > 0 && aiCnt >= otherCnt ? " is-ai" : "");
      bar.style.width = `${Math.max(4, Math.round((cnt / maxCnt) * 100))}%`;
      btn.appendChild(bar);

      const left = document.createElement("span");
      left.className = "author-left";
      const rEl = document.createElement("span");
      rEl.className = "author-rank num-hero" + (rank <= 3 ? ` top-${rank}` : "");
      rEl.textContent = String(rank);
      const nEl = document.createElement("span");
      nEl.className = "author-name";
      nEl.textContent = a.name || "未知作者";
      left.appendChild(rEl);
      left.appendChild(nEl);
      btn.appendChild(left);

      const right = document.createElement("span");
      right.className = "author-right num-hero";
      if (aiCnt > 0) {
        const aiTag = document.createElement("span");
        aiTag.className = "author-ai-tag";
        aiTag.textContent = `AI ${fmt(aiCnt)}`;
        right.appendChild(aiTag);
      }
      const cEl = document.createElement("span");
      cEl.className = "author-count";
      cEl.textContent = `${fmt(cnt)} 条`;
      right.appendChild(cEl);
      btn.appendChild(right);

      btn.addEventListener("click", () => {
        const kwInput = $("input-keyword");
        if (!kwInput) return;
        kwInput.value = a.name || "";
        const clr = $("btn-keyword-clear");
        if (clr) clr.hidden = !kwInput.value.trim();
        scheduleRangeCheck();
        const viewMain = $("view-main");
        if (viewMain && typeof viewMain.scrollTo === "function") {
          viewMain.scrollTo({ top: 0, behavior: "smooth" });
        }
      });

      grid.appendChild(btn);
    });
  }

  function renderCategoryDist(tree) {
    const sec = $("cat-dist-section");
    if (!sec) return;
    const aiNode = (tree && tree.ai) || { total: 0, groups: [] };
    const otherNode = (tree && tree.other) || { total: 0, subs: [], groups: [] };
    const pending = Number((tree && tree.pending) || 0);
    const aiTotal = Number(aiNode.total || 0);
    const otherTotal = Number(otherNode.total || 0);
    const grandTotal = aiTotal + otherTotal + pending;
    const aiGroups = Array.isArray(aiNode.groups) ? aiNode.groups : [];
    const otherSubs = Array.isArray(otherNode.subs) ? otherNode.subs : [];
    const otherGroups = (Array.isArray(otherNode.groups) && otherNode.groups.length > 0)
      ? otherNode.groups
      : otherSubs.map((s) => ({ name: s.name, count: s.count, subs: [] }));

    renderAuthorRank(tree ? tree.authors : null);

    if (!tree || grandTotal <= 0 || (!aiGroups.length && !otherGroups.length)) {
      sec.hidden = true;
      state.lastCatSig = "";
      return;
    }
    sec.hidden = false;

    const sig = `${state.catTab}::${JSON.stringify(tree)}`;
    if (sig === state.lastCatSig) return;
    state.lastCatSig = sig;

    const metaParts = [`AI ${fmt(aiTotal)}`, `其他 ${fmt(otherTotal)}`];
    if (pending > 0) metaParts.push(`待分类 ${fmt(pending)}`);
    $("cat-total-badge").textContent = metaParts.join(" · ");

    document.querySelectorAll("#cat-tabs .cat-tab").forEach((btn) => {
      const active = btn.dataset.catTab === state.catTab;
      btn.classList.toggle("is-active", active);
      btn.setAttribute("aria-selected", String(active));
    });

    const body = $("cat-body");
    body.textContent = "";

    const showAi = (state.catTab === "all" || state.catTab === "ai") && aiGroups.length > 0;
    const showOther = (state.catTab === "all" || state.catTab === "other") && otherGroups.length > 0;

    if (showAi) {
      body.appendChild(renderCategoryGroupBlock({
        title: "AI 笔记",
        isAi: true,
        total: aiTotal,
        grandTotal,
        groups: aiGroups,
      }));
    }
    if (showOther) {
      body.appendChild(renderCategoryGroupBlock({
        title: "其他收藏",
        isAi: false,
        total: otherTotal,
        grandTotal,
        groups: otherGroups,
      }));
    }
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
    const runLabel = $("btn-hp-run-label");
    const dueCount = Number(hp.due_count || 0);
    runLabel.textContent = hp.busy ? "停止" : (dueCount > 0 ? `巡检到期 (${dueCount})` : "全量巡检");
    runBtn.classList.toggle("danger-pill", Boolean(hp.busy));
    runBtn.classList.toggle("btn-key", !hp.busy);
    runBtn.disabled = false;
    $("btn-hp-refresh").disabled = Boolean(hp.busy);
    const hpGalleryBtn = $("btn-hp-gallery");
    if (hpGalleryBtn) hpGalleryBtn.disabled = !targets.some((t) => Boolean(t.dest_exists));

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
      state.lastHpSig = "";
      return;
    }
    emptyEl.hidden = true;
    listEl.hidden = false;

    const hpSig = JSON.stringify({
      busy: Boolean(hp.busy),
      cur: hp.current_target_id || "",
      targets: targets.map((t) => ({
        id: t.id, name: t.name, enabled: Boolean(t.enabled),
        file_count: t.file_count || 0, interval_label: t.interval_label || "",
        next_due_at: t.next_due_at || "", due: Boolean(t.due),
        dest: t.dest || "", target_dir: t.target_dir || "",
        dest_exists: Boolean(t.dest_exists), in_last_run: Boolean(t.in_last_run),
        current_new_count: t.current_new_count || 0,
        last_run: t.last_run || {},
      })),
    });
    if (hpSig === state.lastHpSig) return;
    state.lastHpSig = hpSig;

    const makeHpIcon = (kind) => {
      const svg = document.createElementNS("http://www.w3.org/2000/svg", "svg");
      svg.setAttribute("viewBox", "0 0 16 16");
      svg.setAttribute("width", "14");
      svg.setAttribute("height", "14");
      svg.setAttribute("fill", "none");
      svg.setAttribute("stroke", "currentColor");
      svg.setAttribute("stroke-width", "1.4");
      svg.setAttribute("stroke-linecap", "round");
      svg.setAttribute("stroke-linejoin", "round");
      svg.setAttribute("aria-hidden", "true");
      const add = (tag, attrs) => {
        const el = document.createElementNS("http://www.w3.org/2000/svg", tag);
        for (const [k, v] of Object.entries(attrs)) el.setAttribute(k, v);
        svg.appendChild(el);
      };
      if (kind === "run") {
        add("path", { d: "M13 8a5 5 0 1 1-1.46-3.54" });
        add("path", { d: "M13 3v3h-3" });
      } else if (kind === "open") {
        add("path", { d: "M2.5 5a1.5 1.5 0 0 1 1.5-1.5h2.2l1.3 1.5H12a1.5 1.5 0 0 1 1.5 1.5v5A1.5 1.5 0 0 1 12 13H4a1.5 1.5 0 0 1-1.5-1.5V5z" });
      } else if (kind === "trash") {
        add("path", { d: "M2.5 4h11" });
        add("path", { d: "M5.5 4V2.8a.8.8 0 0 1 .8-.8h3.4a.8.8 0 0 1 .8.8V4" });
        add("path", { d: "M4 4l.7 9a1 1 0 0 0 1 .9h4.6a1 1 0 0 0 1-.9L12 4" });
        add("path", { d: "M6.8 6.8v4.4M9.2 6.8v4.4" });
      } else {
        add("path", { d: "M11.2 2.8a1.5 1.5 0 0 1 2.12 2.12L6.2 12.04l-2.8.68.68-2.8 7.12-7.12z" });
      }
      return svg;
    };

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
      const metaText = (last.ok === false && last.error)
        ? last.error
        : (t.dest || t.interval_label || "—");
      meta.textContent = metaText;
      if (t.dest) meta.title = t.dest;
      info.appendChild(titleLine);
      info.appendChild(meta);

      const right = document.createElement("div");
      right.className = "hp-row-right";

      const stat = document.createElement("div");
      stat.className = "hp-row-stat num-hero";
      const statFiles = document.createElement("span");
      statFiles.className = "hp-stat-files";
      statFiles.textContent = `${fmt(t.file_count || 0)} 文件`;
      const statSub = document.createElement("span");
      statSub.className = "hp-stat-sub";
      if (t.next_due_at && t.enabled) {
        statSub.textContent = t.due ? "已到期" : `下次 ${t.next_due_at}`;
      } else {
        statSub.textContent = t.interval_label || (t.enabled ? "待巡检" : "已停用");
      }
      stat.appendChild(statFiles);
      stat.appendChild(statSub);

      const actions = document.createElement("div");
      actions.className = "hp-row-actions";
      const btnRun = document.createElement("button");
      btnRun.type = "button";
      btnRun.className = "hp-icon-btn";
      btnRun.title = "立即巡检";
      btnRun.setAttribute("aria-label", "立即巡检");
      btnRun.disabled = Boolean(hp.busy);
      btnRun.appendChild(makeHpIcon("run"));
      btnRun.addEventListener("click", async () => {
        const res = await api("/api/homepage/run", { target_id: t.id });
        if (!res.ok) showModal("无法巡检", res.error || "");
        else pollOnce();
      });
      const btnOpen = document.createElement("button");
      btnOpen.type = "button";
      btnOpen.className = "hp-icon-btn";
      btnOpen.title = "浏览文件（右键在资源管理器打开）";
      btnOpen.setAttribute("aria-label", "浏览文件（右键在资源管理器打开）");
      btnOpen.disabled = !t.dest_exists;
      btnOpen.appendChild(makeHpIcon("open"));
      btnOpen.addEventListener("click", async () => {
        const res = await api("/api/homepage/open-folder", {
          dest: t.target_dir || t.dest || "", name: t.name || "", mode: "gallery",
        });
        if (res && res.ok === false) showModal("无法打开目录", res.error || "");
      });
      btnOpen.addEventListener("contextmenu", async (ev) => {
        ev.preventDefault();
        await api("/api/homepage/open-folder", {
          dest: t.target_dir || t.dest || "", mode: "explorer",
        });
      });
      const btnEdit = document.createElement("button");
      btnEdit.type = "button";
      btnEdit.className = "hp-icon-btn";
      btnEdit.title = "编辑追踪目标";
      btnEdit.setAttribute("aria-label", "编辑追踪目标");
      btnEdit.appendChild(makeHpIcon("edit"));
      btnEdit.addEventListener("click", () => openTargetModal(t));
      const btnDel = document.createElement("button");
      btnDel.type = "button";
      btnDel.className = "hp-icon-btn danger";
      btnDel.title = "删除人物并清空资料文件夹（移入回收站）";
      btnDel.setAttribute("aria-label", "删除人物并清空资料文件夹");
      btnDel.disabled = Boolean(hp.busy);
      btnDel.appendChild(makeHpIcon("trash"));
      btnDel.addEventListener("click", () => {
        const displayName = t.name || t.id;
        const folderPath = t.target_dir || t.dest || "未设置目录";
        showModal(
          `确认清空「${displayName}」？`,
          `确认后将执行以下操作：\n1. 删除这个人物栏及其同步追踪状态；\n2. 将对应的资料文件夹移入系统回收站：\n   ${folderPath}\n3. 内置画廊中该人物的内容也会一并消失，相当于清空。\n\n如需恢复，可前往系统回收站还原文件夹。`,
          async () => {
            const res = await api("/api/homepage/target/delete", { id: t.id, trash_folder: true });
            if (!res || !res.ok) {
              showModal("清空失败", (res && res.error) || "删除失败，请稍后重试");
              return;
            }
            state.lastHpSig = "";
            pollOnce();
          },
          { okText: "确认清空并移入回收站", danger: true }
        );
      });
      actions.appendChild(btnRun);
      actions.appendChild(btnOpen);
      actions.appendChild(btnEdit);
      actions.appendChild(btnDel);

      right.appendChild(stat);
      right.appendChild(actions);

      main.appendChild(swWrap);
      main.appendChild(info);
      main.appendChild(right);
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

  function formatFilterCatLabel(token) {
    const s = String(token || "");
    if (s.startsWith("ai:")) return s.slice(3) || "未分类";
    if (s.startsWith("other:")) return s.slice(6) || "未分类";
    if (s === "pending") return "待分类";
    return s;
  }

  function renderCatFilterTrigger() {
    const btn = $("btn-cat-filter");
    const lbl = $("cat-filter-label");
    const clr = $("btn-cat-filter-clear");
    if (!btn || !lbl) return;
    const sel = state.filterCategories || [];
    if (!sel.length) {
      lbl.textContent = "不限";
      btn.classList.add("is-empty");
      btn.classList.remove("has-clear");
      btn.title = "点击筛选类别（可单选或多选）";
      if (clr) clr.hidden = true;
    } else {
      const names = sel.map(formatFilterCatLabel);
      lbl.textContent = names.length <= 2 ? names.join("、") : `${names.slice(0, 2).join("、")} 等 ${names.length} 项`;
      btn.classList.remove("is-empty");
      btn.classList.add("has-clear");
      btn.title = names.join("、");
      if (clr) clr.hidden = false;
    }
    const cnt = $("cat-filter-count");
    if (cnt) cnt.textContent = sel.length ? `已选 ${sel.length} 项` : "未筛选";
  }

  function renderCatFilterPop() {
    const body = $("cat-filter-body");
    if (!body) return;
    const prevScroll = body.scrollTop;
    body.textContent = "";
    const tree = (state.data && state.data.category_tree) || null;
    const aiGroups = (tree && tree.ai && Array.isArray(tree.ai.groups)) ? tree.ai.groups : [];
    const otherSubs = (tree && tree.other && Array.isArray(tree.other.subs)) ? tree.other.subs : [];
    const pendingCnt = Number((tree && tree.pending) || 0);
    if (!aiGroups.length && !otherSubs.length && !pendingCnt) {
      const emp = document.createElement("div");
      emp.className = "cat-pop-empty";
      emp.textContent = "暂无类别数据，先执行一次「刷新数据」或「全仓同步」。";
      body.appendChild(emp);
      return;
    }

    const toggleToken = (token) => {
      const cur = new Set(state.filterCategories || []);
      if (cur.has(token)) cur.delete(token);
      else cur.add(token);
      state.filterCategories = Array.from(cur);
      renderCatFilterTrigger();
      renderCatFilterPop();
      scheduleRangeCheck();
    };

    const addGroup = (title, items, isAi) => {
      if (!items.length) return;
      const g = document.createElement("div");
      g.className = "cat-pop-group";
      const head = document.createElement("div");
      head.className = "cat-pop-group-head";
      const lbl = document.createElement("span");
      lbl.className = "cat-pop-group-label" + (isAi ? " is-ai" : "");
      lbl.textContent = title;
      const act = document.createElement("button");
      act.type = "button";
      act.className = "cat-pop-group-act";
      const tokens = items.map((x) => x.token);
      const allSelected = tokens.every((tk) => state.filterCategories.includes(tk));
      act.textContent = allSelected ? "清空" : "全选";
      act.addEventListener("click", () => {
        const cur = new Set(state.filterCategories || []);
        if (allSelected) tokens.forEach((tk) => cur.delete(tk));
        else tokens.forEach((tk) => cur.add(tk));
        state.filterCategories = Array.from(cur);
        renderCatFilterTrigger();
        renderCatFilterPop();
        scheduleRangeCheck();
      });
      head.appendChild(lbl);
      head.appendChild(act);
      g.appendChild(head);

      const grid = document.createElement("div");
      grid.className = "cat-pop-grid";
      for (const it of items) {
        const checked = state.filterCategories.includes(it.token);
        const btn = document.createElement("button");
        btn.type = "button";
        btn.className = "cat-pop-opt" + (isAi ? " is-ai" : "") + (checked ? " is-checked" : "");
        btn.setAttribute("aria-pressed", String(checked));
        const nm = document.createElement("span");
        nm.className = "cat-pop-opt-name";
        nm.textContent = it.name;
        const cnt = document.createElement("span");
        cnt.className = "cat-pop-opt-cnt num-hero";
        cnt.textContent = fmt(it.count);
        btn.appendChild(nm);
        btn.appendChild(cnt);
        btn.addEventListener("click", () => toggleToken(it.token));
        grid.appendChild(btn);
      }
      g.appendChild(grid);
      body.appendChild(g);
    };

    addGroup("AI 笔记（大类）", aiGroups.map((x) => ({
      token: `ai:${x.name}`,
      name: x.name,
      count: Number(x.count || 0),
    })), true);
    addGroup("其他收藏（子类）", otherSubs.map((x) => ({
      token: `other:${x.name}`,
      name: x.name,
      count: Number(x.count || 0),
    })), false);
    if (pendingCnt > 0) {
      addGroup("未分类", [{ token: "pending", name: "待分类", count: pendingCnt }], false);
    }
    body.scrollTop = prevScroll;
  }

  function closeCatFilterPop() {
    const pop = $("cat-filter-pop");
    if (pop) hideSurface(pop);
    const btn = $("btn-cat-filter");
    if (btn) btn.setAttribute("aria-expanded", "false");
  }

  function openCatFilterPop() {
    const pop = $("cat-filter-pop");
    const anchor = $("btn-cat-filter");
    if (!pop || !anchor) return;
    if (!pop.hidden) { closeCatFilterPop(); return; }
    hideSurface($("calendar-pop"));
    renderCatFilterPop();
    const rect = anchor.getBoundingClientRect();
    const popW = 396;
    pop.style.left = `${Math.max(12, Math.min(window.innerWidth - popW - 12, rect.left))}px`;
    pop.style.top = `${Math.min(window.innerHeight - 330, rect.bottom + 6)}px`;
    pop.hidden = false;
    anchor.setAttribute("aria-expanded", "true");
  }

  function scheduleRangeCheck() {
    state.dirtyFields = true;
    clearTimeout(state.rangeTimer);
    state.rangeTimer = setTimeout(async () => {
      const res = await api("/api/range-check", {
        frm: $("input-from").value.trim(),
        to: $("input-to").value.trim(),
        categories: state.filterCategories || [],
        keyword: $("input-keyword").value.trim(),
      });
      if (res && res.ok) {
        state.dirtyFields = false;
        pollOnce();
      } else {
        const rh = $("range-hint");
        rh.textContent = (res && res.error) || "日期格式：YYYY-MM-DD";
        rh.className = "range-hint num-hero tone-warn";
      }
    }, 300);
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
    hideSurface($("cat-filter-pop"));
    const cbtn = $("btn-cat-filter");
    if (cbtn) cbtn.setAttribute("aria-expanded", "false");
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
  $("input-keyword").addEventListener("input", () => {
    const clr = $("btn-keyword-clear");
    if (clr) clr.hidden = !$("input-keyword").value.trim();
    scheduleRangeCheck();
  });
  $("btn-keyword-clear").addEventListener("click", () => {
    $("input-keyword").value = "";
    $("btn-keyword-clear").hidden = true;
    scheduleRangeCheck();
  });
  $("btn-cat-filter").addEventListener("click", (e) => {
    e.stopPropagation();
    openCatFilterPop();
  });
  $("btn-cat-filter-clear").addEventListener("click", (e) => {
    e.stopPropagation();
    state.filterCategories = [];
    renderCatFilterTrigger();
    if (!$("cat-filter-pop").hidden) renderCatFilterPop();
    scheduleRangeCheck();
  });
  $("cat-filter-pop").addEventListener("click", (e) => {
    e.stopPropagation();
  });
  $("cat-filter-reset").addEventListener("click", () => {
    state.filterCategories = [];
    renderCatFilterTrigger();
    renderCatFilterPop();
    scheduleRangeCheck();
  });
  $("cat-filter-done").addEventListener("click", closeCatFilterPop);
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
      categories: state.filterCategories || [],
      keyword: $("input-keyword").value.trim(),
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
      categories: state.filterCategories || [],
      keyword: $("input-keyword").value.trim(),
    });
    if (!res.ok) showModal("无法导出", res.error || "");
    else { state.dirtyFields = false; pollOnce(); }
  });
  $("btn-refresh").addEventListener("click", async () => {
    await api("/api/refresh", {
      frm: $("input-from").value.trim(),
      to: $("input-to").value.trim(),
      categories: state.filterCategories || [],
      keyword: $("input-keyword").value.trim(),
    });
    pollOnce();
  });
  $("btn-retry").addEventListener("click", async () => {
    const res = await api("/api/retry", {});
    if (!res.ok) showModal("无法续跑", res.error || "");
    else pollOnce();
  });
  $("btn-open").addEventListener("click", async () => {
    const res = await api("/api/open-folder", {});
    if (res && res.ok === false) showModal("无法打开批次", res.error || "");
  });
  $("btn-open").addEventListener("contextmenu", async (ev) => {
    ev.preventDefault();
    await api("/api/open-folder", { mode: "explorer" });
  });
  $("btn-open-folder").addEventListener("click", async () => {
    const res = await api("/api/open-folder", { mode: "explorer" });
    if (res && res.ok === false) showModal("无法打开文件夹", res.error || "");
  });
  function normalizeReportText(text) {
    return String(text || "").replace(/待判定/g, "待加工（缺 AI 判定）");
  }

  async function openGapsModal() {
    const res = await api("/api/gaps");
    if (!res || !res.ok) return;
    state.gapsCache = res;
    $("gaps-modal-title").textContent = `待加工 ${res.count || 0} 条`;
    $("gaps-modal-text").textContent = res.text || "";
    $("btn-gaps-tr").hidden = !res.has_tr;
    $("btn-gaps-tr").disabled = Boolean(res.tr_busy);
    $("gaps-tr-status").textContent = res.tr_status || "";
    $("gaps-mask").hidden = false;
  }

  function closeReportModal() {
    hideSurface($("report-mask"));
  }

  function openReportModal(report, markdown, live) {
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

    const m = rep.metrics || null;
    const liveObj = (live && typeof live === "object") ? live : null;
    const liveGap = (liveObj && typeof liveObj.gap_count === "number") ? Number(liveObj.gap_count) : null;
    const liveTotal = (liveObj && Number(liveObj.total || 0)) || 0;
    const liveAi = (liveObj && Number(liveObj.ai || 0)) || 0;
    const patchStages = new Set(["新增收藏", "视频转写", "百字介绍", "概念标引"]);
    const hasHistPatchWarn = (Number((m && m.new_pending) || 0) > 0)
      || rows.some((r) => String((r && r["状态"]) || "").toLowerCase() === "warn" && patchStages.has(String((r && r["环节"]) || "")));
    const resolvedLater = liveGap === 0 && hasHistPatchWarn;

    const banner = $("report-live-banner");
    banner.textContent = "";
    if (liveGap !== null && liveGap > 0) {
      banner.className = "report-live-banner is-action";
      const txt = document.createElement("span");
      txt.className = "report-live-text num-hero";
      txt.textContent = `当前知识库仍有 ${fmt(liveGap)} 条待加工（缺 AI 判定 / 转写 / 介绍等）`;
      const act = document.createElement("button");
      act.type = "button";
      act.className = "report-live-btn";
      act.textContent = "去补加工";
      act.addEventListener("click", () => {
        closeReportModal();
        openGapsModal();
      });
      banner.appendChild(txt);
      banner.appendChild(act);
      banner.hidden = false;
    } else if (resolvedLater || (liveObj && liveObj.stale_vs_report && liveGap === 0)) {
      banner.className = "report-live-banner is-resolved";
      const parts = ["该报告为批次历史快照"];
      if (resolvedLater) parts.push("未完成项后续已全部补齐");
      if (liveTotal > 0) {
        parts.push(`当前 ${fmt(liveTotal)} 收藏 / ${fmt(liveAi)} AI 笔记 / 全部就绪`);
      }
      const txt = document.createElement("span");
      txt.className = "report-live-text num-hero";
      txt.textContent = parts.join(" · ");
      banner.appendChild(txt);
      banner.hidden = false;
    } else {
      banner.hidden = true;
    }

    const kpiBox = $("report-kpis");
    kpiBox.textContent = "";
    if (m && typeof m === "object") {
      const newPending = Number(m.new_pending || 0);
      const kpis = [
        { label: "总收藏", num: fmt(m.total || 0), cls: "", sub: liveTotal > 0 && liveTotal !== Number(m.total || 0) ? `当前 ${fmt(liveTotal)}` : "", subCls: "" },
        {
          label: "本次新增",
          num: Number(m.new || 0) > 0 ? `+${fmt(m.new)}` : "0",
          cls: Number(m.new || 0) > 0 ? (newPending > 0 && !resolvedLater ? "is-warn" : "is-ok") : "",
          sub: newPending > 0 ? (resolvedLater ? "后续已补齐" : `含 ${fmt(newPending)} 待加工`) : "",
          subCls: newPending > 0 ? (resolvedLater ? "is-ok" : "is-warn") : "",
        },
        { label: "本次取消", num: fmt(m.removed || 0), cls: "", sub: "", subCls: "" },
        {
          label: "AI 笔记",
          num: fmt(m.ai || 0),
          cls: "",
          sub: (liveAi > 0 && liveAi !== Number(m.ai || 0))
            ? `当前 ${fmt(liveAi)}`
            : (Number(m.concepts || 0) > 0 ? `${fmt(m.concepts)} 概念` : ""),
          subCls: "",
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
          sub.className = `report-kpi-sub num-hero${k.subCls ? ` ${k.subCls}` : ""}`;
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
        const stageText = String((r && (r["环节"] || r.title || r.name)) || "步骤");
        const isResolvedRow = resolvedLater && stRaw === "warn" && patchStages.has(stageText);
        const stCls = isResolvedRow ? "is-resolved" : (stRaw === "warn" ? "is-warn" : stRaw === "skip" ? "is-skip" : "is-ok");
        const resultText = normalizeReportText(String((r && (r["结果"] || r.result || r.message)) || "—"));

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
        if (isResolvedRow) {
          const tag = document.createElement("span");
          tag.className = "report-resolved-tag";
          tag.textContent = "后续已补齐";
          result.appendChild(tag);
        }
        rowEl.appendChild(dot);
        rowEl.appendChild(stage);
        rowEl.appendChild(result);
        listEl.appendChild(rowEl);
      }
    }

    $("report-mask").hidden = false;
  }

  $("btn-report").addEventListener("click", async () => {
    const res = await api("/api/report");
    if (res && res.ok && res.report) {
      openReportModal(res.report, res.markdown || "", res.live || null);
    } else {
      showModal("入库报告", "本批次暂无入库报告。");
    }
  });
  $("btn-report-close").addEventListener("click", closeReportModal);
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

  $("btn-patch").addEventListener("click", openGapsModal);
  document.querySelectorAll("#cat-tabs .cat-tab").forEach((btn) => {
    btn.addEventListener("click", () => {
      state.catTab = btn.dataset.catTab || "all";
      state.lastCatSig = "";
      renderCategoryDist((state.data && state.data.category_tree) || null);
      syncHeight(false);
    });
  });
  $("btn-gaps-close").addEventListener("click", () => { hideSurface($("gaps-mask")); });
  $("gaps-mask").addEventListener("click", (e) => {
    if (e.target === $("gaps-mask")) hideSurface($("gaps-mask"));
  });
  $("btn-gaps-ai").addEventListener("click", () => copyText((state.gapsCache && state.gapsCache.ai_prompt) || "", $("gaps-tr-status"), "已复制 AI 补齐指令"));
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
  $("btn-set-open-kb").addEventListener("click", async () => {
    const res = await api("/api/settings/open-kb", { kb_dir: $("set-kb").value.trim(), mode: "uke" });
    if (res && res.ok === false) showModal("无法打开知识库", res.error || "");
  });
  $("btn-set-open-kb").addEventListener("contextmenu", async (ev) => {
    ev.preventDefault();
    await api("/api/settings/open-kb", { kb_dir: $("set-kb").value.trim(), mode: "explorer" });
  });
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
  $("btn-hp-gallery").addEventListener("click", async () => {
    const res = await api("/api/homepage/open-gallery", {});
    if (!res.ok) showModal("无法浏览文件", res.error || "");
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
    hideSurface($("cat-filter-pop"));
    const cbtn = $("btn-cat-filter");
    if (cbtn) cbtn.setAttribute("aria-expanded", "false");
  });
  $("cal-today").addEventListener("click", () => {
    const d = new Date();
    const iso = `${d.getFullYear()}-${String(d.getMonth() + 1).padStart(2, "0")}-${String(d.getDate()).padStart(2, "0")}`;
    if (state.calTarget) { $(state.calTarget).value = iso; scheduleRangeCheck(); }
    hideSurface($("calendar-pop"));
    hideSurface($("cat-filter-pop"));
    const cbtn = $("btn-cat-filter");
    if (cbtn) cbtn.setAttribute("aria-expanded", "false");
  });
  document.addEventListener("click", (e) => {
    const pop = $("calendar-pop");
    if (!pop.hidden && !pop.contains(e.target) && !e.target.closest(".cal-trigger")) hideSurface(pop);
    const cpop = $("cat-filter-pop");
    if (cpop && !cpop.hidden && !cpop.contains(e.target) && !e.target.closest("#btn-cat-filter")) closeCatFilterPop();
  });
  document.addEventListener("keydown", (e) => {
    if (e.key === "Escape") {
      if (!$("hp-modal-mask").hidden) hideSurface($("hp-modal-mask"));
      else if (!$("modal-mask").hidden) hideSurface($("modal-mask"));
      else if (!$("gaps-mask").hidden) hideSurface($("gaps-mask"));
      else if ($("cat-filter-pop") && !$("cat-filter-pop").hidden) closeCatFilterPop();
      else if (!$("calendar-pop").hidden) hideSurface($("calendar-pop"));
      else if (state.view === "settings") switchView("main");
    }
  });

  async function pollOnce() {
    try { renderMain(await api("/api/state")); } catch (_) {}
  }

  poll();
})();
