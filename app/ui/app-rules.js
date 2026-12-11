// GD Quiet page script: Rules tab ("when / if / do" rules, like Shortcuts on an iPhone).
// A rule is edited as blocks or as code (app_rules.py and rules.py do the rest).
// Everything here is built with createElement and textContent: rule text never becomes HTML.

let rulesTimer = null;
let rulesLast = null;        // the last get_rules answer
let ruleDraft = null;        // the rule being edited (a copy), or null
let ruleMode = "blocks";     // "blocks" | "code"
let ruleFocus = null;        // the last text box typed in (Variables are put there)
let ruleDeleteArmed = "";    // the rule whose Delete was clicked once
let ruleDeleteTimer = null;

const RULE_CHEVRON = '<svg viewBox="0 0 16 16" fill="none" stroke="currentColor" stroke-width="1.6" stroke-linecap="round"><path d="M4 6l4 4 4-4"/></svg>';

const RULE_EXAMPLES = [
  {
    label: "Focus on demons",
    rule: {
      name: "Focus on demons", when: { event: "percent_reaches", value: 50 }, match: "all",
      if: [{ var: "level.difficulty", op: "contains", value: "demon" }],
      do: [{ do: "deafen" }, { do: "alert", text: "Locked in on {level.name}" }], else: [],
    },
  },
  {
    label: "Celebrate a new best",
    rule: {
      name: "Celebrate a new best", when: { event: "new_best" }, match: "all", if: [],
      do: [{ do: "sound", sound: "best" }, { do: "alert", text: "New best: {event.percent}% on {level.name}!" }], else: [],
    },
  },
  {
    label: "Breathe",
    rule: {
      name: "Breathe", when: { event: "heart_above", value: 150 }, match: "all", if: [{ var: "in_level", op: "==", value: true }],
      do: [{ do: "alert", text: "Breathe: {heart.bpm} BPM" }], else: [],
    },
  },
  {
    label: "Pause music in a level",
    rule: {
      name: "Pause music in a level", when: { event: "level_starts" }, match: "all", if: [],
      do: [{ do: "pause_music", app: "" }], else: [],
    },
  },
];

async function rulesCall(fn) {
  try {
    if (!api()) return null;
    const d = await fn(api());
    if (d) renderRules(d);
    return d;
  } catch (_) {
    return null;
  }
}

async function rulesLoop() {
  clearTimeout(rulesTimer);
  if (!$("view-rules").classList.contains("on")) return;
  try {
    if (api() && api().get_rules && !pageHidden()) renderRules(await api().get_rules());
  } catch (_) {}
  rulesTimer = setTimeout(rulesLoop, pageHidden() ? 3000 : 1000);
}

function rlSelect(options, value, aria, onChange) {
  const wrap = hrEl("div", undefined, "select-sm");
  const sel = hrEl("select", undefined, "inp");
  sel.setAttribute("aria-label", aria);
  options.forEach(([v, label]) => {
    const o = document.createElement("option");
    o.value = v;
    o.textContent = label;
    sel.appendChild(o);
  });
  sel.value = value;
  if (sel.value !== value && options.length) sel.value = options[0][0];
  sel.addEventListener("change", () => onChange(sel.value));
  wrap.appendChild(sel);
  wrap.insertAdjacentHTML("beforeend", RULE_CHEVRON);
  return wrap;
}

// `fillable`: a message or clip name, where {variables} are filled in (Variables go there).
function rlInput(value, placeholder, aria, onInput, kind = "text", fillable = false) {
  const i = hrEl("input", undefined, "inp" + (kind === "text" ? " rl-text" : ""));
  i.type = "text";
  if (kind === "number") i.inputMode = "decimal";
  i.placeholder = placeholder || "";
  i.setAttribute("aria-label", aria);
  i.value = value === null || value === undefined ? "" : String(value);
  i.maxLength = 200;
  i.addEventListener("input", () => onInput(i.value));
  i.addEventListener("focus", () => (ruleFocus = fillable ? i : null));
  return i;
}

function rlSmallBtn(text, aria, onClick, cls = "btn ghost sm") {
  const b = hrButton(text, cls, onClick);
  b.setAttribute("aria-label", aria);
  return b;
}

function rlError(text) {
  $("rl-error").textContent = text || "";
}

function rlCopy(rule) {
  return JSON.parse(JSON.stringify(rule));
}

// ---- the list ----

