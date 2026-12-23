/* One snapshot/JPEG request at a time per observer; no history or control API. */
(() => {
  "use strict";
  const zh = navigator.language.toLowerCase().startsWith("zh");
  const words = {
    title: ["Capsule Vision Inspection Observer", "胶囊检测 · 监视页"],
    connected: ["Connected", "已连接"], lost: ["Disconnected", "连接中断"],
    stale: ["Stale data", "数据已过期"], unavailable: ["Unavailable", "暂无数据"],
    waiting: ["Waiting for data", "等待数据"], missing: ["Image unavailable", "暂无图像"],
    empty: ["No cameras configured", "尚未配置相机"],
    retained: ["Retained image", "上次保留的图像"], fault: ["Application fault", "应用故障"],
    lastFault: ["Last known state · Application fault", "上次状态 · 应用故障"],
    slot: ["Slot", "槽位"], pending: ["Pending", "待定"],
    SUCCESS: ["Technical status · SUCCESS", "执行成功（SUCCESS）"],
    ERROR: ["Technical status · ERROR", "技术异常（ERROR）"],
    DISABLED: ["Technical status · DISABLED", "检测已停用（DISABLED）"],
    groups: ["Groups", "检测组数"], duration: ["Group time", "组耗时"],
    groupMetrics: ["PLC group metrics", "PLC 检测组统计"],
    groupHelp: [
      "Completed inspection groups matched to the PLC counter. Timing starts when the first cycle is accepted and ends with the last required result. It excludes later PLC counter checks, writes and ACK.",
      "只统计已完成且匹配 PLC 计数器的检测组。组耗时从首个周期开始计时，到组内最后一个检测结果完成为止，不含后续 PLC 计数器核对、写入和确认时间。",
    ],
  };
  const t = key => words[key][zh ? 1 : 0];
  const element = id => document.getElementById(id);
  document.documentElement.lang = zh ? "zh" : "en";
  document.title = t("title");
  const symbols = {
    ok: "M5 12l4 4L19 6", ng: "M6 6l12 12M18 6L6 18", empty: "M6 6h12v12H6z",
    unknown: "M12 3L22 21H2zM12 9v5M12 17v.1",
    unavailable: "M6 12h12",
    retained: "M7 5v14M17 5v14", stale: "M12 4a8 8 0 1 0 0 16a8 8 0 1 0 0-16M12 8v4l3 2",
    missing: "M4 5h16v14H4zM4 15l5-5 5 5 3-3 3 3M8 8h.1",
  };
  function icon(kind) {
    const svg = document.createElementNS("http://www.w3.org/2000/svg", "svg");
    for (const [name, value] of Object.entries({ viewBox: "0 0 24 24", fill: "none", stroke: "currentColor", "stroke-width": "1.8", "stroke-linecap": "round", "stroke-linejoin": "round", "aria-hidden": "true" })) svg.setAttribute(name, value);
    const path = document.createElementNS("http://www.w3.org/2000/svg", "path");
    path.setAttribute("d", symbols[kind]);
    svg.append(path);
    return svg;
  }
  function described(node, description) {
    if (node.getAttribute("role") !== "img") node.setAttribute("role", "img");
    if (node.getAttribute("aria-label") !== description) node.setAttribute("aria-label", description);
  }
  const cards = new Map();
  const viewport = element("camera-viewport");
  let latest = null, stopped = false, busy = false, epoch = 0, next = null, controller = null;
  let freshUntil = -Infinity;
  let cameraOrder = [], imageStart = 0;
  const refreshIntervalMs = 500;
  const current = token => !stopped && epoch === token;
  const expired = deadline => performance.now() > deadline;
  function publicationDeadline(response, started) {
    const header = response.headers.get("X-Publication-Age-Ms");
    if (header === null || !/^\d+$/.test(header)) return -Infinity;
    const ageMs = Number(header);
    // Using the request start charges the entire snapshot round trip.
    return Number.isSafeInteger(ageMs) ? started + 6000 - ageMs : -Infinity;
  }

  function connection(key) {
    const display = key === "connected" && ![...cards.values()].some(card => card.loaded) ? "unavailable" : key;
    const caption = display === "connected" ? "" : t(display), label = element("connection");
    if (element("connection-text").textContent !== caption) element("connection-text").textContent = caption;
    if (label.title) label.removeAttribute("title");
    if (label.getAttribute("aria-label") !== t(display)) label.setAttribute("aria-label", t(display));
    const tone = display === "connected" ? "normal" : "warning";
    if (label.dataset.tone !== tone) label.dataset.tone = tone;
    const fault = element("fault");
    const hidden = latest?.application_state !== "FAULT";
    if (fault.hidden !== hidden) fault.hidden = hidden;
    const detail = t(["lost", "stale", "waiting"].includes(key) ? "lastFault" : "fault");
    if (fault.textContent !== detail) fault.textContent = detail;
    const quiet = !caption && fault.hidden && element("metrics").hidden;
    if (element("signals").hidden !== quiet) element("signals").hidden = quiet;
  }
  function indicators(card, channels, neutral = null) {
    channels = Array.isArray(channels) ? channels : [];
    const identified = channels.length === 6 &&
      new Set(channels.map(channel => channel?.channel_id)).size === 6 &&
      channels.every(channel => Number.isSafeInteger(channel?.channel_id) && channel.channel_id > 0);
    for (let slot = 0; slot < 6; slot++) {
      const channel = channels[slot];
      const business = channel?.business_status;
      const kind = neutral ?? (["OK", "NG", "EMPTY", "UNKNOWN"].includes(business) ? business.toLowerCase() : "unavailable");
      const error = !neutral && channel?.technical_status === "ERROR";
      const label = card.channels.children[slot];
      if (identified && label.dataset.channelId !== String(channel.channel_id)) label.dataset.channelId = String(channel.channel_id);
      const className = `channel ${kind}${error ? " error" : ""}`;
      if (label.className !== className) label.className = className;
      if (label.dataset.kind !== kind) { label.replaceChildren(icon(kind)); label.dataset.kind = kind; }
      const identity = label.dataset.channelId ? `CH${label.dataset.channelId.padStart(2, "0")}` : `${card.id} · ${t("slot")} ${slot + 1}`;
      described(label, `${identity} · ${neutral || !channel ? t(neutral ?? "unavailable") : `${business} · ${t(channel.technical_status)}`}`);
      if (label.title !== identity) label.title = identity;
    }
  }
  function observation(card, kind) {
    const node = card.observation, hidden = !["retained", "stale"].includes(kind);
    if (node.title) node.removeAttribute("title");
    if (node.hidden !== hidden) node.hidden = hidden;
    if (hidden) return;
    if (node.className !== `observation ${kind}`) {
      node.className = `observation ${kind}`;
      described(node, t(kind));
      node.replaceChildren(icon(kind));
    }
  }
  function neutralize(card, kind = "stale", channels = []) {
    card.matchedUntil = null;
    indicators(card, channels, "unavailable");
    if (card.group) groupIndicators(card, kind !== "connected");
    observation(card, kind);
  }
  function clearImage(card) {
    if (card.url) URL.revokeObjectURL(card.url);
    card.url = null;
    if (card.loaded) card.image.removeAttribute("src");
    card.loaded = card.scope = null;
    for (const label of card.channels.children) delete label.dataset.channelId;
    if (!card.image.hidden) card.image.hidden = true;
    if (card.placeholder.hidden) card.placeholder.hidden = false;
    neutralize(card, "connected");
  }
  function makeCard(id) {
    const root = document.createElement("section");
    root.className = "camera";
    const title = document.createElement("h2");
    title.textContent = id;
    const heading = document.createElement("div");
    heading.className = "camera-heading";
    const observation = document.createElement("span");
    observation.className = "observation";
    observation.hidden = true;
    heading.append(title, observation);
    const picture = document.createElement("div");
    picture.className = "picture";
    const image = document.createElement("img");
    image.alt = id;
    image.hidden = true;
    const empty = document.createElement("span");
    empty.className = "placeholder";
    described(empty, t("missing"));
    empty.append(icon("missing"));
    picture.append(image, empty);
    const channels = document.createElement("div");
    channels.className = "channels";
    for (let slot = 0; slot < 6; slot++) channels.append(document.createElement("span"));
    root.append(heading, picture, channels);
    const card = { id, root, picture, image, placeholder: empty, observation, channels, url: null, loaded: null, scope: null, matchedUntil: null, aspect: 1 };
    indicators(card, [], "unavailable");
    return card;
  }
  function signature(snapshot, row) {
    const id = row.image_identity;
    const dimensions = row.jpeg_dimensions;
    return id && id.camera_id === row.camera_id &&
      Number.isSafeInteger(id.image_epoch) && id.image_epoch > 0 &&
      [id.generation, id.cycle_id, id.sequence, id.frame_revision].every(value => Number.isSafeInteger(value) && value >= 0) &&
      Array.isArray(id.shape) && id.shape.length === 3 && id.shape[2] === 3 &&
      id.shape.slice(0, 2).every(value => Number.isSafeInteger(value) && value > 0) &&
      dimensions && [dimensions.width, dimensions.height].every(value => Number.isSafeInteger(value) && value > 0 && value <= 640) &&
      ["current", "reference", "retained", "stale"].includes(row.image_status) &&
      row.image_url === `/api/cameras/${encodeURIComponent(row.camera_id)}.jpg?publisher=${encodeURIComponent(snapshot.publisher_id)}&image=${[id.image_epoch, id.generation, id.cycle_id, id.sequence, id.frame_revision, ...id.shape.slice(0, 2)].join("-")}`
      ? JSON.stringify([snapshot.publisher_id, id.image_epoch, id.generation, id.cycle_id, id.camera_id, id.sequence, id.frame_revision, id.shape]) : null;
  }
  function arrange() {
    const wall = element("cameras"), count = cameraOrder.length;
    if (!count || stopped) return;
    const width = viewport.clientWidth, height = viewport.clientHeight;
    const channelRowHeight = latest?.four_cycle ? 28 : 22;
    const minCardWidth = latest?.four_cycle ? 6 * channelRowHeight + 5 * 2 : 132;
    let best = -1, columns = 1;
    // At most six uniform grids: score the actual contain-fitted image area.
    for (let candidate = 1; candidate <= count; candidate++) {
      const rows = Math.ceil(count / candidate);
      const w = (width - (candidate - 1) * 4) / candidate;
      const h = (height - (rows - 1) * 4) / rows - channelRowHeight;
      if (candidate > 1 && w < minCardWidth) continue;
      const area = cameraOrder.reduce((sum, id) => {
        const ratio = cards.get(id).aspect;
        return sum + Math.min(w, Math.max(0, h) * ratio) * Math.min(Math.max(0, h), w / ratio);
      }, 0);
      if (area > best) { best = area; columns = candidate; }
    }
    const rows = Math.ceil(count / columns);
    wall.style.gridTemplateColumns = `repeat(${columns}, minmax(0, 1fr))`;
    wall.style.gridTemplateRows = `repeat(${rows}, minmax(0, 1fr))`;
    wall.style.minHeight = `${rows * 96 + (rows - 1) * 4}px`;
  }
  function matching(row) {
    const channels = Array.isArray(row.channels) ? row.channels : [];
    return row.image_status !== "reference" && row.result_status === "matched" && channels.length === 6 && new Set(channels.map(channel => channel?.channel_id)).size === 6 &&
      channels.every(channel => Number.isSafeInteger(channel?.channel_id) && channel.channel_id > 0 &&
        ["OK", "NG", "EMPTY", "UNKNOWN"].includes(channel.business_status) && ["SUCCESS", "ERROR", "DISABLED"].includes(channel.technical_status));
  }
  function groupIndicators(card, neutral = false) {
    const rows = card.group;
    if (!rows) return;
    for (let slot = 0; slot < 6; slot++) {
      const label = card.channels.children[slot], row = rows[slot];
      const states = row.states.map(state => neutral ? "pending" : state);
      const identity = `${card.id} · CH${row.channel_id}`;
      const results = states.map((state, index) => {
        const result = state === "pending" ? t("pending") : state.toUpperCase();
        return `#${card.cycles[index] ?? "—"} ${result}`;
      });
      const description = [identity, ...results].join(" · ");
      label.className = "channel group";
      label.dataset.channelId = String(row.channel_id);
      const signature = states.join(",");
      if (label.dataset.kind !== signature) {
        label.dataset.kind = signature;
        const lamps = states.map(state => {
          const lamp = document.createElement("i"); lamp.className = `lamp ${state}`; return lamp;
        });
        label.replaceChildren(...lamps);
      }
      described(label, description);
      label.title = description;
    }
  }
  function status(card, row, key, snapshot) {
    const publicationExpired = expired(freshUntil);
    if (snapshot.four_cycle && card.group) {
      card.matchedUntil = null;
      groupIndicators(card, publicationExpired || snapshot.group_progress?.generation !== snapshot.generation);
      observation(card, publicationExpired ? "stale" : row.image_status === "retained" ? "retained" : "connected");
      return;
    }
    const stale = publicationExpired || row.result_status === "stale" || row.image_status === "stale" ||
      row.image_identity && row.image_identity.generation !== 0 && row.image_identity.generation !== snapshot.generation;
    const matched = matching(row);
    if (!stale && key && card.loaded === key && matched) {
      card.matchedUntil = freshUntil;
      indicators(card, row.channels);
      observation(card, row.image_status === "retained" ? "retained" : "connected");
      return;
    }
    const waiting = !stale && (row.result_status === "pending" || matched);
    // Retain one complete observation, not newer judgments on older pixels.
    // Only a matching observation renews its existing six-second freshness.
    if (waiting && card.matchedUntil !== null && !expired(card.matchedUntil)) {
      if (row.image_status === "retained") observation(card, "retained");
      return;
    }
    neutralize(card, stale || waiting && card.loaded || row.result_status === "matched" && !matched ? "stale" :
      ["reference", "retained"].includes(row.image_status) ? "retained" : "connected", row.channels);
  }
  function markLost(key) {
    connection(key);
    for (const card of cards.values()) {
      neutralize(card);
    }
  }
  function checkFreshness() {
    if (expired(freshUntil)) { markLost("stale"); return false; }
    for (const card of cards.values()) {
      if (card.matchedUntil !== null && expired(card.matchedUntil)) neutralize(card);
    }
    return true;
  }
  async function decodeImage(url, signal) {
    const decoded = new Image();
    let cancel;
    const aborted = new Promise((_, reject) => {
      cancel = () => { decoded.src = ""; reject(new Error("Aborted")); };
    });
    signal.addEventListener("abort", cancel, { once: true });
    try {
      decoded.src = url;
      if (signal.aborted) cancel();
      await Promise.race([decoded.decode(), aborted]);
      return decoded;
    } finally {
      signal.removeEventListener("abort", cancel);
    }
  }
  async function show(snapshot, deadline, token, signal) {
    if (!current(token)) return;
    if (typeof snapshot.publisher_id !== "string" || !snapshot.publisher_id || !Number.isSafeInteger(snapshot.revision) || snapshot.revision < 1 ||
        !Number.isSafeInteger(snapshot.generation) || snapshot.generation < 0 ||
        !Array.isArray(snapshot.configured_camera_ids) || snapshot.configured_camera_ids.length > 6 ||
        !snapshot.configured_camera_ids.every(id => typeof id === "string" && id.length) ||
        new Set(snapshot.configured_camera_ids).size !== snapshot.configured_camera_ids.length || !Array.isArray(snapshot.cameras) ||
        snapshot.cameras.some(row => !row || typeof row.camera_id !== "string") ||
        new Set(snapshot.cameras.map(row => row.camera_id)).size !== snapshot.cameras.length) {
      for (const card of cards.values()) clearImage(card);
      throw new Error("Invalid snapshot metadata");
    }
    if (latest?.publisher_id === snapshot.publisher_id) {
      if (snapshot.revision < latest.revision) { checkFreshness(); return; }
      if (snapshot.revision === latest.revision) deadline = Math.min(deadline, freshUntil);
    }
    const modeChanged = Boolean(latest?.four_cycle) !== Boolean(snapshot.four_cycle);
    latest = snapshot;
    freshUntil = deadline;
    const metrics = element("metrics"), counts = snapshot.metrics;
    const hidden = !snapshot.group_counting || !counts;
    if (metrics.hidden !== hidden) metrics.hidden = hidden;
    if (!hidden) {
      const fields = [
        `${t("groups")} ${counts.batches}`, `OK ${counts.ok}`, `NG ${counts.ng}`, `EMPTY ${counts.empty}`,
        `${t("duration")} ${counts.duration_ms == null ? "--" : `${Math.round(counts.duration_ms)} ms`}`,
      ];
      if (metrics.textContent !== fields.join(" · ")) {
        metrics.replaceChildren(...fields.flatMap((field, index) => {
          const pair = document.createElement("span");
          pair.textContent = field;
          return index ? [" · ", pair] : [pair];
        }));
      }
      if (metrics.title !== t("groupHelp")) metrics.title = t("groupHelp");
      if (metrics.getAttribute("aria-label") !== t("groupMetrics")) metrics.setAttribute("aria-label", t("groupMetrics"));
      if (metrics.getAttribute("aria-description") !== metrics.title) metrics.setAttribute("aria-description", metrics.title);
    } else if (metrics.title) {
      metrics.removeAttribute("title");
      metrics.removeAttribute("aria-label");
      metrics.removeAttribute("aria-description");
    }
    const order = snapshot.configured_camera_ids;
    for (const [id, card] of cards) {
      if (!order.includes(id)) { clearImage(card); cards.delete(id); }
    }
    for (const id of order) if (!cards.has(id)) cards.set(id, makeCard(id));
    let changed = order.length !== cameraOrder.length || order.some((id, index) => id !== cameraOrder[index]);
    if (changed) {
      element("cameras").replaceChildren(...order.map(id => cards.get(id).root));
      cameraOrder = [...order];
      imageStart = 0;
    }
    if (element("empty").hidden !== (order.length !== 0)) element("empty").hidden = order.length !== 0;
    if (element("empty").textContent !== t("empty")) element("empty").textContent = t("empty");
    connection(expired(freshUntil) ? "stale" : "connected");
    const pending = [];
    // Prepare replacements silently while compatible complete observations stay.
    for (const id of order) {
      if (!current(token)) return;
      const card = cards.get(id);
      const row = snapshot.cameras.find(row => row.camera_id === id) ?? { image_status: "unavailable", result_status: "unavailable", channels: [] };
      const groups = row.group_channels;
      card.group = snapshot.four_cycle && Array.isArray(groups) && groups.length === 6 &&
        new Set(groups.map(channel => channel?.channel_id)).size === 6 &&
        groups.every(channel => Number.isSafeInteger(channel?.channel_id) && channel.channel_id > 0 &&
          Array.isArray(channel.states) && channel.states.length === 4 && channel.states.every(state => ["ok", "ng", "empty", "pending"].includes(state))) ? groups : null;
      card.cycles = snapshot.group_progress?.cycles ?? [];
      const key = signature(snapshot, row);
      if (!key || !row.image_url) {
        clearImage(card);
        status(card, row, key, snapshot);
        continue;
      }
      if (card.loaded === key) { status(card, row, key, snapshot); continue; }
      const identity = row.image_identity;
      const scope = JSON.stringify([snapshot.publisher_id, identity.image_epoch, identity.generation, id, identity.shape]);
      // Generation-zero references can come from different setup sources;
      // they have no immutable Production session and must not bridge changes.
      if (card.scope !== scope || identity.generation === 0 && card.loaded) {
        clearImage(card);
        card.scope = scope;
      }
      const aspect = row.jpeg_dimensions.width / row.jpeg_dimensions.height;
      if (card.aspect !== aspect) { card.aspect = aspect; changed = true; }
      status(card, row, key, snapshot);
      if (expired(freshUntil) || !matching(row) && !["reference", "retained"].includes(row.image_status)) continue;
      pending.push({ card, row, key, scope });
    }
    if (changed || modeChanged) arrange();
    const start = imageStart % Math.max(1, pending.length);
    let superseded = false;
    // A superseded batch gives the next camera first chance on the same serial
    // queue, without changing card order, retries, or request ownership.
    for (const { card, row, key, scope } of [...pending.slice(start), ...pending.slice(0, start)]) {
      if (!current(token)) return;
      if (!checkFreshness()) break;
      const response = await fetch(row.image_url, { signal, cache: "no-store", credentials: "omit" });
      if (!current(token)) return;
      if (!response.ok) {
        if (response.status === 410) { superseded = true; status(card, row, key, snapshot); }
        else if (snapshot.four_cycle) status(card, row, key, snapshot);
        else neutralize(card);
        continue; // One attempt per poll; 410 waits for fresh metadata.
      }
      const blob = await response.blob();
      if (!current(token)) return;
      const url = URL.createObjectURL(blob);
      let retained = false;
      try {
        const decoded = await decodeImage(url, signal);
        if (!current(token)) return;
        if (decoded.naturalWidth !== row.jpeg_dimensions.width || decoded.naturalHeight !== row.jpeg_dimensions.height) throw new Error("Invalid JPEG dimensions");
        if (expired(freshUntil)) { status(card, row, key, snapshot); continue; }
        const previous = card.url;
        decoded.alt = snapshot.four_cycle ? `${card.id} · #${row.image_identity.cycle_id}` : card.id;
        if (snapshot.four_cycle) decoded.title = `${decoded.alt} · ${row.image_identity.generation}/${row.image_identity.sequence}`;
        card.picture.replaceChild(decoded, card.image);
        card.image = decoded;
        card.url = url;
        card.loaded = key;
        card.scope = scope;
        if (!card.placeholder.hidden) card.placeholder.hidden = true;
        retained = true;
        if (previous) URL.revokeObjectURL(previous);
        status(card, row, key, snapshot);
      } catch {
        if (current(token)) {
          if (snapshot.four_cycle) status(card, row, key, snapshot);
          else neutralize(card);
        }
      } finally {
        if (!retained) URL.revokeObjectURL(url);
      }
    }
    if (current(token)) {
      if (superseded) imageStart = (start + 1) % Math.max(1, pending.length);
      if (checkFreshness()) connection("connected");
    }
  }
  async function poll() {
    if (stopped || busy) return;
    busy = true;
    const started = performance.now(), token = ++epoch;
    const active = controller = new AbortController();
    const deadline = setTimeout(() => {
      if (current(token)) { ++epoch; markLost("lost"); active.abort(); }
    }, 5000);
    try {
      const response = await fetch("/api/snapshot", { signal: active.signal, cache: "no-store", credentials: "omit" });
      if (!current(token)) return;
      if (response.status === 503) markLost("waiting");
      else if (!response.ok) throw new Error(`Snapshot HTTP ${response.status}`);
      else await show(await response.json(), publicationDeadline(response, started), token, active.signal);
    } catch {
      if (current(token)) markLost("lost");
    } finally {
      clearTimeout(deadline);
      if (controller === active) controller = null;
      busy = false;
      if (!stopped) next = setTimeout(poll, Math.max(0, refreshIntervalMs - (performance.now() - started)));
    }
  }
  const layoutObserver = new ResizeObserver(arrange);
  layoutObserver.observe(viewport);
  window.addEventListener("pagehide", () => {
    stopped = true;
    layoutObserver.disconnect();
    ++epoch;
    clearTimeout(next);
    if (controller) controller.abort();
    for (const card of cards.values()) clearImage(card);
  });
  window.addEventListener("pageshow", () => {
    if (stopped) {
      stopped = false;
      layoutObserver.observe(viewport);
      poll();
    }
  });
  poll();
})();
