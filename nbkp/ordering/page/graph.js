"use strict";
// The page of `nbkp ordering graph -o html`: docs/internals.md, "The Page of the Backup
// Graph". Text of the config only reaches the page through textContent and attributes.

const CARD_WIDTH = 290;
const HEAD_HEIGHT = 50;
const ROW_HEIGHT = 27;
const DOT_STEP = 13;
const DOTS_PER_LINE = 20;
const COLUMN_GAP = 150;
const CARD_GAP = 26;
const LANE_HEIGHT = 12;
/** More services than this in one card, and they are dots instead of rows. */
const MAX_SERVICE_ROWS = 8;

const ENGINES = ["rsync", "rclone", "restic", "borg", "forge", "database", "command", "git"];

// In the SVG itself, so that an exported picture has it too.
const SVG_STYLE = `
  text { font: 13px system-ui, -apple-system, "Segoe UI", sans-serif; fill: var(--ink); }
  .card > rect { fill: var(--surface); stroke: var(--axis); }
  .name { font-weight: 600; font-size: 14px; }
  .sub, .badge text { fill: var(--ink-2); font-size: 11px; }
  .rule { stroke: var(--line); }
  .row > rect { fill: transparent; }
  .row, .dot { cursor: pointer; outline: none; }
  .row:hover > rect, .row:focus-visible > rect { fill: var(--glow); }
  .link { fill: none; stroke-width: 1.8; stroke-linecap: round; opacity: 0.75; }
  .link.many { stroke-width: 5; opacity: 0.55; }
  .link.off { stroke: var(--axis) !important; stroke-dasharray: 4 5; }
  .hit { fill: none; stroke: transparent; stroke-width: 13; cursor: pointer; }
  .count { font-size: 11px; font-weight: 600; paint-order: stroke; stroke: var(--plane); stroke-width: 5px; }
  .dot { stroke-width: 1.5; }
  .dot.off { fill: var(--surface) !important; stroke: var(--axis) !important; }
  .icon { fill: none; stroke: var(--ink-2); stroke-width: 1.3; }
  .faded { opacity: 0.1 !important; }
  .waiting { opacity: 0.3; }
  .link.waiting { opacity: 0.14; }
  .dot.waiting { opacity: 0.2; }
  .reached > rect { fill: var(--glow); }
  .selected > rect { fill: var(--glow); stroke: var(--rsync); }
  .dot.selected { stroke: var(--ink) !important; stroke-width: 2.5; }
  .comet { fill: none; stroke-width: 5; stroke-linecap: round; }
`;

const $ = (id) => document.getElementById(id);
const data = JSON.parse($("data").textContent);
const engineColor = (type) => `var(--${ENGINES.includes(type) ? type : "command"})`;

function svg(name, attributes = {}, ...children) {
  const node = document.createElementNS("http://www.w3.org/2000/svg", name);
  for (const [key, value] of Object.entries(attributes)) node.setAttribute(key, value);
  node.append(...children);
  return node;
}

function html(name, attributes = {}, ...children) {
  const node = document.createElement(name);
  for (const [key, value] of Object.entries(attributes)) node.setAttribute(key, value);
  node.append(...children);
  return node;
}

const plural = (count, one, many = `${one}s`) => `${count} ${count === 1 ? one : many}`;
const shorten = (text, length) =>
  text.length <= length ? text : `${text.slice(0, length - 1)}…`;
const mean = (values) => values.reduce((a, b) => a + b, 0) / values.length;

/** What the names have in common, up to a hyphen, or "" for nothing. */
function commonName(names) {
  const parts = names.map((name) => name.split("-"));
  const count = parts[0].findIndex((part, i) => parts.some((other) => other[i] !== part));
  return parts[0].slice(0, count === -1 ? undefined : count).join("-");
}

// ── What to draw ────────────────────────────────────────────────────────────────────

/**
 * The cards, the places in them, and the links between places.
 *
 * A place is where data is: a folder of a volume, or a service. Its key is what the
 * syncs, the drawing and the selection have in common.
 */