function renderRules(d) {
  rulesLast = d;
  if (d.error) rlError(d.error);
  const list = $("rl-list");
  const sig = JSON.stringify([d.rules.map((r) => [r.id, r.name, r.enabled, r.summary]), ruleDeleteArmed]);
  if (list.dataset.sig !== sig) {
    list.dataset.sig = sig;
    list.textContent = "";
    if (!d.rules.length) list.appendChild(hrEl("div", "No rules yet. Make one, or start from an example below.", "sub-desc"));
    d.rules.forEach((r) => {
      const card = hrEl("div", undefined, "rl-card" + (r.enabled ? "" : " off"));
      const tog = hrEl("button", undefined, "toggle" + (r.enabled ? " on" : ""));
      tog.type = "button";
      tog.setAttribute("aria-label", `Turn ${r.name} ${r.enabled ? "off" : "on"}`);
      tog.addEventListener("click", () => rulesCall((a) => a.set_rule_enabled(r.id, !r.enabled)).then(flashSaved));
      const text = hrEl("div", undefined, "rl-card-text");
      text.appendChild(hrEl("b", r.name));
      text.appendChild(hrEl("span", r.summary, "sub-desc"));
      const btns = hrEl("div", undefined, "rl-card-btns");
      btns.appendChild(rlSmallBtn("Edit", `Edit ${r.name}`, () => rlEdit(r)));
      btns.appendChild(rlSmallBtn("Run now", `Run ${r.name} now`, () => rulesCall((a) => a.run_rule_now(r.id))));
      const armed = ruleDeleteArmed === r.id;
      btns.appendChild(rlSmallBtn(armed ? "Click again" : "Delete", `Delete ${r.name}`, () => rlDelete(r), armed ? "btn danger sm" : "btn ghost sm"));
      card.append(tog, text, btns);
      list.appendChild(card);
    });
  }
  $("rl-new").disabled = d.rules.length >= (d.max_rules || 50);

  const ex = $("rl-examples");
  if (!ex.childElementCount) {
    RULE_EXAMPLES.forEach((e) => ex.appendChild(rlSmallBtn(e.label, `New rule from the example ${e.label}`, () => rlEdit({ ...rlCopy(e.rule), enabled: true }))));
  }

  // Variables: the rows are made once, their values are updated each time.
  const vars = $("rl-vars");
  const vsig = d.variables.map((v) => v.name).join("|");
  if (vars.dataset.sig !== vsig) {
    vars.dataset.sig = vsig;
    vars.textContent = "";
    d.variables.forEach((v) => {
      const row = hrEl("button", undefined, "rl-var");
      row.type = "button";
      row.title = v.label;
      row.dataset.name = v.name;
      row.appendChild(hrEl("span", v.name, "rl-var-name"));
      row.appendChild(hrEl("span", v.label, "rl-var-label"));
      row.appendChild(hrEl("span", "", "rl-var-value"));
      row.addEventListener("mousedown", (e) => e.preventDefault());   // keep the text box focused
      row.addEventListener("click", () => rlInsertVariable(v.name));
      vars.appendChild(row);
    });
  }
  d.variables.forEach((v) => {
    const row = vars.querySelector(`[data-name="${CSS.escape(v.name)}"] .rl-var-value`);
    if (row && row.textContent !== (v.value || "-")) row.textContent = v.value || "-";
  });

  const log = $("rl-log");
  const lsig = JSON.stringify(d.log);
  if (log.dataset.sig !== lsig) {
    log.dataset.sig = lsig;
    log.textContent = "";
    if (!d.log.length) log.appendChild(hrEl("div", "Nothing yet. When a rule runs, it shows here.", "sub-desc"));
    d.log.forEach((l) => {
      const row = hrEl("div", undefined, "rl-log-row");
      row.appendChild(hrEl("span", new Date(l.at * 1000).toLocaleTimeString(), "rl-log-time"));
      row.appendChild(hrEl("b", l.rule));
      row.appendChild(hrEl("span", l.text));
      log.appendChild(row);
    });
  }
}

function rlDelete(r) {
  clearTimeout(ruleDeleteTimer);
  if (ruleDeleteArmed !== r.id) {
    ruleDeleteArmed = r.id;
    if (rulesLast) renderRules(rulesLast);
    ruleDeleteTimer = setTimeout(() => {
      ruleDeleteArmed = "";
      if (rulesLast) renderRules(rulesLast);
    }, 3000);
    return;
  }
  ruleDeleteArmed = "";
  if (ruleDraft && ruleDraft.id === r.id) rlClose();
  rulesCall((a) => a.delete_rule(r.id)).then(flashSaved);
}

function rlInsertVariable(name) {
  const box = ruleFocus;
  if (!box || !document.body.contains(box) || box.closest("[hidden]")) {
    rlError("Click in a message or clip name first (or the code), then click a variable.");
    return;
  }
  rlError("");
  const insert = box.tagName === "TEXTAREA" ? name : `{${name}}`;
  const start = box.selectionStart ?? box.value.length;
  const end = box.selectionEnd ?? box.value.length;
  box.value = box.value.slice(0, start) + insert + box.value.slice(end);
  box.selectionStart = box.selectionEnd = start + insert.length;
  box.focus();
  box.dispatchEvent(new Event("input"));
}

