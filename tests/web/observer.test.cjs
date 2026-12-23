/* Execute the actual browser script with deterministic DOM, fetch and clocks. */
const { test } = require("node:test");
const assert = require("node:assert/strict");
const vm = require("node:vm");
const fs = require("node:fs");
const script = fs.readFileSync("src/capsule_vision/web/static/observer.js", "utf8");
const html = fs.readFileSync("src/capsule_vision/web/static/observer.html", "utf8");
const flush = () => new Promise(resolve => setImmediate(resolve));
const deferred = () => {
  let resolve, reject;
  const promise = new Promise((yes, no) => { resolve = yes; reject = no; });
  return { promise, resolve, reject };
};

class Element {
  constructor(tag) {
    this.writes = 0; this.tag = tag; this.children = []; this.attributes = {}; this.style = {}; this.hidden = false; this.value = ""; this.remounts = 0;
    this.dataset = new Proxy({}, { set: (data, name, value) => { this.writes++; data[name] = value; return true; }, deleteProperty: (data, name) => { if (name in data) this.writes++; return delete data[name]; } });
  }
  set hidden(value) { this.writes++; this._hidden = value; }
  get hidden() { return this._hidden; }
  set className(value) { this.writes++; this._className = value; }
  get className() { return this._className; }
  set title(value) { this.writes++; this._title = value; }
  get title() { return this._title; }
  set textContent(value) { this.writes++; this.value = String(value); this.children = []; }
  get textContent() { return this.value + this.children.map(child => typeof child === "string" ? child : child.textContent).join(""); }
  append(...children) { this.writes++; this.children.push(...children); }
  replaceChildren(...children) { this.writes++; this.value = ""; this.children = children; this.remounts++; }
  replaceChild(child, previous) { const index = this.children.indexOf(previous); assert.notEqual(index, -1); this.children[index] = child; }
  setAttribute(name, value) { this.writes++; this.attributes[name] = String(value); }
  getAttribute(name) { return this.attributes[name] ?? null; }
  removeAttribute(name) { this.writes++; if (name === "title") delete this._title; else delete this[name]; delete this.attributes[name]; }
}

function fixture(language = "en") {
  const origin = 100000;
  const h = { now: origin, wallOffset: 0, calls: [], active: 0, maxActive: 0, urlCount: 0, urls: new Set(), maxUrls: 0, timers: new Map(), events: {}, nodes: new Map() };
  for (const match of html.matchAll(/id="([^"]+)"/g)) h.nodes.set(match[1], new Element("div"));
  const get = id => h.nodes.get(id) ?? null;
  const viewport = get("camera-viewport");
  viewport.clientWidth = 1912; viewport.clientHeight = 1072;
  let viewportResized;
  const imageUrl = (snapshot, row) => {
    const id=row.image_identity;
    return `/api/cameras/${encodeURIComponent(row.camera_id)}.jpg?publisher=${encodeURIComponent(snapshot.publisher_id)}&image=${[id.image_epoch,id.generation,id.cycle_id,id.sequence,id.frame_revision,...id.shape.slice(0,2)].join("-")}`;
  };
  const publicationTimes = new WeakMap();
  h.stamp = (snapshot, ageMs = 0) => {
    const publishedAt = h.now - ageMs;
    publicationTimes.set(snapshot, publishedAt);
    snapshot.published_at = new Date(publishedAt).toISOString();
  };
  h.snapshot = (revision = 1, ageMs = 0) => {
    const snapshot = {
    publisher_id: "process-one", revision, generation: 1, application_state: "RUNNING", latest_cycle_id: 1, refresh_interval_ms: 500,
    configured_camera_ids: ["CAM6", "CAM5", "CAM4", "CAM3", "CAM2", "CAM1"],
    cameras: [6, 5, 4, 3, 2, 1].map(id => ({
      camera_id: `CAM${id}`, image_status: "current", result_status: "matched",
      image_identity: { image_epoch:id, camera_id: `CAM${id}`, generation: 1, cycle_id: 1, sequence: 7, frame_revision: id, shape: [960, 1056, 3] },
      jpeg_dimensions: { width: 640, height: 582 },
      channels: Array.from({ length: 6 }, (_, slot) => ({ channel_id: (id - 1) * 6 + slot + 1, business_status: "OK", technical_status: "SUCCESS" })),
    })),
    };
    h.stamp(snapshot, ageMs);
    for(const row of snapshot.cameras)row.image_url=imageUrl(snapshot,row);
    return snapshot;
  };
  h.value = h.snapshot();
  h.updateUrls = () => { for(const row of h.value.cameras) if(row.image_url && row.image_identity)row.image_url=imageUrl(h.value,row); };
  h.response = (status = 200, value = h.value, age = String(h.now - publicationTimes.get(value))) => ({
    status, ok: status >= 200 && status < 300,
    headers: new Headers(age === null ? {} : { "X-Publication-Age-Ms": age }),
    json: async () => structuredClone(value), blob: async () => ({ type: "image/jpeg" }),
  });
  h.handler = path => h.response(200);
  h.decode = () => Promise.resolve();
  class Clock extends Date { static now() { return h.now + h.wallOffset; } }
  class Image extends Element {
    constructor() { super("img"); this.naturalWidth = 640; this.naturalHeight = 582; }
    decode() { return h.decode(this); }
  }
  let timerId = 0;
  h.context = vm.createContext({
    navigator: { language }, Date: Clock, performance: { now: () => h.now - origin }, Image, AbortController,
    ResizeObserver: class {
      constructor(callback) { this.callback = callback; }
      observe(target) { assert.equal(target, viewport); viewportResized = this.callback; }
      disconnect() { viewportResized = null; }
    },
    document: { documentElement: {}, getElementById: get, createElement: tag => new Element(tag), createElementNS: (_namespace, tag) => new Element(tag) },
    window: { addEventListener: (name, callback) => { h.events[name] = callback; } },
    setTimeout: (callback, delay) => { const id = ++timerId; h.timers.set(id, { callback, delay }); return id; },
    clearTimeout: id => h.timers.delete(id),
    URL: {
      createObjectURL: () => { const url = `blob:${++h.urlCount}`; h.urls.add(url); h.maxUrls = Math.max(h.maxUrls, h.urls.size); return url; },
      revokeObjectURL: url => h.urls.delete(url),
    },
    fetch: async (path, options) => {
      assert.equal(options.cache, "no-store");
      h.calls.push(path); h.active++; h.maxActive = Math.max(h.maxActive, h.active);
      try { return await h.handler(path, options); } finally { h.active--; }
    },
  });
  h.start = async () => { vm.runInContext(script, h.context); await flush(); };
  h.tick = async (delay = 500) => {
    const found = [...h.timers].find(([, value]) => delay === 5000 ? value.delay === delay : value.delay < 5000);
    assert.ok(found, "Expected one pending timer");
    const [id, value] = found;
    h.timers.delete(id); h.now += value.delay; value.callback(); await flush();
  };
  h.node = get;
  h.card = index => get("cameras").children[index];
  h.image = index => h.card(index).children[1].children[0];
  h.observation = index => h.card(index).children[0].children[1];
  h.indicators = index => h.card(index).children[2].children;
  h.channel = (index, slot = 0) => h.indicators(index)[slot];
  h.neutral = (index, kind) => assert.deepEqual(h.indicators(index).map(label => label.dataset.kind), Array(6).fill(kind));
  h.connection = () => h.node("connection-text").textContent;
  h.jpegCalls = () => h.calls.filter(path => path.includes(".jpg"));
  h.presentationWrites = index => [h.card(index), ...h.card(index).children, ...h.card(index).children[0].children, ...h.card(index).children[1].children, ...h.indicators(index)].map(node => node.writes);
  h.resize = (width, height, statusSpace = 0) => {
    viewport.clientWidth = width - 8;
    viewport.clientHeight = height - 8 - statusSpace;
    viewportResized?.();
  };
  h.stop = () => h.events.pagehide();
  return h;
}

