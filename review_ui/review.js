const { $, button, el, icon, kind, missing, present, topic, types } =
  await import("./proposal.js").catch(error => {
    document.querySelector("nav").hidden = true;
    document.querySelector("#loading").textContent =
      "レビュー画面を読み込めません。レビューサーバーを再起動してから、ページを再読み込みしてください。";
    throw error;
  });

const decisions = {approve: "承認", revise: "修正", reject: "却下", hold: "保留継続"};
const states = {all: "すべて", open: "未回答", waiting: "前提待ち", hold: "保留", done: "判定済み"};
const drawer = $("#drawer"), menu = $("#menu"), modal = $("#modal"), queue = $("#queue");
const form = $("#response"), reason = $("#reason");
const catalog = await api("runs").catch(error => {
  $("#loading").textContent = error.message + " ページを再読み込みしてください。";
});
let data, labels, current, answer, code, timer;
let busy = false, list = false, tab = "all", previous = [];
const skipped = new Set(), collapsed = new Set();

async function api(path, options) {
  const response = await fetch("/api/" + path, options);
  const value = await response.json();
  if (!response.ok) throw Error(value);
  return value;
}
function setBusy(value) {
  busy = value;
  $("header").inert = $("main").inert = value;
  $("main").setAttribute("aria-busy", String(value));
}
function toast(message) {
  clearTimeout(timer);
  $("#toast").textContent = message;
  $("#toast").hidden = false;
  timer = setTimeout(() => $("#toast").hidden = true, 3400);
}
function state(r) {
  if (r.decision) return r.decision === "hold" ? "hold" : "done";
  return r.waiting.length ? "waiting" : "open";
}
function status(r) {
  if (r.decision) return decisions[r.decision];
  if (r.waiting.length) return "前提待ち";
  if (r.recheck) return "再確認";
  return r.can_approve ? "未回答" : "要確認";
}
function stats() {
  const counts = {all: 0, open: 0, waiting: 0, hold: 0, done: 0};
  for (const r of Object.values(data.items)) {
    counts.all++;
    counts[state(r)]++;
  }
  return counts;
}
function progress() {
  const n = stats(), c = data.counts;
  $("#bar").max = n.all || 1;
  $("#bar").value = n.done;
  $("#answered").textContent = "判定済 " + n.done + " / " + n.all;
  $("#answered").title = "回答済み " + (n.done + n.hold) + " 件（保留継続 " + n.hold + " 件を含む）";
  $("#summary").textContent = labels.name + " ・ " + data.run + " ｜ 保留 " + c.pending +
    " 件（起点 " + c.direct + "・依存 " + c.dependent + "） 上位概念 " + c.new_parent + " 件・" + c.groups + " 組";
  $("#more").title = labels.name + " ・ " + data.run;
}
function options(node, entries) {
  node.replaceChildren(...Object.entries(entries).map(([id, text]) => new Option(text, id)));
}
function rows() {
  const impact = $("#impact").value, query = $("#search").value.trim().toLowerCase();
  const result = Object.entries(data.items).filter(([id, r]) => {
    if (tab !== "all" && state(r) !== tab) return false;
    if ($("#kind").value && kind(r) !== $("#kind").value) return false;
    if (impact === "dep" ? !r.dependent : impact && (impact === "yes") !== !!r.impacts.length) return false;
    return !query || [id, r.source, r.local_id, r.label, topic(r, labels), ...Object.values(data.sources[r.source].fields)]
      .join(" ").toLowerCase().includes(query);
  });
  return result.sort(([, a], [, b]) =>
    ($("#sort").value && b.impacts.length - a.impacts.length) || a.dependent - b.dependent);
}
function renderQueue(reset = false) {
  const top = reset ? 0 : queue.scrollTop;
  const n = stats();
  $("#tabs").replaceChildren(...Object.entries(states).map(([key, text]) => {
    const node = button(text + " " + n[key], () => { tab = key; renderQueue(true); });
    node.setAttribute("aria-pressed", String(key === tab));
    return node;
  }));
  const groups = new Map(), containers = new Map(), result = rows();
  for (const group of data.groups) {
    for (const id of group.review_ids) groups.set(id, group);
  }
  const content = document.createDocumentFragment();
  for (const [id, r] of result) {
    const group = groups.get(id);
    let parent = content;
    if (group) {
      const key = group.review_ids[0];
      if (!containers.has(key)) {
        const box = el("details");
        box.open = !collapsed.has(key);
        box.ontoggle = () => box.open ? collapsed.delete(key) : collapsed.add(key);
        box.append(el("summary", (group.name || missing) + " ・ " + group.source_count + " 出典 / 全 " +
          group.proposal_count + " 件"));
        containers.set(key, box);
        content.append(box);
      }
      parent = containers.get(key);
    }
    const item = button("", () => navigate(id), id === current ? "chosen" : "");
    const text = el("span");
    const impact = r.impacts.length ? " ・ 波及 " + r.impacts.length + " 件" : "";
    text.append(el("small", r.source + " ・ " + types[kind(r)] + " ・ " + (r.dependent ? "依存" : "起点") + impact));
    text.append(group ? "子候補：" + (r.candidate_id ? r.right || missing : "指定なし") : topic(r, labels));
    text.append(el("small", data.sources[r.source].fields[labels.title], "excerpt"));
    item.append(text, el("em", status(r), r.decision));
    parent.append(item);
  }
  if (!result.length) content.append(el("p", "条件に合う提案はありません。", "info"));
  queue.replaceChildren(content);
  queue.scrollTop = top;
  $("#count").textContent = result.length + " 件を表示 ｜ 回答済み " + (n.done + n.hold) + " 件（保留を含む）・DB未反映";
}
function showQueue() {
  drawer.showModal();
  renderQueue();
}

