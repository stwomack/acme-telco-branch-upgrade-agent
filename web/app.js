const $ = id => document.getElementById(id);
const transcript = $("transcript");
const input = $("input");
const faultIds = ["st_louis_fault", "tulsa_fault", "lost_response"];
const modeNames = {live: "Live OpenAI", rehearsal: "Scripted rehearsal"};
const stageNames = {
  queued: "Waiting for Worker", interpreting: "Interpreting request", checking: "Checking branch inventory",
  clarification: "Clarification needed", awaiting_approval: "Awaiting approval", submitting: "Submitting approved orders",
  rejected: "Proposal rejected", completed: "Order submission complete", blocked: "No eligible upgrades", error: "Case error",
};
const toolNames = {
  get_current_service_speed: "Current service speed", get_circuit_capacity: "Circuit capacity",
  get_router_capacity: "Router capacity",
};
const outcomeNames = {
  eligible: "Eligible", hold: "On hold", unknown: "Eligibility unknown", unchanged: "Already subscribed",
  downgrade: "Downgrade",
};
const route = location.pathname.match(/^\/case\/([^/]+)$/);
let caseId = route && decodeURIComponent(route[1]);
let settings;
let snapshot;
let statusMarker;
let lastRender;
let busy = false;
const submissionStorage = "branch-submission-" + location.pathname;
let submitted = JSON.parse(sessionStorage.getItem(submissionStorage) || "null");
const expanded = new Set(JSON.parse(sessionStorage.getItem("branch-expanded-" + caseId) || "[]"));
const mbps = value => value == null ? "—" : value.toLocaleString("en-US") + " Mbps";

function node(tag, text, className) {
  const el = document.createElement(tag);
  if (text !== undefined) el.textContent = text;
  if (className) el.className = className;
  return el;
}

async function api(path, data) {
  const response = await fetch(path, data === undefined ? {cache: "no-store"} : {
    method: "POST", headers: {"Content-Type": "application/json"}, body: JSON.stringify(data),
  });
  const result = await response.json();
  if (!response.ok) {
    const error = new Error(typeof result.detail === "string" ? result.detail : "Request failed.");
    error.status = response.status;
    throw error;
  }
  return result;
}

function showError(error) {
  $("error").textContent = error?.message || "";
  $("error").style.display = error ? "block" : "none";
}

function sizeInput() {
  input.style.height = "auto";
  input.style.height = Math.min(input.scrollHeight, 168) + "px";
}

function controls(open) {
  const panel = $("controls-panel");
  panel.inert = !open;
  panel.classList.toggle("open", open);
  $("controls-backdrop").classList.toggle("open", open);
  $("controls-toggle").setAttribute("aria-expanded", String(open));
  (open ? $("controls-close") : $("controls-toggle")).focus();
}

function renderRuntime(worker, waiting) {
  $("worker-label").textContent = worker ? "Worker online" : "Worker offline";
  const command = $("runtime-command");
  command.hidden = worker && !waiting;
  command.replaceChildren(node("strong", worker ? "Crash the Worker at approval" : "Restart the Worker"));
  command.append(node("code", worker ? "./scripts/worker-crash.sh" : "./scripts/worker-start.sh"));
  $("controls-toggle").querySelector(".status-dot").classList.toggle("injecting", !worker);
}

function speedList(branch) {
  const list = node("dl");
  for (const [label, value] of [
    ["Subscribed", branch.current], ["Requested", branch.target], ["Circuit limit", branch.circuit],
    ["Router limit", branch.router], ["Limiting speed", branch.limit],
  ]) {
    list.append(node("dt", label), node("dd", mbps(value)));
  }
  return list;
}

function currentBranches(data) {
  if (data.state.branches) return data.state.branches;
  return (data.state.sites || []).map(site => {
    const available = name => data.lookups.find(entry => entry.site === site && entry.lookup === name && entry.http === 200)?.mbps;
    const router = available("get_router_capacity");
    const circuit = available("get_circuit_capacity");
    return {
      site, target: data.state.target, current: available("get_current_service_speed"), router, circuit,
      limit: router == null || circuit == null ? null : Math.min(router, circuit),
    };
  });
}