test("configured order and authoritative channel statuses, without camera judgments", async () => {
  const h = fixture();
  h.value.cameras[0].channels[0] = { channel_id: 36, business_status: "NG", technical_status: "ERROR" };
  h.value.cameras[0].channels[5].channel_id = 31;
  await h.start();
  assert.deepEqual(h.node("cameras").children.map(card => card.children[0].children[0].textContent), h.value.configured_camera_ids);
  assert.equal(h.channel(0).attributes["aria-label"], "CH36 · NG · Technical status · ERROR");
  assert.equal(h.channel(0).dataset.kind, "ng");
  assert.match(h.channel(0).className, /error/);
  assert.equal(h.connection(), "");
  assert.equal(h.node("fault").hidden, true);
  assert.equal(h.image(0).alt, "CAM6");
  assert.equal(h.maxActive, 1);
  assert.equal(h.urls.size, 6);
  h.stop(); assert.equal(h.urls.size, 0); assert.equal(h.timers.size, 0);
});

test("initial incomplete image stays neutral; matched pixels are reused for later evidence", async () => {
  const h = fixture();
  h.value.cameras[0].result_status = "pending";
  await h.start(); h.neutral(0, "unavailable");
  assert.equal(h.image(0).hidden, true); assert.equal(h.jpegCalls().length, 5);
  h.value = h.snapshot(2);
  h.value.cameras[0].channels[0].business_status = "NG";
  await h.tick();
  assert.equal(h.channel(0).attributes["aria-label"], "CH31 · NG · Technical status · SUCCESS");
  assert.equal(h.channel(0).dataset.kind, "ng");
  const first = h.image(0).src;
  assert.equal(h.jpegCalls().length, 6);
  h.value = h.snapshot(3); h.value.cameras[0].channels[0].business_status = "EMPTY";
  await h.tick(); assert.equal(h.image(0).src, first); assert.equal(h.jpegCalls().length, 6);
  assert.equal(h.channel(0).dataset.kind, "empty");
  h.stop();
});

for (const field of ["image_epoch", "generation", "cycle_id", "sequence", "frame_revision", "shape"]) {
  test(`full image identity changes: ${field}`, async () => {
    const h = fixture(); await h.start();
    const old = h.image(0).src;
    h.value = h.snapshot(2);
    h.value.cameras[0].image_identity[field] = field === "shape" ? [961, 1056, 3] : 99;
    if (field === "generation") h.value.generation = 99;
    h.updateUrls();
    await h.tick();
    assert.notEqual(h.image(0).src, old);
    assert.equal(h.jpegCalls().length, 7);
    assert.equal(h.channel(0).dataset.kind, "ok");
    assert.ok(!h.urls.has(old));
    h.stop();
  });
}

test("new publisher prevents old process frame/revision aliasing", async () => {
  const h = fixture(); await h.start();
  const old = h.image(0).src;
  h.value = h.snapshot(1); h.value.publisher_id = "process-two";
  for (const row of h.value.cameras) row.image_url = row.image_url.replace("process-one", "process-two");
  await h.tick();
  assert.notEqual(h.image(0).src, old); assert.equal(h.jpegCalls().length, 12);
  h.stop();
});

test("missing, stale and pending observations; no valid configuration", async () => {
  const h = fixture();
  h.value.cameras[0].image_url = null; h.value.cameras[0].image_status = "unavailable";
  h.value.cameras[0].image_identity = null; h.value.cameras[0].result_status = "unavailable"; h.value.cameras[0].channels = [];
  h.value.cameras[1].image_url = null; h.value.cameras[1].image_status = "stale"; h.value.cameras[1].result_status = "stale";
  h.value.cameras[2].result_status = "pending";
  await h.start();
  assert.equal(h.jpegCalls().length, 3);
  assert.ok(h.image(0).hidden); assert.ok(h.image(1).hidden);
  h.neutral(0, "unavailable"); h.neutral(1, "unavailable"); h.neutral(2, "unavailable");
  assert.ok(h.image(2).hidden);
  assert.equal(h.observation(0).hidden, true);
  assert.equal(h.observation(1).hidden, false); assert.match(h.observation(1).attributes["aria-label"], /Stale/);
  h.value = h.snapshot(2); h.value.configured_camera_ids = []; h.value.cameras = [];
  await h.tick();
  assert.equal(h.node("cameras").children.length, 0); assert.equal(h.node("empty").hidden, false);
  assert.equal(h.urls.size, 0); h.stop();
});

test("410 is a normal race, one attempt then a fresh publication", async () => {
  const h = fixture();
  h.handler = path => h.response(path.includes("CAM6") ? 410 : 200);
  await h.start();
  assert.equal(h.card(0).children[1].children[1].attributes["aria-label"], "Image unavailable");
  h.neutral(0, "unavailable"); assert.equal(h.jpegCalls().length, 6);
  h.value = h.snapshot(2); h.handler = () => h.response();
  await h.tick();
  assert.equal(h.jpegCalls().length, 7); assert.equal(h.image(0).hidden, false);
  assert.equal(h.channel(0).dataset.kind, "ok"); h.stop();
});

test("503, network failure and recovery remain distinct from application state", async () => {
  const h = fixture(); h.handler = () => h.response(503);
  await h.start(); assert.match(h.connection(), /Waiting/);
  h.handler = () => h.response(); await h.tick();
  const old = h.image(0).src;
  h.handler = () => { throw new Error("offline"); }; await h.tick();
  assert.equal(h.connection(), "Disconnected");
  assert.equal(h.node("fault").hidden, true); h.neutral(0, "unavailable");
  h.value = h.snapshot(2); h.handler = () => h.response(); await h.tick();
  assert.equal(h.image(0).src, old); assert.equal(h.jpegCalls().length, 6);
  assert.equal(h.channel(0).dataset.kind, "ok"); h.stop();
});

test("stale publication and older revision cannot masquerade as current state", async () => {
  const h = fixture(); h.value = h.snapshot(5); await h.start();
  h.value = h.snapshot(4); h.value.application_state = "FAULT";
  await h.tick(); assert.equal(h.node("fault").hidden, true);
  assert.equal(h.jpegCalls().length, 6);
  h.now += 5500;  // The next poll takes the last accepted publication beyond six seconds.
  await h.tick();
  assert.equal(h.connection(), "Stale data"); h.neutral(0, "unavailable");
  h.value = h.snapshot(6, 20000);
  await h.tick(); assert.equal(h.connection(), "Stale data");
  h.neutral(0, "unavailable"); h.stop();
});

for (const offset of [0, 30000, -30000]) {
  test(`publication is fresh through six seconds regardless of client wall offset ${offset} ms`, async () => {
    const h = fixture();
    h.wallOffset = offset;
    await h.start();
    const image = h.image(0);
    assert.equal(h.channel(0).dataset.kind, "ok");
    h.now += 5500;
    await h.tick();
    assert.equal(h.channel(0).dataset.kind, "ok"); // Exactly 6000 ms.
    h.now += 1500;
    await h.tick();
    assert.equal(h.connection(), "Stale data");
    h.neutral(0, "unavailable");
    assert.equal(h.image(0), image);
    assert.equal(h.jpegCalls().length, 6);
    h.value = h.snapshot(2);
    await h.tick();
    assert.equal(h.channel(0).dataset.kind, "ok");
    assert.equal(h.image(0), image);
    h.stop();
  });
}

test("wall-clock steps during a poll affect neither freshness nor the next poll delay", async () => {
  const h = fixture();
  h.handler = path => {
    const response = h.response();
    if (path === "/api/snapshot") { h.wallOffset += 3600000; h.now += 120; }
    return response;
  };
  await h.start();
  assert.equal(h.channel(0).dataset.kind, "ok");
  assert.deepEqual([...h.timers.values()].map(timer => timer.delay), [380]);
  h.wallOffset = -7200000;
  h.now += 6000;
  await h.tick();
  assert.equal(h.connection(), "Stale data");
  h.neutral(0, "unavailable");
  h.stop();
});

