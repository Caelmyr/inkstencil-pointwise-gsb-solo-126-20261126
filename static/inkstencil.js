"use strict";

const $ = (id) => document.getElementById(id);
const settingsForm = $("settings");
const sides = ["reference", "impression"];
const boxes = ["box", "paper_reference", "paper_impression", "cut"];
const scalars = ["dx", "dy", "row", "scale", "ink_threshold"];
const grainScalars = ["grain_angle"];
const edges = ["left", "top", "right", "bottom"];
const statuses = {
  both_ink: "均有墨", both_paper: "均为纸底", loss: "缺印", gain: "溢墨", unobserved: "缺证"
};
const labels = { reference: "参考", impression: "留样" };
let card = null;
let captures = {};
let measure = null;
let mapImage = null;
let pick = null;
let lastPoint = null;
let probeRun = 0;
let mapRun = 0;
let work = false;
let grainResult = null;
let grainChoice = null;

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
  const select = $("card-list");
  select.replaceChildren(new Option("选择保存的印样", ""));
  for (const item of cards) {
    select.add(new Option(item.name + (item.synthetic ? "（合成）" : ""), item.id));
  }
  select.value = card?.id || "";
}

function configure() {
  settingsForm.elements.cardName.value = card.name;
  for (const key of scalars) settingsForm.elements[key].value = card.settings[key];
  for (const key of grainScalars) settingsForm.elements[key].value = card.settings[key];
  settingsForm.elements.cut_mode.value = card.settings.cut_mode || "manual";
  for (const box of boxes) {
    for (const edge of edges) settingsForm.elements[box + "-" + edge].value = card.settings[box][edge];
  }
  $("probe-x").max = card.sources.reference.width - 1;
  $("probe-y").max = card.sources.reference.height - 1;
  $("card-title").textContent = card.name;
  $("card-kind").textContent = card.synthetic ? "合成练习" : "印样卡";
  $("revision").textContent = "保存版本 " + card.revision;
  grainResult = null;
  grainChoice = null;
  $("grain-panel").hidden = true;
}