function sidebar(branches, quantity) {
  $("itin-count").textContent = branches.length + (branches.length === 1 ? " site" : " sites");
  $("itin-total").textContent = quantity;
  const rows = branches.map(branch => {
    const row = node("div", undefined, "itin-row");
    const content = node("div", undefined, "it-main");
    const kind = node("span", outcomeNames[branch.outcome] || "Checking inventory", "it-kind");
    kind.dataset.outcome = branch.outcome || "pending";
    content.append(kind, node("strong", branch.site, "it-title"), speedList(branch));
    if (branch.reason) content.append(node("span", branch.reason, "it-sub"));
    row.append(content);
    return row;
  });
  $("itin-items").replaceChildren(...(rows.length ? rows : [node("p", "Customer sites appear here after you send a request.", "itin-empty")]));
}

function disclosure(id, title, contents) {
  const list = node("details");
  list.dataset.log = id;
  list.open = expanded.has(id);
  list.append(node("summary", title), contents);
  list.addEventListener("toggle", () => {
    if (!list.isConnected) return;
    if (list.open) expanded.add(id);
    else expanded.delete(id);
    sessionStorage.setItem("branch-expanded-" + caseId, JSON.stringify([...expanded]));
  });
  return list;
}

function renderAttempts(attempts, describe) {
  const list = node("ol", undefined, "attempts");
  for (const attempt of attempts) {
    const line = node("li");
    line.append(node("strong", "HTTP " + attempt.http, attempt.http < 400 ? "passed" : "failed"));
    line.append(document.createTextNode(" · SDK attempt " + attempt.attempt + " · " + describe(attempt)));
    line.append(node("div", new Date(attempt.at).toLocaleTimeString() + " · Activity " + attempt.activity_id, "lookup-meta"));
    list.append(line);
  }
  return list;
}

function lookupCard(data) {
  if (!data.state.sites) return null;
  const checking = data.state.stage === "checking";
  const card = node("section", undefined, "progress-card");
  card.append(node("div", checking ? "Checking branch inventory" : "Inventory checks", "title"));
  const stages = node("div", undefined, "stages");
  for (const site of data.state.sites) {
    for (const [tool, label] of Object.entries(toolNames)) {
      const attempts = data.lookups.filter(row => row.site === site && row.lookup === tool);
      const latest = attempts.at(-1);
      const row = node("div");
      const result = !latest ? (checking ? "Waiting" : "Unavailable")
        : latest.http === 200 ? mbps(latest.mbps)
        : latest.http === 503 && checking ? "Retrying" : "Unavailable";
      const description = site + " · " + label + " · " + result;
      if (latest) {
        const attemptList = document.createDocumentFragment();
        attemptList.append(node("div", tool, "lookup-meta"), renderAttempts(attempts, attempt => (
          attempt.http === 200 ? mbps(attempt.mbps) + (attempt.service_id ? " · " + attempt.service_id : "")
            : attempt.http === 503 ? "Service unavailable" : "Inventory unavailable"
        )));
        row.append(disclosure(site + "/" + tool, description + " · " + attempts.length +
          (attempts.length === 1 ? " attempt" : " attempts"), attemptList));
      } else {
        row.append(node("span", description, "stage"));
      }
      stages.append(row);
    }
  }
  card.append(stages);
  return card;
}

function branchCard(data, branches) {
  if (!branches.length) return null;
  const bubble = node("section", undefined, "msg assistant branch-evidence");
  bubble.append(node("h2", "Branch evidence"));
  bubble.append(node("p", data.state.sites.join(" and ") + " requested at " + mbps(data.state.target) + "."));
  if (data.state.recommendation) bubble.append(node("p", data.state.recommendation));
  for (const branch of branches) {
    const section = node("section");
    section.dataset.site = branch.site;
    section.append(node("h3", branch.site), speedList(branch));
    if (branch.reason) section.append(node("p", branch.reason));
    for (const error of branch.errors || []) section.append(node("p", error, "detail-note"));
    bubble.append(section);
  }
  return bubble;
}