test("a younger age on the same revision cannot move its deadline or revive it", async () => {
  const h = fixture();
  let age = "5000";
  h.handler = () => h.response(200, h.value, age);
  await h.start();
  age = "0";
  await h.tick();
  await h.tick();
  assert.equal(h.channel(0).dataset.kind, "ok"); // Original deadline.
  await h.tick();
  h.neutral(0, "unavailable");
  await h.tick();
  assert.equal(h.connection(), "Stale data");
  assert.equal(h.jpegCalls().length, 6);
  h.value = h.snapshot(1);
  h.value.publisher_id = "replacement";
  h.updateUrls();
  await h.tick();
  assert.equal(h.channel(0).dataset.kind, "ok");
  assert.equal(h.jpegCalls().length, 12);
  h.stop();
});

test("absent or invalid publication ages cannot admit images or establish judgments", async () => {
  for (const age of [null, "", " ", "-1", "1.5", "0x10", "1e2", "NaN", "Infinity", "0, 1", "9007199254740992"]) {
    const h = fixture();
    h.handler = () => h.response(200, h.value, age);
    await h.start();
    assert.equal(h.connection(), "Stale data", String(age));
    assert.equal(h.jpegCalls().length, 0);
    h.neutral(0, "unavailable");
    h.value = h.snapshot(2);
    h.handler = () => h.response();
    await h.tick();
    assert.equal(h.channel(0).dataset.kind, "ok");
    h.stop();
  }
});

test("snapshot transfer and JSON processing consume the remaining publication lifetime", async () => {
  const h = fixture();
  h.handler = path => {
    assert.equal(path, "/api/snapshot");
    const response = h.response(200, h.value, "4900");
    h.now += 700;
    return { ...response, json: async () => { h.now += 401; return response.json(); } };
  };
  await h.start();
  assert.equal(h.connection(), "Stale data");
  assert.equal(h.jpegCalls().length, 0);
  assert.equal(h.urls.size, 0);
  h.stop();
});

test("two polls of already-expired metadata request zero JPEGs and recover on a fresh revision", async () => {
  const h = fixture();
  h.value = h.snapshot(1, 10000);
  await h.start();
  await h.tick();
  assert.deepEqual(h.calls, ["/api/snapshot", "/api/snapshot"]);
  assert.equal(h.urls.size, 0);
  h.value = h.snapshot(2);
  await h.tick();
  assert.equal(h.channel(0).dataset.kind, "ok");
  assert.equal(h.jpegCalls().length, 6);
  h.stop();
});

test("expiry during JPEG decode discards the result and stops the serial queue", async () => {
  const h = fixture(), held = deferred();
  h.value = h.snapshot(1, 5990);
  h.decode = () => held.promise;
  await h.start();
  assert.equal(h.urls.size, 1);
  h.now += 11;
  held.resolve();
  await flush();
  assert.equal(h.connection(), "Stale data");
  assert.equal(h.jpegCalls().length, 1);
  assert.equal(h.urls.size, 0);
  h.neutral(0, "unavailable");
  h.value = h.snapshot(2);
  h.decode = () => Promise.resolve();
  await h.tick();
  assert.equal(h.jpegCalls().length, 7);
  assert.equal(h.channel(0).dataset.kind, "ok");
  assert.equal(h.maxActive, 1);
  h.stop();
});

test("a camera waiting for matching evidence expires as another camera completes", async () => {
  const h = fixture(), first = deferred(), second = deferred();
  h.value = h.snapshot(2, 5400);
  await h.start();
  const retained = h.image(0);
  h.value = h.snapshot(3);
  h.value.cameras[0].result_status = "pending";
  h.value.cameras[1].image_identity.sequence++;
  h.value.cameras[2].image_identity.sequence++;
  h.updateUrls();
  const decodes = [first, second];
  h.decode = () => decodes.shift().promise;
  await h.tick();
  assert.equal(h.channel(0).dataset.kind, "ok");
  h.now += 101;
  first.resolve();
  await flush();
  assert.equal(decodes.length, 0); // The second replacement is still decoding.
  assert.equal(h.image(0), retained);
  h.neutral(0, "unavailable");
  assert.equal(h.channel(1).dataset.kind, "ok");
  second.resolve();
  await flush();
  h.stop();
});

test("an older revision cannot keep a retained match alive while other matches are fresh", async () => {
  const h = fixture();
  h.value = h.snapshot(2, 5400);
  await h.start();
  const image = h.image(0);
  h.value = h.snapshot(3);
  h.value.cameras[0].result_status = "pending";
  await h.tick();
  assert.equal(h.channel(0).dataset.kind, "ok");
  h.value = h.snapshot(2);
  await h.tick();
  assert.equal(h.image(0), image);
  h.neutral(0, "unavailable");
  assert.equal(h.channel(1).dataset.kind, "ok");
  assert.equal(h.connection(), "");
  h.stop();
});

test("slow request has no overlapping polls, aborts once and recovers", async () => {
  const h = fixture(); const held = deferred();
  h.handler = (_path, options) => {
    options.signal.addEventListener("abort", () => held.reject(new Error("aborted")), { once: true });
    return held.promise;
  };
  await h.start();
  assert.equal(h.calls.length, 1); assert.equal(h.timers.size, 1);
  assert.equal([...h.timers.values()][0].delay, 5000);
  await h.tick(5000);
  assert.equal(h.active, 0); assert.equal(h.connection(), "Disconnected");
  h.value = h.snapshot(2); h.handler = () => h.response(); await h.tick();
  assert.equal(h.maxActive, 1); assert.equal(h.channel(0).dataset.kind, "ok"); h.stop();
});

test("delayed JPEG keeps complete observations quiet until each replacement is ready", async () => {
  const h = fixture(); await h.start(); const held = deferred();
  const original = h.image(0), other = h.image(1);
  h.value = h.snapshot(2); h.value.cameras[0].image_identity.sequence = 8;
  h.value.cameras[1].image_identity.sequence = 9;
  h.updateUrls();
  h.handler = path => path.includes("CAM6") ? held.promise : h.response();
  const writes = h.presentationWrites(0);
  await h.tick();
  assert.equal(h.image(0), original); assert.equal(original.hidden, false); assert.equal(h.channel(0).dataset.kind, "ok");
  assert.equal(h.image(1), other); assert.equal(other.hidden, false); assert.equal(h.channel(1).dataset.kind, "ok");
  assert.equal(h.observation(0).hidden, true); assert.equal(h.observation(1).hidden, true);
  assert.deepEqual(h.presentationWrites(0), writes);
  assert.ok(h.urls.has(original.src));
  held.resolve(h.response()); await flush();
  assert.equal(h.image(0).hidden, false); assert.equal(h.channel(0).dataset.kind, "ok");
  assert.notEqual(h.image(0), original); assert.ok(!h.urls.has(original.src));
  h.stop();
});

test("late image decode after page disposal cannot restore pixels/results", async () => {
  const h = fixture(); const held = deferred(); h.decode = () => held.promise;
  await h.start(); assert.equal(h.urls.size, 1);
  h.stop(); held.resolve(); await flush();
  assert.equal(h.image(0).hidden, true); h.neutral(0, "unavailable");
  assert.equal(h.urls.size, 0); assert.equal(h.timers.size, 0);
});

test("image decode timeout cancels ownership and permits the next poll", async () => {
  const h = fixture(); const held = deferred(); h.decode = () => held.promise;
  await h.start(); await h.tick(5000);
  assert.equal(h.urls.size, 0); assert.equal(h.image(0).hidden, true);
  h.decode = () => Promise.resolve(); h.value = h.snapshot(2);
  await h.tick(); assert.equal(h.channel(0).dataset.kind, "ok");
  const newest = h.image(0).src;
  held.resolve(); await flush(); assert.equal(h.image(0).src, newest);
  h.stop();
});

test("normal header/cards are minimal; metadata and explanations remain API-only", async () => {
  assert.doesNotMatch(html, /<h1|<dl>|id="(?:scope|state|cycle|time)(?:-label)?"|<button|<dialog/);
  const h = fixture(); await h.start();
  assert.equal(h.connection(), "");
  assert.match(h.node("connection").attributes["aria-label"], /Connected/);
  assert.equal(h.node("fault").hidden, true);
  for (const id of ["state", "cycle", "time", "scope"]) assert.equal(h.node(id), null);
  for (let camera = 0; camera < 6; camera++) {
    assert.equal(h.card(camera).textContent.replace(/\s+/g, " ").trim(), h.value.configured_camera_ids[camera]);
    assert.equal(h.indicators(camera).length, 6);
    assert.ok(h.observation(camera).hidden);
    assert.equal(h.observation(camera).className, "observation");
  }
  h.stop();
});