function buildModel() {
  const endpoints = new Map(data.nodes.map((node) => [node.slug, node]));
  const volumes = new Map(data.volumes.map((volume) => [volume.slug, volume]));
  const services = new Map(data.services.map((service) => [service.slug, service]));
  const isSnapshot = (edge) => edge.type === "in-place-snapshot";
  const position = new Map(data.run_order.map((slug, i) => [slug, i]));

  const snapshots = new Map();
  for (const node of data.nodes)
    if (node.snapshot_mode !== "none")
      snapshots.set(node.slug, { engine: node.snapshot_mode, retention_rules: node.retention_rules });
  // A sync that copies a folder further reads its latest snapshot, which nbkp has as an
  // endpoint of its own. Here, both are the folder.
  const folderOf = new Map();
  for (const edge of data.edges.filter(isSnapshot)) {
    snapshots.set(edge.source, { ...snapshots.get(edge.destination), inPlace: true });
    folderOf.set(edge.destination, edge.source);
  }

  const cards = new Map();
  const places = new Map();
  const cardOf = (id, make) => {
    if (!cards.has(id)) cards.set(id, { id, places: [], ...make() });
    return cards.get(id);
  };
  const addPlace = (key, card, label, extra) => {
    if (!places.has(key)) {
      places.set(key, { key, card, label, in: [], out: [], ...extra });
      card.places.push(places.get(key));
    }
    return places.get(key);
  };
  const volumePlace = (endpointSlug) => {
    const slug = folderOf.get(endpointSlug) ?? endpointSlug;
    const endpoint = endpoints.get(slug);
    const volume = volumes.get(endpoint.volume);
    const card = cardOf(`volume ${volume.slug}`, () => ({
      title: volume.slug,
      subtitle: volume.ssh_endpoint ?? "this computer",
      encrypted: volume.encrypted,
    }));
    return addPlace(slug, card, endpoint.subdir || "(whole volume)", {
      name: slug,
      snapshots: snapshots.get(slug),
    });
  };
  // A service that one sync reads and another writes is at both sides of the graph.
  const outsidePlace = (sync, side) => {
    const type = sync.service ? services.get(sync.service).type : sync.type;
    const name = sync.service ?? sync.sync;
    const card = cardOf(`${side} ${type}`, () => ({
      title: type,
      outside: sync.service ? "service" : type,
      type,
    }));
    return addPlace(`${side} ${name}`, card, name, { name, engine: sync.type });
  };

  const syncs = data.edges
    .map((edge) => ({ ...edge, order: position.get(edge.sync) }))
    .sort((a, b) => a.order - b.order);
  const links = new Map();
  for (const sync of syncs) {
    if (isSnapshot(sync)) {
      sync.at = volumePlace(sync.source);
      continue;
    }
    sync.from = sync.source ? volumePlace(sync.source) : outsidePlace(sync, "from");
    sync.to = sync.destination ? volumePlace(sync.destination) : outsidePlace(sync, "to");
    sync.from.out.push(sync);
    sync.to.in.push(sync);
  }
  for (const card of cards.values()) describeService(card);
  // The syncs of dots are one link: 200 lines side by side say nothing more.
  for (const sync of syncs.filter((each) => each.from)) {
    const end = (place) => (place.card.dots ? place.card.id : place.key);
    const id = [end(sync.from), end(sync.to), sync.type].join("|");
    if (!links.has(id))
      links.set(id, { id, from: sync.from, to: sync.to, type: sync.type, syncs: [] });
    sync.link = links.get(id);
    sync.link.syncs.push(sync);
  }
  return { cards: [...cards.values()], places, links: [...links.values()], syncs };
}

const isOff = (place) => [...place.in, ...place.out].every((sync) => !sync.enabled);

function describeService(card) {
  if (!card.outside) return;
  card.dots = card.places.length > MAX_SERVICE_ROWS;
  if (!card.dots) {
    card.subtitle = plural(card.places.length, card.outside);
    return;
  }
  card.title = commonName(card.places.map((place) => place.name)) || card.type;
  const off = card.places.filter(isOff).length;
  card.subtitle = `${card.places.length} ${card.type} ${card.outside}s${off ? `, ${off} off` : ""}`;
}

// ── Where to draw it ────────────────────────────────────────────────────────────────

const headY = (card) => card.y + HEAD_HEIGHT;
const placeY = (place) =>
  place.card.dots
    ? headY(place.card) + (heightOf(place.card) - HEAD_HEIGHT) / 2
    : headY(place.card) + place.card.places.indexOf(place) * ROW_HEIGHT + ROW_HEIGHT / 2;

function heightOf(item) {
  if (item.lane) return LANE_HEIGHT;
  const body = item.dots
    ? Math.ceil(item.places.length / DOTS_PER_LINE) * DOT_STEP + 14
    : item.places.length * ROW_HEIGHT + 6;
  return HEAD_HEIGHT + body;
}

/** Put each card in the column after everything it gets data from. */
function assignColumns(model) {
  const next = new Map(model.cards.map((card) => [card, new Set()]));
  for (const { from, to } of model.links)
    if (from.card !== to.card) next.get(from.card).add(to.card);

  // Folders of two drives can be copied both ways: such a loop is cut where it closes.
  const state = new Map();
  const visit = (card) => {
    state.set(card, "open");
    for (const target of [...next.get(card)])
      if (state.get(target) === "open") next.get(card).delete(target);
      else if (!state.has(target)) visit(target);
    state.set(card, "done");
  };
  for (const card of model.cards) if (!state.has(card)) visit(card);

  const column = (card) => {
    if (card.column === undefined) {
      const sources = model.cards.filter((other) => next.get(other).has(card));
      card.column = Math.max(-1, ...sources.map(column)) + 1;
    }
    return card.column;
  };
  model.cards.forEach(column);
  // What nothing feeds goes right before the first card it feeds.
  for (const card of model.cards)
    if (card.column === 0 && next.get(card).size > 0)
      card.column = Math.min(...[...next.get(card)].map((target) => target.column)) - 1;
}

