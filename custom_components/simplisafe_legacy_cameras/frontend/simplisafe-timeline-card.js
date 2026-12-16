/*
 * SimpliSafe event timeline card.
 *
 * Lists the pictures SimpliSafe Legacy Cameras saved for one camera's motion
 * and doorbell events, newest first, grouped by day. Tap a picture to see it
 * full size. Served by the integration; no separate install is needed.
 *
 *   type: custom:simplisafe-timeline-card
 *   entity: camera.front_door_camera   # any entity of this integration
 *   title: Front door activity          # optional; "" hides the title
 *
 * The card can also be set up in the dashboard's visual editor.
 */

const DOMAIN = "simplisafe_legacy_cameras";
const PAGE_SIZE = 20;
// The most pictures the integration returns in one request.
const MAX_PAGE = 100;
// Picture links are signed for an hour; refresh them well before that.
const RELOAD_MS = 30 * 60 * 1000;
const KINDS = {
  // `ha` is Home Assistant's own name for the event, used for languages
  // this card has no strings for.
  motion: { key: "motion", icon: "mdi:motion-sensor",
    ha: "component.binary_sensor.entity_component.motion.name" },
  ring: { key: "ring", icon: "mdi:doorbell",
    ha: "component.event.entity_component.doorbell.name" },
};

// The card's own text. Add a language by adding a table with the same keys;
// a missing key falls back to English. Dates and "today"/"yesterday" come
// from the browser in the user's language.
const STRINGS = {
  en: {
    title: "Event pictures",
    choose_entity: "Choose an entity from SimpliSafe Legacy Cameras",
    loading: "Loading…",
    load_error: "Could not load pictures: {error}",
    refresh_error: "Could not refresh: {error}",
    saving_off: "Saving pictures is off. Turn it on in the SimpliSafe Legacy Cameras " +
      "integration's settings (Configure).",
    no_pictures: "No pictures yet.",
    older_error: "Could not load older pictures: {error}. ",
    try_again: "Try again",
    scroll_more: "Scroll for older pictures",
    open_full: "Open full size",
    close: "Close",
    kind_at: "{kind} at {time}",
    motion: "Motion",
    ring: "Doorbell ring",
    editor_entity: "Camera or event picture",
    editor_title: "Title",
    editor_title_helper: "Leave empty to show no title.",
  },
};

function language(hass) {
  return hass?.locale?.language || hass?.language || "en";
}

// Text in the user's language, else English. `{name}` is filled from vars.
function tr(hass, key, vars = {}) {
  const lang = language(hass);
  const base = lang.split("-")[0];
  const text = STRINGS[lang]?.[key] ?? STRINGS[base]?.[key] ?? STRINGS.en[key] ?? key;
  return text.replace(/\{(\w+)\}/g, (_m, name) => (name in vars ? String(vars[name]) : `{${name}}`));
}

function hasStrings(hass) {
  const lang = language(hass);
  return Boolean(STRINGS[lang] || STRINGS[lang.split("-")[0]]);
}

function kindLabel(hass, kind) {
  if (!kind) return "";
  if (!hasStrings(hass) && kind.ha) {
    const name = hass?.localize?.(kind.ha);
    if (name) return name;
  }
  return tr(hass, kind.key);
}

