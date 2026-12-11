// GD Quiet page script: Applying GD Quiet's state to the page, and recording hotkeys.

function applyState(state) {
  if (!state) return;
  latestState = state;
  const cfg = state.cfg || {};
  const status = state.status || {};
  const reading = state.reading || {};
  const test = state.test || {};
  const obs = state.obs || {};
  const audioMode = cfg.audio_mode === "duck" ? "duck" : "mute";
  const threshold = Math.round(Number(cfg.mute_at_percent ?? 50));
  const nApps = (cfg.selected_apps || []).length;

  // Sidebar
  $("app-version").textContent = "v" + (state.app_version || "");
  $("nav-apps-label").textContent = audioMode === "duck" ? "Apps to duck" : "Apps to mute";
  $("nav-apps-badge").textContent = String(nApps);

  const wHead = $("watcher-head");
  const wantHeadCls = "watcher-head " + (status.code || "watching");
  if (wHead.className !== wantHeadCls) wHead.className = wantHeadCls;
  const rawHead = status.headline || "Watching";
  $("watcher-state-txt").textContent = rawHead.charAt(0).toUpperCase() + rawHead.slice(1).toLowerCase();
  if (Date.now() - liveAt > 600) renderLivePct(reading.percent);
  $("watcher-sub").textContent = status.sub || "Waiting for a run";

  $("watcher-thresh").textContent = `${audioMode === "duck" ? "Ducks at" : "Mutes past"} ${threshold}%`;

  $("sidebar-watch-txt").textContent = cfg.watch_enabled ? "Pause watching" : "Resume watching";
  const whk = cfg.watch_toggle_hotkey;
  const hkKbd = $("sidebar-hk-kbd");
  if (whk && whk.label) {
    hkKbd.textContent = whk.label;
    hkKbd.style.display = "inline-block";
  } else {
    hkKbd.style.display = "none";
  }
  $("sidebar-restore-btn").textContent =
    audioMode === "duck" ? "Restore audio & undeafen" : "Unmute & undeafen all";

  const isBusy = Boolean(state.updating || state.checking_updates);
  const updBtn = $("sidebar-update-btn");
  const setUpdBtn = $("settings-check-updates-btn");
  const bannerInstallBtn = $("update-banner-install");
  updBtn.disabled = isBusy;
  if (setUpdBtn) setUpdBtn.disabled = isBusy;
  if (bannerInstallBtn) {
    bannerInstallBtn.disabled = Boolean(state.updating);
    bannerInstallBtn.textContent = state.updating ? state.update_btn_text || "Updating..." : "Update now";
  }

  const downBanner = $("downgrade-banner");
  const downBannerBtn = $("downgrade-banner-btn");
  const setDownBtn = $("settings-downgrade-btn");
  const betaNote = $("settings-beta-note");
  if (state.is_beta_build) {
    const stableVer = state.latest_stable && state.latest_stable.version;
    if (setDownBtn) {
      setDownBtn.style.display = "inline-flex";
      setDownBtn.disabled = isBusy;
      setDownBtn.textContent = stableVer ? `Downgrade to v${stableVer}` : "Downgrade to latest stable";
    }
    if (betaNote) {
      betaNote.style.display = "block";
      betaNote.textContent = stableVer
        ? `Running beta v${state.app_version}. You can downgrade to stable v${stableVer} anytime.`
        : `Running beta v${state.app_version}. You can downgrade to the latest stable release anytime.`;
    }
    if (downBanner && downBannerBtn) {
      if (state.show_downgrade_banner && state.latest_stable) {
        $("downgrade-banner-txt").textContent = `You opted out of beta updates (currently on v${state.app_version}). Downgrade to latest stable v${state.latest_stable.version}?`;
        downBannerBtn.disabled = Boolean(state.updating);
        downBannerBtn.textContent = state.updating ? state.update_btn_text || "Downgrading..." : `Downgrade to v${state.latest_stable.version}`;
        downBanner.classList.add("show");
      } else {
        downBanner.classList.remove("show");
      }
    }
  } else {
    if (setDownBtn) setDownBtn.style.display = "none";
    if (betaNote) betaNote.style.display = "none";
    if (downBanner) downBanner.classList.remove("show");
  }

  if (state.updating || state.checking_updates) {
    $("sidebar-update-txt").textContent = state.update_btn_text || (state.updating ? "Updating..." : "Checking...");
    updBtn.classList.remove("has-update");
    if (setUpdBtn) setUpdBtn.textContent = state.update_btn_text || "Checking...";
  } else if (state.pending_update && state.pending_update.latest_version) {
    $("sidebar-update-txt").textContent = `Install v${state.pending_update.latest_version} update`;
    updBtn.classList.add("has-update");
    if (setUpdBtn) {
      setUpdBtn.textContent = `Install v${state.pending_update.latest_version} update`;
    }
  } else {
    $("sidebar-update-txt").textContent = state.update_btn_text || "Check for updates";
    updBtn.classList.remove("has-update");
    if (setUpdBtn) {
      setUpdBtn.textContent = "Check for updates now";
    }
  }
  $("footer-msg").textContent = state.footer_message || "";

  // Update banner
  const uBanner = $("update-banner");
  if (state.show_update_banner && state.pending_update) {
    $("update-banner-txt").textContent = `New version v${state.pending_update.latest_version} is available (current: v${state.app_version}).`;
    const notesEl = $("update-banner-notes");
    if (notesEl) {
      let notes = (state.pending_update.release_notes || "").trim();
      // Strip the generic install instructions section so only real patch notes show
      const installIdx = notes.indexOf("### Install GD Quiet");
      if (installIdx > 0) {
        notes = notes.substring(0, installIdx).replace(/\n---\s*$/, "").trim();
      } else if (installIdx === 0) {
        notes = "";  // entire body is install instructions, no patch notes
      }
      if (notes) {
        // Only re-render when the notes change, so polling doesn't reset the scroll position.
        if (notesEl.dataset.raw !== notes) {
          notesEl.dataset.raw = notes;
          notesEl.innerHTML = renderNotesMarkdown(notes);
        }
        notesEl.style.display = "block";
      } else {
        notesEl.dataset.raw = "";
        notesEl.innerHTML = "";
        notesEl.style.display = "none";
      }
    }
    uBanner.classList.add("show");
  } else {
    uBanner.classList.remove("show");
  }

  renderAccount(state.account);
  renderLevelLabel(state);
  renderSidebarTabs(cfg);
  renderBetaNotice(state);

  // Overview
  $("ov-threshold-title").textContent = audioMode === "duck" ? "Duck threshold" : "Mute threshold";
  const levelOnly = Boolean(cfg.level_only_mute && cfg.level_label_enabled);
  const gateText = (state.level_label && state.level_label.mute_gate) || "";
  $("ov-threshold-desc").textContent = levelOnly
    ? "Only each level's own % is used (Levels tab). " + (gateText ? gateText + "." : "")
    : audioMode === "duck"
    ? "Lower selected app volume when your progress passes the threshold."
    : "Mute selected apps when your progress passes the threshold.";
  if (document.activeElement !== $("ov-pct-input") && !activeSlider) {
    $("ov-pct-input").value = String(threshold);
  }
  setSliderFill($("ov-threshold"), threshold);
  $("ov-unmute100-tog").classList.toggle("on", Boolean(cfg.unmute_at_100));

  if (recordingTarget !== "watch") {
    $("ov-hk-kbd").textContent = whk && whk.label ? whk.label : "Not set";
  }
  const hkStatusEl = $("ov-hk-status");
  hkStatusEl.textContent = state.watch_hotkey_status || "Inactive";
  hkStatusEl.classList.toggle("ok", (state.watch_hotkey_status || "").toLowerCase().includes("active"));

  $("ov-setup-apps").textContent = `${nApps} selected`;
  const dhk = cfg.deafen_hotkey;
  const deafenSetup = $("ov-setup-deafen");
  deafenSetup.classList.remove("ok", "warn");
  if (cfg.auto_deafen && dhk && dhk.label) {
    deafenSetup.textContent = `${dhk.label} · Ready`;
    deafenSetup.classList.add("ok");
  } else if (cfg.auto_deafen) {
    deafenSetup.textContent = "Set hotkey";
    deafenSetup.classList.add("warn");
  } else {
    deafenSetup.textContent = "Off";
  }
  $("ov-setup-capture").textContent = `${state.capture_short || "Auto"} · ${cfg.target_process || "geometrydash.exe"}`;
  $("ov-level-profile").textContent = state.active_level_profile || "No level detected yet";
  $("ov-level-status").textContent = state.level_detection_status || "";

  // The reading test: its length is a setting (it always said 30 s), and it tests
  // game memory too when that's what GD Quiet reads.
  const testSecs = Math.round(Number(cfg.test_duration_s ?? 30));
  $("test-toggle-btn").textContent = test.active ? "Stop test" : `Start ${testSecs}s test`;
  $("test-title").textContent = `${testSecs}-second reading test`;
  $("test-progress-fill").style.width = `${Math.max(0, Math.min(100, (test.ratio || 0) * 100))}%`;
  $("test-status").textContent = test.status_text || "Ready to test";
  $("test-live").textContent =
    test.last_percent !== null && test.last_percent !== undefined ? `${test.last_percent.toFixed(2)}%` : "--%";
  $("test-peak").textContent =
    test.peak_percent !== null && test.peak_percent !== undefined ? `${test.peak_percent.toFixed(2)}%` : "--%";
  $("test-reads").textContent = String(test.valid_reads || 0);
  $("test-duration").textContent = `${Math.round(Number(cfg.test_duration_s ?? 30))} seconds`;
  renderTestChart(test, threshold);

  const milestones = test.milestones || [];
  const seenList = $("test-seen-list");
  const mSig = milestones.length ? `${milestones.length}:${milestones[milestones.length - 1]}` : "0";
  if (seenList.dataset.sig !== mSig) {
    seenList.dataset.sig = mSig;
    if (milestones.length) {
      $("test-seen-empty").style.display = "none";
      seenList.innerHTML = milestones.map((m) => `<li>${escapeHtml(m)}</li>`).join("");
      seenList.scrollTop = seenList.scrollHeight;
    } else {
      $("test-seen-empty").style.display = "block";
      seenList.innerHTML = "";
    }
  }

  const note = $("test-note");
  note.classList.remove("pass", "warn");
  if (test.verdict) {
    $("test-note-txt").textContent = test.verdict;
    if (test.completed) {
      note.classList.add(test.passed ? "pass" : "warn");
    }
  }

  // Apps
  renderApps(state);
  renderMixer(state);
  renderClips(state);
  renderOverlay(state);

  // Discord auto-deafen
  $("deafen-desc").textContent = `Automatically toggle Discord deafen past ${threshold}%, then undeafen on death, 100%, or exit.`;
  $("deafen-toggle").classList.toggle("on", Boolean(cfg.auto_deafen));
  if (recordingTarget !== "deafen") {
    $("deafen-hk-input").value = dhk && dhk.label ? dhk.label : "Not set";
    const hkWarn = (state.hotkey_warnings || {}).deafen || "";
    $("deafen-hk-warn").hidden = !hkWarn;
    $("deafen-hk-warn").textContent = hkWarn ? `${hkWarn} Record a new one.` : "";
  }

  const dPill = $("deafen-status-pill");
  let dCls = "ready";
  let dTxt = "Disabled";
  if (status.deafened_by_us) {
    dCls = "ready bad";
    dTxt = "Deafened by GD Quiet";
  } else if (cfg.auto_deafen && dhk && dhk.label) {
    dCls = "ready ok";
    dTxt = "Auto-undeafen ready";
  } else if (cfg.auto_deafen) {
    dCls = "ready warn";
    dTxt = "Set hotkey";
  }
  if (dPill.className !== dCls) dPill.className = dCls;
  $("deafen-status-txt").textContent = dTxt;

  const step3 = $("deafen-step3-badge");
  if (cfg.auto_deafen && dhk && dhk.label) {
    step3.className = "step-badge ok";
    step3.textContent = `Ready (${dhk.label})`;
  } else if (dhk && dhk.label) {
    step3.className = "step-badge warn";
    step3.textContent = "Enable toggle above";
  } else {
    step3.className = "step-badge warn";
    step3.textContent = "Needs hotkey";
  }

  // Screen capture
  const sel = $("cap-target-select");
  const rawProcs = state.open_processes || [];
  const procItems = [];
  const seenProcs = new Set();
  for (const item of rawProcs) {
    const val = typeof item === "string" ? item : item && item.value;
    const lbl = typeof item === "string" ? item : (item && item.label) || val;
    if (val && !seenProcs.has(val)) {
      seenProcs.add(val);
      procItems.push({ value: val, label: lbl });
    }
  }
  const wantTarget = cfg.target_process || "geometrydash.exe";
  if (wantTarget && !seenProcs.has(wantTarget)) {
    procItems.unshift({ value: wantTarget, label: wantTarget });
  }
  const procsKey = JSON.stringify(procItems);
  if (sel.dataset.procsKey !== procsKey) {
    sel.dataset.procsKey = procsKey;
    sel.innerHTML = procItems
      .map((p) => `<option value="${escapeHtml(p.value)}">${escapeHtml(p.label)}</option>`)
      .join("");
  }
  if (document.activeElement !== sel && sel.value !== wantTarget) {
    sel.value = wantTarget;
  }

  const wBanner = $("cap-watch-banner");
  const watchingOn = Boolean(cfg.watch_enabled);
  wBanner.classList.toggle("ok", watchingOn);
  $("cap-watch-banner-txt").textContent = watchingOn
    ? reading.status_text || "Watching screen..."
    : "Screen watcher paused · No screen data is being read.";

  applyRegionBoxPosition(cfg);

  const prevImg = $("cap-preview-img");
  const prevPh = $("cap-preview-placeholder");
  const regionBox = $("cap-region-box");
  if (reading.preview_data_url && watchingOn) {
    if (prevImg.dataset.lastSrc !== reading.preview_data_url) {
      prevImg.dataset.lastSrc = reading.preview_data_url;
      prevImg.src = reading.preview_data_url;
    }
    prevImg.classList.add("show");
    prevPh.classList.add("hide");
    regionBox.classList.add("hide");
  } else if (!watchingOn || !prevImg.dataset.lastSrc) {
    // Only show placeholder when watcher is off or no preview was ever received.
    // Keep the last preview visible between preview_interval updates to avoid flicker.
    prevImg.classList.remove("show");
    prevPh.classList.remove("hide");
    regionBox.classList.remove("hide");
    $("cap-ph-title").textContent = watchingOn ? "Waiting for capture" : "Capture is paused";
    $("cap-ph-sub").textContent = watchingOn
      ? "Open Geometry Dash to see live screen data."
      : "Resume watching to see live screen data.";
  }


  $("cap-status-txt").textContent = reading.status_text || (watchingOn ? "Waiting for Geometry Dash..." : "Screen watcher paused");
  $("cap-ocr-diag").textContent = reading.diagnostic || "Raw OCR: (waiting)";
  const pillCls = "pill " + (watchingOn ? "active" : "paused");
  if ($("cap-pill").className !== pillCls) $("cap-pill").className = pillCls;
  $("cap-pill-txt").textContent = watchingOn ? status.headline || "Watching" : "Paused";

  const activePreset =
    cfg.watch_mode === "custom_region" && cfg.custom_region && cfg.custom_region.preset
      ? cfg.custom_region.preset
      : cfg.watch_mode === "auto_window"
      ? "auto"
      : "";
  document.querySelectorAll("#cap-opts .opt").forEach((b) => {
    b.classList.toggle("on", b.dataset.preset === activePreset);
  });
  $("cap-region-desc").textContent = state.region_description || "Auto top 12%";

  // Settings
  document.querySelectorAll(".view input[data-num-key]").forEach((inp) => {
    if (document.activeElement === inp) return;
    const key = inp.dataset.numKey;
    const val = cfg[key];
    if (val !== undefined && val !== null && inp.value !== String(val)) {
      inp.value = String(val);
    }
  });
  document.querySelectorAll("button.toggle[data-bool-key]").forEach((tog) => {
    const key = tog.dataset.boolKey;
    tog.classList.toggle("on", Boolean(cfg[key]));
  });
  if (document.activeElement !== $("set-audio-mode") && $("set-audio-mode").value !== audioMode) {
    $("set-audio-mode").value = audioMode;
  }
  const fadeMode = cfg.fade_in_mode || "off";
  if (document.activeElement !== $("set-fade-mode") && $("set-fade-mode").value !== fadeMode) {
    $("set-fade-mode").value = fadeMode;
  }
  const rec = state.recording || { outputs: [], status: "" };
  const recSel = $("set-recording-output");
  if (document.activeElement !== recSel) {
    const wanted = cfg.recording_output_id || "";
    const sig = JSON.stringify(rec.outputs) + "|" + wanted;
    if (recSel.dataset.sig !== sig) {
      recSel.dataset.sig = sig;
      recSel.innerHTML =
        '<option value="">Choose...</option>' +
        rec.outputs
          .filter((o) => !o.default || o.id === wanted)
          .map((o) => `<option value="${escapeHtml(o.id)}">${escapeHtml(o.name)}</option>`)
          .join("");
      recSel.value = wanted;
    }
  }
  const mem = state.memory_reading || {};
  $("mem-warn").hidden = Boolean(mem.accepted);
  $("mem-accepted").hidden = !mem.accepted;
  $("mem-reads").classList.toggle("locked", !mem.accepted);
  document.querySelectorAll("#mem-reads button.toggle").forEach((tog) => { tog.disabled = !mem.accepted; });
  const verSel = $("mem-gd-version");
  const versions = mem.gd_versions || [];
  const verSig = versions.map((v) => v.id).join("|");
  if (verSel.dataset.sig !== verSig) {
    verSel.dataset.sig = verSig;
    verSel.innerHTML = versions
      .map((v) => `<option value="${escapeHtml(v.id)}">${escapeHtml(v.label)}</option>`)
      .join("");
  }
  if (document.activeElement !== verSel && mem.gd_version && verSel.value !== mem.gd_version) {
    verSel.value = mem.gd_version;
  }
  verSel.disabled = !mem.accepted;
  $("mem-detected").textContent = mem.detected || "";
  $("mem-pct-status").textContent = mem.percent_text || "";
  $("mem-level-status").textContent = mem.level_text || "";
  $("mem-opts").classList.toggle("locked", !mem.accepted);
  document.querySelectorAll("#mem-opts button.toggle").forEach((tog) => { tog.disabled = !mem.accepted; });
  document.querySelectorAll("#mem-opts select[data-select-key]").forEach((sel) => {
    sel.disabled = !mem.accepted;
    const want = String((state.cfg || {})[sel.dataset.selectKey] || "normal");
    if (document.activeElement !== sel && sel.value !== want) sel.value = want;
  });
  // Settings > Where GD Quiet reads from: the same settings as the Game memory tab.
  $("src-lock").hidden = Boolean(mem.accepted);
  document.querySelectorAll("#src-panel select[data-source-key]").forEach((sel) => {
    sel.disabled = !mem.accepted;
    // The fallback is its own setting; the others are only in use once memory is unlocked.
    const gated = sel.dataset.sourceKey !== "memory_screen_fallback";
    const on = (!gated || Boolean(mem.accepted)) && Boolean(cfg[sel.dataset.sourceKey]);
    const want = on ? sel.dataset.on : sel.dataset.off;
    if (document.activeElement !== sel && sel.value !== want) sel.value = want;
  });
  $("mem-rescan-btn").disabled = !mem.accepted;
  $("mem-report-btn").disabled = !mem.accepted;
  renderMemoryLive(mem);
  const listenSel = $("set-listening-output");
  if (document.activeElement !== listenSel) {
    const recId = cfg.recording_output_id || "";
    const current = (rec.outputs.find((o) => o.default) || {}).id || "";
    const lsig = JSON.stringify(rec.outputs) + "|" + recId;
    if (listenSel.dataset.sig !== lsig) {
      listenSel.dataset.sig = lsig;
      listenSel.innerHTML = rec.outputs
        .filter((o) => o.id !== recId || o.default)
        .map((o) => `<option value="${escapeHtml(o.id)}">${escapeHtml(o.name)}</option>`)
        .join("");
      listenSel.value = current;
    }
  }
  $("recording-status").textContent = rec.status || "";
  const gameMsg = $("game-audio-status");
  gameMsg.textContent = cfg.hide_game_audio
    ? (rec.game_status || (rec.game_hidden ? "On: Geometry Dash plays on your recording output." : ""))
    : "";
  gameMsg.classList.toggle("warn", Boolean(cfg.hide_game_audio && rec.game_status));
  $("recording-status").classList.toggle("warn", Boolean(rec.status) && !rec.status.startsWith("Ready"));
  $("rec-restore-name-btn").hidden = !rec.renamed;
  const recTest = state.recording_test;
  const recMsg = $("recording-test-msg");
  recMsg.textContent = recTest ? recTest.message : "";
  // The steps set up the recording output, which "Hear Geometry Dash only in recordings" uses too.
  $("rec-steps").hidden = !cfg.keep_audio_in_recordings && !cfg.hide_game_audio;
  recMsg.style.color =
    recTest && recTest.result === "pass" ? "var(--green)" : recTest && recTest.result === "fail" ? "var(--red, #ef4444)" : "";
  $("recording-test-btn").disabled = Boolean(recTest && recTest.result === "running");

  const obsBadge = $("obs-status-badge");
  obsBadge.classList.toggle("off", !obs.running);
  $("obs-status-txt").textContent = obs.status_text || (obs.running ? "Running locally" : "Stopped");
  if ($("obs-url-input").value !== (obs.url || "")) {
    $("obs-url-input").value = obs.url || "";
  }
  $("obs-toggle-btn").textContent = obs.running ? "Stop OBS overlay" : "Enable OBS overlay";
  $("config-path-box").textContent = state.config_path || "";
}

