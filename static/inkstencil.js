"use strict";

const $ = (id) => document.getElementById(id);
const settingsForm = $("settings");
const sides = ["reference", "impression"];
const boxes = ["box", "paper_reference", "paper_impression", "cut"];
const scalars = ["dx", "dy", "row", "scale", "ink_threshold"];
const edges = ["left", "top", "right", "bottom"];
const statuses = {
  both_ink: "均有墨", both_paper: "均为纸底", loss: "缺印", gain: "溢墨", unobserved: "缺证"
};
const labels = { reference: "参考", impression: "留样" };
const headNames = { narrow: "窄条", wide: "宽条" };
let card = null;
let allCards = [];
let captures = {};
let measure = null;
let mapImage = null;
let pick = null;
let lastPoint = null;
let probeRun = 0;
let mapRun = 0;
let work = false;

async function api(path, options) {
  const response = await fetch("/inkstencil" + path, options);
  const data = await response.json();
  if (!response.ok) throw new Error(data.error || "印样操作未完成");
  return data;
}

function cardURL(suffix, extra = {}) {
  const params = new URLSearchParams({ revision: card.revision, ...extra });
  return "/cards/" + card.id + suffix + "?" + params;
}

function notice(message, error = false) {
  $("message").textContent = message;
  $("message").dataset.error = error;
  $("message").hidden = !message;
}

async function run(callback) {
  if (work) return;
  work = true;
  notice("");
  try {
    await callback();
  } catch (error) {
    notice(error.message, true);
  } finally {
    work = false;
  }
}

function image(src) {
  return new Promise((resolve, reject) => {
    const photo = new Image();
    photo.onload = () => resolve(photo);
    photo.onerror = () => reject(new Error("无法加载印样图像"));
    photo.src = src;
  });
}

async function updateList() {
  const { cards } = await api("/cards");
  allCards = cards;
  const select = $("card-list");
  select.replaceChildren(new Option("选择保存的印样", ""));
  for (const item of cards) {
    select.add(new Option(item.name + (item.synthetic ? "（合成）" : ""), item.id));
  }
  select.value = card?.id || "";
  renderReprint();
}

function configure() {
  settingsForm.elements.cardName.value = card.name;
  for (const key of scalars) settingsForm.elements[key].value = card.settings[key];
  for (const box of boxes) {
    for (const edge of edges) settingsForm.elements[box + "-" + edge].value = card.settings[box][edge];
  }
  $("probe-x").max = card.sources.reference.width - 1;
  $("probe-y").max = card.sources.reference.height - 1;
  $("card-title").textContent = card.name;
  $("card-kind").textContent = card.synthetic ? "合成练习" : "印样卡";
  $("revision").textContent = "保存版本 " + card.revision;
}

function readSettings() {
  const settings = {};
  for (const name of scalars) settings[name] = settingsForm.elements[name].valueAsNumber;
  for (const box of boxes) {
    settings[box] = Object.fromEntries(edges.map((edge) => [
      edge, settingsForm.elements[box + "-" + edge].valueAsNumber
    ]));
  }
  return settings;
}

function shift(box, dx, dy) {
  return { left: box.left + dx, right: box.right + dx, top: box.top + dy, bottom: box.bottom + dy };
}

function outline(ctx, box, color, dashed = false) {
  const { left, top, right, bottom } = box;
  ctx.strokeStyle = color;
  ctx.lineWidth = 2.5;
  ctx.setLineDash(dashed ? [7, 5] : []);
  ctx.strokeRect(left + 1, top + 1, Math.max(0, right - left - 2), Math.max(0, bottom - top - 2));
  ctx.setLineDash([]);
}

function cross(ctx, point, color) {
  if (!point) return;
  const { x, y } = point;
  ctx.strokeStyle = "#161c22";
  ctx.lineWidth = 6;
  ctx.beginPath();
  ctx.moveTo(x - 11, y);
  ctx.lineTo(x + 11, y);
  ctx.moveTo(x, y - 11);
  ctx.lineTo(x, y + 11);
  ctx.stroke();
  ctx.strokeStyle = color;
  ctx.lineWidth = 2.5;
  ctx.stroke();
}

