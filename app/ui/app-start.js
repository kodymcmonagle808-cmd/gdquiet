// GD Quiet page script: Starts the page once pywebview is ready (loaded last).

window.addEventListener("pywebviewready", async () => {
  bindEvents();
  heartBind();
  trackerBind();
  rulesBind();
  try {
    if (api()) {
      applyState(await api().get_state(wantPreview(), true));
    }
  } catch (_) {}
  // Shown and filled in: the window takes its real title, which is what the
  // launcher waits for before its progress bar finishes.
  try {
    if (api() && api().ui_ready) api().ui_ready();
  } catch (_) {}
  pollLoop();
  liveLoop();
  loadDifficultyIcons();
});