function jsKeyEventToSpec(e) {
  const modKeys = new Set(["Control", "Shift", "Alt", "Meta"]);
  if (modKeys.has(e.key)) return null;

  const mods = [];
  if (e.ctrlKey) mods.push("ctrl");
  if (e.shiftKey) mods.push("shift");
  if (e.altKey) mods.push("alt");

  // The Windows key can't be part of a GD Quiet hotkey: dropped, Win+K was saved
  // as plain K, which then fired on every K typed anywhere.
  if (e.metaKey) return null;

  const vk = e.keyCode || 0;
  if (!vk) return null;

  // The label names the key pressed, not the character Shift made of it
  // (Shift+1 read "Shift+!", but the key saved is 1).
  const CODE_LABELS = { Minus: "-", Equal: "=", BracketLeft: "[", BracketRight: "]", Backslash: "\\",
    Semicolon: ";", Quote: "'", Comma: ",", Period: ".", Slash: "/", Backquote: "`" };
  const code = e.code || "";
  let keyLabel = e.key;
  if (/^Key[A-Z]$/.test(code)) keyLabel = code.slice(3);
  else if (/^Digit\d$/.test(code)) keyLabel = code.slice(5);
  else if (/^Numpad\d$/.test(code)) keyLabel = "Num " + code.slice(6);
  else if (CODE_LABELS[code]) keyLabel = CODE_LABELS[code];
  else if (keyLabel === " ") keyLabel = "Space";
  else if (keyLabel.length === 1) keyLabel = keyLabel.toUpperCase();
  else if (/^F\d{1,2}$/i.test(keyLabel)) keyLabel = keyLabel.toUpperCase();

  const parts = [];
  if (mods.includes("ctrl")) parts.push("Ctrl");
  if (mods.includes("shift")) parts.push("Shift");
  if (mods.includes("alt")) parts.push("Alt");
  parts.push(keyLabel);

  return { modifiers: mods, vk: vk, label: parts.join("+") };
}

