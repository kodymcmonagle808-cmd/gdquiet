// GD Quiet page script: What every button, switch and field does.

function bindEvents() {
  mixBind();

  // Titlebar controls
  $("win-min").addEventListener("click", () => api() && api().window_minimize());
  $("win-max").addEventListener("click", () => api() && api().window_toggle_maximize());
  $("win-close").addEventListener("click", () => api() && api().window_close());

  // Sidebar nav & Overview quick links
  document.querySelectorAll("nav button[data-page]").forEach((btn) => {
    btn.addEventListener("click", () => showPage(btn.dataset.page));
  });
  document.querySelectorAll("[data-nav]").forEach((btn) => {
    btn.addEventListener("click", () => showPage(btn.dataset.nav));
  });

  // Slider drag tracking so polls never snap the thumb back while dragging
  const releaseSlider = () => {
    activeSlider = null;
  };
  window.addEventListener("pointerup", releaseSlider);
  window.addEventListener("mouseup", releaseSlider);
  window.addEventListener("touchend", releaseSlider);

  [$("ov-threshold")].forEach((slider) => {
    if (!slider) return;
    const startDrag = () => {
      activeSlider = slider;
    };
    slider.addEventListener("pointerdown", startDrag);
    slider.addEventListener("mousedown", startDrag);
    slider.addEventListener("touchstart", startDrag);
  });

  // Sidebar controls
  $("sidebar-watch-btn").addEventListener("click", async () => {
    await mutate((a) => a.toggle_watching());
    flashSaved();
  });
  $("sidebar-restore-btn").addEventListener("click", async () => {
    await mutate((a) => a.force_restore_all());
  });
  $("sidebar-update-btn").addEventListener("click", async () => {
    await mutate((a) => a.check_or_install_update());
  });

  // Banners
  $("update-banner-install").addEventListener("click", async () => {
    await mutate((a) => a.install_pending_update());
  });
  $("update-banner-later").addEventListener("click", async () => {
    await mutate((a) => a.dismiss_update_banner());
  });
  $("downgrade-banner-btn").addEventListener("click", async () => {
    await mutate((a) => a.downgrade_to_stable());
  });
  $("downgrade-banner-later").addEventListener("click", async () => {
    await mutate((a) => a.dismiss_downgrade_banner());
  });
  // Discord account
  $("acct-signin-btn").addEventListener("click", async () => {
    const waiting = latestState && latestState.account && latestState.account.status === "waiting";
    await mutate((a) => (waiting ? a.discord_cancel_sign_in() : a.discord_sign_in()));
  });
  $("acct-signout-btn").addEventListener("click", async () => {
    await mutate((a) => a.discord_sign_out());
  });
  $("acct-avatar").addEventListener("error", () => {
    $("acct-avatar").hidden = true;
  });

  // Eclipse level-name label box
  $("lvl-drag-btn").addEventListener("click", async () => {
    await mutate((a) => a.pick_region_now("level"));
    flashSaved();
  });
  $("lvl-delay-btn").addEventListener("click", async () => {
    const btn = $("lvl-delay-btn");
    btn.disabled = true;
    for (let s = 3; s >= 1; s--) {
      btn.textContent = `Picking in ${s}s...`;
      await new Promise((r) => setTimeout(r, 1000));
    }
    btn.textContent = "Pick with 3s delay";
    btn.disabled = false;
    await mutate((a) => a.pick_region_now("level"));
    flashSaved();
  });
  $("lvl-find-btn").addEventListener("click", async () => {
    // Give the user time to switch to Geometry Dash and start playing.
    const btn = $("lvl-find-btn");
    btn.disabled = true;
    for (let s = 5; s >= 1; s--) {
      btn.textContent = `Switch to GD and play... ${s}`;
      await new Promise((r) => setTimeout(r, 1000));
    }
    btn.textContent = "Looking...";
    try {
      await mutate((a) => a.find_label_box());
      flashSaved();
    } finally {
      btn.textContent = "Find automatically";
      btn.disabled = false;
    }
  });
  $("lvl-reset-btn").addEventListener("click", async () => {
    await mutate((a) => a.reset_level_region());
    flashSaved();
  });

  $("copy-diag-btn").addEventListener("click", async () => {
    const btn = $("copy-diag-btn");
    if (!api()) return;
    btn.disabled = true;
    try {
      const text = await api().get_diagnostics();
      const copied = await copyText(text);
      btn.textContent = copied ? "Copied - paste it to report a problem" : "Couldn't copy";
    } finally {
      btn.disabled = false;
      setTimeout(() => (btn.textContent = "Copy diagnostics"), 2600);
    }
  });
  $("send-report-btn").addEventListener("click", async () => {
    const btn = $("send-report-btn");
    const status = $("report-status");
    if (!api() || !api().send_report) return;
    btn.disabled = true;
    status.classList.remove("ok");
    status.textContent = "Sending...";
    try {
      const res = await api().send_report($("report-kind").value, $("report-note").value);
      status.textContent = res.message || "";
      status.classList.toggle("ok", Boolean(res.ok));
      if (res.ok) $("report-note").value = "";
    } catch (_) {
      status.textContent = "Couldn't send the report. Use Copy diagnostics instead.";
    } finally {
      btn.disabled = false;
    }
  });
  $("lvl-dedupe-btn").addEventListener("click", async () => {
    await mutate((a) => a.clean_up_duplicate_levels());
    flashSaved();
  });
  $("lvl-sync-btn").addEventListener("click", async () => {
    await mutate((a) => a.sync_levels_now());
  });
  $("lvl-test-btn").addEventListener("click", async () => {
    const btn = $("lvl-test-btn");
    btn.disabled = true;
    btn.textContent = "Testing…";
    try {
      await mutate((a) => a.test_level_detection());
    } finally {
      btn.disabled = false;
      btn.textContent = "Test detection";
    }
  });

  // Levels list
  $("lvl-add-form").addEventListener("submit", async (e) => {
    e.preventDefault();
    const name = $("lvl-add-name").value.trim();
    if (!name) {
      $("lvl-add-name").focus();
      return;
    }
    const pct = $("lvl-add-threshold").value.trim();
    const levelId = $("lvl-add-id").value.trim();
    await mutate((a) => a.add_level(name, pct === "" ? null : pct, levelId === "" ? null : levelId));
    $("lvl-add-name").value = "";
    $("lvl-add-id").value = "";
    $("lvl-add-threshold").value = "";
    flashSaved();
  });
  $("lvl-search").addEventListener("input", () => {
    if (latestState) renderLevels(latestState.levels || []);
  });
  $("lvl-sort").addEventListener("change", async (e) => {
    if (latestState) renderLevels(latestState.levels || []);
    await mutate((a) => a.set_setting("levels_sort", e.target.value));
  });
  const levelList = $("lvl-list");
  levelList.addEventListener("click", async (e) => {
    const picker = e.target.closest(".lvl-apps");
    if (picker) {
      const key = picker.dataset.key;
      if (e.target.closest("[data-apps-save]")) {
        const apps = [...appsDraft];
        editingAppsKey = null;
        await mutate((a) => a.set_level_apps(key, apps));
        flashSaved();
      } else if (e.target.closest("[data-apps-clear]")) {
        editingAppsKey = null;
        await mutate((a) => a.set_level_apps(key, null));
        flashSaved();
      } else if (e.target.closest("[data-apps-cancel]")) {
        editingAppsKey = null;
        if (latestState) renderLevels(latestState.levels || []);
      }
      return;
    }
    const row = e.target.closest(".lvl-row");
    if (!row) return;
    const key = row.dataset.key;
    if (e.target.closest("[data-level-group]")) {
      if (openGroups.has(key)) openGroups.delete(key);
      else openGroups.add(key);
      try {
        localStorage.setItem("gdq-open-startpos", JSON.stringify([...openGroups]));
      } catch (_) {}
      if (latestState) renderLevels(latestState.levels || []);
      return;
    }
    if (e.target.closest("[data-level-apps]")) {
      if (editingAppsKey === key) {
        editingAppsKey = null;
      } else {
        const level = ((latestState && latestState.levels) || []).find((l) => l.key === key);
        editingAppsKey = key;
        appsDraft = new Set(((level && level.apps) || []).map((a) => a.toLowerCase()));
      }
      document.activeElement && document.activeElement.blur();
      if (latestState) renderLevels(latestState.levels || []);
      return;
    }
    if (e.target.closest("[data-level-fav]")) {
      const btn = e.target.closest("[data-level-fav]");
      const next = !btn.classList.contains("on");
      btn.classList.toggle("on", next);
      await mutate((a) => a.set_level_favorite(key, next));
      flashSaved();
      return;
    }
    if (e.target.closest("[data-level-toggle]")) {
      const tog = e.target.closest("[data-level-toggle]");
      const next = !tog.classList.contains("on");
      tog.classList.toggle("on", next);
      await mutate((a) => a.set_level_enabled(key, next));
      flashSaved();
    } else if (e.target.closest("[data-level-reset]")) {
      if (armedResetKey === key) {
        armedResetKey = null;
        clearTimeout(armedResetTimer);
        await mutate((a) => a.reset_level_stats(key));
        flashSaved();
      } else {
        armedResetKey = key;
        clearTimeout(armedResetTimer);
        armedResetTimer = setTimeout(() => {
          armedResetKey = null;
          if (latestState) renderLevels(latestState.levels || []);
        }, 3000);
        if (latestState) renderLevels(latestState.levels || []);
      }
    } else if (e.target.closest("[data-level-delete]")) {
      if (armedDeleteKey === key) {
        armedDeleteKey = null;
        clearTimeout(armedDeleteTimer);
        await mutate((a) => a.delete_level(key));
        flashSaved();
      } else {
        armedDeleteKey = key;
        clearTimeout(armedDeleteTimer);
        armedDeleteTimer = setTimeout(() => {
          armedDeleteKey = null;
          if (latestState) renderLevels(latestState.levels || []);
        }, 3000);
        if (latestState) renderLevels(latestState.levels || []);
      }
    }
  });
  const saveLevelThreshold = async (inp) => {
    const row = inp.closest(".lvl-row");
    if (!row) return;
    await mutate((a) => a.set_level_threshold(row.dataset.key, inp.value));
    flashSaved();
  };
  levelList.addEventListener("change", (e) => {
    if (e.target.matches("[data-app-proc]")) {
      const proc = e.target.dataset.appProc;
      if (e.target.checked) appsDraft.add(proc);
      else appsDraft.delete(proc);
      return;
    }
    if (e.target.matches("[data-level-parent]")) {
      const row = e.target.closest(".lvl-row");
      if (row) mutate((a) => a.set_level_parent(row.dataset.key, e.target.value)).then(flashSaved);
      return;
    }
    if (e.target.matches("[data-level-threshold]")) saveLevelThreshold(e.target);
    if (e.target.matches("[data-level-until]")) {
      const row = e.target.closest(".lvl-row");
      if (row) mutate((a) => a.set_level_mute_until(row.dataset.key, e.target.value)).then(flashSaved);
    }
  });
  levelList.addEventListener("keydown", (e) => {
    if (e.key === "Enter" && e.target.matches("[data-level-threshold], [data-level-until]")) e.target.blur();
  });
  $("lvl-chips").addEventListener("click", async (e) => {
    const btn = e.target.closest("[data-level-filter]");
    if (!btn) return;
    // Only the chosen filter changes here: savedLevelFilter keeps tracking the saved
    // setting, or the render below took the old saved value as a change made elsewhere
    // and put the filter back (and then saved that, so the chips never worked).
    const chosen = btn.dataset.levelFilter;
    levelFilter = chosen;
    if (latestState) renderLevels(latestState.levels || []);
    await mutate((a) => a.set_setting("levels_filter", chosen));
  });

  // Overview threshold & controls
  $("ov-threshold").addEventListener("input", (e) => {
    const val = e.target.value;
    e.target.style.setProperty("--fill", val + "%");
    $("ov-pct-input").value = val;
    $("watcher-thresh").textContent = `${
        latestState && latestState.cfg && latestState.cfg.audio_mode === "duck" ? "Ducks at" : "Mutes past"
      } ${val}%`;
    $("test-thresh-line").style.bottom = val + "%";
    $("test-thresh-lbl").textContent = `${val}% threshold`;
  });
  $("ov-threshold").addEventListener("change", async (e) => {
    activeSlider = null;
    await mutate((a) => a.set_threshold(Number(e.target.value)));
    flashSaved();
  });
  const commitOvPct = async () => {
    const raw = $("ov-pct-input").value;
    const val = parseFloat(raw);
    // Not a number: sent anyway so GD Quiet says so (it did nothing before, silently).
    await mutate((a) => a.set_threshold(Number.isNaN(val) ? raw : val));
    if (!Number.isNaN(val)) flashSaved();
  };
  $("ov-apply-btn").addEventListener("click", commitOvPct);
  $("ov-pct-input").addEventListener("keydown", (e) => {
    if (e.key === "Enter") commitOvPct();
  });

  $("ov-unmute100-tog").addEventListener("click", async () => {
    const next = !$("ov-unmute100-tog").classList.contains("on");
    $("ov-unmute100-tog").classList.toggle("on", next);
    await mutate((a) => a.set_setting("unmute_at_100", next));
    flashSaved();
  });
  $("ov-record-hk").addEventListener("click", () => {
    if (recordingTarget === "watch") stopRecording(true);
    else startRecording("watch");
  });
  $("ov-clear-hk").addEventListener("click", async () => {
    stopRecording(false);
    await mutate((a) => a.clear_watch_hotkey());
    flashSaved();
  });
  $("ov-save-setup").addEventListener("click", async () => {
    await mutate((a) => a.save_setup());
    flashSaved();
  });
  $("ov-pick-spot").addEventListener("click", async () => {
    await mutate((a) => a.pick_region_now());
  });
  $("test-toggle-btn").addEventListener("click", async () => {
    await mutate((a) => a.toggle_screen_test());
  });

  // Apps (delegated click listener so rows never drop clicks!)
  $("apps-list-body").addEventListener("click", async (e) => {
    const row = e.target.closest(".trow");
    if (!row) return;
    const proc = row.dataset.proc;
    if (!proc) return;
    const actBtn = row.querySelector(".act");
    const nextOn = !row.classList.contains("is-selected");
    row.classList.toggle("is-selected", nextOn);
    if (actBtn) {
      actBtn.classList.toggle("on", nextOn);
      const mode = latestState && latestState.cfg && latestState.cfg.audio_mode === "duck" ? "duck" : "mute";
      actBtn.textContent = nextOn ? (mode === "duck" ? "Will duck" : "Will mute") : "Select";
    }
    await mutate((a) => a.toggle_app(proc));
    flashSaved();
  });

  $("apps-search").addEventListener("input", () => latestState && renderApps(latestState));
  $("apps-bg-check").addEventListener("change", async (e) => {
    const checked = e.target.checked;
    await mutate((a) => a.set_setting("show_background_audio", checked));
    flashSaved();
  });
  $("apps-refresh-btn").addEventListener("click", async () => {
    await mutate((a) => a.refresh_windows());
  });
  $("apps-clear-btn").addEventListener("click", async () => {
    await mutate((a) => a.clear_selected_apps());
    flashSaved();
  });

  // Discord auto-deafen
  $("deafen-toggle").addEventListener("click", async () => {
    const next = !$("deafen-toggle").classList.contains("on");
    $("deafen-toggle").classList.toggle("on", next);
    await mutate((a) => a.set_setting("auto_deafen", next));
    flashSaved();
  });
  $("deafen-record-btn").addEventListener("click", () => {
    if (recordingTarget === "deafen") stopRecording(true);
    else startRecording("deafen");
  });
  $("deafen-test-btn").addEventListener("click", async () => {
    await mutate((a) => a.test_deafen_hotkey());
  });
  $("deafen-clear-btn").addEventListener("click", async () => {
    stopRecording(false);
    await mutate((a) => a.clear_deafen_hotkey());
    flashSaved();
  });

  const showGuideTab = (tab) => {
    const isFixes = tab === "fixes";
    $("guide-tab-steps").classList.toggle("on", !isFixes);
    $("guide-tab-fixes").classList.toggle("on", isFixes);
    $("guide-steps").classList.toggle("off", isFixes);
    $("guide-fixes").classList.toggle("on", isFixes);
  };
  $("guide-tab-steps").addEventListener("click", () => showGuideTab("steps"));
  $("guide-tab-fixes").addEventListener("click", () => showGuideTab("fixes"));
  $("deafen-trouble-btn").addEventListener("click", () => showGuideTab("fixes"));

  // Screen capture
  $("cap-target-select").addEventListener("change", async (e) => {
    const val = e.target.value;
    await mutate((a) => a.set_target_process(val));
    flashSaved();
  });
  $("cap-refresh-btn").addEventListener("click", async () => {
    await mutate((a) => a.refresh_target_windows());
  });
  document.querySelectorAll("#cap-opts .opt").forEach((btn) => {
    btn.addEventListener("click", async () => {
      document.querySelectorAll("#cap-opts .opt").forEach((o) => o.classList.remove("on"));
      btn.classList.add("on");
      await mutate((a) => a.set_region_preset(btn.dataset.preset));
      flashSaved();
    });
  });
  $("cap-drag-btn").addEventListener("click", async () => {
    await mutate((a) => a.pick_region_now());
  });
  $("cap-delay-btn").addEventListener("click", async () => {
    const btn = $("cap-delay-btn");
    btn.disabled = true;
    for (let s = 3; s >= 1; s--) {
      btn.textContent = `Picking in ${s}s...`;
      await new Promise((r) => setTimeout(r, 1000));
    }
    btn.textContent = "Pick with 3s delay";
    btn.disabled = false;
    await mutate((a) => a.pick_region_now());
  });

  // Settings
  document.querySelectorAll(".view button.apply[data-apply-key]").forEach((btn) => {
    btn.addEventListener("click", async () => {
      const key = btn.dataset.applyKey;
      const inp = document.querySelector(`.view input[data-num-key="${key}"]`);
      if (!inp) return;
      const val = parseFloat(inp.value);
      // Not a number: send it anyway, so GD Quiet says "That needs to be a number."
      await mutate((a) => a.set_setting(key, Number.isNaN(val) ? inp.value : val));
      if (!Number.isNaN(val)) flashSaved();
    });
  });
  document.querySelectorAll(".view input[data-num-key]").forEach((inp) => {
    inp.addEventListener("keydown", async (e) => {
      if (e.key !== "Enter") return;
      const val = parseFloat(inp.value);
      await mutate((a) => a.set_setting(inp.dataset.numKey, Number.isNaN(val) ? inp.value : val));
      if (!Number.isNaN(val)) flashSaved();
    });
  });
  document.querySelectorAll("button.toggle[data-bool-key]").forEach((tog) => {
    tog.addEventListener("click", async () => {
      const key = tog.dataset.boolKey;
      const next = !tog.classList.contains("on");
      tog.classList.toggle("on", next);
      await mutate((a) => a.set_setting(key, next));
      flashSaved();
    });
  });
  // Starting % by difficulty: save when a box loses focus or Enter is pressed.
  const saveDiffPct = async (inp) => {
    await mutate((a) => a.set_difficulty_start_pct(inp.dataset.diffKey, inp.value.trim()));
    flashSaved();
  };
  $("set-diff-pcts").addEventListener("change", (e) => {
    if (e.target.matches("input[data-diff-key]")) saveDiffPct(e.target);
  });
  $("set-diff-pcts").addEventListener("keydown", (e) => {
    if (e.key === "Enter" && e.target.matches("input[data-diff-key]")) e.target.blur();
  });
  $("death-level").addEventListener("change", (e) => {
    deathKey = e.target.value;
    deathLoop();
  });
  $("death-use-btn").addEventListener("click", async () => {
    if (!deathData || !deathData.summary || deathData.summary.suggested === null) return;
    await mutate((a) => a.set_level_threshold(deathData.key, deathData.summary.suggested));
    flashSaved();
    deathLoop();
  });
  // The disarm timers are cleared on confirm: a timer left from an earlier arm
  // disarmed the next one early, so its confirm click only armed it again.
  let deathClearArmed = false;
  let deathClearTimer = null;
  $("death-clear-btn").addEventListener("click", async () => {
    const btn = $("death-clear-btn");
    clearTimeout(deathClearTimer);
    if (!deathClearArmed) {
      deathClearArmed = true;
      btn.textContent = "Click again to clear";
      deathClearTimer = setTimeout(() => {
        deathClearArmed = false;
        btn.textContent = "Clear deaths";
      }, 3000);
      return;
    }
    deathClearArmed = false;
    btn.textContent = "Clear deaths";
    if (deathData && deathData.key) {
      try {
        renderDeaths(await api().reset_deaths(deathData.key));
      } catch (_) {}
    }
  });
  let perfResetArmed = false;
  let perfResetTimer = null;
  $("perf-reset-btn").addEventListener("click", async () => {
    const btn = $("perf-reset-btn");
    clearTimeout(perfResetTimer);
    if (!perfResetArmed) {
      perfResetArmed = true;
      btn.textContent = "Click again to reset";
      perfResetTimer = setTimeout(() => {
        perfResetArmed = false;
        btn.textContent = "Reset stats";
      }, 3000);
      return;
    }
    perfResetArmed = false;
    btn.textContent = "Reset stats";
    try {
      renderPerformance(await api().reset_performance());
    } catch (_) {}
  });
  $("mem-gd-version").addEventListener("change", async (e) => {
    await mutate((a) => a.set_setting("memory_gd_version", e.target.value));
    flashSaved();
  });
  document.querySelectorAll("#mem-opts select[data-select-key]").forEach((sel) => {
    sel.addEventListener("change", async () => {
      await mutate((a) => a.set_setting(sel.dataset.selectKey, sel.value));
      flashSaved();
    });
  });
  document.querySelectorAll("#src-panel select[data-source-key]").forEach((sel) => {
    sel.addEventListener("change", async () => {
      await mutate((a) => a.set_setting(sel.dataset.sourceKey, sel.value === sel.dataset.on));
      flashSaved();
    });
  });
  $("src-open-memory").addEventListener("click", () => showPage("memory"));
  $("release-stuck-btn").addEventListener("click", async () => {
    await mutate((a) => a.release_stuck_apps());
  });
  $("mem-rescan-btn").addEventListener("click", async () => {
    await mutate((a) => a.rescan_memory());
  });
  $("mem-report-btn").addEventListener("click", async () => {
    const btn = $("mem-report-btn");
    if (!api()) return;
    btn.disabled = true;
    try {
      const text = await api().get_memory_report();
      const copied = await copyText(text);
      btn.textContent = copied ? "Copied" : "Couldn't copy";
    } finally {
      btn.disabled = false;
      setTimeout(() => (btn.textContent = "Copy memory report"), 2600);
    }
  });
  $("mem-ack").addEventListener("change", () => {
    $("mem-accept-btn").disabled = !$("mem-ack").checked;
  });
  $("mem-accept-btn").addEventListener("click", async () => {
    if (!$("mem-ack").checked) return;
    await mutate((a) => a.accept_memory_reading());
    flashSaved();
  });
  $("mem-withdraw-btn").addEventListener("click", async () => {
    $("mem-ack").checked = false;
    $("mem-accept-btn").disabled = true;
    await mutate((a) => a.withdraw_memory_reading());
    flashSaved();
  });
  $("set-apply-listening-output").addEventListener("click", async () => {
    await mutate((a) => a.set_listening_output($("set-listening-output").value));
    flashSaved();
  });
  $("rec-name-btn").addEventListener("click", async () => {
    const id = $("set-recording-output").value;
    await mutate((a) => a.name_recording_output(id));
    flashSaved();
  });
  $("rec-restore-name-btn").addEventListener("click", async () => {
    await mutate((a) => a.restore_recording_output_name());
    flashSaved();
  });
  $("set-apply-recording-output").addEventListener("click", async () => {
    await mutate((a) => a.set_setting("recording_output_id", $("set-recording-output").value || null));
    flashSaved();
  });
  $("recording-test-btn").addEventListener("click", async () => {
    await mutate((a) => a.run_recording_test());
  });
  $("set-apply-audio-mode").addEventListener("click", async () => {
    await mutate((a) => a.set_setting("audio_mode", $("set-audio-mode").value));
    flashSaved();
  });
  $("set-audio-mode").addEventListener("change", async (e) => {
    await mutate((a) => a.set_setting("audio_mode", e.target.value));
    flashSaved();
  });
  $("set-apply-fade-mode").addEventListener("click", async () => {
    await mutate((a) => a.set_setting("fade_in_mode", $("set-fade-mode").value));
    flashSaved();
  });
  $("set-fade-mode").addEventListener("change", async (e) => {
    await mutate((a) => a.set_setting("fade_in_mode", e.target.value));
    flashSaved();
  });

  $("obs-copy-btn").addEventListener("click", async () => {
    const inp = $("obs-url-input");
    const copied = Boolean(inp.value) && (await copyText(inp.value));
    if (copied) await mutate((a) => a.copy_obs_url());
    $("obs-copy-btn").textContent = copied ? "Copied" : "Couldn't copy";
    setTimeout(() => ($("obs-copy-btn").textContent = "Copy URL"), 1400);
  });
  $("obs-toggle-btn").addEventListener("click", async () => {
    await mutate((a) => a.toggle_obs_overlay());
    flashSaved();
  });
  $("obs-preview-btn").addEventListener("click", () => {
    api() && api().preview_obs_overlay();
  });
  $("settings-check-updates-btn").addEventListener("click", async () => {
    await mutate((a) => a.check_or_install_update());
  });
  $("settings-downgrade-btn").addEventListener("click", async () => {
    await mutate((a) => a.downgrade_to_stable());
  });
  $("open-config-btn").addEventListener("click", () => {
    api() && api().open_config_folder();
  });
  $("reset-defaults-btn").addEventListener("click", async () => {
    const btn = $("reset-defaults-btn");
    if (!resetArmed) {
      resetArmed = true;
      btn.textContent = "Confirm reset?";
      clearTimeout(resetTimer);
      resetTimer = setTimeout(() => {
        resetArmed = false;
        btn.textContent = "Reset to defaults";
      }, 4000);
      return;
    }
    resetArmed = false;
    clearTimeout(resetTimer);
    btn.textContent = "Reset to defaults";
    await mutate((a) => a.reset_defaults());
    flashSaved();
  });

  // Global hotkey capture listener (capture phase so focused buttons or F5 never interfere)
  window.addEventListener(
    "keydown",
    async (e) => {
      if (recordingTarget) {
        e.preventDefault();
        e.stopPropagation();
        if (e.key === "Escape") {
          stopRecording(true);
          return;
        }
        const spec = jsKeyEventToSpec(e);
        if (!spec) return;
        const target = recordingTarget;
        stopRecording(false);
        if (target === "watch") {
          await mutate((a) => a.set_watch_hotkey(spec));
        } else {
          await mutate((a) => a.set_deafen_hotkey(spec));
        }
        flashSaved();
        return;
      }
      if (e.key === "F5" || (e.ctrlKey && (e.key === "r" || e.key === "R"))) {
        e.preventDefault();
      }
    },
    true
  );
}