async function decide(action) {
  if (busy) return;
  busy = true;
  const buttons = transcript.querySelectorAll(".approval-card button");
  buttons.forEach(button => button.disabled = true);
  try {
    await api("/api/cases/" + encodeURIComponent(caseId) + "/decision", {
      case_id: caseId, proposal_id: snapshot.state.proposal_id, action,
    });
    await poll(true);
  } catch (error) {
    showError(error);
    buttons.forEach(button => button.disabled = false);
  } finally {
    busy = false;
  }
}

function approvalCard(data) {
  const state = data.state;
  if (!state.proposal_id) return null;
  const panel = node("section", undefined, "approval-card");
  const action = state.decision || data.receipt?.action;
  const title = action === "reject" && state.decision ? "Proposal rejected"
    : state.decision === "approve" ? "Order approved by representative"
    : data.receipt ? "Approval received by Temporal" : "Awaiting approval";
  panel.append(node("h2", title, "title"));
  panel.append(node("div", "Prepared service change", "conf-args-label"));
  for (const change of state.changes) {
    panel.append(node("div", change.site + " · " + change.service_id + "\n" +
      mbps(change.old_mbps) + " → " + mbps(change.new_mbps), "conf-args"));
  }
  if (data.receipt && !state.decision) {
    panel.append(node("p", (action === "approve" ? "Approve" : "Reject") +
      " recorded as Temporal history event " + data.receipt.event_id + ". Waiting for the Worker to apply it.", "desc"));
  }
  panel.append(node("p", orderCount(data.orders.length), "detail-note"));
  if (!action && state.stage === "awaiting_approval") {
    const approve = node("button", "Approve", "pill");
    const reject = node("button", "Reject", "reject");
    approve.onclick = () => decide("approve");
    reject.onclick = () => decide("reject");
    panel.append(approve, reject);
  }
  return panel;
}

function orderCount(count) {
  return count + (count === 1 ? " order" : " orders");
}

function orderCard(data) {
  if (!data.orders.length && !data.order_attempts.length) return null;
  const panel = node("section", undefined, "progress-card order-card");
  panel.append(node("h2", "Order receipt", "title"));
  for (const receipt of data.orders) {
    const change = receipt.change;
    panel.append(
      node("strong", receipt.receipt_id),
      node("div", change.site + " · " + change.service_id),
      node("div", mbps(change.old_mbps) + " → " + mbps(change.new_mbps)),
      node("p", "Demo order submitted. Existing service speed is unchanged.", "detail-note"),
    );
  }
  const counts = ["St. Louis", "Tulsa"].map(site => {
    const count = data.orders.filter(order => order.change.site === site).length;
    return site + " · " + orderCount(count);
  });
  panel.append(node("p", counts.join(" · "), "detail-note"));
  const attempts = data.order_attempts;
  panel.append(disclosure("orders", attempts.length + (attempts.length === 1 ? " submission attempt" : " submission attempts"),
    renderAttempts(attempts, attempt => attempt.outcome + " · " + attempt.key + " · " + (attempt.receipt_id || "No receipt"))));
  return panel;
}

function caseLink(data) {
  const target = $("conv-id");
  if (!data.temporal_url || target.firstChild?.href === data.temporal_url) return;
  const link = node("a", data.case_id + " ↗");
  link.href = data.temporal_url;
  link.target = "_blank";
  link.rel = "noopener noreferrer";
  link.title = "Open execution history in Temporal Web UI";
  target.replaceChildren(link);
}