function readSettings() {
  const settings = {};
  for (const name of scalars) settings[name] = settingsForm.elements[name].valueAsNumber;
  for (const name of grainScalars) settings[name] = settingsForm.elements[name].valueAsNumber;
  settings.cut_mode = settingsForm.elements.cut_mode.value;
  for (const box of boxes) {
    settings[box] = Object.fromEntries(edges.map((edge) => [
      edge, settingsForm.elements[box + "-" + edge].valueAsNumber
    ]));
  }
  settings.grain_window = card?.settings?.grain_window ?? null;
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

function polygonOutline(ctx, polygon, color) {
  if (!polygon || polygon.length < 3) return;
  ctx.strokeStyle = color;
  ctx.lineWidth = 2.5;
  ctx.setLineDash([9, 5]);
  ctx.beginPath();
  ctx.moveTo(polygon[0][0], polygon[0][1]);
  for (let i = 1; i < polygon.length; i++) ctx.lineTo(polygon[i][0], polygon[i][1]);
  ctx.closePath();
  ctx.stroke();
  ctx.setLineDash([]);
}

function grainPolygon(settings) {
  const window = settings.grain_window;
  if (settings.cut_mode !== "grain" || !window) return null;
  // Rebuild the polygon from the saved center, angle and cut-box size.
  const width = settings.cut.right - settings.cut.left;
  const height = settings.cut.bottom - settings.cut.top;
  const theta = window.angle * Math.PI / 180;
  const ux = Math.cos(theta), uy = Math.sin(theta);
  const vx = -uy, vy = ux;
  const hx = width / 2, hy = height / 2;
  const cx = window.center_x, cy = window.center_y;
  return [
    [cx - hx * ux - hy * vx, cy - hx * uy - hy * vy],
    [cx + hx * ux - hy * vx, cy + hx * uy - hy * vy],
    [cx + hx * ux + hy * vx, cy + hx * uy + hy * vy],
    [cx - hx * ux + hy * vx, cy - hx * uy + hy * vy]
  ];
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
    const knife = grainPolygon(saved);
    if (knife) polygonOutline(ctx, knife.map(([x, y]) => [x + dx, y + dy]), "#e8c15f");
    const preview = grainChoicePolygon();
    if (preview) polygonOutline(ctx, preview.map(([x, y]) => [x + dx, y + dy]), "#f0d28a");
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

function grainChoicePolygon() {
  if (!grainResult || !grainChoice) return null;
  return grainChoice.polygon;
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
  if (card.settings.cut_mode === "grain" && card.settings.grain_window) {
    const gw = card.settings.grain_window;
    $("cut-note").textContent = measure.cut_ready ?
      "纸纹斜窗 " + mm(gw.width) + " × " + mm(gw.height) + " mm · 方向 " + gw.angle +
      "° · 下载为两张顺刀线旋正、同宽高的图片" :
      "纸纹窗无效，请重新寻窗或切回手填裁样";
  } else {
    $("cut-note").textContent = measure.cut_ready ?
      "手填裁样 " + mm(cut.right - cut.left) + " × " + mm(cut.bottom - cut.top) + " mm" :
      "裁样框跨出留样原片";
  }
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

function describeGrain(entry, recommended) {
  return (recommended ? "推荐窗" : "备选窗") +
    " · 整笔 " + entry.intact_strokes + " 笔 · 窗边切断 " + entry.cut_strokes +
    " 笔 · 缺印 " + entry.loss_pixels.toLocaleString("zh-CN") + " px（" +
    entry.loss_area_mm2.toLocaleString("zh-CN") + " mm²）";
}

function renderGrain(result) {
  grainResult = result;
  grainChoice = result.recommended;
  $("grain-panel").hidden = false;
  const total = result.total_strokes;
  const rec = result.recommended;
  $("grain-summary").textContent =
    "纸纹 " + result.angle + "° · 窗宽高 " + result.window_width + "×" + result.window_height +
    " px · 共扫描 " + result.candidate_count.toLocaleString("zh-CN") + " 个位置、图中连通着墨 " +
    total + " 笔。推荐窗留下整笔 " + rec.intact_strokes + " 笔，窗边切断 " + rec.cut_strokes +
    " 笔，窗内缺印 " + rec.loss_pixels.toLocaleString("zh-CN") + " px（" +
    rec.loss_area_mm2.toLocaleString("zh-CN") + " mm²）。";
  const choices = $("grain-choices");
  choices.replaceChildren();
  const entries = [["recommended", result.recommended, true],
                   ...result.alternatives.map((entry) => ["alternative", entry, false])];
  for (const [kind, entry, recommended] of entries) {
    const button = document.createElement("button");
    button.type = "button";
    button.className = "grain-choice" + (recommended ? " selected" : "");
    button.dataset.kind = kind;
    button.textContent = describeGrain(entry, recommended);
    button.addEventListener("click", () => {
      grainChoice = entry;
      for (const el of choices.querySelectorAll(".grain-choice")) el.classList.remove("selected");
      button.classList.add("selected");
      paint();
    });
    choices.append(button);
  }
  paint();
}

async function grainSearch() {
  // Persist current form values first so the search uses the latest angle,
  // cut size, threshold and displacement without a separate manual save.  A
  // search itself never adopts a window, so keep any stale grain window from
  // blocking the measurement while the user is still choosing a position.
  const settings = readSettings();
  settings.cut_mode = "manual";
  const payload = { settings, name: settingsForm.elements.cardName.value,
                    revision: card.revision };
  card = await api("/cards/" + card.id, {
    method: "PATCH", headers: { "Content-Type": "application/json" }, body: JSON.stringify(payload)
  });
  configure();
  settingsForm.elements.cut_mode.value = "manual";
  try {
    const result = await api(cardURL("/grain-search", {}), { method: "POST" });
    renderGrain(result);
    notice("寻窗完成：已在检查框内按纸纹方向扫描全部可落窗位置。");
  } catch (error) {
    $("grain-panel").hidden = true;
    throw error;
  }
}

async function adoptGrain() {
  if (!grainResult || !grainChoice) return;
  const settings = readSettings();
  settings.cut_mode = "grain";
  settings.grain_window = {
    center_x: grainChoice.center.x, center_y: grainChoice.center.y,
    angle: grainResult.angle,
    width: grainResult.window_width, height: grainResult.window_height
  };
  const payload = { settings, name: settingsForm.elements.cardName.value, revision: card.revision };
  card = await api("/cards/" + card.id, {
    method: "PATCH", headers: { "Content-Type": "application/json" }, body: JSON.stringify(payload)
  });
  configure();
  await Promise.all([loadMeasurement(), updateList()]);
  notice("已采用纸纹窗，刀线显示在两张原片上，可直接下载顺刀线旋正的裁样。");
}

function clearGrain() {
  settingsForm.elements.cut_mode.value = "manual";
  grainResult = null;
  grainChoice = null;
  $("grain-panel").hidden = true;
  paint();
  notice("已切回手填横平竖直裁样，保存后生效。");
}

$("grain-search").addEventListener("click", () => run(grainSearch));
$("grain-adopt").addEventListener("click", () => run(adoptGrain));
$("grain-clear").addEventListener("click", clearGrain);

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
updateList().catch((error) => notice(error.message, true));