function aliasChoices(r) {
  const pair = "「" + r.body.name + "」は「" + r.right + "」の";
  return {alias_broader: pair + "上位概念", alias_narrower: pair + "下位概念", distinct: "別の概念", other: "その他"};
}
function candidate(r, id) {
  if (id == null) return "指定なし";
  return r.candidates.find(c => c.id === id)?.name || missing;
}
function diff(r, before, after) {
  const changes = ["名称：" + before.name + " → " + after.name];
  if ("candidate_id" in before) {
    changes.push("子候補：" + candidate(r, before.candidate_id) + " → " + candidate(r, after.candidate_id));
  }
  return changes.join("\n");
}
function details() {
  const r = data.items[current], box = $("#extra"), source = data.sources[r.source];
  box.replaceChildren();
  const dl = el("dl");
  const item = (key, value) => dl.append(el("dt", key), el("dd", value || missing));
  item("実行", labels.name + " ・ " + data.run);
  item("出典", r.source + (source.url ? "\n" + source.url : ""));
  if (data.scope) item("対象範囲", data.scope);
  item("モデルの理由", r.reason);
  item("保留理由", r.hold);
  item("引用", r.evidence.map(q => (labels.fields[q.field] || q.field) + "：" + q.quote).join("\n"));
  box.append(dl, el("h3", "提示候補と定義"));
  if (!r.candidates.length) box.append(el("p", missing, "info"));
  for (const c of r.candidates) {
    const label = c.id === r.candidate_id ? (r.category === "new_parent" ? "指定された子候補" : "指定対象") : "提示のみ";
    box.append(el("b", c.name), el("span", label, "pill"), el("p", c.definition || missing, "info"));
  }
  const links = (heading, ids) => {
    box.append(el("h3", heading + " ・ " + ids.length + " 件"));
    for (const id of ids) {
      const other = data.items[id];
      const name = other.source + " ｜ " + topic(other, labels) + " ・ " + status(other);
      box.append(button(name, () => navigate(id), "link details-link"));
    }
  };
  links("前提の提案", r.pending_deps);
  for (const dep of r.other_deps) {
    const label = {initial:"初回承認", approve:"CLI承認", reject:"CLI却下"}[dep.status] || "特定できません";
    box.append(el("p", (dep.name || types[dep.op] || "依存先") + " ・ " + label, "info"));
  }
  links("依存による波及", r.impacts);
  box.append(el("p", "起点ごとの再確認対象です。自動で解決する件数ではありません。", "info"));
  const extra = Object.keys(data.items).filter(id =>
    data.items[id].pending_deps.includes(current) && !r.impacts.includes(id));
  if (extra.length) links("ほかの直接依存", extra);
  box.append(el("h3", "人の判定履歴 ・ " + r.history.length + " 件"));
  for (const entry of r.history.toReversed()) {
    const record = el("div", null, "record");
    record.append(el("b", decisions[entry.decision]), "　" + new Date(entry.at).toLocaleString("ja-JP"),
      entry.version === r.version ? "" : "（旧版）");
    if (entry.reviewer_reason_code) record.append(el("p", aliasChoices(r)[entry.reviewer_reason_code]));
    if (entry.reason || entry.reviewer_reason) record.append(el("p", entry.reason || entry.reviewer_reason));
    if (entry.after) record.append(el("p", diff(r, entry.before, entry.after)));
    box.append(record);
  }
  if (r.before) box.append(button("修正案を記録する", () => {
    if (!canLeave()) return;
    modal.close();
    begin("revise");
  }, "btn"));
  const raw = el("details");
  raw.append(el("summary", "内部 ID と元の提案"), el("pre", JSON.stringify({
    review_id:current, local_id:r.local_id, proposal:r.proposal, candidates:r.candidates.map(c => [c.id,c.name])
  }, null, 2)));
  box.append(raw);
  modal.showModal();
}