function paint() {
  if (!card) return;
  const saved = card.settings;
  for (const side of sides) {
    const photo = captures[side];
    const canvas = $("photo-" + side);
    if (!photo) continue;
    if (canvas.width !== photo.naturalWidth || canvas.height !== photo.naturalHeight) {
      canvas.width = photo.naturalWidth;
      canvas.height = photo.naturalHeight;
    }
    const ctx = canvas.getContext("2d");
    ctx.drawImage(side === "reference" && mapImage ? mapImage : photo, 0, 0);
    const isReference = side === "reference";
    const dx = isReference ? 0 : saved.dx;
    const dy = isReference ? 0 : saved.dy;
    outline(ctx, shift(saved.box, dx, dy), "#8e412e");
    outline(ctx, shift(saved.cut, dx, dy), "#357a6d", true);
    outline(ctx, saved["paper_" + side], "#5f6da3", true);
    const y = saved.row + dy + .5;
    ctx.strokeStyle = "#ba654d";
    ctx.lineWidth = 1.5;
    ctx.beginPath();
    ctx.moveTo(Math.max(0, saved.box.left + dx), y);
    ctx.lineTo(Math.min(canvas.width, saved.box.right + dx), y);
    ctx.stroke();
    cross(ctx, lastPoint?.[side], "#fcf6dc");
    if (pick?.side === side) cross(ctx, pick, "#eab151");
  }
}

function drawChart(rows) {
  const graph = $("profile-chart");
  const ctx = graph.getContext("2d");
  const w = graph.width;
  const h = graph.height;
  ctx.clearRect(0, 0, w, h);
  for (const value of [1, .5, 0]) {
    const y = 12 + (h - 30) * (1 - value);
    ctx.strokeStyle = "#434647";
    ctx.beginPath();
    ctx.moveTo(35, y);
    ctx.lineTo(w - 13, y);
    ctx.stroke();
    ctx.fillStyle = "#c0b9b0";
    ctx.font = "11px system-ui";
    ctx.fillText(value, 8, y + 4);
  }
  for (const [side, color] of [["reference", "#e6a988"], ["impression", "#85bcc1"]]) {
    ctx.beginPath();
    ctx.strokeStyle = color;
    ctx.lineWidth = 2;
    let drawing = false;
    rows.forEach((row, index) => {
      const value = row[side]?.ink;
      if (value == null) {
        drawing = false;
        return;
      }
      const x = 35 + (w - 48) * index / Math.max(1, rows.length - 1);
      const y = 12 + (h - 30) * (1 - value);
      if (drawing) ctx.lineTo(x, y);
      else ctx.moveTo(x, y);
      drawing = true;
    });
    ctx.stroke();
  }
}

