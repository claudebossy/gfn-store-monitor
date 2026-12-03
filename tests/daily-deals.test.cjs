const assert = require("node:assert/strict");
const { readFileSync } = require("node:fs");
const path = require("node:path");
const test = require("node:test");
const vm = require("node:vm");

const html = readFileSync(path.join(__dirname, "..", "site", "daily-deals.html"), "utf8");
const script = html.match(/<script>([\s\S]*?)<\/script>/)[1];
const NOW = Date.UTC(2026, 10, 20, 21);
const HOUR = 3600000;
const timestamp = (hoursAgo) => new Date(NOW - hoursAgo * HOUR).toISOString();
const offer = (store = "STEAM", hoursAgo = 1) => ({
  timestamp: timestamp(hoursAgo),
  expiry: null,
  cut: 50,
  price: { amount: 10, currency: "CHF" },
  regular: { amount: 20, currency: "CHF" },
  gfn_stores: [store],
  drm: [{ name: store }],
  shop: { name: "Fanatical" },
  voucher: "SAVE",
  url: "https://itad.link/original/?affiliate=keep"
});
const game = (title, score, offers = [offer()]) => ({
  title,
  offers,
  itad_url: "https://isthereanydeal.com/game/example/info/",
  opencritic: score === null ? null : {
    top_critic_score: score, url: "https://opencritic.com/game/1/example"
  }
});

async function loadPage(games, { status = 200, age = 0 } = {}) {
  const nodes = new Map();
  const timers = [];
  class Node {
    constructor(tag = "div") {
      this.tagName = tag;
      this.children = [];
      this.listeners = new Map();
      this.value = "";
      this.hidden = false;
      this.textContent = "";
    }
    append(...children) { this.children.push(...children); }
    replaceChildren(...children) { this.children = children; }
    addEventListener(event, handler) { this.listeners.set(event, handler); }
    fire(event) { this.listeners.get(event)(); }
  }
  function node(id) {
    if (!nodes.has(id)) nodes.set(id, new Node());
    return nodes.get(id);
  }
  class Clock extends Date {
    constructor(...args) { super(...(args.length ? args : [NOW])); }
    static now() { return NOW; }
  }
  const context = vm.createContext({
    Date: Clock, Intl, URL, console,
    document: { getElementById: node, createElement: (tag) => new Node(tag) },
    fetch: async () => ({
      status,
      ok: status === 200,
      json: async () => ({ games, generated_at: timestamp(age), country: "CH" })
    }),
    setInterval: (handler) => timers.push(handler)
  });
  vm.runInContext(script.replace("      load();", "      const loaded = load();"), context);
  await vm.runInContext("loaded", context);
  return { node, context, timers };
}

function text(node) {
  return [node.textContent, ...node.children.map(text)].join(" ");
}

function descendants(node) {
  return [node, ...node.children.flatMap(descendants)];
}

test("daily overview ranks scores descending and leaves unrated games last", async () => {
  const page = await loadPage([
    game("Unrated", null), game("Lower", 72), game("Best", 93)
  ]);
  const cards = page.node("games").children;
  assert.match(text(cards[0]), /1\. Best/);
  assert.match(text(cards[1]), /2\. Lower/);
  assert.match(text(cards[2]), /3\. Unrated/);
  assert.match(text(cards[2]), /not rated/);
  assert.match(text(cards[0]), /Voucher required: SAVE/);
  const purchase = descendants(cards[0]).find((node) => node.textContent === "View deal at Fanatical");
  assert.equal(purchase.href, offer().url);
});

test("store filters only retain playable offers and review/search filters compose", async () => {
  const page = await loadPage([
    game("Caf\u00e9 Quest", 90, [offer("STEAM"), offer("EPIC")]),
    game("Low Quest", 79),
    game("Unrated", null, [offer("EPIC")])
  ]);
  page.node("search").value = "cafe quest";
  page.node("store").value = "EPIC";
  page.node("reviews").value = "80";
  page.node("store").fire("change");
  assert.equal(page.node("games").children.length, 1);
  const card = text(page.node("games").children[0]);
  assert.match(card, /EPIC on GFN/);
  assert.doesNotMatch(card, /STEAM on GFN/);
  page.node("search").value = "missing";
  page.node("search").fire("input");
  assert.match(page.node("status").textContent, /No matching deals/);
});

test("aged, expired, and rounded-below-50-percent offers never appear", async () => {
  const expired = { ...offer(), expiry: new Date(NOW).toISOString() };
  const rounded = { ...offer(), price: { amount: 10.01, currency: "CHF" } };
  const page = await loadPage([
    game("Old", 99, [offer("STEAM", 24.01)]),
    game("Expired", 95, [expired]),
    game("Below threshold", 94, [rounded]),
    game("Boundary", 80, [offer("STEAM", 24)])
  ]);
  assert.equal(page.node("games").children.length, 1);
  assert.match(text(page.node("games").children[0]), /Boundary/);
  assert.equal(page.timers.length, 1);
  page.timers[0]();
});

test("missing data explains setup and an overdue snapshot is visibly marked", async () => {
  const missing = await loadPage([], { status: 404 });
  assert.match(missing.node("status").textContent, /no API key is needed/);
  assert.equal(missing.node("games").children.length, 0);
  const stale = await loadPage([game("Recent", 90)], { age: 8 });
  assert.equal(stale.node("warning").hidden, false);
  assert.match(stale.node("warning").textContent, /older/);
  const failed = await loadPage([], { status: 500 });
  assert.match(failed.node("status").textContent, /HTTP 500/);
});

test("untrusted titles remain text and non-web links are not clickable", async () => {
  const malicious = game("<img src=x onerror=alert(1)>", 90);
  malicious.itad_url = "javascript:alert(1)";
  const page = await loadPage([malicious]);
  const heading = descendants(page.node("games")).find((node) =>
    node.tagName === "a" && node.textContent.includes("<img"));
  assert.equal(heading.textContent, "1. <img src=x onerror=alert(1)>");
  assert.equal(heading.href, undefined);
});