test("six ordered SVG symbols preserve business state and independent ERROR", async () => {
  const h = fixture();
  const ids = [36, 31, 35, 32, 34, 33];
  const states = [["OK", "SUCCESS"], ["NG", "SUCCESS"], ["EMPTY", "SUCCESS"], ["UNKNOWN", "SUCCESS"], ["NG", "ERROR"], ["UNKNOWN", "ERROR"]];
  h.value.cameras[0].channels = states.map(([business_status, technical_status], index) => ({ channel_id: ids[index], business_status, technical_status }));
  await h.start();
  for (let slot = 0; slot < 6; slot++) {
    const label = h.channel(0, slot);
    assert.equal(label.dataset.kind, states[slot][0].toLowerCase());
    assert.equal(label.attributes["aria-label"], `CH${ids[slot]} · ${states[slot][0]} · Technical status · ${states[slot][1]}`);
    assert.equal(label.title, `CH${ids[slot]}`);
    assert.equal(label.attributes.role, "img");
    assert.equal(label.className.includes(" error"), states[slot][1] === "ERROR");
    assert.equal(label.children[0].tag, "svg");
    assert.equal(label.children[0].attributes["aria-hidden"], "true");
    assert.equal(label.textContent.trim(), "");
  }
  assert.equal(new Set(h.indicators(0).slice(0, 4).map(label => label.children[0].children[0].attributes.d)).size, 4);
  assert.equal(h.node("fault").hidden, true); // Ordinary check ERROR is not application FAULT.
  h.value = h.snapshot(2);
  h.value.cameras[0].channels[0] = { channel_id: 31, business_status: "EMPTY", technical_status: "ERROR" };
  h.value.cameras[0].channels[1] = { channel_id: 32, business_status: "UNKNOWN", technical_status: "DISABLED" };
  await h.tick();
  assert.equal(h.channel(0).dataset.kind, "empty"); assert.match(h.channel(0).className, /error/);
  assert.equal(h.channel(0, 1).dataset.kind, "unknown"); assert.doesNotMatch(h.channel(0, 1).className, /error/);
  assert.match(h.channel(0, 1).attributes["aria-label"], /DISABLED/);
  h.stop();
});

test("initial pending work is neutral and never invents ChannelIds or rebuilds its symbols", async () => {
  const h = fixture();
  h.value.cameras[0].result_status = "pending"; h.value.cameras[0].channels = [];
  await h.start(); h.neutral(0, "unavailable");
  const neutralIcon = h.channel(0).children[0];
  for (let slot = 0; slot < 6; slot++) {
    assert.equal(h.channel(0, slot).attributes["aria-label"], `CAM6 · Slot ${slot + 1} · Unavailable`);
    assert.doesNotMatch(h.channel(0, slot).attributes["aria-label"], /CH\d/);
  }
  h.value = h.snapshot(2); h.value.cameras[0].image_url = null; h.value.cameras[0].result_status = "unavailable";
  await h.tick(); h.neutral(0, "unavailable");
  assert.equal(h.channel(0).children[0], neutralIcon);
  assert.ok(h.image(0).hidden);
  h.stop();
});

test("retained and older-generation pixels have subtle indicators, not fresh judgments", async () => {
  const h = fixture(); h.value.application_state = "READY";
  for (const row of h.value.cameras) row.image_status = "retained";
  await h.start();
  const original = h.image(0).src;
  assert.equal(h.channel(0).dataset.kind, "ok");
  assert.equal(h.observation(0).hidden, false); assert.equal(h.observation(0).attributes["aria-label"], "Retained image");
  h.node("connection").title = "stale telemetry";
  h.observation(0).title = "stale runtime detail";
  h.value = h.snapshot(2); h.value.application_state = "READY"; h.value.generation = 2;
  for (const row of h.value.cameras) { row.image_status = "retained"; row.result_status = "stale"; row.channels = []; }
  await h.tick();
  assert.equal(h.image(0).src, original); assert.equal(h.jpegCalls().length, 6);
  assert.equal(h.observation(0).attributes["aria-label"], "Stale data");
  assert.equal(h.observation(0).title, undefined);
  assert.equal(h.node("connection").title, undefined);
  h.neutral(0, "unavailable"); h.stop();
});

test("authoritative FAULT stays separate from connection failure, including last-known fault", async () => {
  const h = fixture(); h.value.application_state = "FAULT";
  await h.start();
  assert.equal(h.connection(), ""); assert.equal(h.node("fault").hidden, false);
  assert.equal(h.node("fault").textContent, "Application fault");
  h.handler = () => { throw new Error("offline"); }; await h.tick();
  assert.equal(h.connection(), "Disconnected");
  assert.equal(h.node("fault").textContent, "Last known state · Application fault");
  h.neutral(0, "unavailable");
  h.value = h.snapshot(2); h.value.application_state = "READY"; h.handler = () => h.response();
  await h.tick(); assert.equal(h.node("fault").hidden, true); h.stop();
});

test("localized feedback and icon states remain accessible without runtime titles", async () => {
  const h = fixture("zh-CN");
  h.value.cameras[0].channels[1] = { channel_id: 32, business_status: "NG", technical_status: "ERROR" };
  h.value.cameras[0].channels[2] = { channel_id: 33, business_status: "UNKNOWN", technical_status: "DISABLED" };
  await h.start();
  assert.equal(h.context.document.title, "胶囊检测 · 监视页");
  assert.equal(h.context.document.documentElement.lang, "zh");
  assert.equal(h.connection(), ""); assert.equal(h.node("connection").attributes["aria-label"], "已连接");
  assert.equal(h.channel(0, 1).attributes["aria-label"], "CH32 · NG · 技术异常（ERROR）");
  assert.equal(h.channel(0, 2).attributes["aria-label"], "CH33 · UNKNOWN · 检测已停用（DISABLED）");
  assert.equal(h.channel(0).attributes["aria-label"], "CH31 · OK · 执行成功（SUCCESS）");
  h.value = h.snapshot(2); h.value.application_state = "FAULT";
  await h.tick(); assert.equal(h.node("fault").textContent, "应用故障");
  h.handler = () => { throw new Error("offline"); }; await h.tick();
  assert.equal(h.connection(), "连接中断"); assert.equal(h.node("fault").textContent, "上次状态 · 应用故障");
  h.stop();
});

test("no configured images is concise unavailability, never inferred FAULT", async () => {
  const h = fixture(); h.value.configured_camera_ids = []; h.value.cameras = []; h.value.application_state = "UNCONFIGURED";
  await h.start(); assert.equal(h.connection(), "Unavailable"); assert.equal(h.node("fault").hidden, true);
  assert.equal(h.node("empty").hidden, false); assert.equal(h.jpegCalls().length, 0); h.stop();
});

test("browser polls every 500 ms without overlapping or refetching unchanged images", async () => {
  const h = fixture();
  await h.start();
  assert.deepEqual([...h.timers.values()].map(timer => timer.delay), [500]);
  h.value = h.snapshot(2);
  h.value.refresh_interval_ms = 2000;
  await h.tick();
  assert.equal(h.jpegCalls().length, 6);
  assert.deepEqual([...h.timers.values()].map(timer => timer.delay), [500]);
  h.value = h.snapshot(3);
  h.value.cameras[0].image_identity.frame_revision++;
  h.updateUrls();
  await h.tick();
  assert.equal(h.jpegCalls().length, 7);
  assert.equal(h.maxActive, 1);
  assert.deepEqual([...h.timers.values()].map(timer => timer.delay), [500]);
  h.stop(); assert.equal(h.urls.size, 0); assert.equal(h.timers.size, 0);
});

