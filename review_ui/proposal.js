// 事例内の表記と、事例を超えて使う概念を分けて表示する。
export const $ = selector => document.querySelector(selector);
export const missing = "記録なし";
export const types = {
  FACT: "事実", REL: "関係", LINK: "概念の照合", CONCEPT: "新しい概念", ALIAS: "別名",
  IS_A: "上下関係", new_parent: "上位概念の新設", hold: "照合の保留", invalid: "検証エラー",
  reparent: "親の変更", redefine: "再定義", merge: "統合", split: "分割",
  delete: "削除", new_relation: "関係型の新設",
};
const relations = {ACTOR: "動作主", PARTICIPANT: "当事者", STATE_OF: "状態の対象", OBJECT: "対象"};
const statuses = {near_miss: "未遂", negated: "否定", intended: "目的", attempted: "試み",
  possible: "可能性", unknown: "不明"};
const kinds = {Entity: "実体", State: "状態", Event: "出来事"};

export function el(tag, text, cls) {
  const node = document.createElement(tag);
  if (text != null) node.textContent = text;
  if (cls) node.className = cls;
  return node;
}
export function button(text, action, cls) {
  const node = el("button", text, cls);
  node.type = "button";
  node.onclick = action;
  return node;
}
export function icon(name) {
  const svg = document.createElementNS("http://www.w3.org/2000/svg", "svg");
  const use = document.createElementNS(svg.namespaceURI, "use");
  svg.setAttribute("class", "icon");
  svg.setAttribute("aria-hidden", "true");
  use.setAttribute("href", "#i-" + name);
  svg.append(use);
  return svg;
}
export const kind = r => r.category === "invalid" ? "invalid" : r.op || r.category;
const term = (type, labels) => labels.relations[type] || relations[type] || type || missing;
function status(node, labels) {
  if (node.status === "actual") return node.kind === "State" ? "肯定" : labels.actual;
  return statuses[node.status] || "";
}

export function topic(r, labels) {
  const name = r.label || missing;
  switch (kind(r)) {
    case "FACT": return [name, status(r.node, labels)].filter(Boolean).join(" ・ ");
    case "REL": return [r.left || missing, term(r.body.type, labels), r.right || missing].join(" → ");
    case "LINK": return (r.node.surface || r.left || missing) + " → " + (r.right || missing);
    case "IS_A": return (r.left || missing) + " → " + (r.right || missing);
    case "ALIAS": return name + " ≒ " + (r.right || missing);
    case "invalid": return r.hold || name;
    default: return name;
  }
}
function question(r, labels) {
  const a = "「" + (r.left || missing) + "」", b = "「" + (r.right || missing) + "」";
  const x = "「" + (r.label || missing) + "」";
  const st = status(r.node, labels);
  if (r.restriction && r.category === "review") return "対象が不明なこの案を、引き続き保留しますか？";
  switch (kind(r)) {
    case "FACT":
      if (r.node.status === "negated") return x + "は原文で否定されていますか？";
      return st ? x + "を「" + st + "」として記録してよいですか？" : "原文から" + x + "を読み取れますか？";
    case "REL": {
      const relation = r.body.type;
      const phrase = labels.questions[relation] || {
        ACTOR: "{a}の主体は{b}ですか？", PARTICIPANT: "{b}はこの{a}の当事者ですか？",
        OBJECT: "{a}の対象は{b}ですか？", STATE_OF: "{a}は{b}の状態ですか？",
      }[relation];
      if (phrase) return phrase.replace(/\{[ab]\}/g, key => key === "{a}" ? a : b);
      return a + "の" + term(relation, labels) + "は" + b + "ですか？";
    }
    case "CONCEPT": return "この定義で" + x + "を新しく登録しますか？";
    case "LINK": return "この記述は" + b + "を指していますか？";
    case "ALIAS": return x + "を" + b + "の別名にしますか？";
    case "IS_A": return a + "は" + b + "の一種ですか？";
    case "new_parent": return x + "を上位概念にする案を保留しますか？";
    case "invalid": return "この検証エラーを保留に残しますか？";
    case "hold": return x + "の照合を引き続き保留しますか？";
    default: return "この変更案を引き続き保留しますか？";
  }
}