/** Order the cards, their rows and the lanes of long links, so that few links cross. */
function layOut(model) {
  assignColumns(model);
  const width = Math.max(...model.cards.map((card) => card.column)) + 1;
  const columns = Array.from({ length: width }, () => []);
  for (const card of model.cards) columns[card.column].push(card);
  for (const link of model.links) {
    link.lanes = [];
    for (let i = link.from.card.column + 1; i < link.to.card.column; i += 1) {
      const lane = { lane: true, link, column: i };
      link.lanes.push(lane);
      columns[i].push(lane);
    }
  }
  const middle = (item) => item.y + heightOf(item) / 2;
  const stops = (link) => [link.from, ...link.lanes, link.to];
  const stopY = (stop) => (stop.lane ? middle(stop) : placeY(stop));
  const neighbours = (stop) =>
    model.links.flatMap((link) => {
      const path = stops(link);
      const i = path.findIndex((each) => each === stop || (stop.card?.dots && each.card === stop.card));
      return i === -1 ? [] : [path[i - 1], path[i + 1]].filter(Boolean).map(stopY);
    });
  /** How far the item is from the height its links would like it at. */
  const pull = (item) => {
    const own = item.lane ? [item] : item.dots ? [item.places[0]] : item.places;
    const gaps = own.flatMap((stop) => neighbours(stop).map((y) => y - stopY(stop)));
    return gaps.length ? mean(gaps) : 0;
  };
  const stack = (column) => {
    const wanted = column.map((item) => item.y);
    let bottom = -Infinity;
    for (const item of column) {
      item.y = Math.max(item.y, bottom);
      bottom = item.y + heightOf(item) + CARD_GAP;
    }
    const shift = mean(column.map((item, i) => wanted[i] - item.y));
    for (const item of column) item.y += shift;
  };
  for (const column of columns) {
    let y = 0;
    for (const item of column) {
      item.y = y;
      y += heightOf(item) + CARD_GAP;
    }
    for (const item of column) item.y -= y / 2;
  }
  for (let round = 0; round < 40; round += 1)
    for (const column of round % 2 ? [...columns].reverse() : columns) {
      for (const card of column.filter((item) => !item.lane && !item.dots)) {
        const wanted = new Map(
          card.places.map((place) => {
            const heights = neighbours(place);
            return [place, heights.length ? mean(heights) : placeY(place)];
          }),
        );
        card.places.sort((a, b) => wanted.get(a) - wanted.get(b) || a.key.localeCompare(b.key));
      }
      for (const item of column) item.y += pull(item);
      // Only the first rounds change the order: the last ones settle the heights.
      if (round < 30) column.sort((a, b) => middle(a) - middle(b));
      stack(column);
    }
  const x = (column) => column * (CARD_WIDTH + COLUMN_GAP);
  for (const card of model.cards) card.x = x(card.column);
  for (const link of model.links) link.path = route(link, x);

  const items = columns.flat();
  const top = Math.min(...items.map((item) => item.y));
  return {
    x: -30,
    y: top - 30,
    width: x(width - 1) + CARD_WIDTH + 60,
    height: Math.max(...items.map((item) => item.y + heightOf(item))) - top + 60,
  };
}

/** The path of a link: from the right of a card to the left of the next. */
function route(link, x) {
  const [from, to] = [link.from.card, link.to.card];
  const [y1, y2] = [placeY(link.from), placeY(link.to)];
  if (from.column === to.column) {
    const side = from.x + CARD_WIDTH;
    return `M${side},${y1}C${side + 60},${y1} ${side + 60},${y2} ${side},${y2}`;
  }
  if (from.column > to.column) {
    const [start, end] = [from.x, to.x + CARD_WIDTH];
    const bend = (start - end) / 2;
    return `M${start},${y1}C${start - bend},${y1} ${end + bend},${y2} ${end},${y2}`;
  }
  const points = [
    [from.x + CARD_WIDTH, y1],
    ...link.lanes.flatMap((lane) => {
      const y = lane.y + LANE_HEIGHT / 2;
      return [[x(lane.column), y], [x(lane.column) + CARD_WIDTH, y]];
    }),
    [to.x, y2],
  ];
  const curve = ([x1, y1], [x2, y2]) => {
    const bend = (x2 - x1) / 2;
    return `C${x1 + bend},${y1} ${x2 - bend},${y2} ${x2},${y2}`;
  };
  return points
    .slice(1)
    .reduce(
      // Between two curves, a lane is straight.
      (path, point, i) => path + (i % 2 ? `L${point.join(",")}` : curve(points[i], point)),
      `M${points[0].join(",")}`,
    );
}

// ── Drawing ─────────────────────────────────────────────────────────────────────────

const root = $("graph");
const model = buildModel();
const box = model.cards.length ? layOut(model) : { x: 0, y: 0, width: 400, height: 200 };
const comets = svg("g");

/** The element of each place, and of each link, by the object it draws. */
const drawn = new Map();

function focusable(node, label, target) {
  node.setAttribute("tabindex", "0");
  node.setAttribute("role", "button");
  node.setAttribute("aria-label", label);
  node.addEventListener("click", () => {
    if (!dragged) select(target);
  });
  node.addEventListener("keydown", (event) => {
    if (event.key !== "Enter" && event.key !== " ") return;
    event.preventDefault();
    select(target);
  });
  node.addEventListener("pointerenter", () => preview(target));
  node.addEventListener("pointerleave", () => preview(null));
  return node;
}

