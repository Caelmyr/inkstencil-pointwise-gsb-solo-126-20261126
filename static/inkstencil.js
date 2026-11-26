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
let card = null;
let captures = {};
let measure = null;
let mapImage = null;
let pick = null;
let lastPoint = null;
let probeRun = 0;
let mapRun = 0;
let stripeRun = 0;
let stripeBundle = null;
let stripeAdopted = null;
let stripeResult = null;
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
  const select = $("card-list");
  select.replaceChildren(new Option("选择保存的印样", ""));
  for (const item of cards) {
    select.add(new Option(item.name + (item.synthetic ? "（合成）" : ""), item.id));
  }
  select.value = card?.id || "";
}

function configure() {
  settingsForm.elements.cardName.value = card.name;
  for (const key of scalars) {
    const value = card.settings[key];
    settingsForm.elements[key].value = value == null ? "" : value;
  }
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

function sameBox(a, b) {
  return !!a && !!b && edges.every((edge) => a[edge] === b[edge]);
}

function geometryContains(box, x, y) {
  return !!box && x >= box.left && x < box.right && y >= box.top && y < box.bottom;
}

function currentFormBoxMatchesSaved() {
  return sameBox(readSettings().box, card?.settings.box);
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
    if (isReference) drawStripeOverlay(ctx);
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

function formatMM(value) {
  if (value == null || !Number.isFinite(value)) return "留空";
  return Number(value).toFixed(3);
}

function renderStripeBundle() {
  const summary = $("stripe-summary");
  const button = $("stripe-adopt");
  const lineBox = $("stripe-lines");
  if (!stripeBundle) {
    button.disabled = true;
    lineBox.replaceChildren();
    return;
  }
  const adopted = stripeAdopted?.revision === stripeBundle.revision &&
    stripeAdopted?.angle_deg === stripeBundle.angle_deg;
  summary.textContent = (adopted ? "已采用 · " : "候选方向，待确认 · ") + stripeBundle.summary;
  button.disabled = false;
  button.textContent = adopted ? "已确认采用（可再次确认）" : "确认并采用此方向";
  lineBox.replaceChildren();
  for (const line of stripeBundle.lines) {
    const chip = document.createElement("span");
    chip.className = "stripe-chip " + (line.included ? "included" : "excluded");
    chip.dataset.lineId = line.id;
    chip.dataset.included = String(line.included);
    chip.title = line.reason;
    chip.textContent = line.id + (line.included ? " ✓" : " —");
    lineBox.append(chip);
  }
}

async function refreshStripeBundle() {
  stripeBundle = null;
  renderStripeBundle();
  try {
    stripeBundle = await api(cardURL("/stripe-bundle"));
  } catch (error) {
    stripeBundle = null;
    $("stripe-summary").textContent = "尚未选出可采用的墨条束：" + error.message;
  }
  renderStripeBundle();
  paint();
  return stripeBundle;
}

async function ensureStripeAdopted(useOriginalEntry = true) {
  if (!currentFormBoxMatchesSaved()) {
    throw new Error("检查框有未保存改动；请先「保存并测读」，再用新框选束确认。");
  }
  if (!stripeBundle) await refreshStripeBundle();
  if (!stripeBundle) throw new Error("当前检查框内没有可采用的墨条束。");
  stripeAdopted = stripeBundle;
  $("stripe-enabled").checked = true;
  $("click-mode").value = useOriginalEntry ? "row" : "stripe";
  $("gesture").textContent = "已采用 " + stripeBundle.angle_deg.toFixed(1) +
    "° 墨条束。请用「取横截线」在参考原照当前检查框内点一下；取消勾选或点「切回普通原行」可恢复普通原行。";
  renderStripeBundle();
  paint();
}

function ordinaryRowMode() {
  $("stripe-enabled").checked = false;
  $("click-mode").value = "row";
  $("gesture").textContent = "已切回普通水平原行；点击参考原片填写 Y，保存并测读后生效。";
  paint();
}

function renderStripeResult() {
  if (!stripeResult) return;
  $("stripe-result").textContent = stripeResult.summary;
  const list = $("stripe-measurements");
  list.replaceChildren();
  const crossingByIndex = new Map((stripeResult.crossings || stripeResult.measurements || [])
    .map((item) => [item.index, item]));
  for (const item of stripeResult.line_results || []) {
    const crossing = crossingByIndex.get(item.crossing_index);
    const row = document.createElement("li");
    row.className = "stripe-measurement " + item.status;
    row.dataset.lineId = item.line_id;
    row.dataset.status = item.status;
    row.dataset.widthMm = item.width_mm ?? "";
    row.dataset.pitchMm = item.pitch_to_next_mm ?? "";
    row.dataset.openingMm = item.opening_mm ?? "";
    row.dataset.widthPx = item.width_px ?? "";
    const width = item.width_mm == null ? "宽留空" :
      "宽 " + formatMM(item.width_mm) + " mm（" + item.width_px + " px）";
    const pitch = item.pitch_to_next_mm == null ? "下一节距留空" :
      "到 " + item.next_line_id + " 节距 " + formatMM(item.pitch_to_next_mm) +
      " mm（" + item.pitch_to_next_px + " px）";
    const opening = item.opening_mm == null ? "" :
      " · 净开口 " + formatMM(item.opening_mm) + " mm";
    let sides = "";
    if (item.status === "measured" && crossing?.left && crossing?.right) {
      sides = " · 两侧 (" + crossing.left.x + "," + crossing.left.y + ")/(" +
        crossing.right.x + "," + crossing.right.y + ")";
    }
    row.textContent = item.line_id + " · " + width + " · " + pitch + opening +
      " · " + item.reason + sides;
    list.append(row);
  }
}

async function measureStripe(x, y) {
  if (!stripeAdopted || !$("stripe-enabled").checked) {
    await ensureStripeAdopted($("click-mode").value !== "stripe");
  }
  if (!currentFormBoxMatchesSaved()) {
    throw new Error("检查框已改动；请先保存并用新框重新选束确认。");
  }
  const token = ++stripeRun;
  const data = await api(cardURL("/stripe-measure", {
    x, y, angle: stripeAdopted.angle_deg
  }));
  if (token !== stripeRun || data.revision !== card.revision) return;
  stripeResult = data;
  $("probe-x").value = x;
  $("probe-y").value = y;
  renderStripeResult();
  paint();
}

function stripeLabel(ctx, text, x, y, color = "#f7e7b5") {
  const fontSize = Math.max(13, Math.round(ctx.canvas.width / 48));
  ctx.font = "700 " + fontSize + "px system-ui, sans-serif";
  const metrics = ctx.measureText(text);
  const pad = Math.max(4, fontSize * .35);
  ctx.fillStyle = "rgba(18,22,24,.82)";
  ctx.fillRect(x - metrics.width / 2 - pad, y - fontSize * .75,
               metrics.width + pad * 2, fontSize * 1.25);
  ctx.fillStyle = color;
  ctx.textAlign = "center";
  ctx.textBaseline = "middle";
  ctx.fillText(text, x, y);
}

function drawStripeOverlay(ctx) {
  if (!$("stripe-enabled").checked || !stripeAdopted) return;
  const plan = stripeAdopted;
  ctx.save();
  ctx.lineCap = "round";
  for (const line of plan.lines || []) {
    if (!line.included) continue;
    ctx.strokeStyle = "rgba(133,188,193,.42)";
    ctx.lineWidth = Math.max(1.2, ctx.canvas.width / 650);
    for (const segment of line.segments || []) {
      ctx.beginPath();
      ctx.moveTo(segment.start.x + .5, segment.start.y + .5);
      ctx.lineTo(segment.end.x + .5, segment.end.y + .5);
      ctx.stroke();
    }
  }
  if (stripeResult && stripeResult.bundle?.angle_deg === plan.angle_deg) {
    const transect = stripeResult.transect;
    ctx.strokeStyle = "rgba(247,225,150,.9)";
    ctx.lineWidth = Math.max(1.5, ctx.canvas.width / 520);
    ctx.setLineDash([10, 7]);
    ctx.beginPath();
    ctx.moveTo(transect.start.x + .5, transect.start.y + .5);
    ctx.lineTo(transect.end.x + .5, transect.end.y + .5);
    ctx.stroke();
    ctx.setLineDash([]);

    const radius = Math.max(4.5, ctx.canvas.width / 150);
    for (const item of stripeResult.measurements || []) {
      if (item.status === "measured") {
        ctx.strokeStyle = "rgba(230,169,136,.72)";
        ctx.lineWidth = Math.max(3, ctx.canvas.width / 260);
        ctx.beginPath();
        ctx.moveTo(item.left.x, item.left.y);
        ctx.lineTo(item.right.x, item.right.y);
        ctx.stroke();
        for (const side of [item.left, item.right]) {
          ctx.beginPath();
          ctx.arc(side.x, side.y, radius, 0, Math.PI * 2);
          ctx.fillStyle = "#fcf6dc";
          ctx.fill();
          ctx.lineWidth = Math.max(2, ctx.canvas.width / 500);
          ctx.strokeStyle = "#7b2f24";
          ctx.stroke();
        }
        stripeLabel(ctx, (item.width_mm ?? 0).toFixed(2),
                    item.center.x, item.center.y - radius * 2.2);
      } else if (item.center) {
        const { x, y } = item.center;
        ctx.strokeStyle = "#ff8b7d";
        ctx.lineWidth = Math.max(2.5, ctx.canvas.width / 430);
        ctx.beginPath();
        ctx.moveTo(x - radius, y - radius);
        ctx.lineTo(x + radius, y + radius);
        ctx.moveTo(x + radius, y - radius);
        ctx.lineTo(x - radius, y + radius);
        ctx.stroke();
      }
    }
  }
  ctx.restore();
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
  stripeBundle = null;
  stripeAdopted = null;
  stripeResult = null;
  stripeRun += 1;
  $("stripe-enabled").checked = false;
  $("stripe-result").textContent = "";
  $("stripe-measurements").replaceChildren();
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
  await Promise.all([loadMeasurement(), updateList(), refreshStripeBundle()]);
}

async function save() {
  const payload = { settings: readSettings(), name: settingsForm.elements.cardName.value, revision: card.revision };
  const oldBox = card.settings.box;
  const hadStripeAdoption = !!stripeAdopted;
  card = await api("/cards/" + card.id, {
    method: "PATCH", headers: { "Content-Type": "application/json" }, body: JSON.stringify(payload)
  });
  configure();
  const boxChanged = !sameBox(oldBox, card.settings.box);
  stripeResult = null;
  stripeAdopted = null;
  $("stripe-enabled").checked = false;
  $("stripe-result").textContent = "";
  $("stripe-measurements").replaceChildren();
  await Promise.all([loadMeasurement(), updateList(), refreshStripeBundle()]);
  if (!boxChanged && hadStripeAdoption && stripeBundle) {
    stripeAdopted = stripeBundle;
    $("stripe-enabled").checked = true;
    renderStripeBundle();
    paint();
  } else if (boxChanged) {
    $("gesture").textContent = "检查框已更改：已按新框重新选束，请查看纳入线号并点「采用此方向」确认。";
  }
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
  const stripeWanted = mode === "stripe" ||
    (mode === "row" && $("stripe-enabled").checked && !!stripeAdopted);
  if (mode === "probe" || mode === "row" || mode === "stripe") {
    if (fromRef.x < 0 || fromRef.y < 0 || fromRef.x >= card.sources.reference.width || fromRef.y >= card.sources.reference.height) {
      throw new Error("这个留样像素未配到参考原片。");
    }
    if (stripeWanted) {
      if (!geometryContains(card.settings.box, fromRef.x, fromRef.y)) {
        throw new Error("墨条束截线点请点在当前检查框内；测读只使用该框中的像素。");
      }
      await measureStripe(fromRef.x, fromRef.y);
      return;
    }
    if (mode === "probe") await probe(fromRef.x, fromRef.y);
    else {
      settingsForm.elements.row.value = fromRef.y;
      $("gesture").textContent = "已填写普通原行 Y = " + fromRef.y + "。保存并测读后生效。";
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
  const mode = $("click-mode").value;
  if (mode === "row") {
    // The original row entry is shared: the checkbox decides whether it uses the
    // adopted stripe normal or the legacy horizontal Y reading.
    if ($("stripe-enabled").checked && stripeAdopted) {
      $("gesture").textContent = "墨条束已采用：在当前检查框内点一下，即沿法线垂直测宽和节距。";
    } else {
      $("gesture").textContent = "普通原行模式：点击参考原片填写横截线 Y，保存并测读后生效。";
    }
  } else if (mode === "stripe") {
    $("stripe-enabled").checked = true;
    run(async () => {
      try {
        await ensureStripeAdopted(false);
      } catch (error) {
        $("stripe-enabled").checked = false;
        $("click-mode").value = "row";
        throw error;
      }
    });
  } else {
    $("gesture").textContent = "";
  }
  paint();
});
$("stripe-refresh").addEventListener("click", () => run(async () => {
  if (!currentFormBoxMatchesSaved()) await save();
  else await refreshStripeBundle();
}));
$("stripe-adopt").addEventListener("click", () => run(() => ensureStripeAdopted(true)));
$("stripe-normal").addEventListener("click", () => run(() => ordinaryRowMode()));
$("stripe-enabled").addEventListener("change", () => run(async () => {
  try {
    if ($("stripe-enabled").checked) await ensureStripeAdopted(true);
    else ordinaryRowMode();
  } catch (error) {
    $("stripe-enabled").checked = false;
    throw error;
  }
}));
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
