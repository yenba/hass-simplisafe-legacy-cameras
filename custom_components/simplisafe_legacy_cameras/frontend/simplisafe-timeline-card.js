/*
 * SimpliSafe event timeline card.
 *
 * Lists the pictures SimpliSafe Legacy Cameras saved for one camera's motion
 * and doorbell events, newest first, grouped by day. Tap a picture to see it
 * full size. Served by the integration; no separate install is needed.
 *
 *   type: custom:simplisafe-timeline-card
 *   entity: camera.front_door_camera   # any entity of this integration
 *   title: Front door activity          # optional
 */

const DOMAIN = "simplisafe_legacy_cameras";
const PAGE_SIZE = 20;
// Picture links are signed for an hour; refresh them well before that.
const RELOAD_MS = 30 * 60 * 1000;
const KINDS = {
  motion: { label: "Motion", icon: "mdi:motion-sensor" },
  ring: { label: "Doorbell ring", icon: "mdi:doorbell" },
};

const STYLE = `
  ha-card { height: 100%; display: flex; flex-direction: column; overflow: hidden; }
  .header { padding: 16px 16px 8px; font-size: 1.25em; font-weight: 500;
    color: var(--ha-card-header-color, var(--primary-text-color)); }
  .list { flex: 1; overflow-y: auto; padding: 0 16px 16px; min-height: 0; }
  .day { position: sticky; top: 0; z-index: 1; padding: 8px 0 4px;
    background: var(--ha-card-background, var(--card-background-color, #fff));
    color: var(--secondary-text-color); font-size: 0.9em; font-weight: 500; }
  .item { display: flex; gap: 12px; align-items: center; padding: 6px 0;
    border-bottom: 1px solid var(--divider-color); }
  .item:last-child { border-bottom: none; }
  .thumb { width: 128px; aspect-ratio: 16 / 9; flex: none; border-radius: 8px;
    object-fit: cover; cursor: zoom-in; background: var(--secondary-background-color); }
  .text { display: flex; flex-direction: column; gap: 2px; min-width: 0; }
  .kind { display: flex; align-items: center; gap: 6px; color: var(--primary-text-color); }
  .kind ha-icon { --mdc-icon-size: 18px; color: var(--state-icon-color, var(--secondary-text-color)); }
  .time { color: var(--secondary-text-color); font-size: 0.9em; }
  .note { padding: 16px 0; color: var(--secondary-text-color); }
  .more { padding: 8px 0; text-align: center; color: var(--secondary-text-color); font-size: 0.9em; }
  .viewer { position: fixed; inset: 0; z-index: 10; display: flex; flex-direction: column;
    align-items: center; justify-content: center; gap: 8px; padding: 16px;
    background: rgba(0, 0, 0, 0.85); cursor: zoom-out; }
  .viewer img { max-width: 100%; max-height: calc(100% - 40px); object-fit: contain; border-radius: 8px; }
  .viewer div { color: #fff; }
`;

class SimpliSafeTimelineCard extends HTMLElement {
  setConfig(config) {
    if (!config || !config.entity) {
      throw new Error("Choose an entity from SimpliSafe Legacy Cameras");
    }
    this._config = config;
    this._items = [];
    this._loaded = false;
    this._render();
    this._load(false);
  }

  set hass(hass) {
    const first = !this._hass;
    this._hass = hass;
    if (first) {
      this._load(false);
      return;
    }
    // Load again when one of the camera's picture entities changes.
    const key = (this._watch || []).map((id) => hass.states[id]?.state).join("|");
    if (this._watchKey !== undefined && key !== this._watchKey) {
      this._watchKey = key;
      this._load(false);
    }
  }

  connectedCallback() {
    this._timer = setInterval(() => this._load(true), RELOAD_MS);
  }

  disconnectedCallback() {
    clearInterval(this._timer);
  }

  getCardSize() {
    return 6;
  }

  getGridOptions() {
    return { columns: 12, rows: 6, min_rows: 3 };
  }

  static getStubConfig(hass) {
    const entity = Object.keys(hass.entities || {}).find(
      (id) => id.startsWith("camera.") && hass.entities[id].platform === DOMAIN,
    );
    return { entity: entity || "", title: "Front door activity" };
  }

  async _fetch(params) {
    return this._hass.callWS({
      type: `${DOMAIN}/pictures`,
      entity_id: this._config.entity,
      ...params,
    });
  }

  // Load the newest pictures. With `all`, reload as many as are shown, so
  // their links stay fresh.
  async _load(all) {
    if (!this._hass || !this._config || this._busy) return;
    this._busy = true;
    try {
      const limit = all ? Math.min(100, Math.max(PAGE_SIZE, this._items.length)) : PAGE_SIZE;
      const result = await this._fetch({ limit });
      this._error = undefined;
      this._keepDays = result.keep_days;
      this._watch = result.entities;
      this._watchKey = result.entities.map((id) => this._hass.states[id]?.state).join("|");
      const fresh = result.pictures;
      const seen = new Set(fresh.map(itemKey));
      const older = all ? [] : this._items.filter((item) => !seen.has(itemKey(item)) &&
        (!fresh.length || item.time < fresh[fresh.length - 1].time));
      this._items = [...fresh, ...older];
      if (!this._loaded || all) this._more = fresh.length === limit;
      this._loaded = true;
    } catch (err) {
      this._error = err.message || String(err);
    } finally {
      this._busy = false;
    }
    this._render();
  }