// ---- the editor ----

function rlEdit(rule) {
  ruleDraft = rlCopy(rule);
  ruleDraft.if = ruleDraft.if || [];
  ruleDraft.do = ruleDraft.do || [];
  ruleDraft.else = ruleDraft.else || [];
  delete ruleDraft.summary;
  delete ruleDraft.code;
  ruleMode = "blocks";
  rlError("");
  $("rl-editor-group").hidden = false;
  $("rl-editor-title").textContent = ruleDraft.id ? `Edit "${ruleDraft.name}"` : "New rule";
  rlShowMode();
  $("rl-editor-group").scrollIntoView({ block: "nearest" });
}

function rlClose() {
  ruleDraft = null;
  ruleFocus = null;
  $("rl-editor-group").hidden = true;
  rlError("");
}

function rlShowMode() {
  $("rl-mode-blocks").classList.toggle("on", ruleMode === "blocks");
  $("rl-mode-code").classList.toggle("on", ruleMode === "code");
  $("rl-blocks").hidden = ruleMode !== "blocks";
  $("rl-code-wrap").hidden = ruleMode !== "code";
  if (ruleMode === "blocks") rlRenderBlocks();
}

function rlBlock(title, cls) {
  const b = hrEl("div", undefined, "rl-block " + cls);
  b.appendChild(hrEl("div", title, "rl-block-title"));
  return b;
}

function rlRenderBlocks() {
  const d = rulesLast;
  const box = $("rl-blocks");
  box.textContent = "";
  if (!d || !ruleDraft) return;
  const draft = ruleDraft;

  const nameRow = hrEl("div", undefined, "rl-row");
  nameRow.appendChild(hrEl("span", "Name", "rl-label"));
  nameRow.appendChild(rlInput(draft.name || "", "My rule", "Rule name", (v) => (draft.name = v)));
  box.appendChild(nameRow);

  // When
  const when = rlBlock("When", "when");
  const wrow = hrEl("div", undefined, "rl-row");
  const trig = d.triggers.find((t) => t.id === (draft.when || {}).event) || d.triggers[0];
  draft.when = { event: trig.id, ...(trig.unit ? { value: (draft.when || {}).value ?? "" } : {}) };
  wrow.appendChild(rlSelect(d.triggers.map((t) => [t.id, t.label]), trig.id, "When", (v) => {
    draft.when = { event: v };
    rlRenderBlocks();
  }));
  if (trig.unit) {
    const num = rlInput(draft.when.value, trig.unit === "%" ? "50" : "120", `${trig.label} (${trig.unit})`, (v) => (draft.when.value = v), "number");
    num.classList.add("rl-num");
    wrow.appendChild(num);
    wrow.appendChild(hrEl("span", trig.unit, "unit"));
  }
  when.appendChild(wrow);
  box.appendChild(when);

  // If
  const iff = rlBlock("If", "if");
  if (draft.if.length > 1) {
    iff.appendChild(rlSelect([["all", "All of these are true"], ["any", "Any of these is true"]], draft.match === "any" ? "any" : "all",
      "All or any", (v) => (draft.match = v)));
  }
  if (!draft.if.length) iff.appendChild(hrEl("div", "Always (no conditions).", "sub-desc"));
  draft.if.forEach((c, i) => {
    const row = hrEl("div", undefined, "rl-row");
    row.appendChild(rlSelect(d.variables.map((v) => [v.name, v.name]), c.var, "Variable", (v) => (c.var = v)));
    row.appendChild(rlSelect(d.ops.map((o) => [o.id, o.label]), c.op, "Comparison", (v) => {
      c.op = v;
      rlRenderBlocks();
    }));
    if (c.op !== "isset" && c.op !== "isempty") {
      const val = c.value === true ? "yes" : c.value === false ? "no" : c.value;
      row.appendChild(rlInput(val, "value", "Value", (v) => (c.value = v)));
    }
    row.appendChild(rlSmallBtn("✕", "Remove this condition", () => {
      draft.if.splice(i, 1);
      rlRenderBlocks();
    }));
    iff.appendChild(row);
  });
  if (draft.if.length < 10) {
    iff.appendChild(rlSmallBtn("+ Condition", "Add a condition", () => {
      draft.if.push({ var: "level.difficulty", op: "contains", value: "demon" });
      rlRenderBlocks();
    }));
  }
  box.appendChild(iff);

  box.appendChild(rlActionsBlock("Do", "do", draft.do));
  box.appendChild(rlActionsBlock("Otherwise (when the If isn't true)", "else", draft.else));
}