function finish() {
  const n = stats();
  $("#finish").textContent = !n.all ? "保留はありません" :
    n.open ? "今回の確認はここまでです" : "今すぐ回答できる未回答の提案はありません";
  $("#stats").replaceChildren(...["open","waiting","hold","done"].map(key => {
    const node = el("div", states[key]);
    node.append(el("b", n[key]));
    return node;
  }));
  $("#message").textContent = n.waiting ? "前提待ちの提案は一覧から確認できます。" :
    "判定はオントロジーに反映されていません。";
  $("#resume").hidden = !(n.open || n.hold);
}
function show(id) {
  current = id;
  $("#open").disabled = false;
  cancel();
  progress();
  $("#work").hidden = !id;
  $("#done").hidden = !!id;
  window.scrollTo(0, 0);
  if (!id) return finish();
  const r = data.items[id];
  present(r, data.sources[r.source], labels, list, () => begin("reject"));
  if (r.history.length) $("#type").append(el("span", status(r) + " ・ 未反映"));
  $("#yes").disabled = !r.can_approve;
  $("#back").disabled = !previous.length;
  const notice = $("#block");
  notice.replaceChildren();
  if (r.restriction) notice.append(r.restriction);
  if (r.waiting.length) {
    const rejected = r.waiting.some(id => data.items[id]?.decision === "reject") ||
      r.other_deps.some(dep => dep.status === "reject");
    notice.append(rejected ? "却下された前提があるため、承認できません。" :
      "未承認の前提が " + r.waiting.length + " 件あります。");
    const deps = r.waiting.filter(key => data.items[key]);
    if (deps.length === 1) notice.append(button("前提を見る", () => navigate(deps[0])));
    else notice.append(button("前提の詳細", details));
  }
  if (!r.can_approve) notice.append("却下または保留を選べます。");
  notice.hidden = r.can_approve;
}
function canLeave() {
  return form.hidden || (!reason.value && !code && answer !== "revise") || confirm("入力中の内容を破棄しますか？");
}
function navigate(id, remember = true) {
  if (!canLeave()) return;
  if (drawer.open) drawer.close();
  if (modal.open) modal.close();
  if (current && remember && current !== id) previous.push(current);
  show(id);
}
function next() {
  // 元の操作順で前提の直後に後続を提示。保留・スキップはこの周回で再提示しない。
  const ids = Object.keys(data.items);
  const start = ids.indexOf(current) + 1;
  return [...ids.slice(start), ...ids.slice(0, start)].find(id =>
    state(data.items[id]) === "open" && !skipped.has(id));
}