function render(data) {
  snapshot = data;
  const state = data.state;
  const branches = currentBranches(data);
  $("mode-label").textContent = modeNames[data.mode];
  const status = (state.stage === "awaiting_approval" && data.receipt
    ? "Decision recorded" : stageNames[state.stage]) + " · " + orderCount(data.orders.length);
  if ($("case-status").textContent !== status) $("case-status").textContent = status;
  $("mode").value = data.mode;
  $("mode").disabled = true;
  faultIds.forEach(id => {
    $(id).checked = data.options[id];
    $(id).disabled = true;
  });
  renderRuntime(data.worker, state.stage === "awaiting_approval" && !data.receipt);
  caseLink(data);
  const signature = JSON.stringify([data.state, data.receipt, data.lookups, data.orders, data.order_attempts]);
  if (signature === lastRender) return;
  lastRender = signature;
  sidebar(branches, data.orders.length);
  const focused = document.activeElement.closest("details")?.dataset.log;
  const sections = [
    node("div", data.request, "msg user"), lookupCard(data), branchCard(data, branches), approvalCard(data), orderCard(data),
    state.reason ? node("div", state.reason, "msg assistant") : null,
  ].filter(Boolean);
  transcript.replaceChildren(...sections);
  if (focused) {
    [...transcript.querySelectorAll("details")].find(el => el.dataset.log === focused)
      ?.querySelector("summary").focus({preventScroll: true});
  }
  const marker = state.stage + Boolean(data.receipt);
  if (statusMarker !== marker) {
    statusMarker = marker;
    if (["awaiting_approval", "completed"].includes(state.stage)) {
      const relevant = transcript.querySelector(state.stage === "completed" ? ".order-card" : ".approval-card");
      relevant?.scrollIntoView({block: "nearest"});
    }
  }
  const canResubmit = ["clarification", "error"].includes(state.stage);
  input.disabled = !canResubmit;
  $("send").disabled = !canResubmit;
  if (canResubmit && !input.value) {
    input.value = data.request;
    sizeInput();
  }
}

async function poll(force = false) {
  if (caseId) {
    const candidate = await api("/api/cases/" + encodeURIComponent(caseId));
    if (candidate.case_id === caseId) render(candidate);
  } else if (!force) {
    const status = await api("/api/settings");
    renderRuntime(status.worker, false);
  }
}

async function loop() {
  try {
    await poll();
    if ($("error").dataset.pollError) showError(null);
    delete $("error").dataset.pollError;
  } catch (error) {
    showError(error);
    $("error").dataset.pollError = "1";
  } finally {
    setTimeout(loop, 750);
  }
}

$("composer").onsubmit = async event => {
  event.preventDefault();
  if (busy || !settings || !input.value.trim() || input.disabled) return;
  busy = true;
  $("send").disabled = true;
  const body = {
    request: input.value.trim(), mode: snapshot?.mode || $("mode").value,
    ...Object.fromEntries(faultIds.map(id => [id, $(id).checked])),
  };
  if (!submitted || JSON.stringify(submitted.body) !== JSON.stringify(body)) {
    submitted = {body, token: crypto.randomUUID()};
    sessionStorage.setItem(submissionStorage, JSON.stringify(submitted));
  }
  try {
    const result = await api("/api/cases", {...body, token: submitted.token});
    sessionStorage.removeItem(submissionStorage);
    location.assign("/case/" + encodeURIComponent(result.case_id));
  } catch (error) {
    showError(error);
    $("send").disabled = false;
    busy = false;
  }
};

$("controls-toggle").onclick = () => controls(true);
$("controls-close").onclick = () => controls(false);
$("controls-backdrop").onclick = () => controls(false);
$("new-session-top").onclick = () => location.assign("/");
$("mode").onchange = () => $("mode-label").textContent = modeNames[$("mode").value];
document.addEventListener("keydown", event => {
  if (event.key === "Escape" && !$("controls-panel").inert) controls(false);
});
input.addEventListener("input", sizeInput);
input.addEventListener("keydown", event => {
  if (event.key === "Enter" && !event.shiftKey && !event.isComposing) {
    event.preventDefault();
    $("composer").requestSubmit();
  }
});

async function boot() {
  input.disabled = true;
  $("send").disabled = true;
  try {
    settings = await api("/api/settings");
    renderRuntime(settings.worker, false);
    if (!caseId) {
      const draft = submitted?.body;
      const mode = draft?.mode === "rehearsal" ? "rehearsal" : settings.mode;
      $("mode").value = mode;
      $("mode").querySelector('[value="live"]').disabled = settings.mode !== "live";
      $("mode-label").textContent = modeNames[mode];
      input.value = draft?.request || settings.featured;
      if (draft) faultIds.forEach(id => $(id).checked = draft[id]);
      input.disabled = false;
      $("send").disabled = false;
      sizeInput();
      sidebar([], 0);
    }
    await loop();
  } catch (error) {
    showError(error);
  }
}

boot();