function startRecording(target) {
  recordingTarget = target;
  if (document.activeElement && typeof document.activeElement.blur === "function") {
    document.activeElement.blur();
  }
  if (target === "watch") {
    $("ov-record-hk").textContent = "Press keys...";
    $("ov-hk-kbd").textContent = "Press a key or combo...";
  } else if (target === "deafen") {
    $("deafen-record-btn").textContent = "Press keys...";
    $("deafen-hk-input").value = "Key or combo...";
  }
}

function stopRecording(restore) {
  recordingTarget = null;
  $("ov-record-hk").textContent = "Record";
  $("deafen-record-btn").textContent = "Record";
  if (restore && latestState) applyState(latestState);
}

// ---- Settings > Sidebar: which tabs show on the left ----
const SIDE_ALWAYS = ["overview", "settings"];

function sideHidden(cfg) {
  const list = Array.isArray(cfg.hidden_tabs) ? cfg.hidden_tabs : [];
  return new Set(list.filter((p) => typeof p === "string" && !SIDE_ALWAYS.includes(p)));
}

function renderSidebarTabs(cfg) {
  const hidden = sideHidden(cfg);
  const buttons = [...document.querySelectorAll("nav button[data-page]")];
  buttons.forEach((b) => b.classList.toggle("user-hidden", hidden.has(b.dataset.page)));
  const current = buttons.find((b) => b.classList.contains("on"));
  if (current && hidden.has(current.dataset.page)) showPage("overview");
  const box = $("side-tabs");
  const sig = JSON.stringify([...hidden].sort());
  if (box.dataset.sig === sig) return;
  box.dataset.sig = sig;
  box.textContent = "";
  buttons.filter((b) => !SIDE_ALWAYS.includes(b.dataset.page)).forEach((b) => {
    const page = b.dataset.page;
    const label = page === "apps" ? "Apps to mute" : (b.querySelector("span") || b).firstChild.textContent.trim();
    const row = document.createElement("div");
    row.className = "side-row" + (hidden.has(page) ? " off" : "");
    const text = document.createElement("div");
    const name = document.createElement("span");
    name.textContent = label;
    text.appendChild(name);
    if (page === "levels") {
      const note = document.createElement("span");
      note.className = "side-note";
      note.textContent = "Needs level detection on";
      text.appendChild(note);
    }
    const tog = document.createElement("button");
    tog.type = "button";
    tog.className = "toggle" + (hidden.has(page) ? "" : " on");
    tog.setAttribute("aria-label", `Show ${label} in the sidebar`);
    tog.addEventListener("click", async () => {
      const next = new Set(sideHidden((latestState && latestState.cfg) || {}));
      if (next.has(page)) next.delete(page); else next.add(page);
      tog.classList.toggle("on", !next.has(page));
      row.classList.toggle("off", next.has(page));
      await mutate((a) => a.set_setting("hidden_tabs", [...next]));
      flashSaved();
    });
    row.append(text, tog);
    box.appendChild(row);
  });
}