// 一致位置は原文の欄ごとに調べる。引用の外へ表記を探しに行かない。
function matches(text, word) {
  const result = [];
  if (word) {
    for (let i = text.indexOf(word); i !== -1; i = text.indexOf(word, i + 1)) result.push(i);
  }
  return result;
}
function evidence(r, source, labels) {
  const box = $("#source");
  box.replaceChildren();
  const words = r.op === "REL" ? [r.left_node.surface, r.right_node.surface] : [r.node.surface || r.body.surface];
  const notes = new Set();
  if (!r.evidence.length) notes.add("引用の記録はありません。");
  if (r.evidence.some(q => !q.quote || !source.fields[q.field]?.includes(q.quote))) {
    notes.add("原文と一致しない引用があります。");
  }
  for (const [field, text] of Object.entries(source.fields)) {
    const quotes = r.evidence.filter(q => q.field === field);
    const p = el("p", null, "field" + (quotes.length ? "" : " context"));
    p.append(el("strong", labels.fields[field] || field));
    const ranges = [];
    for (const q of quotes) {
      const offsets = matches(text, q.quote);
      if (!offsets.length) continue;
      const parts = [...new Set(words.filter(Boolean))].flatMap(word => {
        const found = matches(q.quote, word);
        return found.map(i => ({i, len: word.length, ambiguous: found.length > 1}));
      });
      if (!parts.length && words.some(Boolean)) {
        notes.add("引用内に表記が見つかりません。");
        continue;
      }
      if (!parts.length) parts.push({i: 0, len: q.quote.length});
      for (const offset of offsets) {
        for (const part of parts) {
          const ambiguous = offsets.length > 1 || part.ambiguous;
          if (ambiguous) notes.add("複数の一致箇所を薄く表示しています。");
          const start = offset + part.i;
          ranges.push({start, end: start + part.len, ambiguous});
        }
      }
    }
    // 重なる候補は一続きにして原文を二重に出さない。
    const merged = [];
    for (const range of ranges.sort((a, b) => a.start - b.start)) {
      const prev = merged.at(-1);
      if (prev && prev.end > range.start) {
        prev.end = Math.max(prev.end, range.end);
        prev.ambiguous ||= range.ambiguous;
      } else merged.push(range);
    }
    let pos = 0;
    for (const {start, end, ambiguous} of merged) {
      p.append(text.slice(pos, start), el("mark", text.slice(start, end), ambiguous ? "faint" : ""));
      pos = end;
    }
    p.append(text.slice(pos));
    box.append(p);
  }
  for (const note of notes) box.append(el("p", note, "info"));
}

function target(text, cls, reject) {
  const node = button(text, reject, "target " + cls);
  node.title = "この提案の却下理由を開く";
  node.setAttribute("aria-label", "判定対象：" + text + "。却下理由を開く");
  const light = on => document.querySelectorAll("#source mark:not(.faint)").forEach(m => m.classList.toggle("lit", on));
  node.onfocus = node.onmouseenter = () => light(true);
  node.onblur = node.onmouseleave = () => light(false);
  return node;
}
function detail(title, text) {
  const d = el("div", null, "detail");
  d.append(el("strong", title), text || missing);
  return d;
}

function facts(box, r, labels, list, reject) {
  const isFact = r.op === "FACT";
  function fact(node, focus) {
    const name = node.label || missing;
    const element = focus ? target(name, "node", reject) : el("div", name, "node");
    const state = [kinds[node.kind], status(node, labels)].filter(Boolean).join(" ・ ");
    if (state) element.append(el("small", state));
    if (node.surface && name !== node.surface) element.append(el("small", "原文：" + node.surface));
    return element;
  }
  const graph = el("div", null, list ? "lines" : "graph");
  const links = isFact ? r.links : [{outgoing: true, type: r.body.type, node: r.right_node}];
  const first = isFact ? r.node : r.left_node;
  if (!links.length) {
    box.append(fact(first, true));
  } else if (list) {
    const text = isFact ? topic(r, labels) + "　原文：" + (first.surface || missing) : topic(r, labels);
    graph.append(target(text, "focusbox", reject));
    for (const edge of isFact ? links : []) {
      const ends = [first, edge.node];
      if (!edge.outgoing) ends.reverse();
      const line = el("div", null, "row");
      line.append(fact(ends[0], false), "→ " + term(edge.type, labels) + " →", fact(ends[1], false));
      graph.append(line);
    }
    box.append(graph);
  } else {
    // 事実は一つのノードにまとめ、入ってくる関係は矢印も逆向きにする。
    const anchor = fact(first, isFact);
    const visible = links.slice(0, 3);
    anchor.style.gridRow = "span " + visible.length;
    graph.append(anchor);
    for (const edge of visible) {
      const label = term(edge.type, labels);
      graph.append(isFact ? el("div", label, "relation" + (edge.outgoing ? "" : " reverse")) :
        target(label, "relation", reject), fact(edge.node, false));
    }
    box.append(graph);
    if (visible.length < links.length) {
      box.append(el("p", "関連する " + links.length + " 件のうち3件を表示。リストで全件を確認できます。", "caption"));
    }
  }
  if (isFact && !links.length) box.append(el("p", "関連する関係の記録はありません。", "caption"));
  return isFact ? "今回の事実だけを判断します。" : "両端を結ぶ、この向きの関係だけを判断します。";
}

