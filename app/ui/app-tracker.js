// GD Quiet page script: Tracker tab (your levels in a Google Sheet).

let trackerTimer = null;
let trackerLast = null;

async function trackerCall(fn) {
  try {
    if (!api()) return;
    const t = await fn(api());
    if (t) renderTracker(t);
    if (api().get_state) applyState(await api().get_state(wantPreview(), true));
  } catch (_) {}
}

async function trackerLoop() {
  clearTimeout(trackerTimer);
  if (!$("view-tracker").classList.contains("on")) return;
  try {
    if (api() && api().get_tracker && !pageHidden()) renderTracker(await api().get_tracker());
  } catch (_) {}
  // Quicker while something's happening (signing in, making or syncing a sheet).
  trackerTimer = setTimeout(trackerLoop, trackerLast && (trackerLast.busy || trackerLast.signing_in) ? 700 : 3000);
}

function tkStep(box, n, title) {
  const head = hrEl("div", undefined, "tk-head");
  head.appendChild(hrEl("span", String(n), "step-n"));
  head.appendChild(hrEl("span", title));
  box.appendChild(head);
}

function tkRow() { return hrEl("div", undefined, "tk-row"); }

function tkInput(placeholder, label, value) {
  const i = hrEl("input", undefined, "inp");
  i.placeholder = placeholder;
  i.setAttribute("aria-label", label);
  if (value) i.value = value;
  return i;
}