function drawLink(link) {
  const off = link.syncs.every((sync) => !sync.enabled);
  const line = svg("path", {
    d: link.path,
    class: `link${link.syncs.length > MAX_SERVICE_ROWS ? " many" : ""}${off ? " off" : ""}`,
    style: `stroke:${engineColor(link.type)}`,
  });
  const hit = svg("path", { d: link.path, class: "hit" });
  hit.addEventListener("pointerenter", () => preview(link));
  hit.addEventListener("pointerleave", () => preview(null));
  hit.addEventListener("click", () => {
    if (!dragged) select(link);
  });
  drawn.set(link, line);
  const group = svg("g", {}, line, hit);
  if (link.syncs.length > 1 && !link.to.card.dots && !link.from.card.dots) {
    const disabled = link.syncs.filter((sync) => !sync.enabled).length;
    group.append(
      svg(
        "text",
        {
          class: "count",
          x: link.to.card.x - 12,
          y: placeY(link.to) - 11,
          "text-anchor": "end",
        },
        `${plural(link.syncs.length, "sync")}${disabled ? `, ${disabled} off` : ""}`,
      ),
    );
  }
  return group;
}

const LOCK = "M-4,0h8v6h-8z M-2.5,0v-2.5a2.5,2.5 0 0 1 5,0v2.5";
/** Snapshots taken in place, of what is there: a clock. */
const CLOCK = "M-4.5,0a4.5,4.5 0 1 0 9,0a4.5,4.5 0 1 0 -9,0 M0,-2.6v2.6l1.9,1.2";
/** Snapshots that a sync makes, one for each run: a stack. */
const STACK = "M0,-4.8l4.8,2.4l-4.8,2.4l-4.8,-2.4z M-4.8,0.2l4.8,2.4l4.8,-2.4 M-4.8,2.6l4.8,2.4l4.8,-2.4";
const snapshotIcon = (kept) => (kept.inPlace ? CLOCK : STACK);

function drawRow(place, i) {
  const kept = place.snapshots;
  const row = svg(
    "g",
    { class: "row", transform: `translate(0,${HEAD_HEIGHT + i * ROW_HEIGHT})` },
    svg("rect", { x: 5, width: CARD_WIDTH - 10, height: ROW_HEIGHT - 1, rx: 6 }),
    svg("text", { x: 14, y: 18 }, shorten(place.label, kept ? 23 : 38)),
  );
  if (kept)
    row.append(
      svg(
        "g",
        { class: "badge", transform: `translate(${CARD_WIDTH - 98},13)` },
        svg("path", { d: snapshotIcon(kept), class: "icon" }),
        svg("text", { x: 10, y: 4 }, kept.engine),
        svg("text", { x: 86, y: 4, "text-anchor": "end" }, kept.retention_rules ? mostKept(kept.retention_rules) : "∞"),
      ),
    );
  drawn.set(place, row);
  return focusable(row, `${place.card.title}, ${place.label}`, place);
}

function drawDot(place, i) {
  const dot = svg("circle", {
    class: `dot${isOff(place) ? " off" : ""}`,
    cx: 20 + (i % DOTS_PER_LINE) * DOT_STEP,
    cy: HEAD_HEIGHT + 12 + Math.floor(i / DOTS_PER_LINE) * DOT_STEP,
    r: 4.2,
    style: `fill:${engineColor(place.engine)};stroke:${engineColor(place.engine)}`,
  });
  drawn.set(place, dot);
  return focusable(dot, place.name, place);
}

function drawCard(card) {
  const group = svg(
    "g",
    { class: "card", transform: `translate(${card.x},${card.y})` },
    svg("rect", { width: CARD_WIDTH, height: heightOf(card), rx: 12 }),
    svg("text", { class: "name", x: 14, y: 22 }, shorten(card.title, 30)),
    svg("text", { class: "sub", x: 14, y: 38 }, shorten(card.subtitle, 42)),
    svg("path", { class: "rule", d: `M0,${HEAD_HEIGHT - 3}h${CARD_WIDTH}` }),
  );
  if (card.encrypted) {
    const lock = svg("path", {
      class: "icon",
      d: LOCK,
      transform: `translate(${CARD_WIDTH - 20},18) scale(1.25)`,
    });
    lock.append(svg("title", {}, "Encrypted: nbkp unlocks it"));
    group.append(lock);
  }
  group.append(...card.places.map(card.dots ? drawDot : drawRow));
  return group;
}

function draw() {
  root.replaceChildren(
    svg("style", {}, SVG_STYLE),
    ...model.links.map(drawLink),
    comets,
    ...model.cards.map(drawCard),
  );
}

// ── What is lit up ──────────────────────────────────────────────────────────────────

let selected = null;
let query = "";
const hiddenEngines = new Set();

/** The places the data of these places comes from, and all those it goes on to. */
function lineage(places) {
  const reach = (start, side, end) => {
    const seen = new Set(start);
    const visit = (place) =>
      place[side].forEach((sync) => {
        if (seen.has(sync[end])) return;
        seen.add(sync[end]);
        visit(sync[end]);
      });
    start.forEach(visit);
    return seen;
  };
  return new Set([...reach(places, "in", "from"), ...reach(places, "out", "to")]);
}

function lineageOf(target) {
  if (target.card) return lineage([target]);
  // Through this link only: not the other copies of what it starts from.
  return new Set(
    target.syncs.flatMap(({ from, to }) => [from, ...upstream(from), to, ...downstream(to)]),
  );
}