function cancel() {
  answer = code = null;
  form.hidden = true;
  $("#actions").hidden = false;
  $("#error").hidden = true;
  $("#confirm").disabled = false;
  $("#work").classList.remove("rejected");
  $("#edit")?.remove();
  reason.value = "";
}
function editFields(r) {
  const edit = el("div");
  edit.id = "edit";
  const name = el("input"), child = el("select");
  name.id = "name";
  name.maxLength = 200;
  name.value = r.before.name;
  name.required = true;
  const label = el("label", r.op === "ALIAS" ? "別名の表記" : "上位概念の名称");
  label.append(name);
  edit.append(label);
  if (r.category === "new_parent") {
    const select = el("label", "子候補");
    child.id = "child";
    child.append(new Option("指定なし", ""));
    for (const c of r.candidates) child.append(new Option(c.name, c.id));
    if (r.candidate_id && !r.target) child.append(new Option("候補の記録なし（選び直してください）", r.candidate_id));
    child.value = r.candidate_id || "";
    select.append(child);
    edit.append(select);
  }
  const preview = el("p");
  edit.append(preview);
  form.prepend(edit);
  edit.oninput = () => preview.textContent = diff(r, r.before, revision());
  edit.oninput();
}
function revision() {
  const result = {name: $("#name").value.trim()};
  if ($("#child")) result.candidate_id = $("#child").value || null;
  return result;
}
function begin(choice) {
  const r = data.items[current];
  if (busy || !r || (choice === "approve" && !r.can_approve)) return;
  if (answer === choice) return reason.focus();
  if (!canLeave()) return;
  cancel();
  answer = choice;
  const reject = choice === "reject";
  $("#work").classList.toggle("rejected", reject);
  $("#actions").hidden = true;
  form.hidden = false;
  $("#feedback").hidden = !(reject && r.op === "ALIAS" && r.body.name && r.right);
  const choices = $("#choices");
  choices.replaceChildren();
  if (!$("#feedback").hidden) {
    for (const [key, text] of Object.entries(aliasChoices(r))) {
      const pick = button(text, () => {
        code = code === key ? null : key;
        for (const node of choices.children) node.setAttribute("aria-pressed", String(!!code && node === pick));
      });
      pick.setAttribute("aria-pressed", "false");
      choices.append(pick);
    }
  }
  if (choice === "revise") editFields(r);
  $("#comment span").textContent = reject ? "補足コメント（任意）" : decisions[choice] + "の理由（必須）";
  reason.required = !reject;
  $("#confirm").textContent = (choice === "hold" ? "保留" : decisions[choice]) + "を確定";
  $("#confirm").className = reject ? "btn alert" : "btn main";
  form.scrollIntoView({block:"nearest"});
  (form.querySelector("input, #choices button") || reason).focus({preventScroll:true});
}
function failure(message, stale = false) {
  $("#error").textContent = message;
  $("#error").hidden = false;
  $("#confirm").disabled = stale;
  $("#error").scrollIntoView({block:"nearest"});
}
function retrieve(selection) {
  return api("review?" + new URLSearchParams({domain:selection.domain, run:selection.run}));
}
form.onsubmit = async event => {
  event.preventDefault();
  if (busy || !answer || $("#confirm").disabled) return;
  const r = data.items[current];
  const payload = {domain:data.domain, run:data.run, review_id:current, version:r.version,
    prerequisites_version:r.prerequisites_version,
    previous_id:r.history.at(-1)?.decision_id ?? null, decision:answer, submission_id:crypto.randomUUID()};
  if (answer === "reject") {
    if (code) payload.reviewer_reason_code = code;
    if (reason.value.trim()) payload.reviewer_reason = reason.value.trim();
  } else {
    if (!reason.value.trim()) return failure("判断理由を入力してください。");
    payload.reason = reason.value;
  }
  if (answer === "revise") {
    const change = revision();
    if (!change.name) return failure("名称を入力してください。");
    if (change.candidate_id && !r.candidates.some(c => c.id === change.candidate_id))
      return failure("提示された候補から選んでください。");
    if (change.name === r.before.name && change.candidate_id === r.before.candidate_id)
      return failure("変更がありません。修正内容を確認してください。");
    payload.revision = change;
  }
  const confirmLabel = $("#confirm").textContent;
  $("#confirm").textContent = "保存を確認中…";
  $("#error").hidden = true;
  setBusy(true);
  try {
    let error;
    try {
      await api("decisions", {method:"POST", headers:{"Content-Type":"application/json"}, body:JSON.stringify(payload)});
    } catch (e) { error = e; }
    // 応答だけを失った場合も再送せず、同じ送信が最新履歴にあるか確かめる。
    const updated = await retrieve(payload);
    const fresh = updated.items[current], latest = fresh?.history.at(-1);
    if (latest?.submission_id !== payload.submission_id) {
      const stale = fresh?.version !== payload.version || (latest?.decision_id ?? null) !== payload.previous_id ||
        fresh?.prerequisites_version !== r.prerequisites_version;
      return failure(stale ? "対象または判定が変わりました。入力を控え、メニューから再読込してください。" :
        (error?.message || "保存を確認できませんでした。"), stale);
    }
    data = updated;
    skipped.delete(current);
    cancel();
    navigate(next());
    toast("判定を保存しました。オントロジーには未反映です");
  } catch (e) {
    failure("最新の履歴を確認できません。入力を控え、再読込してください。 " + e.message, true);
  } finally {
    $("#confirm").textContent = confirmLabel;
    setBusy(false);
  }
};