test("stable camera, picture and channel nodes across repeated publications and decoded replacements", async () => {
  const h = fixture(); await h.start();
  const wall = h.node("cameras"), roots = [...wall.children], pictures = roots.map(root => root.children[1]);
  const labels = h.indicators(0).slice();
  for (let revision = 2; revision <= 5; revision++) {
    h.value = h.snapshot(revision); h.value.cameras[0].image_identity.sequence = revision + 10;
    h.updateUrls();
    await h.tick();
    wall.children.forEach((root, index) => assert.equal(root, roots[index]));
    roots.forEach((root, index) => assert.equal(root.children[1], pictures[index]));
    h.indicators(0).forEach((label, index) => assert.equal(label, labels[index]));
    assert.equal(h.image(0).hidden, false);
    assert.equal(h.urls.size, 6);
  }
  assert.equal(wall.remounts, 1);
  assert.equal(h.maxUrls, 7); h.stop(); assert.equal(h.urls.size, 0);
});

test("old image remains visible through slow decoding; only decoded matching evidence is committed", async () => {
  const h = fixture(); await h.start(); const original = h.image(0), held = deferred();
  h.value = h.snapshot(2); h.value.cameras[0].image_identity.sequence++;
  h.value.cameras[0].channels[0].business_status = "NG";
  h.updateUrls();
  h.decode = () => held.promise;
  await h.tick();
  assert.equal(h.image(0), original); assert.equal(original.hidden, false);
  assert.equal(h.channel(0).dataset.kind, "ok"); assert.equal(h.urls.size, 7);
  assert.equal(h.observation(0).hidden, true);
  held.resolve(); await flush();
  assert.notEqual(h.image(0), original); assert.equal(h.channel(0).dataset.kind, "ng");
  assert.equal(h.urls.size, 6); assert.ok(!h.urls.has(original.src)); h.stop();
});

for (const failure of ["410", "decode", "dimensions", "body"]) {
  test(`replacement ${failure} preserves compatible pixels without attaching new judgments`, async () => {
    const h = fixture(); await h.start(); const original = h.image(0);
    h.value = h.snapshot(2); h.value.cameras[0].image_identity.sequence++;
    h.value.cameras[0].channels[0].business_status = "NG";
    h.updateUrls();
    if (failure === "410") h.handler = path => h.response(path.includes("CAM6") ? 410 : 200);
    if (failure === "decode") h.decode = () => Promise.reject(new Error("bad JPEG"));
    if (failure === "dimensions") h.decode = image => { image.naturalWidth = 639; return Promise.resolve(); };
    if (failure === "body") h.handler = () => ({ ...h.response(), blob: async () => { throw new Error("body interrupted"); } });
    await h.tick();
    assert.equal(h.image(0), original); assert.equal(original.hidden, false);
    if (failure === "410") { assert.equal(h.channel(0).dataset.kind, "ok"); assert.equal(h.observation(0).hidden, true); }
    else h.neutral(0, "unavailable");
    assert.equal(h.urls.size, 6); assert.equal(h.jpegCalls().length, 7);
    h.value.revision++;
    h.handler = () => h.response(); h.decode = () => Promise.resolve();
    await h.tick();
    assert.notEqual(h.image(0), original); assert.equal(h.channel(0).dataset.kind, "ng");
    assert.equal(h.maxActive, 1); assert.equal(h.urls.size, 6); h.stop();
  });
}

test("network loss and stale observations keep pixels explicitly stale, then recover matching results", async () => {
  const h = fixture(); await h.start(); const image = h.image(0), url = image.src;
  h.handler = () => { throw new Error("offline"); }; await h.tick();
  assert.equal(h.image(0), image); assert.equal(image.src, url); assert.equal(image.hidden, false);
  h.neutral(0, "unavailable"); assert.equal(h.observation(0).attributes["aria-label"], "Stale data");
  assert.equal(h.channel(0).attributes["aria-label"], "CH31 · Unavailable");
  h.handler = () => h.response(); h.value = h.snapshot(2, 10000); await h.tick();
  assert.equal(h.connection(), "Stale data"); assert.equal(h.image(0).src, url); h.neutral(0, "unavailable");
  h.value = h.snapshot(3); await h.tick();
  assert.equal(h.channel(0).dataset.kind, "ok"); assert.equal(h.jpegCalls().length, 6); h.stop();
});

for (const boundary of ["publisher", "generation", "shape", "reference", "source_epoch"]) {
  test(`incompatible ${boundary} clears old pixels before waiting on a replacement`, async () => {
    const h = fixture();
    if (boundary === "reference") for (const row of h.value.cameras) { row.image_identity.generation = 0; row.image_status = "reference"; row.result_status = "unavailable"; }
    h.updateUrls();
    await h.start(); const original = h.image(0), originalUrl = original.src, held = deferred();
    h.value = h.snapshot(2); h.value.cameras[0].image_identity.sequence++;
    if (boundary === "publisher") {
      h.value.publisher_id = "replacement";
      for (const row of h.value.cameras) row.image_url = row.image_url.replace("process-one", "replacement");
    }
    if (boundary === "generation") h.value.cameras[0].image_identity.generation++;
    if (boundary === "shape") h.value.cameras[0].image_identity.shape[0]++;
    if (boundary === "source_epoch") h.value.cameras[0].image_identity.image_epoch++;
    if (boundary === "reference") { h.value.cameras[0].image_identity.generation = 0; h.value.cameras[0].image_status = "reference"; }
    h.updateUrls();
    h.handler = path => path.includes("CAM6") ? held.promise : h.response();
    await h.tick();
    assert.equal(original.hidden, true); assert.equal(original.src, undefined);
    assert.ok(!h.urls.has(originalUrl)); h.neutral(0, "unavailable");
    h.stop(); held.resolve(h.response()); await flush();
    assert.equal(h.urls.size, 0); assert.equal(h.image(0).hidden, true);
  });
}

test("invalid frame identity clears its image; invalid channel evidence never becomes a successful check", async () => {
  const h = fixture(); await h.start();
  h.value = h.snapshot(2); h.value.cameras[0].image_identity.camera_id = "CAM1";
  await h.tick(); assert.equal(h.image(0).hidden, true); h.neutral(0, "unavailable");
  h.value = h.snapshot(3); h.value.cameras[0].channels[1].channel_id = h.value.cameras[0].channels[0].channel_id;
  await h.tick(); assert.equal(h.image(0).hidden, true); h.neutral(0, "unavailable");
  h.value = h.snapshot(4); h.value.cameras[0].image_url = h.value.cameras[1].image_url;
  await h.tick(); assert.equal(h.image(0).hidden, true); h.neutral(0, "unavailable");
  h.value = h.snapshot(5); h.value.configured_camera_ids.push("CAM6");
  await h.tick(); assert.equal(h.connection(), "Disconnected");
  assert.equal(h.urls.size, 0); h.stop();
});

test("stable image URLs ignore metadata revisions but reject another frame key from the same camera", async()=>{
  const h=fixture();await h.start();const image=h.image(0),url=h.value.cameras[0].image_url;
  h.value=h.snapshot(100);assert.equal(h.value.cameras[0].image_url,url);await h.tick();
  assert.equal(h.image(0),image);assert.equal(h.jpegCalls().length,6);
  h.value=h.snapshot(101);h.value.cameras[0].image_identity.sequence++;
  // An old image URL with newer metadata must never relabel its pixels.
  await h.tick();assert.equal(h.image(0).hidden,true);h.neutral(0,"unavailable");
  h.value=h.snapshot(102);h.value.cameras[0].image_identity.sequence++;h.updateUrls();await h.tick();
  assert.equal(h.channel(0).dataset.kind,"ok");h.stop();assert.equal(h.urls.size,0);
});

test("superseded JPEG batches rotate serial opportunity without moving cards or retrying", async()=>{
  const h=fixture();await h.start();const roots=[...h.node("cameras").children];
  h.value=h.snapshot(2);for(const row of h.value.cameras)row.image_identity.sequence++;h.updateUrls();
  h.handler=path=>h.response(path.includes(".jpg?")?410:200);await h.tick();
  assert.match(h.jpegCalls()[6],/CAM6\.jpg/);assert.equal(h.jpegCalls().length,12);
  h.value.revision++;h.stamp(h.value);await h.tick();
  assert.match(h.jpegCalls()[12],/CAM5\.jpg/);assert.equal(h.jpegCalls().length,18);
  roots.forEach((node,index)=>assert.equal(h.card(index),node));
  assert.equal(h.maxActive,1);assert.equal(h.timers.size,1);assert.equal(h.urls.size,6);
  h.handler=()=>h.response();h.value.revision++;h.stamp(h.value);await h.tick();
  assert.equal(h.channel(0).dataset.kind,"ok");assert.equal(h.observation(0).hidden,true);h.stop();
});