const upstream = (place) =>
  place.in.flatMap((sync) => [sync.from, ...upstream(sync.from)]);
const downstream = (place) =>
  place.out.flatMap((sync) => [sync.to, ...downstream(sync.to)]);

/** The places that are lit, or null for all. */
function litPlaces(hovered) {
  const target = hovered ?? selected;
  if (target) return lineageOf(target);
  if (!query) return null;
  const has = (text) => text.toLowerCase().includes(query);
  const found = [...model.places.values()].filter(
    (place) =>
      has(place.name) ||
      has(place.label) ||
      has(place.card.title) ||
      place.in.some((sync) => has(sync.sync)),
  );
  return lineage(found);
}

function refresh(hovered = null) {
  const lit = litPlaces(hovered);
  for (const [target, node] of drawn) {
    const faded = target.card
      ? lit !== null && !lit.has(target)
      : hiddenEngines.has(target.type) ||
        (lit !== null &&
          !target.syncs.some((sync) => lit.has(sync.from) && lit.has(sync.to)));
    node.classList.toggle("faded", faded);
    node.classList.toggle("selected", target === selected && Boolean(target.card));
  }
}

const describe = (place) => `${place.card.title} · ${place.label}`;

/** The rules that are set, each with how many snapshots it keeps, or how long. */
const rules = (retention) => Object.entries(retention).filter(([, n]) => n !== null);
/**
 * The most snapshots there can be, as one can count for several rules. No number
 * limits `within` and `all`.
 */
const mostKept = (retention) =>
  rules(retention).every(([, n]) => typeof n === "number")
    ? String(rules(retention).reduce((sum, [, n]) => sum + n, 0))
    : "∞";

function describeSnapshots(kept) {
  const count = kept.retention_rules
    ? rules(kept.retention_rules)
        .map(([rule, n]) => (rule === "within" ? `all within ${n}` : `${n} ${rule}`))
        .join(", ")
    : "all";
  const how = kept.inPlace ? "taken in place" : "made by its sync";
  return `Keeps ${count} ${kept.engine} snapshots, ${how}`;
}

function preview(target) {
  $("tooltip").hidden = !target;
  if (target) {
    const lines = target.card
      ? [
          describe(target),
          target.snapshots && describeSnapshots(target.snapshots),
          ...[...target.in, ...(target.card.outside ? target.out : [])]
            .filter((sync) => !sync.enabled)
            .map((sync) => `${sync.sync} is off`),
        ]
      : [
          target.syncs.length === 1
            ? target.syncs[0].sync
            : `${target.syncs.length} ${target.type} syncs`,
          target.syncs.length === 1 &&
            `${target.type}${target.syncs[0].enabled ? "" : ", off"}`,
        ];
    const [title, ...rest] = lines.filter(Boolean);
    $("tooltip").replaceChildren(title, ...rest.map((line) => html("small", {}, line)));
  }
  if (!run.shown) refresh(target);
}

function select(target) {
  selected = target === selected ? null : target;
  if (run.shown) stopRun();
  showDetails();
  refresh();
}

const syncItem = (sync, place) =>
  html(
    "li",
    {},
    describe(place),
    html("small", {}, `${sync.sync} · ${sync.type}${sync.enabled ? "" : " · off"}`),
  );

function section(title, items) {
  return items.length ? [html("h3", {}, title), html("ul", {}, ...items)] : [];
}

function showDetails() {
  const panel = $("details");
  panel.hidden = !selected;
  stage.classList.toggle("beside-details", Boolean(selected));
  if (!selected) return;
  const close = html("button", { type: "button", "aria-label": "Close" }, "×");
  close.addEventListener("click", () => select(null));
  const isPlace = Boolean(selected.card);
  const title = isPlace
    ? describe(selected)
    : `${describe(selected.from)} → ${selected.syncs.length > 1 ? selected.to.card.title : describe(selected.to)}`;
  panel.replaceChildren(html("header", {}, html("h2", {}, title), close));
  if (isPlace) {
    const onTheWay = lineage([selected]);
    const origins = [...onTheWay].filter((place) => place.in.length === 0);
    const others = [...new Set(origins.flatMap(downstream))].filter(
      (place) => !onTheWay.has(place),
    );
    panel.append(
      html("p", {}, selected.name),
      ...(selected.snapshots ? [html("p", {}, describeSnapshots(selected.snapshots))] : []),
      ...section("Comes from", selected.in.map((sync) => syncItem(sync, sync.from))),
      ...section("Goes to", selected.out.map((sync) => syncItem(sync, sync.to))),
      ...section(
        "Other copies from the same origin",
        others.flatMap((place) => place.in.map((sync) => syncItem(sync, place))),
      ),
    );
  } else {
    panel.append(
      ...section(
        plural(selected.syncs.length, "sync"),
        selected.syncs.map((sync) => syncItem(sync, sync.to)),
      ),
    );
  }
}

// ── Replaying a run ─────────────────────────────────────────────────────────────────

const LINK_MS = 800;
const DOT_MS = 45;
const SNAPSHOT_MS = 160;

