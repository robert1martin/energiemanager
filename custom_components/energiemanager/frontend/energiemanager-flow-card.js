/*
 * Energiemanager Flow Card
 * Cascade power flow (grid - Z1 - secondary unit - Z2 - heat pump - Z3 - main unit/PV/battery).
 * Visual style inspired by power-flow-card-plus (flixlix, MIT).
 * No build step, no external dependencies.
 */

(() => {
"use strict";

const CARD_VERSION = "0.8.0";
const P = "sensor.energiemanager_";

const DEFAULT_ENTITIES = {
  z1: P + "power_z1",
  z2: P + "power_z2",
  z3: P + "power_z3",
  secondary: P + "power_load_secondary",
  secondary_grid: P + "power_secondary_grid",
  secondary_own: P + "power_secondary_own",
  wp: P + "power_load_wp",
  wp_grid: P + "power_wp_grid",
  wp_own: P + "power_wp_own",
  main: P + "power_load_main",
  main_grid: P + "power_main_grid",
  main_own: P + "power_main_own",
  pv: P + "power_pv_total",
  multi_ac: P + "power_multi_ac",
  pv_ac: P + "power_pv_ac",
  pv_dc: P + "power_pv_dc",
  battery: P + "power_battery",
  battery_charge: P + "power_battery_charge",
  battery_discharge: P + "power_battery_discharge",
  grid_to_battery: P + "power_grid_to_battery",
  soc: P + "battery_soc",
  sell_price: P + "sell_price",
};

const DEFAULT_NAMES = {
  grid: "Netz",
  secondary: "Markus",
  z2: "Z2",
  wp: "WP",
  z3: "Z3",
  main: "Wir",
  pv_ac: "PV AC",
  pv_dc: "PV DC",
  battery: "Batterie",
};

const DEFAULT_COLORS = {
  grid: "#488fc2",
  own: "#ff9800",
  battery: "#f06292",
  secondary: "#a280db",
  wp: "#9acd32",
  main: "#7b68ee",
  pv: "#ff9800",
  battery_node: "#26a69a",
};

const ICONS = {
  grid: "mdi:transmission-tower",
  secondary: "mdi:home-lightning-bolt",
  wp: "mdi:heat-pump",
  main: "mdi:home-lightning-bolt",
  z2: "mdi:meter-electric",
  z3: "mdi:meter-electric",
  pv_ac: "mdi:solar-power-variant",
  pv_dc: "mdi:solar-panel",
  battery: "mdi:battery-charging",
};

// --- geometry (SVG viewBox units) -------------------------------------------
// PV AC sits above the bus (enters it from above at the right end), PV DC
// below the bus and joins the battery line above the battery: the MPPT is
// measured before the battery shunt, so DC PV can feed the inverter directly.
const W = 520;
const H = 382;
const R = 46; // node radius
const YT = 68; // top row (consumers)
const YM = 190; // bus
const YB = 318; // battery
const YPA = 122; // PV AC (between top row and bus)
const YPD = 246; // PV DC / DC junction (between bus and battery)
const D = 126; // spacing of the bus nodes (PV column needs >= 2R + gap to the battery column)
const X = { grid: 52 };
X.z2 = X.grid + D;
X.z3 = X.grid + 2 * D;
X.secondary = X.grid + D / 2;
X.wp = X.grid + 1.5 * D;
X.j = X.grid + 2.5 * D; // main unit / multis / battery column
X.main = X.j;
X.battery = X.j;
X.pv = W - R - 6; // PV column
X.pv_ac = X.pv;
X.pv_dc = X.pv;
const BR = 14; // radius of the bends (short + steep)

const NODES = {
  grid: { x: X.grid, y: YM, label: "above" },
  z2: { x: X.z2, y: YM, label: "below" },
  z3: { x: X.z3, y: YM, label: "below" },
  secondary: { x: X.secondary, y: YT, label: "above" },
  wp: { x: X.wp, y: YT, label: "above" },
  main: { x: X.main, y: YT, label: "above" },
  pv_ac: { x: X.pv, y: YPA, label: "above" },
  pv_dc: { x: X.pv, y: YPD, label: "below" },
  battery: { x: X.battery, y: YB, label: "below" },
};

// --- flow paths ---------------------------------------------------------
// Every flow is ONE continuous path from its source to its sink, so the dots
// run through without interruption. Paths pass behind the meter nodes.
const GX = X.grid + R; // grid connection point on the bus
const BATY = YB - R; // top of battery node
const TOPY = YT + R; // bottom of consumer nodes
const PVY = YPA + R; // bottom of PV AC node
const DCX = X.pv - R; // left edge of PV DC node

// corner from the bus (coming from side `dir`: -1 left, +1 right) into vertical
// direction `vy` (-1 up, +1 down) at x
const corner = (x, dir, vy) => `L ${x + dir * BR} ${YM} Q ${x} ${YM} ${x} ${YM + vy * BR}`;
const upTo = (x) => `L ${x} ${TOPY}`;
const downTo = (x) => `L ${x} ${BATY}`;
// PV AC: down from the node, bend onto the bus towards the left
const pvToBus = `M ${X.pv} ${PVY} L ${X.pv} ${YM - BR} Q ${X.pv} ${YM} ${X.pv - BR} ${YM}`;
// battery: up from the node, bend onto the bus towards the left
const batToBusLeft = `M ${X.j} ${BATY} L ${X.j} ${YM + BR} Q ${X.j} ${YM} ${X.j - BR} ${YM}`;
// DC PV: left from the node to the battery line
const dcToJ = `M ${DCX} ${YPD} L ${X.j + BR} ${YPD}`;
const dcUp = `${dcToJ} Q ${X.j} ${YPD} ${X.j} ${YPD - BR}`;
const dcToBusLeft = `${dcUp} L ${X.j} ${YM + BR} Q ${X.j} ${YM} ${X.j - BR} ${YM}`;

const fromGridUp = (x) => `M ${GX} ${YM} ${corner(x, -1, -1)} ${upTo(x)}`;
const fromPvUp = (x) => `${pvToBus} ${corner(x, 1, -1)} ${upTo(x)}`;
const fromBatUp = (x) => `${batToBusLeft} ${corner(x, 1, -1)} ${upTo(x)}`;
const fromDcUp = (x) => `${dcToBusLeft} ${corner(x, 1, -1)} ${upTo(x)}`;

//  id, path, color key (grid | own)
const FLOWS = [
  // grid supplied
  { id: "g_secondary", d: fromGridUp(X.secondary), color: "grid" },
  { id: "g_wp", d: fromGridUp(X.wp), color: "grid" },
  { id: "g_main", d: fromGridUp(X.main), color: "grid" },
  { id: "g_bat", d: `M ${GX} ${YM} ${corner(X.j, -1, 1)} ${downTo(X.j)}`, color: "grid" },
  // PV AC supplied
  { id: "pv_main", d: fromPvUp(X.main), color: "own" },
  { id: "pv_bat", d: `${pvToBus} ${corner(X.j, 1, 1)} ${downTo(X.j)}`, color: "own" },
  { id: "pv_wp", d: fromPvUp(X.wp), color: "own" },
  { id: "pv_secondary", d: fromPvUp(X.secondary), color: "own" },
  { id: "pv_grid", d: `${pvToBus} L ${GX} ${YM}`, color: "own" },
  // DC PV supplied (into the battery or directly through the multis)
  { id: "dc_bat", d: `${dcToJ} Q ${X.j} ${YPD} ${X.j} ${YPD + BR} ${downTo(X.j)}`, color: "own" },
  { id: "dc_main", d: `${dcUp} ${upTo(X.j)}`, color: "own" },
  { id: "dc_wp", d: fromDcUp(X.wp), color: "own" },
  { id: "dc_secondary", d: fromDcUp(X.secondary), color: "own" },
  { id: "dc_grid", d: `${dcToBusLeft} L ${GX} ${YM}`, color: "own" },
  // battery supplied
  { id: "bat_main", d: `M ${X.j} ${BATY} ${upTo(X.j)}`, color: "own" },
  { id: "bat_wp", d: fromBatUp(X.wp), color: "own" },
  { id: "bat_secondary", d: fromBatUp(X.secondary), color: "own" },
  { id: "bat_grid", d: `${batToBusLeft} L ${GX} ${YM}`, color: "own" },
];

// Base network = union of all flow routes, split into non-overlapping parts
const BASE_ROUTES = [
  `M ${GX} ${YM} L ${X.pv - BR} ${YM}`, // whole bus
  `M ${X.pv - BR} ${YM} Q ${X.pv} ${YM} ${X.pv} ${YM - BR} L ${X.pv} ${PVY}`, // PV AC drop
  ...[X.secondary, X.wp, X.main].flatMap((x) => [
    `M ${x - BR} ${YM} Q ${x} ${YM} ${x} ${YM - BR} ${upTo(x)}`,
    `M ${x + BR} ${YM} Q ${x} ${YM} ${x} ${YM - BR}`,
  ]),
  `M ${X.j - BR} ${YM} Q ${X.j} ${YM} ${X.j} ${YM + BR} ${downTo(X.j)}`,
  `M ${X.j + BR} ${YM} Q ${X.j} ${YM} ${X.j} ${YM + BR}`,
  `M ${X.j} ${BATY} ${upTo(X.j)}`,
  `${dcToJ} Q ${X.j} ${YPD} ${X.j} ${YPD - BR}`,
  `M ${X.j + BR} ${YPD} Q ${X.j} ${YPD} ${X.j} ${YPD + BR}`,
];

const DOT_SPACING = 150; // reference length for the animation speed (viewBox units)

const SVG_NS = "http://www.w3.org/2000/svg";

class EnergiemanagerFlowCard extends HTMLElement {
  static getStubConfig() {
    return {};
  }

  setConfig(config) {
    this._config = {
      min_flow: 10,
      max_flow: 8000,
      min_duration: 1.2,
      max_duration: 6,
      show_price: true,
      ...config,
      entities: { ...DEFAULT_ENTITIES, ...(config.entities || {}) },
      names: { ...DEFAULT_NAMES, ...(config.names || {}) },
      _userNames: config.names || {},
      colors: { ...DEFAULT_COLORS, ...(config.colors || {}) },
    };
    this._built = false;
    if (this._hass) this._render();
  }

  set hass(hass) {
    this._hass = hass;
    this._render();
  }

  getCardSize() {
    return 5;
  }

  getGridOptions() {
    return { columns: 12, rows: 5, min_columns: 6 };
  }

  // --- helpers -------------------------------------------------------------

  _num(key) {
    const id = this._config.entities[key];
    const st = id && this._hass.states[id];
    if (!st || st.state === "unavailable" || st.state === "unknown") return null;
    const v = parseFloat(st.state);
    if (Number.isNaN(v)) return null;
    const unit = st.attributes.unit_of_measurement;
    if (unit === "kW") return v * 1000;
    return v;
  }

  _fmtPower(w) {
    if (w === null || w === undefined) return "–";
    const lang = (this._hass.locale && this._hass.locale.language) || this._hass.language || "de";
    const a = Math.abs(w);
    if (a >= 999.5) {
      return (
        new Intl.NumberFormat(lang, { minimumFractionDigits: 1, maximumFractionDigits: 1 }).format(a / 1000) + " kW"
      );
    }
    return new Intl.NumberFormat(lang, { maximumFractionDigits: 0 }).format(a) + " W";
  }

  _fmt(v, digits, unit) {
    const lang = (this._hass.locale && this._hass.locale.language) || "de";
    return new Intl.NumberFormat(lang, { maximumFractionDigits: digits, minimumFractionDigits: digits }).format(v) + unit;
  }

  _moreInfo(key) {
    const entityId = this._config.entities[key];
    if (!entityId) return;
    const ev = new Event("hass-more-info", { bubbles: true, composed: true });
    ev.detail = { entityId };
    this.dispatchEvent(ev);
  }

  // --- DOM construction ----------------------------------------------------

  _build() {
    const c = this._config.colors;
    if (!this.shadowRoot) this.attachShadow({ mode: "open" });
    this.shadowRoot.innerHTML = `
      <style>
        :host {
          --em-grid: ${c.grid};
          --em-own: ${c.own};
          --em-battery: ${c.battery};
        }
        ha-card { padding: 12px; }
        .title { font-size: 1.2em; padding: 0 4px 8px; }
        .wrap {
          position: relative;
          width: 100%;
          aspect-ratio: ${W} / ${H};
          container-type: inline-size;
          max-width: 560px;
          margin: 0 auto;
        }
        svg { position: absolute; inset: 0; width: 100%; height: 100%; overflow: visible; }
        /* Opaque strokes inside a group that is transparent as a whole:
           overlaps at junctions cannot add up to a darker color. */
        g.base { opacity: var(--em-inactive-opacity, 0.25); }
        g.base path {
          fill: none; stroke-width: 1.4;
          stroke: var(--em-inactive, var(--primary-text-color, #7f7f7f));
        }
        path.line { fill: none; stroke-width: 1.4; transition: opacity .4s; }
        path.line.off { opacity: 0; }
        circle.dot { stroke-width: 0; }
        .node {
          position: absolute;
          transform: translate(-50%, -50%);
          width: ${(2 * R * 100) / W}%;
          aspect-ratio: 1;
          border-radius: 50%;
          box-sizing: border-box;
          border: 0.45cqw solid var(--c);
          display: flex; flex-direction: column; align-items: center; justify-content: center;
          text-align: center;
          color: var(--primary-text-color);
          background: var(--card-background-color, var(--ha-card-background, #fff));
          cursor: pointer;
          font-size: 3.1cqw;
          line-height: 1.15;
          gap: 0.2cqw;
        }
        .node ha-icon {
          --mdc-icon-size: 7cqw;
          display: block; width: 7cqw; height: 7cqw; flex: none;
          color: var(--primary-text-color);
        }
        .node .val { white-space: nowrap; }
        .node .sub { font-size: 2.6cqw; color: var(--secondary-text-color); white-space: nowrap; }
        .label {
          position: absolute; transform: translate(-50%, 0);
          font-size: 2.6cqw; color: var(--secondary-text-color); white-space: nowrap;
        }
        .info {
          position: absolute; transform: translate(-50%, -50%);
          text-align: center; font-size: 2.3cqw; line-height: 1.3;
          color: var(--secondary-text-color); white-space: nowrap;
        }
        .info b { color: var(--primary-text-color); font-weight: 500; }
        .footer {
          display: flex; justify-content: space-between; flex-wrap: wrap; gap: 4px 16px;
          font-size: 0.85em; color: var(--secondary-text-color); padding: 8px 4px 0;
        }
        .warn { color: var(--warning-color, #ffa600); }
      </style>
      <ha-card>
        ${this._config.title ? `<div class="title">${this._config.title}</div>` : ""}
        <div class="wrap">
          <svg viewBox="0 0 ${W} ${H}" preserveAspectRatio="xMidYMid meet"></svg>
        </div>
        <div class="footer"></div>
      </ha-card>`;

    const svg = this.shadowRoot.querySelector("svg");
    const wrap = this.shadowRoot.querySelector(".wrap");
    // Neutral base network: every route drawn exactly once, opaque, so
    // overlapping inactive flows cannot add up to a stronger color.
    const baseGroup = document.createElementNS(SVG_NS, "g");
    baseGroup.setAttribute("class", "base");
    for (const d of BASE_ROUTES) {
      const base = document.createElementNS(SVG_NS, "path");
      base.setAttribute("d", d);
      base.setAttribute("vector-effect", "non-scaling-stroke");
      baseGroup.appendChild(base);
    }
    svg.appendChild(baseGroup);

    this._flows = {};
    for (const f of FLOWS) {
      const path = document.createElementNS(SVG_NS, "path");
      path.setAttribute("d", f.d);
      path.setAttribute("id", "p_" + f.id);
      path.setAttribute("class", "line off");
      path.setAttribute("vector-effect", "non-scaling-stroke");
      path.style.stroke = c[f.color];
      svg.appendChild(path);
      this._flows[f.id] = { cfg: f, path, dots: [], len: 0, dur: 0, active: false };
    }
    // dots above all lines
    const dotLayer = document.createElementNS(SVG_NS, "g");
    svg.appendChild(dotLayer);
    this._dotLayer = dotLayer;

    const nodeColor = {
      grid: c.grid, z2: c.grid, z3: c.own, pv_ac: c.pv, pv_dc: c.pv,
      secondary: c.secondary, wp: c.wp, main: c.main, battery: c.battery_node,
    };
    const entityFor = {
      grid: "z1", z2: "z2", z3: "z3", pv_ac: "pv_ac", pv_dc: "pv_dc", secondary: "secondary",
      wp: "wp", main: "main", battery: "battery",
    };
    this._nodes = {};
    for (const [key, n] of Object.entries(NODES)) {
      const el = document.createElement("div");
      el.className = "node";
      el.style.left = (n.x * 100) / W + "%";
      el.style.top = (n.y * 100) / H + "%";
      el.style.setProperty("--c", nodeColor[key]);
      el.innerHTML =
        `<span class="sub top"></span>` +
        (ICONS[key] ? `<ha-icon icon="${ICONS[key]}"></ha-icon>` : "") +
        `<span class="val"></span><span class="sub bottom"></span>`;
      if (key === "battery") {
        // upper half -> SOC entity, lower half -> battery power
        el.addEventListener("click", (ev) => {
          const r = el.getBoundingClientRect();
          this._moreInfo(ev.clientY < r.top + r.height / 2 ? "soc" : "battery");
        });
      } else {
        el.addEventListener("click", () => this._moreInfo(entityFor[key]));
      }
      wrap.appendChild(el);

      const label = document.createElement("div");
      label.className = "label";
      label.textContent = this._config.names[key];
      label.style.left = (n.x * 100) / W + "%";
      const off = R + 4;
      if (n.label === "above") {
        label.style.top = ((n.y - off) * 100) / H + "%";
        label.style.transform = "translate(-50%, -100%)";
      } else {
        label.style.top = ((n.y + off) * 100) / H + "%";
      }
      wrap.appendChild(label);

      this._nodes[key] = {
        el,
        val: el.querySelector(".val"),
        top: el.querySelector(".sub.top"),
        bottom: el.querySelector(".sub.bottom"),
        icon: el.querySelector("ha-icon"),
      };
    }
    const info = document.createElement("div");
    info.className = "info";
    info.style.left = (X.pv * 100) / W + "%";
    info.style.top = ((YPD + R + 34) * 100) / H + "%";
    wrap.appendChild(info);
    this._pvInfo = info;

    this._footer = this.shadowRoot.querySelector(".footer");
    this._built = true;
  }

  // --- update --------------------------------------------------------------

  _duration(w) {
    const cfg = this._config;
    const r = Math.min(1, Math.max(0, w / cfg.max_flow));
    return cfg.max_duration - (cfg.max_duration - cfg.min_duration) * Math.sqrt(r);
  }

  _ensureDots(F) {
    if (!F.len) F.len = F.path.getTotalLength() || 1;
    // one dot per flow (like power-flow-card-plus); optional more on long paths
    const spacing = this._config.dot_spacing;
    const n = spacing ? Math.max(1, Math.round(F.len / spacing)) : 1;
    if (F.dots.length === n) return;
    const c = this._config.colors;
    for (let i = 0; i < n; i++) {
      const dot = document.createElementNS(SVG_NS, "circle");
      dot.setAttribute("r", "4");
      dot.setAttribute("class", "dot");
      dot.style.fill = c[F.cfg.color];
      const anim = document.createElementNS(SVG_NS, "animateMotion");
      anim.setAttribute("repeatCount", "indefinite");
      anim.setAttribute("calcMode", "linear");
      const mpath = document.createElementNS(SVG_NS, "mpath");
      mpath.setAttribute("href", "#p_" + F.cfg.id);
      anim.appendChild(mpath);
      dot.appendChild(anim);
      this._dotLayer.appendChild(dot);
      F.dots.push({ dot, anim, index: i });
    }
  }

  _setFlow(id, value) {
    const F = this._flows[id];
    const active = value !== null && value !== undefined && value >= this._config.min_flow;
    F.path.classList.toggle("off", !active);
    if (!active) {
      for (const d of F.dots) d.dot.style.display = "none";
      F.active = false;
      return;
    }
    this._ensureDots(F);
    // constant dot speed along the path; faster with more power
    const cfg = this._config;
    const r = Math.min(1, Math.max(0, value / cfg.max_flow));
    const perSpacing = cfg.max_duration - (cfg.max_duration - cfg.min_duration) * Math.sqrt(r);
    const dur = (perSpacing * F.len) / DOT_SPACING;
    const changed = !F.active || Math.abs(dur - F.dur) / (F.dur || 1) > 0.15;
    if (changed) {
      const n = F.dots.length;
      for (const d of F.dots) {
        d.anim.setAttribute("dur", dur.toFixed(2) + "s");
        d.anim.setAttribute("begin", (-(d.index * dur) / n).toFixed(2) + "s");
      }
      F.dur = dur;
    }
    for (const d of F.dots) d.dot.style.display = "";
    F.active = true;
  }

  _setNode(key, text, opts = {}) {
    const n = this._nodes[key];
    n.val.textContent = text;
    n.val.style.color = opts.color || "";
    n.top.textContent = opts.top || "";
    n.top.style.display = opts.top ? "" : "none";
    n.bottom.textContent = opts.bottom || "";
    n.bottom.style.display = opts.bottom ? "" : "none";
    if (opts.ring) n.el.style.setProperty("--c", opts.ring);
    if (opts.icon && n.icon) n.icon.setAttribute("icon", opts.icon);
  }

  /*
   * Decompose the cascade into source -> sink flows (W).
   * Grid shares of secondary/WP/main and grid->battery come from the integration
   * (identical to the billing attribution).
   * Victron DC side: the MPPT is measured before the battery shunt. AC output
   * of the multis is fed by DC PV first, then by the battery; remaining DC PV
   * charges the battery.
   * AC side own power: PV AC, then DC PV (via multis), then battery supply
   * main first; the rest flows left over Z3 to WP, secondary, grid.
   */
  _decompose(v) {
    const pos = (x) => Math.max(x || 0, 0);
    const pv = pos(v.pv_ac);
    const multi = v.multi_ac || 0;
    const acOut = pos(-multi); // multis feed the AC bus
    const acIn = pos(multi); // multis draw from the AC bus (charging)
    const pvdc = pos(v.pv_dc);
    const dcAc = Math.min(pvdc, acOut);
    const gBat = Math.min(pos(v.grid_to_battery), acIn);

    const f = {
      g_secondary: pos(v.secondary_grid),
      g_wp: pos(v.wp_grid),
      g_main: pos(v.main_grid),
      g_bat: gBat,
      dc_bat: pvdc - dcAc,
    };
    f.pv_bat = Math.min(Math.max(pv - pos(v.main_own), 0), acIn - gBat);
    const left = { pv: pv - f.pv_bat, dc: dcAc, bat: acOut - dcAc };
    for (const [sink, need0] of [
      ["main", pos(v.main_own)],
      ["wp", pos(v.wp_own)],
      ["secondary", pos(v.secondary_own)],
      ["grid", pos(v.grid_export)],
    ]) {
      let need = need0;
      for (const src of ["pv", "dc", "bat"]) {
        const take = Math.min(need, left[src]);
        f[`${src}_${sink}`] = take;
        left[src] -= take;
        need -= take;
      }
    }
    return f;
  }

  _applyUnitNames() {
    // names configured in the integration, unless overridden in the card
    const st = this._hass.states[P + "status"];
    const un = st && st.attributes.unit_names;
    if (!un) return;
    const key = JSON.stringify(un);
    if (key === this._unitNamesKey) return;
    this._unitNamesKey = key;
    for (const k of ["main", "secondary"]) {
      if (un[k] && !this._config._userNames[k]) this._config.names[k] = un[k];
    }
    this._built = false;
  }

  _render() {
    if (!this._config || !this._hass) return;
    this._applyUnitNames();
    if (!this._built) this._build();
    const c = this._config.colors;
    const v = (k) => this._num(k);

    const z1 = v("z1"), z2 = v("z2"), z3 = v("z3");
    const g2b = v("grid_to_battery");
    const secondary = v("secondary"), wp = v("wp");
    const flows = this._decompose({
      pv_ac: v("pv_ac"),
      pv_dc: v("pv_dc"),
      multi_ac: v("multi_ac"),
      grid_to_battery: g2b,
      secondary_grid: v("secondary_grid"),
      secondary_own: v("secondary_own"),
      wp_grid: v("wp_grid"),
      wp_own: v("wp_own"),
      main_grid: v("main_grid"),
      main_own: v("main_own"),
      grid_export: z1 !== null ? Math.max(-z1, 0) : 0,
    });
    for (const f of FLOWS) this._setFlow(f.id, flows[f.id]);
    const vals = { pv_ac: v("pv_ac"), pv_dc: v("pv_dc") };

    const dirColor = (p) => (p === null || Math.abs(p) < this._config.min_flow ? "" : p > 0 ? c.grid : c.own);

    this._setNode("grid", this._fmtPower(z1), { color: dirColor(z1) });
    this._setNode("z2", this._fmtPower(z2), { color: dirColor(z2), ring: dirColor(z2) || c.grid });
    this._setNode("z3", this._fmtPower(z3), { color: dirColor(z3), ring: dirColor(z3) || c.own });

    this._setNode("secondary", this._fmtPower(secondary));
    this._setNode("wp", this._fmtPower(wp));
    this._setNode("main", this._fmtPower(v("main")));

    // PV rings turn grey below min_flow (night / no production)
    const idle = "var(--em-idle, var(--disabled-text-color, #bdbdbd))";
    const pvRing = (p) => (p !== null && p >= this._config.min_flow ? c.pv : idle);
    this._setNode("pv_ac", this._fmtPower(vals.pv_ac), { ring: pvRing(vals.pv_ac) });
    this._setNode("pv_dc", this._fmtPower(vals.pv_dc), { ring: pvRing(vals.pv_dc) });
    const pvTotal = v("pv");
    const infoHtml = pvTotal === null ? "" : `PV gesamt<br><b>${this._fmtPower(pvTotal)}</b>`;
    if (infoHtml !== this._pvInfoHtml) {
      this._pvInfo.innerHTML = infoHtml;
      this._pvInfoHtml = infoHtml;
    }

    const bat = v("battery");
    const soc = v("soc");
    let batText = this._fmtPower(bat);
    let batColor = "";
    if (bat !== null && Math.abs(bat) >= this._config.min_flow) {
      batColor = bat > 0 ? ((g2b || 0) > bat / 2 ? c.grid : c.own) : c.battery_node;
    }
    let icon = "mdi:battery";
    if (soc !== null) {
      const lvl = Math.min(100, Math.max(0, Math.round(soc / 10) * 10));
      icon = lvl === 100 ? "mdi:battery" : lvl === 0 ? "mdi:battery-outline" : `mdi:battery-${lvl}`;
    }
    this._setNode("battery", batText, {
      color: batColor,
      top: soc !== null ? this._fmt(soc, 1, " %") : "",
      icon,
    });

    // footer: prices / status
    const parts = [];
    if (this._config.show_price) {
      const sp = this._hass.states[this._config.entities.sell_price];
      if (sp && !isNaN(parseFloat(sp.state))) {
        const sell = parseFloat(sp.state) * 100;
        const spot = sp.attributes.spot_price;
        parts.push(
          `<span class="${sell < 0 ? "warn" : ""}">Einspeisung: ${this._fmt(sell, 2, " ct/kWh")}` +
            (spot !== null && spot !== undefined ? ` (Spot ${this._fmt(spot * 100, 2, " ct")})` : "") +
            `</span>`
        );
      }
    }
    const status = this._hass.states[P + "status"];
    if (status && status.state !== "ok") {
      parts.push(`<span class="warn">Status: ${status.state}</span>`);
    }
    const html = parts.join("");
    if (html !== this._footerHtml) {
      this._footer.innerHTML = html;
      this._footer.style.display = html ? "" : "none";
      this._footerHtml = html;
    }
  }
}

if (!customElements.get("energiemanager-flow-card")) {
  customElements.define("energiemanager-flow-card", EnergiemanagerFlowCard);
  window.customCards = window.customCards || [];
  window.customCards.push({
    type: "energiemanager-flow-card",
    name: "Energiemanager Flow",
    description: "Kaskadierter Energiefluss Netz – Nebeneinheit – WP – Haupteinheit/PV/Akku",
    preview: true,
  });
  console.info(`%c ENERGIEMANAGER-FLOW-CARD %c ${CARD_VERSION} `, "color:white;background:#ff9800", "color:#ff9800");
}
})();