test("five/six camera removal and reordering preserve configured identities, nodes and bounded ownership", async () => {
  const h = fixture(); await h.start(); const roots = [...h.node("cameras").children], removed = h.image(0).src;
  h.value = h.snapshot(2); h.value.configured_camera_ids = h.value.configured_camera_ids.slice(1);
  h.value.cameras = h.value.cameras.slice(1); await h.tick();
  assert.deepEqual(h.node("cameras").children, roots.slice(1)); assert.equal(h.urls.size, 5); assert.ok(!h.urls.has(removed));
  assert.equal(h.channel(0).title, "CH25"); assert.equal(h.indicators(4).length, 6);
  h.value.configured_camera_ids.reverse(); await h.tick();
  assert.deepEqual(h.node("cameras").children, roots.slice(1).reverse()); assert.equal(h.jpegCalls().length, 6);
  h.value = h.snapshot(3); await h.tick();
  assert.equal(h.node("cameras").children.length, 6); assert.equal(h.urls.size, 6);
  assert.equal(h.jpegCalls().length, 7); h.stop();
});

for (const count of [5, 6]) {
  test(`${count} camera contain-area layout reflows without remounts or downloads`, async () => {
    const h = fixture(); h.value.configured_camera_ids = h.value.configured_camera_ids.slice(-count); h.value.cameras = h.value.cameras.slice(-count);
    await h.start(); const roots = [...h.node("cameras").children], urls = roots.map((_, index) => h.image(index).src);
    for (const [w, height, columns] of [[1920, 1080, 3], [1080, 1920, 2], [1366, 768, 3], [390, 844, 2], [1080, 1080, 2], [5000, 900, count], [1920, 1080, 3]]) {
      h.resize(w, height);
      assert.equal(h.node("cameras").style.gridTemplateColumns, `repeat(${columns}, minmax(0, 1fr))`, `${w}x${height}`);
      h.node("cameras").children.forEach((root, index) => assert.equal(root, roots[index]));
      assert.deepEqual(roots.map((_, index) => h.image(index).src), urls);
    }
    assert.equal(h.node("cameras").remounts, 1); assert.equal(h.jpegCalls().length, count); h.stop();
  });
}

test("status appearing, wrapping and clearing refits the same camera images at a fixed window size", async () => {
  const h = fixture();
  await h.start();
  const wall = h.node("cameras"), images = wall.children.map((_, i) => h.image(i));
  const columns = () => wall.style.gridTemplateColumns;
  h.resize(820, 850);
  assert.equal(h.node("signals").hidden, true);
  assert.equal(columns(), "repeat(2, minmax(0, 1fr))");

  h.value = h.snapshot(2);
  h.value.group_counting = true;
  h.value.metrics = { batches: 5, ok: 27, ng: 2, empty: 1, duration_ms: 125 };
  await h.tick();
  assert.equal(h.node("signals").hidden, false);
  const fields = h.node("metrics").children;
  assert.deepEqual(fields.filter(node => typeof node !== "string").map(node => node.textContent),
    ["Groups 5", "OK 27", "NG 2", "EMPTY 1", "Group time 125 ms"]);
  h.resize(820, 850, 27);
  assert.equal(columns(), "repeat(2, minmax(0, 1fr))");

  h.value.application_state = "FAULT";
  h.stamp(h.value, 20000);
  await h.tick();
  assert.equal(h.connection(), "Stale data");
  assert.equal(h.node("fault").textContent, "Last known state · Application fault");
  assert.equal(h.node("metrics").children, fields);
  h.resize(820, 850, 55);
  assert.equal(columns(), "repeat(3, minmax(0, 1fr))");
  h.neutral(0, "unavailable");

  h.value = h.snapshot(3);
  await h.tick();
  assert.equal(h.node("signals").hidden, true);
  h.resize(820, 850);
  assert.equal(columns(), "repeat(2, minmax(0, 1fr))");
  assert.equal(wall.remounts, 1);
  images.forEach((image, i) => assert.equal(h.image(i), image));
  assert.equal(h.jpegCalls().length, 6);
  h.stop();
});

test("image aspect ratios, not device breakpoints, select the useful-area grid", async () => {
  const h = fixture();
  for (const row of h.value.cameras) { row.image_identity.shape = [1600, 640, 3]; row.jpeg_dimensions = { width: 256, height: 640 }; }
  h.updateUrls();
  h.decode = image => { image.naturalWidth = 256; image.naturalHeight = 640; return Promise.resolve(); };
  await h.start(); h.resize(1080, 1920);
  assert.equal(h.node("cameras").style.gridTemplateColumns, "repeat(3, minmax(0, 1fr))"); h.stop();
});

test("timeout of replacement decoding retains old pixels, fences late work and permits bfcache recovery", async () => {
  const h = fixture(); await h.start(); const original = h.image(0), held = deferred();
  h.value = h.snapshot(2); h.value.cameras[0].image_identity.sequence++;
  h.updateUrls();
  h.decode = () => held.promise; await h.tick(); await h.tick(5000);
  assert.equal(h.image(0), original); assert.equal(original.hidden, false); assert.equal(h.urls.size, 6);
  h.neutral(0, "unavailable"); assert.equal(h.connection(), "Disconnected");
  h.stop(); assert.equal(h.urls.size, 0);
  h.value.revision++; h.stamp(h.value);
  h.decode = () => Promise.resolve(); h.events.pageshow(); held.resolve(); await flush();
  assert.equal(h.urls.size, 6); assert.equal(h.channel(0).dataset.kind, "ok");
  assert.equal(h.maxActive, 1); h.stop(); assert.equal(h.timers.size, 0);
});

for (const count of [5, 6]) {
  test(`${count} cameras: identical captions with advancing frames have no indicator or observation DOM writes`, async () => {
    const h = fixture();
    h.value.configured_camera_ids = h.value.configured_camera_ids.slice(-count); h.value.cameras = h.value.cameras.slice(-count);
    await h.start();
    const labels = Array.from({length:count},(_,i)=>h.indicators(i).slice());
    const icons = labels.map(row=>row.map(label=>label.children[0]));
    const writes = labels.map(row=>row.map(label=>label.writes));
    const markers = Array.from({length:count},(_,i)=>h.observation(i).writes);
    for (let revision=2;revision<=10;revision++) {
      h.value.revision=revision; h.stamp(h.value);
      for (const row of h.value.cameras) row.image_identity.sequence++;
      h.updateUrls();
      await h.tick();
      for(let camera=0;camera<count;camera++) {
        assert.equal(h.observation(camera).hidden,true); assert.equal(h.observation(camera).writes,markers[camera]);
        h.indicators(camera).forEach((label,slot)=>{assert.equal(label,labels[camera][slot]);assert.equal(label.children[0],icons[camera][slot]);assert.equal(label.writes,writes[camera][slot]);});
      }
    }
    assert.equal(h.maxUrls,count+1); h.stop(); assert.equal(h.urls.size,0);
  });
}

test("unchanged complete observations renew freshness without any repeated DOM writes", async () => {
  const h=fixture(); await h.start(); const writes=h.presentationWrites(0), globals=["connection","connection-text","fault","signals","empty"].map(id=>h.node(id).writes);
  const expiresAt = h.now + 6000;
  do {
    h.value = h.snapshot(h.value.revision + 1);
    await h.tick();
  } while (h.now <= expiresAt);
  assert.deepEqual(h.presentationWrites(0),writes);
  assert.deepEqual(["connection","connection-text","fault","signals","empty"].map(id=>h.node(id).writes),globals);
  assert.equal(h.channel(0).dataset.kind,"ok");assert.equal(h.observation(0).hidden,true);assert.equal(h.jpegCalls().length,6);h.stop();
});