/** When each enabled sync starts and ends. The lengths are for the eye, not real. */
const steps = model.syncs
  .filter((sync) => sync.enabled)
  .map((sync) => {
    const isDot = sync.link && (sync.to.card.dots || sync.from.card.dots);
    return { sync, length: sync.at ? SNAPSHOT_MS : isDot ? DOT_MS : LINK_MS };
  });
let total = 0;
for (const step of steps) {
  step.start = total;
  total += step.length;
}

const run = { shown: false, playing: false, time: 0, last: 0 };

function showRun() {
  const reached = new Set(
    [...model.places.values()].filter((place) => place.in.length === 0),
  );
  const used = new Set();
  let current = null;
  for (const step of steps) {
    if (step.start > run.time) break;
    current = step;
    if (!step.sync.link) continue;
    used.add(step.sync.link);
    if (step.start + step.length <= run.time) reached.add(step.sync.to);
  }
  for (const [target, node] of drawn) {
    node.classList.remove("faded");
    node.classList.toggle("waiting", !(target.card ? reached : used).has(target));
    node.classList.toggle("reached", Boolean(target.card) && reached.has(target));
  }
  drawComet(current);
  const done = run.time >= total;
  const at = steps.indexOf(current) + 1;
  $("caption").textContent = done
    ? `All ${plural(steps.length, "sync")} done.`
    : current
      ? `${at} / ${steps.length} · ${current.sync.sync}`
      : "";
  $("scrub").value = total ? (1000 * run.time) / total : 0;
}

function drawComet(step) {
  comets.replaceChildren();
  if (!step?.sync.link || run.time >= total) return;
  const { link } = step.sync;
  const line = drawn.get(link);
  const length = line.getTotalLength();
  const tail = Math.min(90, length / 3);
  const progress = (run.time - step.start) / step.length;
  // Uploads that follow each other within a blink are one stream of dashes.
  const stream = step.length === DOT_MS;
  comets.append(
    svg("path", {
      class: "comet",
      d: link.path,
      style: `stroke:${engineColor(link.type)}`,
      "stroke-dasharray": stream ? "14 34" : `${tail} ${length + tail}`,
      "stroke-dashoffset": stream ? -run.time / 4 : tail - progress * (length + tail),
    }),
  );
}

function tick(now) {
  if (!run.playing) return;
  run.time = Math.min(total, run.time + (now - run.last) * Number($("speed").value));
  run.last = now;
  showRun();
  if (run.time >= total) pauseRun();
  else requestAnimationFrame(tick);
}

function pauseRun() {
  run.playing = false;
  $("play").textContent = run.time >= total ? "Play again" : "Continue";
}

function playRun() {
  if (run.time >= total) run.time = 0;
  enterRun();
  run.playing = true;
  run.last = performance.now();
  $("play").textContent = "Pause";
  requestAnimationFrame(tick);
}

function enterRun() {
  run.shown = true;
  selected = null;
  showDetails();
  refresh();
}

function stopRun() {
  Object.assign(run, { shown: false, playing: false, time: 0 });
  comets.replaceChildren();
  for (const node of drawn.values()) node.classList.remove("waiting", "reached");
  $("play").textContent = "Play a run";
  $("caption").textContent = "";
  $("scrub").value = 0;
}

$("play").disabled = $("scrub").disabled = steps.length === 0;
$("play").addEventListener("click", () => (run.playing ? pauseRun() : playRun()));
$("scrub").addEventListener("input", () => {
  if (!run.shown) enterRun();
  run.time = (total * Number($("scrub").value)) / 1000;
  if (!run.playing) pauseRun();
  showRun();
});

// ── Moving around ───────────────────────────────────────────────────────────────────

const stage = $("stage");
let view = { ...box };
let dragged = false;

function showView() {
  root.setAttribute("viewBox", [view.x, view.y, view.width, view.height].join(" "));
}

function fit() {
  view = { ...box };
  showView();
}

/** Screen pixels to units of the drawing, which the browser centres in the stage. */
const scale = () =>
  Math.max(view.width / stage.clientWidth, view.height / stage.clientHeight);

stage.addEventListener(
  "wheel",
  (event) => {
    event.preventDefault();
    const point = new DOMPoint(event.clientX, event.clientY).matrixTransform(
      root.getScreenCTM().inverse(),
    );
    const wanted = Math.exp(event.deltaY * (event.ctrlKey ? 0.01 : 0.0016));
    const width = Math.min(box.width * 2, Math.max(260, view.width * wanted));
    const factor = width / view.width;
    view = {
      x: point.x - (point.x - view.x) * factor,
      y: point.y - (point.y - view.y) * factor,
      width,
      height: view.height * factor,
    };
    showView();
  },
  { passive: false },
);

let drag = null;
stage.addEventListener("pointerdown", (event) => {
  drag = { x: event.clientX, y: event.clientY, view: { ...view } };
  dragged = false;
});
window.addEventListener("pointermove", (event) => {
  const tooltip = $("tooltip");
  tooltip.style.left = `${Math.min(event.clientX + 14, innerWidth - tooltip.offsetWidth - 8)}px`;
  tooltip.style.top = `${Math.min(event.clientY + 14, innerHeight - tooltip.offsetHeight - 8)}px`;
  if (!drag) return;
  const [dx, dy] = [event.clientX - drag.x, event.clientY - drag.y];
  // A hand that shakes while it clicks does not drag.
  if (!dragged && Math.hypot(dx, dy) < 5) return;
  dragged = true;
  stage.classList.add("dragging");
  view = { ...drag.view, x: drag.view.x - dx * scale(), y: drag.view.y - dy * scale() };
  showView();
});
window.addEventListener("pointerup", () => {
  drag = null;
  stage.classList.remove("dragging");
});