function runOptions() {
  $("#run").replaceChildren(...catalog[$("#domain").value].runs.map(id => new Option(id, id)));
}
function showMenu() {
  if (data) {
    $("#domain").value = data.domain;
    runOptions();
    $("#run").value = data.run;
  }
  menu.showModal();
}
async function load(selection) {
  if (busy || !canLeave()) return;
  menu.close();
  setBusy(true);
  $("#loading").hidden = false;
  $("#loading").textContent = "読み込み中…";
  try {
    const result = await retrieve(selection);
    const same = data?.domain === selection.domain && data.run === selection.run;
    data = result;
    labels = catalog[data.domain];
    if (!same) {
      skipped.clear();
      previous = [];
      collapsed.clear();
      tab = "all";
      queue.scrollTop = 0;
      for (const node of document.querySelectorAll(".filters input, .filters select")) node.value = "";
    }
    const original = $("#kind").value;
    options($("#kind"), {"": "すべての種類", ...Object.fromEntries(Object.values(data.items).map(r => [kind(r), types[kind(r)]]))});
    if (same && [...$("#kind").options].some(o => o.value === original)) $("#kind").value = original;
    previous = previous.filter(id => data.items[id]);
    const keep = same && data.items[current];
    current = keep ? current : null;
    show(current || next());
    $("#loading").hidden = true;
  } catch (error) {
    if (!data) $("#loading").textContent = error.message;
    else {
      $("#loading").hidden = true;
      toast("読込失敗。元の実行を表示中です。 " + error.message);
    }
  } finally { setBusy(false); }
}

for (const node of document.querySelectorAll("[data-icon]")) node.prepend(icon(node.dataset.icon));
for (const node of document.querySelectorAll("[data-close]")) node.onclick = () => node.closest("dialog").close();
for (const node of document.querySelectorAll(".filters input, .filters select")) node.oninput = () => renderQueue(true);
$("#yes").onclick = () => begin("approve");
$("#wait").onclick = () => begin("hold");
$("#no").onclick = () => begin("reject");
$("#cancel").onclick = cancel;
$("#details").onclick = details;
$("#view").onclick = () => {
  list = !list;
  const r = data.items[current];
  present(r, data.sources[r.source], labels, list, () => begin("reject"));
};
$("#skip").onclick = () => {
  if (!canLeave()) return;
  cancel();
  skipped.add(current);
  navigate(next());
};
$("#back").onclick = () => {
  if (!canLeave()) return;
  cancel();
  navigate(previous.pop(), false);
};
$("#resume").onclick = () => {
  skipped.clear();
  navigate(next() || Object.keys(data.items).find(id => state(data.items[id]) === "hold"));
};
$("#open").onclick = $("#reviewList").onclick = showQueue;
$("#more").onclick = showMenu;
$("#domain").onchange = runOptions;
$("#menu form").onsubmit = e => {
  e.preventDefault();
  load({domain:$("#domain").value, run:$("#run").value});
};
$("#reload").onclick = () => data ? load(data) : location.reload();
document.onkeydown = e => {
  if (busy || !current || e.isComposing || e.keyCode === 229 || e.repeat || e.ctrlKey || e.metaKey ||
      e.altKey || e.shiftKey || $("dialog[open]") || !form.hidden || e.target.matches("input,textarea,select,[contenteditable]")) return;
  const key = {"1":"approve", "2":"reject", "3":"hold"}[e.key];
  if (key) begin(key);
};
window.onbeforeunload = e => { if (!form.hidden && (reason.value || code || answer === "revise")) e.preventDefault(); };
$("#open").disabled = true;
if (catalog && Object.keys(catalog).length) {
  options($("#domain"), Object.fromEntries(Object.entries(catalog).map(([id, entry]) => [id, entry.name])));
  runOptions();
  await load({domain:$("#domain").value, run:$("#run").value});
} else {
  if (catalog) $("#loading").textContent = "閲覧できる実行がありません。";
  $("#more").disabled = true;
}