function rlActionsBlock(title, cls, list) {
  const d = rulesLast;
  const block = rlBlock(title, cls);
  if (!list.length) block.appendChild(hrEl("div", cls === "do" ? "Add what the rule does." : "Nothing.", "sub-desc"));
  list.forEach((a, i) => {
    const meta = d.actions.find((x) => x.id === a.do) || d.actions[0];
    const row = hrEl("div", undefined, "rl-row");
    row.appendChild(rlSelect(d.actions.map((x) => [x.id, x.label]), meta.id, "Action", (v) => {
      list[i] = { do: v };
      rlRenderBlocks();
    }));
    meta.params.forEach((p) => {
      if (p.kind === "on/off") {
        if (a[p.name] === undefined) a[p.name] = true;
        row.appendChild(rlSelect([["on", "On"], ["off", "Off"]], a[p.name] ? "on" : "off", "On or off", (v) => (a[p.name] = v === "on")));
      } else if (p.kind === "sound") {
        if (!a[p.name]) a[p.name] = "best";
        row.appendChild(rlSelect(d.sounds.map((s) => [s, s === "best" ? "New best chime" : s === "mute" ? "Mute chime" : "Unmute chime"]),
          a[p.name], "Sound", (v) => (a[p.name] = v)));
      } else {
        const fillable = p.kind === "text" && p.name === "text";   // alert message, clip name
        const inp = rlInput(a[p.name], p.label, p.label, (v) => (a[p.name] = v), p.kind, fillable);
        if (p.kind === "number") inp.classList.add("rl-num");
        row.appendChild(inp);
      }
    });
    if (i > 0) row.appendChild(rlSmallBtn("↑", "Move up", () => {
      [list[i - 1], list[i]] = [list[i], list[i - 1]];
      rlRenderBlocks();
    }));
    row.appendChild(rlSmallBtn("✕", "Remove this action", () => {
      list.splice(i, 1);
      rlRenderBlocks();
    }));
    block.appendChild(row);
  });
  if (list.length < 20) {
    block.appendChild(rlSmallBtn("+ Action", `Add an action to ${title}`, () => {
      list.push({ do: "alert", text: "" });
      rlRenderBlocks();
    }));
  }
  return block;
}

async function rlToCode() {
  const res = await api().rule_to_code(ruleDraft);
  if (res.error) {
    rlError(`${res.error} (finish the blocks first)`);
    return false;
  }
  $("rl-code").value = res.code;
  return true;
}

async function rlFromCode() {
  const res = await api().parse_rule_code($("rl-code").value);
  if (res.error) {
    rlError(res.line ? `Line ${res.line}: ${res.error}` : res.error);
    return false;
  }
  // The code doesn't say which rule it is or whether it's on: keep those.
  ruleDraft = { ...res.rule, id: ruleDraft.id, enabled: ruleDraft.enabled !== false };
  return true;
}

async function rlSave() {
  if (!ruleDraft || !api()) return;
  rlError("");
  if (ruleMode === "code" && !(await rlFromCode())) return;
  const d = await rulesCall((a) => a.save_rule(ruleDraft));
  if (!d) return;
  if (d.error) return rlError(d.error);
  rlClose();
  flashSaved();
}

function rulesBind() {
  $("rl-new").addEventListener("click", () =>
    rlEdit({ name: "My rule", enabled: true, when: { event: "died" }, match: "all", if: [],
      do: [{ do: "alert", text: "Died at {event.percent}% on {level.name}" }], else: [] }));
  $("rl-cancel").addEventListener("click", rlClose);
  $("rl-save").addEventListener("click", rlSave);
  $("rl-mode-blocks").addEventListener("click", async () => {
    if (ruleMode === "blocks" || !ruleDraft) return;
    rlError("");
    if (!(await rlFromCode())) return;
    ruleMode = "blocks";
    rlShowMode();
  });
  $("rl-mode-code").addEventListener("click", async () => {
    if (ruleMode === "code" || !ruleDraft) return;
    rlError("");
    if (!(await rlToCode())) return;
    ruleMode = "code";
    rlShowMode();
    ruleFocus = $("rl-code");
  });
  $("rl-code").addEventListener("focus", () => (ruleFocus = $("rl-code")));
  $("rl-code").addEventListener("keydown", (e) => {
    if (e.key === "Tab") {   // two spaces, not leaving the box
      e.preventDefault();
      rlInsertText("  ");
    }
  });
}

function rlInsertText(text) {
  const box = $("rl-code");
  const start = box.selectionStart, end = box.selectionEnd;
  box.value = box.value.slice(0, start) + text + box.value.slice(end);
  box.selectionStart = box.selectionEnd = start + text.length;
}