// "Today" or "Yesterday" in the user's language.
function relativeDay(hass, daysAgo) {
  const lang = language(hass);
  try {
    const text = new Intl.RelativeTimeFormat(lang, { numeric: "auto" }).format(-daysAgo, "day");
    return text.charAt(0).toLocaleUpperCase(lang) + text.slice(1);
  } catch (_err) {
    return daysAgo === 0 ? "Today" : "Yesterday";
  }
}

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
  .thumb:focus-visible { outline: 2px solid var(--primary-color); outline-offset: 2px; }
  .text { display: flex; flex-direction: column; gap: 2px; min-width: 0; }
  .kind { display: flex; align-items: center; gap: 6px; color: var(--primary-text-color); }
  .kind ha-icon { --mdc-icon-size: 18px; color: var(--state-icon-color, var(--secondary-text-color)); }
  .time { color: var(--secondary-text-color); font-size: 0.9em; }
  .note { padding: 16px 0; color: var(--secondary-text-color); }
  .more { padding: 8px 0; text-align: center; color: var(--secondary-text-color); font-size: 0.9em; }
  .viewer { position: fixed; inset: 0; z-index: 10; display: flex; flex-direction: column;
    align-items: center; justify-content: center; gap: 8px; padding: 16px;
    background: rgba(0, 0, 0, 0.85); cursor: zoom-out; }
  .viewer:focus { outline: none; }
  .viewer img { max-width: 100%; max-height: calc(100% - 56px); object-fit: contain; border-radius: 8px; }
  .viewer .caption { display: flex; gap: 16px; align-items: center; color: #fff; }
  .viewer a, .viewer button { color: #fff; font: inherit; background: none; border: 1px solid #fff;
    border-radius: 6px; padding: 4px 10px; cursor: pointer; text-decoration: none; }
`;

class SimpliSafeTimelineCard extends HTMLElement {
  setConfig(config) {
    if (!config || !config.entity) {
      throw new Error(tr(this._hass, "choose_entity"));
    }
    const entityChanged = this._config?.entity !== config.entity;
    this._config = config;
    if (entityChanged) {
      // Results of loads started for the old entity are ignored.
      this._generation = (this._generation || 0) + 1;
      this._items = [];
      this._loaded = false;
      this._more = false;
      this._error = undefined;
      this._pageError = undefined;
      this._watch = undefined;
      this._watchKey = undefined;
      this._unsubscribe();
    }
    this._render();
    if (entityChanged) this._load(false);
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
    if (this._loaded) this._subscribe();
  }

  disconnectedCallback() {
    clearInterval(this._timer);
    this._unsubscribe();
  }

  getCardSize() {
    return 6;
  }

  getGridOptions() {
    return { columns: 12, rows: 6, min_rows: 3 };
  }

  static getConfigElement() {
    return document.createElement("simplisafe-timeline-card-editor");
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

  // Get a message each time a picture is saved, including late pictures of
  // older events that do not change any entity's state.
  async _subscribe() {
    if (this._unsub || this._subscribing || !this._hass?.connection || !this._config) return;
    this._subscribing = true;
    const generation = this._generation;
    try {
      const unsub = await this._hass.connection.subscribeMessage(
        () => this._load(false),
        { type: `${DOMAIN}/subscribe_pictures`, entity_id: this._config.entity },
      );
      if (generation !== this._generation || !this.isConnected) {
        unsub();
      } else {
        this._unsub = unsub;
      }
    } catch (_err) {
      // Older versions of the integration have no subscription; the card
      // still reloads when a picture entity changes.
    } finally {
      this._subscribing = false;
    }
  }

  _unsubscribe() {
    if (this._unsub) {
      const unsub = this._unsub;
      this._unsub = undefined;
      Promise.resolve(unsub()).catch(() => {});
    }
  }

  // Load the newest pictures. With `all`, reload as many as are shown (in
  // pages), so their links stay fresh. A load asked for while another runs
  // is done right after it.
  async _load(all) {
    if (!this._hass || !this._config) return;
    if (this._busy) {
      this._pending = this._pending || (all ? "all" : "new");
      return;
    }
    this._busy = true;
    const generation = this._generation;
    try {
      const wanted = all ? Math.max(PAGE_SIZE, this._items.length) : PAGE_SIZE;
      const result = await this._fetch({ limit: Math.min(MAX_PAGE, wanted) });
      let fresh = result.pictures;
      let exhausted = fresh.length < Math.min(MAX_PAGE, wanted);
      while (all && !exhausted && fresh.length < wanted) {
        const limit = Math.min(MAX_PAGE, wanted - fresh.length);
        const page = await this._fetch({ before: fresh[fresh.length - 1].time, limit });
        fresh = [...fresh, ...page.pictures];
        exhausted = page.pictures.length < limit;
      }
      if (generation === this._generation) {
        this._error = undefined;
        this._keepDays = result.keep_days;
        this._watch = result.entities;
        this._watchKey = result.entities.map((id) => this._hass.states[id]?.state).join("|");
        const seen = new Set(fresh.map(itemKey));
        const older = all ? [] : this._items.filter((item) => !seen.has(itemKey(item)) &&
          (!fresh.length || item.time < fresh[fresh.length - 1].time));
        this._items = [...fresh, ...older];
        if (!this._loaded || all) this._more = !exhausted;
        this._loaded = true;
      }
    } catch (err) {
      if (generation === this._generation) this._error = err.message || String(err);
    } finally {
      this._busy = false;
    }
    this._render();
    if (this.isConnected) this._subscribe();
    if (this._pending) {
      const pendingAll = this._pending === "all";
      this._pending = undefined;
      this._load(pendingAll);
    }
  }

  async _loadOlder() {
    if (this._busy || !this._more || !this._items.length || this._pageError) return;
    this._busy = true;
    const generation = this._generation;
    try {
      const last = this._items[this._items.length - 1];
      const result = await this._fetch({ before: last.time, limit: PAGE_SIZE });
      if (generation === this._generation) {
        this._items = [...this._items, ...result.pictures];
        this._more = result.pictures.length === PAGE_SIZE;
      }
    } catch (err) {
      // Keep what is shown; offer to try again at the end of the list.
      if (generation === this._generation) this._pageError = err.message || String(err);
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
      const style = document.createElement("style");
      style.textContent = STYLE;
      // Only this part is rebuilt; an open viewer stays open.
      this._content = document.createElement("div");
      this._content.style.display = "contents";
      this.shadowRoot.append(style, this._content);
    }
    const scroll = this._content.querySelector(".list")?.scrollTop || 0;
    this._content.replaceChildren();

    const card = document.createElement("ha-card");
    this._content.append(card);

    if (this._config?.title !== "") {
      const header = el("div", "header", this._config?.title || tr(this._hass, "title"));
      card.append(header);
    }
    const list = el("div", "list");
    card.append(list);

    const hass = this._hass;
    if (this._error && !this._items.length) {
      list.append(el("div", "note", tr(hass, "load_error", { error: this._error })));
    } else if (!this._loaded) {
      list.append(el("div", "note", tr(hass, "loading")));
    } else if (!this._keepDays) {
      list.append(el("div", "note", tr(hass, "saving_off")));
    } else if (!this._items.length) {
      list.append(el("div", "note", tr(hass, "no_pictures")));
    } else {
      if (this._error) list.append(el("div", "note", tr(hass, "refresh_error", { error: this._error })));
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
        const label = dayKey === today ? relativeDay(this._hass, 0)
          : dayKey === yesterday ? relativeDay(this._hass, 1) : fmt.day.format(when);
        list.append(el("div", "day", label));
      }
      const known = KINDS[item.kind];
      const kind = { label: known ? kindLabel(this._hass, known) : item.kind,
        icon: known?.icon || "mdi:cctv" };
      const row = el("div", "item");
      const img = document.createElement("img");
      img.className = "thumb";
      img.loading = "lazy";
      img.alt = tr(this._hass, "kind_at", { kind: kind.label, time: fmt.time.format(when) });
      img.src = item.url;
      img.tabIndex = 0;
      img.setAttribute("role", "button");
      const open = () => this._open(item, kind, fmt.full.format(when), img);
      img.addEventListener("click", open);
      img.addEventListener("keydown", (ev) => {
        if (ev.key === "Enter" || ev.key === " ") {
          ev.preventDefault();
          open();
        }
      });
      const text = el("div", "text");
      const kindLine = el("div", "kind");
      const icon = document.createElement("ha-icon");
      icon.setAttribute("icon", kind.icon);
      kindLine.append(icon, document.createTextNode(kind.label));
      text.append(kindLine, el("div", "time", fmt.time.format(when)));
      row.append(img, text);
      list.append(row);
    }
    if (this._pageError) {
      const row = el("div", "more", tr(this._hass, "older_error", { error: this._pageError }));
      const retry = el("button", "", tr(this._hass, "try_again"));
      retry.addEventListener("click", () => {
        this._pageError = undefined;
        this._loadOlder();
      });
      row.append(retry);
      list.append(row);
    } else if (this._more) {
      list.append(el("div", "more", tr(this._hass, "scroll_more")));
    }
  }

  _open(item, kind, when, opener) {
    this.shadowRoot.querySelector(".viewer")?.remove();
    const viewer = el("div", "viewer");
    viewer.setAttribute("role", "dialog");
    viewer.setAttribute("aria-modal", "true");
    viewer.setAttribute("aria-label", `${kind.label} · ${when}`);
    viewer.tabIndex = -1;
    const img = document.createElement("img");
    img.src = item.url;
    img.alt = tr(this._hass, "kind_at", { kind: kind.label, time: when });
    const caption = el("div", "caption");
    const link = el("a", "", tr(this._hass, "open_full"));
    link.href = item.url;
    link.target = "_blank";
    link.rel = "noopener noreferrer";
    link.addEventListener("click", (ev) => ev.stopPropagation());
    const close = el("button", "", tr(this._hass, "close"));
    caption.append(el("span", "", `${kind.label} · ${when}`), link, close);
    viewer.append(img, caption);
    const done = () => {
      viewer.remove();
      if (opener?.isConnected) opener.focus();
    };
    viewer.addEventListener("click", done);
    viewer.addEventListener("keydown", (ev) => {
      if (ev.key === "Escape") {
        ev.preventDefault();
        done();
      }
    });
    this.shadowRoot.append(viewer);
    viewer.focus();
  }
}

// The dashboard's visual editor for this card. The entity picker lists only
// this integration's entities.
const EDITOR_SCHEMA = [
  { name: "entity", required: true, selector: { entity: { filter: { integration: DOMAIN } } } },
  { name: "title", selector: { text: {} } },
];

class SimpliSafeTimelineCardEditor extends HTMLElement {
  setConfig(config) {
    this._config = { ...config };
    this._render();
  }

  set hass(hass) {
    this._hass = hass;
    this._render();
  }

  _render() {
    if (!this._hass || !this._config) return;
    if (!this._form) {
      this._form = document.createElement("ha-form");
      this._form.computeLabel = (schema) => tr(this._hass, `editor_${schema.name}`);
      this._form.computeHelper = (schema) =>
        schema.name === "title" ? tr(this._hass, "editor_title_helper") : undefined;
      this._form.addEventListener("value-changed", (ev) => {
        ev.stopPropagation();
        const config = { ...this._config, ...ev.detail.value };
        // An emptied title field hides the title, as `title: ""` does in YAML.
        if (!config.title) config.title = "";
        this._config = config;
        this.dispatchEvent(new CustomEvent("config-changed", {
          detail: { config }, bubbles: true, composed: true,
        }));
      });
      this.append(this._form);
    }
    this._form.hass = this._hass;
    this._form.data = this._config;
    this._form.schema = EDITOR_SCHEMA;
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

if (!customElements.get("simplisafe-timeline-card-editor")) {
  customElements.define("simplisafe-timeline-card-editor", SimpliSafeTimelineCardEditor);
}
if (!customElements.get("simplisafe-timeline-card")) {
  customElements.define("simplisafe-timeline-card", SimpliSafeTimelineCard);
  window.customCards = window.customCards || [];
  window.customCards.push({
    type: "simplisafe-timeline-card",
    name: "SimpliSafe event timeline",
    description: "Pictures from a SimpliSafe camera's motion and doorbell events, newest first.",
    documentationURL: "https://github.com/yenba/hass-simplisafe-legacy-cameras#event-pictures-and-timeline",
  });
}