function compare(box, a, b, reject) {
  const pair = el("div", null, "compare");
  for (const [i, [caption, name]] of [a, b].entries()) {
    const col = el("div");
    col.append(el("span", caption, "eyebrow"), i ? el("div", name, "node") : target(name, "node", reject));
    if (i) pair.append(icon("arrow"));
    pair.append(col);
  }
  box.append(pair);
}

export function present(r, source, labels, list, reject) {
  const t = kind(r), graph = t === "FACT" || t === "REL";
  const header = $("#panelTitle"), box = $("#proposal");
  const name = r.label || missing, right = r.right || missing;
  const titles = {FACT: "抽出された事実", REL: "提案された関係", ALIAS: "別名の提案",
    LINK: "分類の提案", IS_A: "上下関係", CONCEPT: "新しい概念", new_parent: "親の新設"};
  $("#type").textContent = types[t] + (["FACT","REL","ALIAS"].includes(t) ? "の確認" : "");
  $("#question").textContent = question(r, labels);
  $("#meta").textContent = labels.name + "　" + r.source;
  $("#view").hidden = !graph;
  $("#view").replaceChildren(icon(list ? "graph" : "list"), list ? "図" : "リスト");
  header.replaceChildren(icon(graph ? "graph" : "tree"), titles[t] || "確認が必要な内容");
  evidence(r, source, labels);
  box.replaceChildren();
  let scope;
  if (graph) scope = facts(box, r, labels, list, reject);
  else if (t === "ALIAS" || t === "LINK") {
    const alias = t === "ALIAS";
    compare(box, alias ? ["追加する別名", name] : ["今回の表記", r.node.surface || r.left || missing],
      [alias ? "既存の概念" : "分類先の概念", right], reject);
    box.append(detail(alias ? "既存の定義" : "分類先の定義", r.right_node.definition));
    scope = alias ? "別の事例でも、同じ意味の表記として扱う提案です。" : "今回の表記だけを分類します。別名の登録ではありません。";
  } else if (t === "IS_A" || t === "new_parent") {
    if (t === "IS_A") {
      compare(box, ["下位概念", r.left || missing], ["上位概念", right], reject);
      box.append(detail("下位概念の定義", r.left_node.definition), detail("上位概念の定義", r.right_node.definition));
      scope = "下位から上位への関係だけを判断します。";
    } else {
      box.append(target(name, "focusbox", reject), detail("指定された子候補", r.candidate_id ? right : "指定なし"));
      if (r.candidate_id) box.append(detail("子候補の定義", r.right_node.definition));
      scope = "既存の親への分類ではなく、新しい親を作る案です。";
    }
  } else {
    box.append(target(r.label || r.body.quote || r.body.type || types[t], "focusbox", reject));
    if (t === "CONCEPT") {
      box.append(detail("一般定義", r.body.definition));
      scope = "この名前と定義の登録だけを判断します。";
    } else {
      if (r.candidate_id) box.append(detail("提案の対象", right), detail("定義", r.right_node.definition));
      if (r.body.surface) box.append(detail("原文表記", r.body.surface));
      if (r.reason && t !== "invalid") box.append(detail("提案理由", r.reason));
    }
  }
  const caption = el("p", null, "caption");
  caption.append(el("b", "判定対象"), "を押すと却下理由を入力できます。");
  if (scope) caption.append(el("br"), scope);
  box.append(caption);
}