test("new incomplete results retain the previous NG/ERROR bundle, then commit matching pixels and all six judgments", async () => {
  const h=fixture();h.value.cameras[0].channels[0]={channel_id:31,business_status:"NG",technical_status:"ERROR"};await h.start();
  const original=h.image(0), labels=h.indicators(0).map(n=>n.attributes["aria-label"]),writes=h.presentationWrites(0);
  for(let revision=2;revision<=3;revision++) {
    h.value=h.snapshot(revision);h.value.cameras[0].image_identity.sequence=8;h.value.cameras[0].result_status="pending";
    h.updateUrls();
    await h.tick();assert.equal(h.image(0),original);assert.deepEqual(h.indicators(0).map(n=>n.attributes["aria-label"]),labels);assert.deepEqual(h.presentationWrites(0),writes);
    assert.equal(h.jpegCalls().length,6);assert.equal(h.observation(0).hidden,true);
  }
  h.value=h.snapshot(4);h.value.cameras[0].image_identity.sequence=8;h.value.cameras[0].channels[0]={channel_id:31,business_status:"EMPTY",technical_status:"SUCCESS"};
  h.updateUrls();
  const held=deferred();h.decode=()=>held.promise;await h.tick();
  assert.equal(h.image(0),original);assert.equal(h.channel(0).dataset.kind,"ng");assert.match(h.channel(0).className,/error/);
  held.resolve();await flush();assert.notEqual(h.image(0),original);assert.equal(h.channel(0).dataset.kind,"empty");assert.doesNotMatch(h.channel(0).className,/error/);
  assert.equal(h.jpegCalls().length,7);assert.equal(h.urls.size,6);h.stop();
});

for(const missing of ["pending","410"]) {
  test(`fresh metadata with prolonged ${missing} cannot renew old complete-result freshness`, async()=>{
    const h=fixture();await h.start();const original=h.image(0);
    const expiresAt = h.now + 6000;
    do {
      h.value = h.snapshot(h.value.revision + 1);
      h.value.cameras[0].image_identity.sequence = 8;
      h.updateUrls();
      if(missing==="pending")h.value.cameras[0].result_status="pending";
      else h.handler=path=>h.response(path.includes("CAM6")?410:200);
      await h.tick();
      assert.equal(h.image(0),original);
      if (h.now <= expiresAt) {
        assert.equal(h.channel(0).dataset.kind, "ok");
        assert.equal(h.observation(0).hidden, true);
      }
    } while (h.now <= expiresAt);
    h.neutral(0,"unavailable");assert.equal(h.observation(0).attributes["aria-label"],"Stale data");assert.equal(h.channel(1).dataset.kind,"ok");
    assert.equal(h.timers.size, 1);
    h.value = h.snapshot(h.value.revision + 1);
    h.value.cameras[0].image_identity.sequence = 8;
    h.updateUrls();
    h.handler = () => h.response();
    await h.tick();
    assert.notEqual(h.image(0),original);assert.equal(h.channel(0).dataset.kind,"ok");assert.equal(h.observation(0).hidden,true);h.stop();
  });
}

test("authoritative invalidation and disconnect do not resurrect a quiet old result during pending recovery", async()=>{
  const h=fixture();await h.start();const image=h.image(0);
  h.value=h.snapshot(2);h.value.generation=2;h.value.application_state="FAULT";
  await h.tick();h.neutral(0,"unavailable");assert.equal(h.image(0),image);assert.equal(h.node("fault").hidden,false);
  h.value=h.snapshot(3);h.value.cameras[0].result_status="unavailable";await h.tick();h.neutral(0,"unavailable");
  h.value=h.snapshot(4);await h.tick();assert.equal(h.channel(0).dataset.kind,"ok");
  h.handler=()=>{throw new Error("offline")};await h.tick();h.neutral(0,"unavailable");
  h.value=h.snapshot(5);h.value.cameras[0].result_status="pending";h.handler=()=>h.response();await h.tick();
  h.neutral(0,"unavailable");assert.equal(h.image(0),image);assert.equal(h.observation(0).attributes["aria-label"],"Stale data");h.stop();
});

function fourCycle(h, revision = 1) {
  h.value = h.snapshot(revision);
  h.value.four_cycle = true;
  h.value.group_counting = true;
  h.value.group_progress = { generation: 1, cycles: [11, 12, 13, 14], eligible: true, invalidated: false };
  h.value.metrics = { batches: 2, ok: 6, ng: 24, empty: 6, duration_ms: 125 };
  for (const row of h.value.cameras) {
    row.group_channels = row.channels.map(channel => ({ channel_id: channel.channel_id, states: ['ok', 'ng', 'empty', 'pending'] }));
    row.image_identity.cycle_id = 14;
  }
  h.updateUrls();
}
test("four-cycle descriptions localize pending and distinguish stale data from a current fault", async () => {
  const h = fixture("zh-CN"); fourCycle(h);
  h.value.application_state = "FAULT";
  await h.start();
  assert.equal(h.channel(0).title, "CAM6 · CH31 · #11 OK · #12 NG · #13 EMPTY · #14 待定");
  assert.equal(h.channel(0).getAttribute("aria-label"), h.channel(0).title);
  h.stamp(h.value, 20000);
  await h.tick();
  assert.equal(h.connection(), "数据已过期");
  assert.equal(h.node("fault").textContent, "上次状态 · 应用故障");
  assert.equal(h.channel(0).title, "CAM6 · CH31 · #11 待定 · #12 待定 · #13 待定 · #14 待定");
  h.stop();
});

test('four-cycle lamps survive blank fourth images and use independent group identity', async () => {
  const h = fixture(); fourCycle(h);
  const blank = h.value.cameras[0]; blank.image_identity = null; blank.image_url = null; blank.channels = []; blank.result_status = blank.image_status = 'unavailable';
  await h.start();
  assert.equal(h.image(0).hidden, true);
  assert.equal(h.channel(0).dataset.kind, 'ok,ng,empty,pending');
  for (const [index, label] of h.indicators(0).entries()) {
    const description = `CAM6 · CH${blank.group_channels[index].channel_id} · #11 OK · #12 NG · #13 EMPTY · #14 Pending`;
    assert.equal(label.getAttribute('aria-label'), description);
    assert.equal(label.title, description);
    assert.deepEqual(label.children.map(lamp => lamp.className), ['lamp ok', 'lamp ng', 'lamp empty', 'lamp pending']);
  }
  assert.match(h.node('metrics').textContent, /Groups 2.*NG 24.*Group time 125 ms/);
  assert.match(h.node('metrics').title, /matched to the PLC counter.*first cycle is accepted.*last required result.*excludes later PLC counter checks, writes and ACK/);
  assert.equal(h.node('metrics').getAttribute('aria-description'), h.node('metrics').title);
  assert.equal(h.node('signals').hidden, false);
  assert.equal(h.channel(0).children.length, 4);
  assert.equal(h.maxActive, 1);
  h.stop();
});
test('switching modes refits six lamp groups without remounting camera cards', async () => {
  const h = fixture(); await h.start();
  h.resize(340, 520);
  const wall = h.node('cameras'), card = h.card(0);
  assert.equal(wall.style.gridTemplateColumns, 'repeat(2, minmax(0, 1fr))');
  fourCycle(h, 2); await h.tick();
  assert.equal(wall.style.gridTemplateColumns, 'repeat(1, minmax(0, 1fr))');
  h.value = h.snapshot(3); await h.tick();
  assert.equal(wall.style.gridTemplateColumns, 'repeat(2, minmax(0, 1fr))');
  assert.equal(h.card(0), card);
  h.stop();
});
function measurePage(page) {
  const result = require('node:child_process').execFileSync('uv',
    ['run', '--no-sync', 'python', 'tests/web/measure_indicator.py'], {
      input: page, encoding: 'utf8', timeout: 10000, windowsHide: true,
      env: { ...process.env, QT_QPA_PLATFORM: 'offscreen', QT_QUICK_BACKEND: 'software', QTWEBENGINE_CHROMIUM_FLAGS: '--disable-gpu' },
    });
  return JSON.parse(result);
}