function renderMeasurement() {
  const counts = $("counts");
  counts.replaceChildren();
  for (const [key, title] of Object.entries(statuses)) {
    const tile = document.createElement("div");
    const name = document.createElement("span");
    const count = document.createElement("strong");
    const unit = document.createElement("small");
    tile.className = "stat " + key;
    name.textContent = title;
    count.textContent = measure.coverage[key].toLocaleString("zh-CN") + " px";
    unit.textContent = measure.area_mm2[key].toLocaleString("zh-CN") + " mm²";
    tile.append(name, count, unit);
    counts.append(tile);
  }
  $("paired-note").textContent = measure.coverage.compared.toLocaleString("zh-CN") + " px 已配对";
  $("paper-levels").textContent = "纸底亮度 · 参考 " + measure.paper_levels.reference.toFixed(2) +
    " · 留样 " + measure.paper_levels.impression.toFixed(2);
  const rows = measure.profile;
  drawChart(rows);
  $("profile-empty").hidden = rows.length > 0;
  $("profile-empty").textContent = "当前横截线在检查框外。";
  const runs = $("loss-runs");
  runs.replaceChildren(document.createTextNode("缺印原段"));
  for (const loss of measure.loss_runs) {
    const item = document.createElement("button");
    item.type = "button";
    item.textContent = loss.first + "–" + loss.last + " · " + loss.width_mm + " mm";
    item.addEventListener("click", () => run(() => probe(loss.first, loss.source_y)));
    runs.append(item);
  }
  if (!measure.loss_runs.length) runs.append(document.createTextNode("无"));
  const cut = card.settings.cut;
  const scale = card.settings.scale;
  const mm = (length) => Number((length * scale).toFixed(3));
  $("cut-note").textContent = measure.cut_ready ?
    "裁样 " + mm(cut.right - cut.left) + " × " + mm(cut.bottom - cut.top) + " mm" :
    "裁样框跨出留样原片";
  for (const link of document.querySelectorAll("[data-export]")) {
    const enabled = link.dataset.export !== "cut.zip" || measure.cut_ready;
    link.setAttribute("aria-disabled", String(!enabled));
    if (enabled) link.href = "/inkstencil" + cardURL("/export/" + link.dataset.export);
    else link.removeAttribute("href");
  }
}

async function refreshMap() {
  const run = ++mapRun;
  mapImage = null;
  paint();
  if (!$("show-map").checked || !card) return;
  const next = await image("/inkstencil" + cardURL("/map.png"));
  if (run !== mapRun) return;
  mapImage = next;
  paint();
}

function renderReprint() {
  if (!card) return;
  const order = card.reprint;
  $("reprint-none").hidden = !!order;
  $("reprint-order").hidden = !order;
  if (!order) {
    $("reprint-status").textContent = "未开单";
    return;
  }
  const confirmed = order.status === "confirmed";
  $("reprint-status").textContent = confirmed ? "已确认" : "待核";
  $("reprint-head").textContent = headNames[order.head] + " · 列 " + order.first_column + "–" + order.last_column;
  $("reprint-promised").textContent = order.promised_longest + " px";
  $("reprint-overprint").textContent = order.overprint + " 列";
  $("reprint-measured").textContent = order.measured_longest == null ? "未测" : order.measured_longest + " px";
  const select = $("reprint-return-list");
  select.replaceChildren(new Option("选择今天补过的回件卡", ""));
  for (const item of allCards) {
    if (item.id === card.id) continue;
    select.add(new Option(item.name + (item.synthetic ? "（合成）" : ""), item.id));
  }
  select.value = order.return_card || "";
  $("reprint-confirm").disabled = confirmed || !order.return_card;
  $("reprint-replan").hidden = confirmed;
  $("reprint-note").textContent = confirmed
    ? "回件实测最长缺印未超过承诺，本单已确认。改选回件将回到待核。"
    : order.return_card
      ? "回件已测读，实测不超过承诺才可确认；改选回件会回到待核。"
      : "未选回件，本单待核。回件卡须是另一张今天补过的成对原照卡。";
}

async function applyReprint(next) {
  card = next;
  configure();
  renderReprint();
  await loadMeasurement();
}

async function loadMeasurement() {
  measure = await api(cardURL("/measurement"));
  renderMeasurement();
  await refreshMap();
}

async function openCard(next) {
  const nextCaptures = await Promise.all(sides.map((side) =>
    image("/inkstencil/cards/" + next.id + "/capture/" + side + ".png")));
  card = next;
  captures = Object.fromEntries(sides.map((side, index) => [side, nextCaptures[index]]));
  lastPoint = null;
  pick = null;
  $("point-result").textContent = "在原片上取点，或输入参考原片坐标。";
  $("probe-x").value = next.settings.box.left;
  $("probe-y").value = next.settings.row;
  $("gesture").textContent = "";
  for (const side of sides) {
    const source = card.sources[side];
    $("label-" + side).textContent = source.name + " · " + source.width + "×" + source.height;
  }
  configure();
  $("empty").hidden = true;
  $("desk").hidden = false;
  await Promise.all([loadMeasurement(), updateList()]);
}