function renderTracker(t) {
  trackerLast = t;
  const sig = JSON.stringify([t.configured, t.connected, t.signing_in, t.sheet, t.tabs, t.busy]);
  const google = $("tk-google"), sheet = $("tk-sheet"), sync = $("tk-sync");
  if (google.dataset.sig !== sig) {
    google.dataset.sig = sig;
    // 1. Google account
    google.textContent = "";
    tkStep(google, 1, "Connect Google");
    if (!t.configured) {
      google.appendChild(hrEl("span", "Google sign-in isn't set up in this version of GD Quiet yet.", "sub-desc"));
    } else if (t.signing_in) {
      google.appendChild(hrEl("span", "Finish signing in on Google's page (it opened in your browser).", "sub-desc"));
      google.appendChild(hrButton("Cancel", "btn ghost sm", () => trackerCall((a) => a.tracker_cancel_sign_in())));
    } else if (t.connected) {
      const row = tkRow();
      row.appendChild(hrEl("span", "Connected to your Google account.", "sub-desc"));
      row.appendChild(hrButton("Disconnect", "btn ghost sm", () => trackerCall((a) => a.tracker_disconnect_google())));
      google.appendChild(row);
    } else {
      google.appendChild(hrEl("span", "GD Quiet asks Google for permission to edit your spreadsheets, so it can fill in your levels.", "sub-desc"));
      google.appendChild(hrButton("Connect Google", "btn primary sm", () => trackerCall((a) => a.tracker_connect_google())));
    }

    // 2. The sheet
    sheet.textContent = "";
    tkStep(sheet, 2, "Pick your sheet");
    sheet.classList.toggle("off", !t.connected);
    if (!t.connected) {
      sheet.appendChild(hrEl("span", "Connect Google first.", "sub-desc"));
    } else if (t.sheet.id) {
      const row = tkRow();
      row.appendChild(hrEl("span", `${t.sheet.title || "Your sheet"}${t.sheet.tab ? `, tab "${t.sheet.tab}"` : ""}`, "tk-sheet-name"));
      row.appendChild(hrButton("Open", "btn ghost sm", () => trackerCall((a) => a.tracker_open_sheet())));
      row.appendChild(hrButton("Use a different sheet", "btn ghost sm", () => trackerCall((a) => a.tracker_forget_sheet())));
      sheet.appendChild(row);
      if ((t.tabs || []).length > 1) {
        const wrap = hrEl("div", undefined, "select-sm");
        const sel = hrEl("select", undefined, "inp");
        sel.setAttribute("aria-label", "Tab");
        t.tabs.forEach((name) => { const o = hrEl("option", name); o.value = name; o.selected = name === t.sheet.tab; sel.appendChild(o); });
        sel.addEventListener("change", () => trackerCall((a) => a.tracker_pick_tab(sel.value)));
        wrap.appendChild(sel);
        const r2 = tkRow();
        r2.appendChild(hrEl("span", "Tab:", "sub-desc"));
        r2.appendChild(wrap);
        sheet.appendChild(r2);
      }
    } else {
      sheet.appendChild(hrEl("span", "Make a new sheet from the GD Quiet template (Level, Best from 0, StartPOS best, Attempts, Difficulty, Status and Rated, with its formulas and colors):", "sub-desc"));
      const r1 = tkRow();
      const name = tkInput("GD Quiet levels", "New sheet's name");
      r1.appendChild(name);
      const make = hrButton(t.busy === "Making your sheet" ? "Making..." : "Make sheet", "btn primary sm",
        () => trackerCall((a) => a.tracker_create_sheet(name.value)));
      make.disabled = !!t.busy;
      r1.appendChild(make);
      sheet.appendChild(r1);
      sheet.appendChild(hrEl("span", "Or connect a sheet you already have (it needs a \"Level\" column in its first row):", "sub-desc"));
      const r2 = tkRow();
      const link = tkInput("https://docs.google.com/spreadsheets/d/...", "Link to your sheet");
      r2.appendChild(link);
      const use = hrButton(t.busy === "Connecting the sheet" ? "Connecting..." : "Connect", "btn sm",
        () => { const v = link.value; trackerCall((a) => a.tracker_use_sheet(v, "")); });
      use.disabled = !!t.busy;
      r2.appendChild(use);
      sheet.appendChild(r2);
    }

    // 3. Sync
    sync.textContent = "";
    tkStep(sync, 3, "Sync");
    const ready = t.connected && t.sheet.id;
    sync.classList.toggle("off", !ready);
    const row = tkRow();
    const now = hrButton(t.busy === "Syncing" ? "Syncing..." : "Sync now", "btn primary sm", () => trackerCall((a) => a.tracker_sync_now()));
    now.disabled = !ready || !!t.busy;
    const check = hrButton(t.busy === "Checking" ? "Checking..." : "Check what would change", "btn ghost sm", () => trackerCall((a) => a.tracker_preview()));
    check.disabled = !ready || !!t.busy;
    row.append(now, check);
    sync.appendChild(row);
    sync.appendChild(hrEl("span", "", "sub-desc tk-last"));
  }
  const last = sync.querySelector(".tk-last");
  if (last) {
    last.textContent = `${t.levels_wanted} of your ${t.levels_total} saved levels would get a row.`
      + (t.last_sync ? ` Last synced ${timeAgo(t.last_sync)}.` : "");
  }
  $("tk-status").textContent = t.busy ? `${t.busy}...` : (t.status || "");
  if (document.activeElement !== $("tk-add")) $("tk-add").value = t.add;
  if (document.activeElement !== $("tk-when")) $("tk-when").value = t.when;

  const list = $("tk-changes");
  const csig = JSON.stringify(t.changes);
  if (list.dataset.sig !== csig) {
    list.dataset.sig = csig;
    list.textContent = "";
    if (!(t.changes || []).length) list.appendChild(hrEl("div", "Changes GD Quiet makes to your sheet show here.", "hr-empty"));
    (t.changes || []).slice().reverse().forEach((c) => {
      const r = hrEl("div", undefined, "tk-change");
      r.appendChild(hrEl("span", `Row ${c.row}`, "r"));
      r.appendChild(hrEl("span", c.level, "n"));
      r.appendChild(hrEl("span", c.what.join(", "), "w"));
      list.appendChild(r);
    });
  }
}

function trackerBind() {
  $("tk-add").addEventListener("change", (e) => trackerCall(async (a) => { await a.set_setting("tracker_add", e.target.value); flashSaved(); return a.get_tracker(); }));
  $("tk-when").addEventListener("change", (e) => trackerCall(async (a) => { await a.set_setting("tracker_when", e.target.value); flashSaved(); return a.get_tracker(); }));
}