test('rendered status occupies only its visible height above the camera grid', () => {
  const css = fs.readFileSync('src/capsule_vision/web/static/observer.css', 'utf8');
  const page = html.replace('<link rel="stylesheet" href="/observer.css">', `<style>${css}</style>`)
    .replace('<script src="/observer.js" defer></script>', '')
    .replace('</body>', `<script>
      const get = id => document.getElementById(id);
      document.body.style.width = "820px";
      document.body.style.height = "700px";
      get("cameras").append(document.createElement("section"));
      get("empty").hidden = true;
      function measure() {
        const row = get("signals").getBoundingClientRect(), grid = get("cameras").getBoundingClientRect();
        return {rowHeight: row.height, rowBottom: row.bottom, rowRight: row.right, top: grid.top, bottom: grid.bottom};
      }
      get("signals").hidden = true;
      const quiet = measure();
      get("signals").hidden = false;
      get("fault").hidden = false;
      get("fault").textContent = "Last known state · Application fault";
      get("connection-text").textContent = "Stale data";
      const combined = measure();
      document.body.style.width = "390px";
      get("metrics").hidden = false;
      get("metrics").textContent = "Groups 12345 · OK 123456 · NG 45 · EMPTY 12 · Group time 500 ms";
      const wrapped = measure();
      get("signals").hidden = true;
      const cleared = measure();
      get("cameras").style.minHeight = "596px";
      get("cameras").replaceChildren();
      get("empty").hidden = false;
      const empty = get("empty").getBoundingClientRect();
      document.title = JSON.stringify({quiet, combined, wrapped, cleared, emptyTop: empty.top,
        emptyHeight: empty.height, emptyGridHeight: get("cameras").getBoundingClientRect().height});
    </script></body>`);
  const {quiet, combined, wrapped, cleared, emptyTop, emptyHeight, emptyGridHeight} = measurePage(page);
  assert.equal(quiet.top, 4);
  assert.equal(quiet.rowHeight, 0);
  assert.equal(quiet.bottom, 696);
  assert.deepEqual(cleared, quiet);
  for (const state of [combined, wrapped]) {
    assert.ok(state.rowHeight > 0);
    assert.equal(state.top, state.rowBottom + 4);
    assert.equal(state.bottom, quiet.bottom);
  }
  assert.ok(wrapped.rowHeight > combined.rowHeight);
  assert.ok(wrapped.rowRight <= 386);
  assert.equal(emptyTop, quiet.top);
  assert.equal(emptyHeight, quiet.bottom - quiet.top);
  assert.equal(emptyGridHeight, 0);
});

test('four-cycle slot and lamp bounds in the rendered observer stylesheet', async () => {
  const h = fixture(); fourCycle(h); await h.start();
  const slot = h.channel(0);
  const lamps = slot.children.map(lamp => `<i class="${lamp.className}"></i>`).join('');
  h.stop();
  const css = fs.readFileSync('src/capsule_vision/web/static/observer.css', 'utf8');
  const page = `<!doctype html><style>${css}</style>
    <div class="channels"><span class="${slot.className}">${lamps}</span></div>
    <script>
      const slot = document.querySelector('.channel');
      const box = slot.getBoundingClientRect();
      const lamps = [...slot.children].map(lamp => {
        const r = lamp.getBoundingClientRect();
        return [r.x - box.x, r.y - box.y, r.width, r.height];
      });
      document.title = JSON.stringify({slot: [box.width, box.height], lamps});
    </script>`;
  assert.deepEqual(measurePage(page), {
    slot: [28, 28], lamps: [[2, 2, 11, 11], [15, 2, 11, 11], [2, 15, 11, 11], [15, 15, 11, 11]],
  });
});
test('four-cycle phase invalidation, stale generation and freshness neutralize lamps without changing images', async () => {
  const h = fixture(); fourCycle(h); await h.start();
  const image = h.image(0);
  fourCycle(h, 2);
  h.value.group_progress.invalidated = true;
  for (const row of h.value.cameras) for (const channel of row.group_channels) channel.states = ['pending', 'pending', 'pending', 'pending'];
  await h.tick();
  assert.equal(h.image(0), image);
  assert.equal(h.channel(0).dataset.kind, 'pending,pending,pending,pending');
  fourCycle(h, 3); h.value.group_progress.generation = 0; await h.tick();
  assert.equal(h.channel(0).dataset.kind, 'pending,pending,pending,pending');
  fourCycle(h, 4); await h.tick();
  assert.equal(h.channel(0).dataset.kind, 'ok,ng,empty,pending');
  h.handler = () => h.response(503); await h.tick();
  assert.equal(h.channel(0).dataset.kind, 'pending,pending,pending,pending');
  h.stop();
});
test("four-cycle lamps and retained pixels respect age even when a publisher is replaced", async () => {
  const h = fixture();
  fourCycle(h);
  await h.start();
  const image = h.image(0);
  assert.equal(h.channel(0).dataset.kind, "ok,ng,empty,pending");
  h.handler = () => h.response(200, h.value, null);
  await h.tick();
  assert.equal(h.image(0), image);
  assert.equal(h.channel(0).dataset.kind, "pending,pending,pending,pending");
  fourCycle(h);
  h.value.publisher_id = "replacement";
  h.stamp(h.value, 10000);
  h.updateUrls();
  h.handler = () => h.response();
  await h.tick();
  assert.equal(h.urls.size, 0);
  assert.equal(h.image(0).hidden, true);
  assert.equal(h.jpegCalls().length, 6);
  fourCycle(h, 2);
  h.value.publisher_id = "replacement";
  h.updateUrls();
  h.handler = path => h.response(path.includes(".jpg") ? 410 : 200);
  await h.tick();
  assert.equal(h.urls.size, 0);
  assert.equal(h.channel(0).dataset.kind, "ok,ng,empty,pending");
  h.stop();
});

test('four-cycle missing new fourth clears previous image without clearing eligible lamps', async () => {
  const h = fixture(); fourCycle(h); await h.start();
  fourCycle(h, 2);
  h.value.cameras[0].image_identity = null;
  h.value.cameras[0].image_url = null;
  h.value.cameras[0].image_status = 'unavailable';
  await h.tick();
  assert.equal(h.image(0).hidden, true);
  assert.equal(h.channel(0).dataset.kind, 'ok,ng,empty,pending');
  assert.equal(h.image(1).hidden, false);
  h.stop();
});
test('new group progress retains the preceding fourth image identity', async () => {
  const h = fixture(); fourCycle(h); await h.start();
  const image = h.image(0);
  assert.equal(image.alt, 'CAM6 · #14');
  assert.equal(image.title, 'CAM6 · #14 · 1/7');
  fourCycle(h, 2); h.value.group_progress.cycles = [15]; h.value.group_progress.eligible = false;
  for (const row of h.value.cameras) for (const channel of row.group_channels) channel.states = ['ng', 'pending', 'pending', 'pending'];
  await h.tick();
  assert.equal(h.image(0), image);
  assert.equal(image.alt, 'CAM6 · #14');
  assert.match(h.channel(0).getAttribute('aria-label'), /#15 NG/);
  h.stop();
});


test('single-cycle group shows physical counters with ordinary single-result indicators', async () => {
  const h = fixture("zh-CN");
  h.value.group_counting = true;
  h.value.four_cycle = false;
  h.value.metrics = { batches: 1, ok: 30, ng: 4, empty: 2, duration_ms: 90 };
  await h.start();
  assert.equal(h.node('metrics').hidden, false);
  assert.match(h.node('metrics').textContent, /检测组数 1.*NG 4.*组耗时 90 ms/);
  assert.match(h.node('metrics').title, /匹配 PLC 计数器.*首个周期.*最后一个检测结果.*计数器核对、写入和确认/);
  assert.equal(h.channel(0).dataset.kind, 'ok');
  assert.equal(h.channel(0).children.length, 1);
  assert.notEqual(h.channel(0).children[0].className, 'lamp ok');
  h.value = h.snapshot(2);
  await h.tick();
  assert.equal(h.node('metrics').hidden, true);
  assert.equal(h.node('metrics').getAttribute('aria-description'), null);
  h.stop();
});