async function save() {
  const payload = { settings: readSettings(), name: settingsForm.elements.cardName.value, revision: card.revision };
  card = await api("/cards/" + card.id, {
    method: "PATCH", headers: { "Content-Type": "application/json" }, body: JSON.stringify(payload)
  });
  configure();
  await Promise.all([loadMeasurement(), updateList()]);
  if (lastPoint) await probe(lastPoint.reference.x, lastPoint.reference.y);
  notice("已保存并更新当前测读。");
}

function formatPoint(point) {
  if (!point) return "没有对应原像素";
  const ink = point.ink == null ? "墨量缺证" : "墨量 " + point.ink.toFixed(3);
  return "(" + point.x + ", " + point.y + ") RGB " + point.rgb.join("/") + " · " + ink;
}

async function probe(x, y) {
  const run = ++probeRun;
  const next = await api(cardURL("/probe", { x, y }));
  if (run !== probeRun || next.revision !== card.revision) return;
  lastPoint = next;
  $("probe-x").value = x;
  $("probe-y").value = y;
  $("point-result").textContent = "参考 " + formatPoint(next.reference) +
    " · 留样 " + formatPoint(next.impression) + (next.delta !== null ? " · 墨量差 " + next.delta.toFixed(3) : "");
  paint();
}

function nativePoint(event, side) {
  const canvas = event.currentTarget;
  const border = canvas.getBoundingClientRect();
  const x = Math.max(0, Math.min(canvas.width - 1, Math.floor((event.clientX - border.left) * canvas.width / border.width)));
  const y = Math.max(0, Math.min(canvas.height - 1, Math.floor((event.clientY - border.top) * canvas.height / border.height)));
  return { x, y, side };
}

function opposite(point) {
  const isReference = point.side === "reference";
  return { x: point.x + (isReference ? card.settings.dx : -card.settings.dx),
           y: point.y + (isReference ? card.settings.dy : -card.settings.dy) };
}

function setBox(name, a, b) {
  const bounds = { left: Math.min(a.x, b.x), right: Math.max(a.x, b.x) + 1,
                   top: Math.min(a.y, b.y), bottom: Math.max(a.y, b.y) + 1 };
  for (const edge of edges) settingsForm.elements[name + "-" + edge].value = bounds[edge];
  settingsForm.elements[name + "-left"].closest("details").open = true;
}

async function handlePhoto(event, side) {
  const point = nativePoint(event, side);
  const mode = $("click-mode").value;
  const fromRef = side === "reference" ? point : opposite(point);
  if (mode === "probe" || mode === "row") {
    if (fromRef.x < 0 || fromRef.y < 0 || fromRef.x >= card.sources.reference.width || fromRef.y >= card.sources.reference.height) {
      throw new Error("这个留样像素未配到参考原片。");
    }
    if (mode === "probe") await probe(fromRef.x, fromRef.y);
    else {
      settingsForm.elements.row.value = fromRef.y;
      $("gesture").textContent = "已填写横截线 Y = " + fromRef.y + "。保存并测读后生效。";
    }
    return;
  }
  const previous = pick;
  const valid = mode === "align" ? previous?.side !== side : previous?.side === side;
  if (!previous || !valid) {
    if ((mode === "box" || mode === "cut") && side !== "reference") {
      throw new Error("请在参考原片上设置这个框。");
    }
    pick = point;
    $("gesture").textContent = mode === "align" ?
      "在另一张原片点同一个实物位置。" : "在同一张原片上点框的另一角。";
    paint();
    return;
  }
  pick = null;
  if (mode === "align") {
    const a = previous.side === "reference" ? previous : point;
    const b = previous.side === "impression" ? previous : point;
    settingsForm.elements.dx.value = b.x - a.x;
    settingsForm.elements.dy.value = b.y - a.y;
    $("gesture").textContent = "已用一对原点填写位移。保存并测读后生效。";
  } else {
    setBox(mode === "paper" ? "paper_" + side : mode, previous, point);
    $("gesture").textContent = "已填写" + labels[side] + "原片的框。保存并测读后生效。";
  }
  paint();
}