  async _loadOlder() {
    if (this._busy || !this._more || !this._items.length) return;
    this._busy = true;
    try {
      const last = this._items[this._items.length - 1];
      const result = await this._fetch({ before: last.time, limit: PAGE_SIZE });
      this._items = [...this._items, ...result.pictures];
      this._more = result.pictures.length === PAGE_SIZE;
    } catch (err) {
      this._error = err.message || String(err);
    } finally {
      this._busy = false;
    }
    this._render();
  }

  _formatters() {
    const hass = this._hass;
    const language = hass?.locale?.language || hass?.language || undefined;
    const timeZone = hass?.locale?.time_zone === "local" ? undefined : hass?.config?.time_zone;
    const make = (options) => new Intl.DateTimeFormat(language, { timeZone, ...options });
    return {
      time: make({ hour: "numeric", minute: "2-digit", second: "2-digit" }),
      day: make({ weekday: "long", month: "long", day: "numeric" }),
      dayKey: make({ year: "numeric", month: "2-digit", day: "2-digit" }),
      full: make({ dateStyle: "medium", timeStyle: "medium" }),
    };
  }

  _render() {
    if (!this.shadowRoot) {
      this.attachShadow({ mode: "open" });
    }
    const root = this.shadowRoot;
    const scroll = root.querySelector(".list")?.scrollTop || 0;
    root.replaceChildren();

    const style = document.createElement("style");
    style.textContent = STYLE;
    const card = document.createElement("ha-card");
    root.append(style, card);

    if (this._config?.title !== "") {
      const header = el("div", "header", this._config?.title || "Event pictures");
      card.append(header);
    }
    const list = el("div", "list");
    card.append(list);

    if (this._error) {
      list.append(el("div", "note", `Could not load pictures: ${this._error}`));
    } else if (!this._loaded) {
      list.append(el("div", "note", "Loading…"));
    } else if (!this._keepDays) {
      list.append(el("div", "note",
        "Saving pictures is off. Turn it on in the SimpliSafe Legacy Cameras " +
        "integration's settings (Configure)."));
    } else if (!this._items.length) {
      list.append(el("div", "note", "No pictures yet."));
    } else {
      this._renderItems(list);
    }

    list.scrollTop = scroll;
    list.addEventListener("scroll", () => {
      if (list.scrollTop + list.clientHeight >= list.scrollHeight - 200) this._loadOlder();
    });
  }

  _renderItems(list) {
    const fmt = this._formatters();
    const today = fmt.dayKey.format(new Date());
    const yesterday = fmt.dayKey.format(new Date(Date.now() - 86400000));
    let currentDay;
    for (const item of this._items) {
      const when = new Date(item.time);
      const dayKey = fmt.dayKey.format(when);
      if (dayKey !== currentDay) {
        currentDay = dayKey;
        const label = dayKey === today ? "Today" : dayKey === yesterday ? "Yesterday" : fmt.day.format(when);
        list.append(el("div", "day", label));
      }
      const kind = KINDS[item.kind] || { label: item.kind, icon: "mdi:cctv" };
      const row = el("div", "item");
      const img = document.createElement("img");
      img.className = "thumb";
      img.loading = "lazy";
      img.alt = `${kind.label} at ${fmt.time.format(when)}`;
      img.src = item.url;
      img.addEventListener("click", () => this._open(item, kind, fmt.full.format(when)));
      const text = el("div", "text");
      const kindLine = el("div", "kind");
      const icon = document.createElement("ha-icon");
      icon.setAttribute("icon", kind.icon);
      kindLine.append(icon, document.createTextNode(kind.label));
      text.append(kindLine, el("div", "time", fmt.time.format(when)));
      row.append(img, text);
      list.append(row);
    }
    if (this._more) list.append(el("div", "more", "Scroll for older pictures"));
  }

  _open(item, kind, when) {
    const viewer = el("div", "viewer");
    const img = document.createElement("img");
    img.src = item.url;
    img.alt = `${kind.label} at ${when}`;
    viewer.append(img, el("div", "", `${kind.label} · ${when}`));
    viewer.addEventListener("click", () => viewer.remove());
    this.shadowRoot.append(viewer);
  }
}

function el(tag, className, text) {
  const node = document.createElement(tag);
  if (className) node.className = className;
  if (text !== undefined) node.textContent = text;
  return node;
}

function itemKey(item) {
  return `${item.time}|${item.kind}`;
}

if (!customElements.get("simplisafe-timeline-card")) {
  customElements.define("simplisafe-timeline-card", SimpliSafeTimelineCard);
  window.customCards = window.customCards || [];
  window.customCards.push({
    type: "simplisafe-timeline-card",
    name: "SimpliSafe event timeline",
    description: "Pictures from a SimpliSafe camera's motion and doorbell events, newest first.",
  });
}