window.addEventListener("keydown", (event) => {
  if (event.key !== "Escape" || $("table").open) return;
  if (run.shown) stopRun();
  if (selected) select(selected);
  $("search").value = query = "";
  refresh();
});

// ── Around the drawing ──────────────────────────────────────────────────────────────

function drawLegend() {
  const types = [...new Set(model.links.map((link) => link.type))].sort(
    (a, b) => ENGINES.indexOf(a) - ENGINES.indexOf(b),
  );
  const items = types.map((type) => {
    const button = html(
      "button",
      { type: "button", "aria-pressed": "true", title: `Show or hide ${type} syncs` },
      html("i", { style: `border-color:${engineColor(type)}` }),
      type,
    );
    button.addEventListener("click", () => {
      if (!hiddenEngines.delete(type)) hiddenEngines.add(type);
      button.setAttribute("aria-pressed", String(!hiddenEngines.has(type)));
      refresh();
    });
    return html("li", {}, button);
  });
  if (model.syncs.some((sync) => !sync.enabled))
    items.push(html("li", { class: "note" }, html("i", { class: "off" }), "off"));
  const kept = [...model.places.values()].map((place) => place.snapshots).filter(Boolean);
  const notes = [
    [kept.find((each) => !each.inPlace), "snapshots by a sync"],
    [kept.find((each) => each.inPlace), "snapshots in place"],
  ];
  for (const [example, label] of notes.filter(([found]) => found)) {
    const icon = svg("svg", { width: 13, height: 13, viewBox: "-6 -6 12 12" });
    icon.append(svg("path", { d: snapshotIcon(example), fill: "none", stroke: "currentColor" }));
    items.push(html("li", { class: "note" }, icon, label));
  }
  $("legend").replaceChildren(...items);
}

function drawTable() {
  const row = (cell, values) =>
    html("tr", {}, ...values.map((value) => html(cell, {}, String(value))));
  const place = (sync, side) => (sync.at ? describe(sync.at) : describe(sync[side]));
  $("table-body").replaceChildren(
    html(
      "table",
      {},
      html("thead", {}, row("th", ["", "Sync", "Engine", "From", "To", "Status"])),
      html(
        "tbody",
        {},
        ...model.syncs.map((sync) =>
          row("td", [
            sync.order + 1,
            sync.sync,
            sync.type,
            place(sync, "from"),
            sync.at ? "its own snapshots" : place(sync, "to"),
            sync.enabled ? "on" : "off",
          ]),
        ),
      ),
    ),
  );
}

function summarize() {
  const copies = model.syncs.filter((sync) => sync.link);
  const off = copies.filter((sync) => !sync.enabled).length;
  const volumes = model.cards.filter((card) => !card.outside).length;
  const services = [...model.places.values()].filter(
    (place) => place.card.outside === "service",
  ).length;
  $("summary").textContent = [
    plural(volumes, "volume"),
    services && plural(services, "service"),
    plural(copies.length, "sync") + (off ? `, ${off} off` : ""),
  ]
    .filter(Boolean)
    .join(" · ");
}

/** The drawing on its own, whole, with the colours of the theme in use. */
function picture() {
  const copy = root.cloneNode(true);
  copy.querySelectorAll(".hit").forEach((node) => node.remove());
  copy.setAttribute("xmlns", "http://www.w3.org/2000/svg");
  copy.setAttribute("viewBox", [box.x, box.y, box.width, box.height].join(" "));
  copy.setAttribute("width", box.width);
  copy.setAttribute("height", box.height);
  copy.prepend(svg("rect", { ...box, fill: "var(--plane)" }));
  const colors = getComputedStyle(document.documentElement);
  return new XMLSerializer()
    .serializeToString(copy)
    .replace(/var\((--[a-z0-9-]+)\)/g, (_, name) => colors.getPropertyValue(name).trim());
}

async function pictureImage() {
  const image = new Image();
  image.src = `data:image/svg+xml,${encodeURIComponent(picture())}`;
  await image.decode();
  return image;
}

function save(name, url) {
  html("a", { href: url, download: name }).click();
}

$("save-svg").addEventListener("click", () => {
  save("backup-graph.svg", `data:image/svg+xml,${encodeURIComponent(picture())}`);
});
$("save-png").addEventListener("click", async () => {
  const image = await pictureImage();
  const canvas = html("canvas", { width: box.width * 2, height: box.height * 2 });
  canvas.getContext("2d").drawImage(image, 0, 0, canvas.width, canvas.height);
  save("backup-graph.png", canvas.toDataURL("image/png"));
});

// ── Recording a run ─────────────────────────────────────────────────────────────────