$("show-map").addEventListener("change", () => refreshMap().catch((error) => notice(error.message, true)));
$("click-mode").addEventListener("change", () => {
  pick = null;
  $("gesture").textContent = "";
  paint();
});
for (const side of sides) {
  $("photo-" + side).addEventListener("click", (event) => run(() => handlePhoto(event, side)));
}
$("probe-form").addEventListener("submit", (event) => {
  event.preventDefault();
  run(() => probe($("probe-x").valueAsNumber, $("probe-y").valueAsNumber));
});
settingsForm.addEventListener("submit", (event) => {
  event.preventDefault();
  run(save);
});
$("card-list").addEventListener("change", (event) => {
  const id = event.target.value;
  if (id) run(async () => openCard(await api("/cards/" + id)));
});
for (const button of [$("open-demo"), $("empty-demo")]) {
  button.addEventListener("click", () => run(async () => {
    await openCard(await api("/practice", { method: "POST" }));
  }));
}
$("toggle-import").addEventListener("click", () => {
  $("import-panel").hidden = !$("import-panel").hidden;
  $("toggle-import").setAttribute("aria-expanded", String(!$("import-panel").hidden));
});
$("import-form").addEventListener("submit", (event) => {
  event.preventDefault();
  run(async () => {
    await openCard(await api("/cards", { method: "POST", body: new FormData(event.target) }));
    event.target.reset();
    $("import-panel").hidden = true;
    $("toggle-import").setAttribute("aria-expanded", "false");
    notice("两张原片已保存。");
  });
});
for (const button of document.querySelectorAll("[data-prepare]")) {
  button.addEventListener("click", () => run(async () => {
    const result = await api(cardURL("/prepare", { side: button.dataset.prepare }), { method: "POST" });
    location.assign(result.url);
  }));
}
async function planOrder() {
  const data = await api("/cards/" + card.id + "/reprint", {
    method: "POST", headers: { "Content-Type": "application/json" },
    body: JSON.stringify({ revision: card.revision })
  });
  await applyReprint(data.card);
  const summary = Object.entries(data.heads)
    .map(([name, outcome]) => headNames[name] + "残段 " + outcome.longest + " px · 重压 " + outcome.overprint + " 列")
    .join("，");
  notice("已开补印单：" + headNames[card.reprint.head] + "。预测 " + summary + "。");
}
for (const button of [$("reprint-plan"), $("reprint-replan")]) {
  button.addEventListener("click", () => run(planOrder));
}
$("reprint-select-return").addEventListener("click", () => run(async () => {
  const returnId = $("reprint-return-list").value;
  if (!returnId) throw new Error("请先从印样卡列表选择今天补过的回件卡。");
  const next = await api("/cards/" + card.id + "/reprint/return", {
    method: "POST", headers: { "Content-Type": "application/json" },
    body: JSON.stringify({ revision: card.revision, return_card: returnId })
  });
  await applyReprint(next);
  notice("回件已测读：最长缺印 " + next.reprint.measured_longest + " px，本单承诺 " +
    next.reprint.promised_longest + " px。");
}));
$("reprint-confirm").addEventListener("click", () => run(async () => {
  const next = await api("/cards/" + card.id + "/reprint/confirm", {
    method: "POST", headers: { "Content-Type": "application/json" },
    body: JSON.stringify({ revision: card.revision })
  });
  await applyReprint(next);
  notice("回件实测未超过承诺，本单已确认。");
}));
updateList().catch((error) => notice(error.message, true));