const VIDEO = { width: 1920, height: 1080, caption: 64, endMs: 1500, frameMs: 1000 / 30 };
// The first one the browser has: Safari and Chrome write MP4, which more programs open.
const VIDEO_TYPE = [
  "video/mp4;codecs=avc1.640028",
  "video/mp4",
  "video/webm;codecs=vp9",
  "video/webm",
].find((type) => globalThis.MediaRecorder?.isTypeSupported(type));

/** Draw the run as it is now, with the caption under it. */
async function drawFrame(context) {
  const { width, height, caption } = VIDEO;
  const colors = getComputedStyle(document.documentElement);
  const image = await pictureImage();
  const fitted = Math.min(width / box.width, (height - caption) / box.height);
  const [w, h] = [box.width * fitted, box.height * fitted];
  context.fillStyle = colors.getPropertyValue("--plane");
  context.fillRect(0, 0, width, height);
  context.drawImage(image, (width - w) / 2, (height - caption - h) / 2, w, h);
  context.fillStyle = colors.getPropertyValue("--ink");
  context.font = "26px system-ui, sans-serif";
  context.textAlign = "center";
  context.fillText($("caption").textContent, width / 2, height - caption / 2 + 8);
}

/** How long the video lasts at the chosen speed, or 0 when there is nothing to play. */
const videoSeconds = () =>
  steps.length ? (total / Number($("speed").value) + VIDEO.endMs) / 1000 : 0;

let recording = null;

/** Play the whole run at the chosen speed, and return it as a video, or null once stopped. */
async function recordRun() {
  const canvas = html("canvas", { width: VIDEO.width, height: VIDEO.height });
  const context = canvas.getContext("2d");
  const chunks = [];
  const recorder = new MediaRecorder(canvas.captureStream(30), {
    mimeType: VIDEO_TYPE,
    videoBitsPerSecond: 8_000_000,
  });
  recorder.addEventListener("dataavailable", (event) => chunks.push(event.data));
  const ended = new Promise((resolve) => recorder.addEventListener("stop", resolve));
  stopRun();
  enterRun();
  showRun();
  await drawFrame(context);
  recorder.start();
  const speed = Number($("speed").value);
  const start = performance.now();
  const length = videoSeconds() * 1000;
  // Slow frames make the video less smooth, not longer: the time is the clock's.
  for (let now = 0; run.shown && now < length; now = performance.now() - start) {
    run.time = Math.min(total, now * speed);
    showRun();
    await drawFrame(context);
    const spent = performance.now() - start - now;
    await new Promise((resolve) => setTimeout(resolve, VIDEO.frameMs - spent));
  }
  recorder.stop();
  await ended;
  const isWhole = run.shown;
  stopRun();
  return isWhole ? new Blob(chunks, { type: VIDEO_TYPE }) : null;
}

/** Use the light theme, so that an export is the same on every computer. */
function enterExport() {
  document.documentElement.dataset.theme = "light";
}

/** For `nbkp ordering graph -o svg`. */
function exportPicture() {
  enterExport();
  return picture();
}

/** For `nbkp ordering graph -o mp4`: the video as base64, or null without MP4. */
async function exportVideo() {
  if (!VIDEO_TYPE?.startsWith("video/mp4")) return null;
  enterExport();
  const video = await recordRun();
  return new Promise((resolve, reject) => {
    const reader = new FileReader();
    reader.addEventListener("load", () => resolve(reader.result.split(",").pop()));
    reader.addEventListener("error", () => reject(reader.error));
    reader.readAsDataURL(video);
  });
}

$("save-video").disabled = !VIDEO_TYPE || steps.length === 0;
$("save-video").addEventListener("click", async () => {
  if (recording) {
    stopRun();
    return;
  }
  $("save-video").textContent = "Stop recording";
  $("play").disabled = $("scrub").disabled = $("speed").disabled = true;
  recording = recordRun();
  try {
    const video = await recording;
    if (video) {
      const url = URL.createObjectURL(video);
      save(`backup-graph.${VIDEO_TYPE.startsWith("video/mp4") ? "mp4" : "webm"}`, url);
      setTimeout(() => URL.revokeObjectURL(url), 60_000);
    }
  } finally {
    recording = null;
    $("save-video").textContent = "Video";
    $("play").disabled = $("scrub").disabled = $("speed").disabled = false;
  }
});

const media = matchMedia("(prefers-color-scheme: dark)");
$("theme").addEventListener("click", () => {
  const { dataset } = document.documentElement;
  const isDark = dataset.theme ? dataset.theme === "dark" : media.matches;
  dataset.theme = isDark ? "light" : "dark";
});
$("fit").addEventListener("click", fit);
$("print").addEventListener("click", () => print());
let beforePrint;
window.addEventListener("beforeprint", () => {
  beforePrint = { view, theme: document.documentElement.dataset.theme };
  document.documentElement.dataset.theme = "light";
  fit();
});
window.addEventListener("afterprint", () => {
  view = beforePrint.view;
  if (beforePrint.theme) document.documentElement.dataset.theme = beforePrint.theme;
  else delete document.documentElement.dataset.theme;
  showView();
});
$("table-open").addEventListener("click", () => $("table").showModal());
$("search").addEventListener("input", (event) => {
  query = event.target.value.trim().toLowerCase();
  if (run.shown) stopRun();
  refresh();
});

draw();
drawLegend();
drawTable();
summarize();
fit();
