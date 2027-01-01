const escapeHtml = (value) => String(value ?? "").replace(/[&<>"']/g, (character) => ({
  "&": "&amp;", "<": "&lt;", ">": "&gt;", '"': "&quot;", "'": "&#39;",
})[character]);

class MyHomeServer1Panel extends HTMLElement {
  constructor() {
    super();
    this.attachShadow({ mode: "open" });
    this.setLocale("en");
    this.view = "devices";
    this.data = null;
    this.error = "";
    this.notice = "";
    this.query = "";
    this.type = "";
    this.sort = "name";
    this.gatewayDraft = null;
    this.gatewayCandidates = [];
    this.gatewayDiscoveryChecked = new Set();
    this.gatewayDiscovering = false;
    this.editError = "";
    this.availability = "";
    this.area = "";
    this.loading = false;
    this.editing = null;
    this.importDraft = null;
    this.busy = false;
    this.showIgnored = false;
    this.selection = new Set();
    this.bulkDraft = null;
    this.bulkUndo = null;
    this.discoverySelection = new Set();
    this.discoverySession = null;
    this.discoveryDraft = null;
    this.scanning = false;
    this.scanCancelling = false;
    this.monitor = null;
    this.monitorEvents = [];
    this.monitorVisible = [];
    this.monitorAfter = 0;
    this.monitorPaused = false;
    this.monitorDuration = 15;
    this.monitorWhere = "";
    this.monitorKind = "";
    this.monitorTimer = null;
    this.monitorGeneration = 0;
    this.liveTimer = null;
    this.liveGeneration = 0;
    this.liveRunning = false;
    this.liveError = "";
    this.entryGeneration = 0;
  }

  setLocale(requested) {
    let locale;
    try {
      [locale] = Intl.getCanonicalLocales(String(requested || "en").replaceAll("_", "-"));
    } catch { locale = "en"; }
    const language = locale.split("-")[0];
    if (!["it", "en", "fr", "de", "es"].includes(language)) locale = "en";
    if (this.locale === locale) return false;
    this.locale = locale;
    this.language = locale.split("-")[0];
    this.numbers = new Intl.NumberFormat(locale);
    this.plurals = new Intl.PluralRules(locale);
    return true;
  }

  t(key, params = {}) {
    const catalogs = globalThis.myhomeTranslations || {};
    const local = catalogs[this.language];
    const template = (Object.hasOwn(local || {}, key) && local[key]) ||
      (Object.hasOwn(catalogs.en || {}, key) && catalogs.en[key]) || key;
    return template.replace(/\{(\w+)\}/g, (match, name) => {
      if (!Object.hasOwn(params, name)) return match;
      const value = params[name];
      return typeof value === "number" ? this.numbers.format(value) : String(value ?? "");
    });
  }

  plural(one, other, count, params = {}) {
    return this.t(this.plurals.select(count) === "one" ? one : other, { ...params, count });
  }

  backend(text) {
    if (!text) return "";
    if (typeof text !== "string") return String(text);
    const match = /^(WHERE [^\s]+ - )(.+)$/.exec(text);
    if (match) return match[1] + this.backend(match[2]);
    const prefix = "Richiesta non inviata.";
    if (text.startsWith(prefix + " ")) return this.t(prefix) + " " + this.t(text.slice(prefix.length + 1));
    return this.t(text);
  }

  // Localize messages on display so existing notices also follow profile changes.
  display(message) {
    return typeof message === "function" ? message() : this.backend(message);
  }

  renderLanguageChange() {
    const root = this.shadowRoot;
    const active = root.activeElement;
    const range = active?.selectionStart != null ? [active.selectionStart, active.selectionEnd, active.selectionDirection] : null;
    // Keep unsaved values in memory only, including the gateway password.
    const fields = "form input, form select";
    const values = [...root.querySelectorAll(fields)].map(field => field.value);
    const advanced = root.querySelector("#edit-form details")?.open;
    const discoveryWarning = root.querySelector(".discovery-error")?.hidden;
    const scroll = [...root.querySelectorAll("dialog, .bulk-review, #monitor-events, nav")].map(el => [el.scrollLeft, el.scrollTop]);
    this.render();
    root.querySelectorAll(fields).forEach((field, i) => { if (i < values.length) field.value = values[i]; });
    if (advanced) root.querySelector("#edit-form details").open = true;
    if (discoveryWarning === false) root.querySelector(".discovery-error").hidden = false;
    if (active) {
      const target = [...root.querySelectorAll("input, select, button, summary, [tabindex]")].find(el =>
        el.tagName === active.tagName && el.id === active.id && el.name === active.name &&
        el.closest("form")?.id === active.closest("form")?.id &&
        el.closest("details")?.dataset.monitorSeq === active.closest("details")?.dataset.monitorSeq &&
        JSON.stringify(el.dataset) === JSON.stringify(active.dataset));
      target?.focus({ preventScroll: true });
      if (range) target?.setSelectionRange(...range);
    }
    root.querySelectorAll("dialog, .bulk-review, #monitor-events, nav").forEach((el, i) => {
      if (scroll[i]) [el.scrollLeft, el.scrollTop] = scroll[i];
    });
  }

  set hass(value) {
    this._hass = value;
    if (this.setLocale(value?.language || value?.locale?.language) && (this.data || this.loading || this.error)) {
      this.renderLanguageChange();
    }
    if (value?.connected === false) this.stopDiscoveryLive();
    else this.startDiscoveryLive();
    if (value?.connected === false && this.monitor) this.closeMonitor();
    if (value?.connected === false) this.stopDiagnosticsLive();
    else if (this.isConnected && this.view === "diagnostics" && this.data && !this.loading) this.startDiagnosticsLive();
    if (!this.data && !this.loading && !this.error) this.load();
    if (this.data && !this.editing) this.updateStates();
    if (this.view === "groups" && this.data?.groups) {
      for (const el of this.shadowRoot.querySelectorAll("[data-gstate]")) {
        const row = this.data.groups.rows.find(r => r.where === el.dataset.gstate);
        if (row) el.textContent = this.groupStatus(row);
      }
    }
  }

  set narrow(value) {
    this._narrow = value;
    if (typeof value === "boolean") this.setAttribute("data-ha-narrow", String(value));
    else this.removeAttribute("data-ha-narrow");
  }
  set panel(value) { this._panel = value; }

  async load(entryId) {
    if (this.loading || this.gatewayDiscovering) return;
    this.stopDiscoveryLive();
    this.stopDiagnosticsLive();
    if (entryId && this.data && entryId !== this.data.entry_id) {
      this.groupDraft = this.groupReview = null;
      this.showGroupAreas = false;
      this.entryGeneration++;
      this.closeMonitor();
      this.gatewayDraft = null;
      this.gatewayCandidates = [];
      this.editing = null;
      this.importDraft = null;
      this.discoveryDraft = null;
      this.discoverySelection.clear();
      this.selection.clear();
      this.bulkDraft = null;
      this.bulkUndo = null;
      this.data = null;
    }
    this.loading = true;
    this.render();
    try {
      const previousData = this.data;
      this.data = await this._hass.callWS({
        type: "myhomeserver1/get",
        ...(entryId ? { entry_id: entryId } : {}),
      });
      if (previousData && (previousData.entry_id !== this.data.entry_id || previousData.revision !== this.data.revision)) {
        this.selection.clear(); this.bulkDraft = null; this.bulkUndo = null;
      }
      if (this.data.setup_pending) this.view = "settings";
      this.error = "";
    } catch (error) {
      this.error = this.message(error);
    } finally {
      this.loading = false;
      this.render();
      this.startDiscoveryLive();
      this.startDiagnosticsLive();
      if (this.data?.setup_pending && !this.gatewayDiscoveryChecked.has(this.data.entry_id)) {
        this.gatewayDiscoveryChecked.add(this.data.entry_id);
        this.discoverGateways(true);
      }
    }
  }

  importContext() {
    return this.data && { entryId: this.data.entry_id, revision: this.data.revision, generation: this.entryGeneration };
  }

  contextCurrent(context) {
    return Boolean(context && !this.loading && this.data && context.entryId === this.data.entry_id && context.revision === this.data.revision && context.generation === this.entryGeneration);
  }

  discardStaleResult(exportStarted = false) {
    this.notice = exportStarted ? "Il gateway o la configurazione sono cambiati. L’esportazione potrebbe essere stata eseguita sul gateway originale." : "Il gateway o la configurazione sono cambiati: importazione annullata. Ripeti la richiesta.";
    this.render();
  }

  message(error) {
    const code = error?.code || "";
    const known = {
      auth_failed: "Inserisci una password OpenWebNet valida. Se cambi host o porta devi reinserirla.",
      cannot_connect: "Connessione al gateway non riuscita. Controlla host, porta e rete.",
      invalid_host: "Inserisci un indirizzo IP o un nome host valido.",
      invalid_port: "Inserisci una porta tra 1 e 65535.",
      conflict: "La configurazione è cambiata. Ricarica la pagina e riprova.",
      not_found: "Configurazione MyHome non trovata.",
      not_loaded: "L'integrazione non è attiva. Controlla le integrazioni.",
      invalid_devices: "Controlla indirizzi, tipi e nomi dei dispositivi.",
      save_failed: "Salvataggio non riuscito. Controlla i log.",
      reload_failed: "Configurazione salvata, ricaricamento non riuscito. Controlla l'integrazione.",
    };
    return Object.hasOwn(known, code) ? known[code] : error?.message || "Operazione non riuscita.";
  }

  state(device) {
    const status = this.statusKey(device);
    let suffix = "";
    if (device.domain === "cover_position") {
      const current = device.entity_id && this._hass?.states?.[device.entity_id];
      const position = current ? current.attributes?.current_position : device.position;
      if (Number.isInteger(position) && position >= 0 && position <= 100) suffix = " · " + position + "%";
    }
    if (status === "opening") return this.t("In salita") + suffix;
    if (status === "closing") return this.t("In discesa") + suffix;
    if (status === "stopped") return this.t("Motore fermo") + suffix;
    return status === "on" ? this.t("Acceso") : status === "off" ? this.t("Spento") : this.t("Non disponibile");
  }

  statusKey(device) {
    const current = device.entity_id && this._hass?.states?.[device.entity_id];
    if (["cover", "cover_position"].includes(device.domain) && current?.state !== "unavailable") {
      const motion = current?.attributes?.motion ?? current?.state ?? device.state;
      if (["opening", "closing", "stopped"].includes(motion)) return motion;
    }
    const state = current?.state ?? device.state;
    return state === "on" || state === "ON" ? "on" : state === "off" || state === "OFF" ? "off" : "unavailable";
  }

  updateStates() {
    for (const element of this.shadowRoot.querySelectorAll("[data-state]")) {
      const device = this.data.devices.find((item) => item.where === element.dataset.state);
      if (device) {
        element.textContent = this.state(device);
        element.dataset.status = this.statusKey(device);
      }
    }
    const available = this.data.devices.filter((device) => this.statusKey(device) !== "unavailable").length;
    const availableCount = this.shadowRoot.querySelector("#available-count");
    const unavailableCount = this.shadowRoot.querySelector("#unavailable-count");
    if (this.view === "devices" && this.availability) {
      const expected = this.data.devices.filter(device =>
        (this.availability === "available") === (this.statusKey(device) !== "unavailable")
      ).map(device => device.where).join(",");
      if (this.filteredAddresses !== expected) {
        this.filteredAddresses = expected;
        this.render();
        return;
      }
    }
    if (availableCount) availableCount.textContent = this.numbers.format(available);
    if (unavailableCount) unavailableCount.textContent = this.numbers.format(this.data.devices.length - available);
  }

  async save(devices) {
    if (this.busy || this.loading || !this.data || !this.editing) return;
    if (this.editing.entryId !== this.data.entry_id || this.editing.revision !== this.data.revision) {
      this.editing = null;
      this.error = "Configurazione cambiata. Riapri il dispositivo.";
      this.render();
      return;
    }
    this.busy = true;
    try {
      const result = await this._hass.callWS({
        type: "myhomeserver1/save",
        entry_id: this.data.entry_id,
        revision: this.data.revision,
        devices,
        confirm_empty: devices.length === 0,
      });
      const editedWhere = this.editing.original ? this.editing.device.where : null;
      this.editing = null;
      await this.load(this.data.entry_id);
      this.notice = result.reloaded ? "Configurazione salvata." : "Configurazione salvata. Ricaricamento non riuscito.";
      this.error = "";
      this.returnFocusWhere = editedWhere;
    } catch (error) {
      this.error = this.message(error);
      this.editError = this.error;
    } finally {
      this.busy = false;
      this.render();
    }
  }

  async configureLogging(form) {
    if (this.busy || this.loading) return;
    const values = new FormData(form);
    this.busy = true;
    try {
      await this._hass.callWS({
        type: "myhomeserver1/log",
        entry_id: this.data.entry_id,
        level: values.get("level"),
        minutes: Number(values.get("minutes")),
        where: values.get("where") || null,
      });
      await this.load(this.data.entry_id);
      this.notice = "Impostazioni diagnostiche aggiornate.";
      this.error = "";
    } catch (error) {
      this.error = this.message(error);
    } finally {
      this.busy = false;
      this.render();
    }
  }

  areaOptions(selected = "") {
    return `<option value="">${escapeHtml(this.t("Non assegnata"))}</option>` +
      (this.data.areas || []).map((area) => `<option value="${escapeHtml(area.area_id)}" ${area.area_id === selected ? "selected" : ""}>${escapeHtml(area.name)}</option>`).join("");
  }

  visibleGroup(row) {
    return this.showGroupAreas || row.where.startsWith("#");
  }

  groupLabel(w) {
    return w === "0" ? this.t("Generale") : (w.startsWith("#") ? this.t("Gruppo MyHome") : this.t("Ambiente MyHome")) + " " + w;
  }

  groupMembers(points) {
    const devices = new Map(this.data.devices.map(d => [d.where, d]));
    return points.map(w => {
      const d = devices.get(w);
      return `<li><code>${escapeHtml(w)}</code> · ${escapeHtml(d?.name || this.t("Non configurato"))}</li>`;
    }).join("");
  }

  groupPayload(row) {
    const {where, name, icon, area_id, members} = row;
    return {where, name, icon, area_id, members};
  }

  groupStatus(row) {
    const entity = this._hass?.states?.[row.entity_id];
    const state = entity?.state ?? row.state;
    const attr = entity?.attributes ?? row;
    const label = this.t(state === "on" ? "Acceso" : state === "off" ? "Spento" : "Non disponibile");
    return label + " · " + (attr.lights_on ?? row.lights_on) + "/" + row.members.length +
      ((attr.unavailable ?? row.unavailable) ? " · " + this.t("Non disponibili") + " " + (attr.unavailable ?? row.unavailable) : "");
  }

  groupSection(discovery) {
    const g = this.data.groups;
    const t = key => escapeHtml(this.t(key));
    if (!g) return "";
    if (!g.available) return `<p class="error">${t("Archivio gruppi non disponibile")}</p>`;
    const scanning = g.status === "running";
    const button = (action, label, w = "", primary = false) => `<button type="button" class="${primary ? "primary" : ""}" data-group="${action}" data-scope="${escapeHtml(w)}" ${this.busy || (scanning && !["cancel","download","ignored"].includes(action)) ? "disabled" : ""}>${t(label)}</button>`;
    const rows = (discovery ? g.candidates.filter(c => c.ignored === Boolean(this.groupIgnored)) : g.rows)
      .filter(r => this.visibleGroup(r))
      .sort((a,b) => {
        const rank = w => w.startsWith("#") ? 0 : w === "0" ? 2 : 1;
        return rank(a.where) - rank(b.where) || a.where.localeCompare(b.where, "en", {numeric:true});
      });
    let previousKind;
    const cards = rows.map(r => {
      const kind = r.where === "0" ? "general" : r.where.startsWith("#") ? "group" : "area";
      const label = this.groupLabel(r.where);
      const area = this.data.areas.find(a => a.area_id === r.area_id)?.name;
      const heading = this.showGroupAreas && previousKind !== kind
        ? `<h3>${t(kind === "group" ? "Gruppi" : kind === "area" ? "Ambiente MyHome" : "Generale")}</h3>` : "";
      previousKind = kind;
      return `${heading}<article class="group-row" data-kind="${kind}" data-address="${escapeHtml(r.where)}">
        <div><ha-icon icon="${escapeHtml(r.icon || "mdi:lightbulb-group")}" aria-hidden="true"></ha-icon>
        <strong>${escapeHtml(r.name || label)}</strong>
        ${discovery ? `<small>${t(r.confirmed ? "Verificato" : kind === "group" ? "Da verificare" : "Dedotto")}</small>` : `<small>${escapeHtml([label,area].filter(Boolean).join(" · "))}</small><span class="pill" data-gstate="${escapeHtml(r.where)}">${escapeHtml(this.groupStatus(r))}</span>`}
        <details><summary>${t("Membri")} (${r.members.length})</summary><ul>${this.groupMembers(r.members)}</ul></details></div>
        <div class="actions">${discovery ? r.ignored ? button("restore","Ripristina",r.where) :
          button("configure","Aggiungi",r.where,true) + button("ignore","Ignora",r.where) :
          button("edit","Modifica",r.where) + button("refresh","Verifica membri",r.where) + button("delete","Elimina",r.where)}</div></article>`;
    }).join("");
    const status = {running:"Ricerca in corso…", complete:"Ricerca completata.", cancelled:"Ricerca annullata.", failed:"Ricerca interrotta. Risultati parziali."}[g.status];
    return `<section class="panel group-panel"><div class="panel-head"><div><h2>${t(discovery ? "Gruppi scoperti" : "Gruppi configurati")}</h2>
      <p>${t(discovery ? "Proposte dal bus e dagli indirizzi noti. Nessun gruppo viene aggiunto automaticamente." : "Gruppi luce, ambienti e generale del bus MyHome.")}</p></div>
      <div class="actions">${discovery ? button("ignored",this.groupIgnored ? "Mostra rilevati" : "Mostra ignorati") +
        (scanning ? button("cancel","Annulla ricerca") : button("scan","Cerca gruppi","",true) + button("scan_full","Ricerca completa")) :
        button("new","Aggiungi gruppo","",true)}</div></div>
      <label class="group-areas"><input type="checkbox" id="group-areas" ${this.showGroupAreas ? "checked" : ""} ${this.busy ? "disabled" : ""}> ${t("Mostra ambienti e generale")}</label>
      ${discovery ? `<p>${t("La ricerca rapida si ferma dopo 5 indirizzi vuoti consecutivi. Usa la ricerca completa per coprire tutti i 255 gruppi.")}</p>` : ""}
      ${status ? `<p role="status">${t(status)} ${g.done}${g.full ? "/255" : ""}</p>${scanning ? `<progress max="255" ${g.full ? 'value="' + g.done + '"' : ""}></progress>` : ""}` : ""}
      ${discovery ? "" : `<div class="group-tools"><input id="group-search" type="search" aria-label="${t("Cerca nome, indirizzo o area")}" placeholder="${t("Cerca nome, indirizzo o area")}">
        <select id="group-type" aria-label="${t("Tipo")}"><option value="">${t("Tutti i tipi")}</option><option value="group">${t("Gruppo MyHome")}</option>${this.showGroupAreas ? `<option value="area">${t("Ambiente MyHome")}</option><option value="general">${t("Generale")}</option>` : ""}</select>
        <details><summary>${t("Importa / esporta")}</summary><div class="actions">${button("download","Scarica JSON")}${button("file","Importa JSON")}${button("export","Esporta sul Raspberry")}${button("read","Importa dal Raspberry")}</div>
        <input hidden type="file" id="group-file" accept=".json,application/json"></details></div>`}
      ${cards || `<p class="empty">${t(discovery ? "Nessun gruppo trovato" : "Nessun gruppo configurato")}</p>`}
      <p hidden id="no-group-match">${t("Nessun gruppo trovato")}</p></section>`;
  }

  groupDialog() {
    const t = k => escapeHtml(this.t(k));
    if (this.groupReview) {
      const {report,token} = this.groupReview;
      return `<dialog aria-labelledby="group-title"><h2 id="group-title">${t("Anteprima gruppi")}</h2>
        <p>${t("Conferma solo i gruppi verificati. I gruppi esistenti non vengono sovrascritti durante l’importazione.")}</p>
        <p>${t("Il comando raggiunge anche attuatori non configurati in Home Assistant. Il circuito luci può includere prese.")}</p>
        ${report.map(r => `<details open><summary>${escapeHtml(r.name)} · ${escapeHtml(this.groupLabel(r.where))} · ${t(r.status === "verified" ? "Verificato" : r.status === "existing" ? "Saltato" : "Non verificato")}</summary>
          ${r.before.length && JSON.stringify(r.before) !== JSON.stringify(r.after) ? `<p>${t("Membri precedenti")} · ${escapeHtml(r.before.join(", "))}</p>` : ""}
          <ul>${this.groupMembers(r.after)}</ul></details>`).join("")}
        <div class="actions"><button data-group="close">${t("Annulla")}</button>${token ? `<button class="primary" data-group="commit">${t("Salva")}</button>` : ""}</div></dialog>`;
    }
    const d = this.groupDraft;
    if (!d) return "";
    const options = ["0","00", ...Array.from({length:9},(_,i)=>String(i+1)), "100", ...Array.from({length:255},(_,i)=>"#"+(i+1))];
    return `<dialog aria-labelledby="group-title"><form id="group-form"><h2 id="group-title">${t(d.edit ? "Modifica" : "Aggiungi gruppo")}</h2>
      <label>${t("Destinazione")}<select name="where" required ${d.fixed ? "disabled" : ""}><option value="">—</option>
      ${options.filter(where => this.visibleGroup({where})).map(w => `<option value="${w}" ${w === d.where ? "selected" : ""}>${escapeHtml(this.groupLabel(w))}</option>`).join("")}</select></label>
      <label>${t("Nome")}<input name="name" required maxlength="120" value="${escapeHtml(d.name)}"></label>
      <label>${t("Icona")}<input name="icon" required maxlength="74" value="${escapeHtml(d.icon)}"></label>
      <label>${t("Area")}<select name="area_id">${this.areaOptions(d.area_id)}</select></label>
      <div class="actions"><button type="button" data-group="close">${t("Annulla")}</button><button type="submit" class="primary">${t("Anteprima gruppi")}</button></div></form></dialog>`;
  }

  async groupRequest(action, payload) {
    if (this.busy || this.loading) return;
    const context = this.importContext();
    const revision = this.groupReview?.revision || this.groupDraft?.revision || this.data.groups.revision;
    this.busy = true;
    this.error = this.notice = "";
    this.shadowRoot.querySelectorAll("[data-group],#group-form button,#group-areas").forEach(el => el.disabled = true);
    const dialog = this.shadowRoot.querySelector("dialog");
    if (!dialog) {
      const note = document.createElement("p");
      note.role = "status";
      note.textContent = this.t("Operazione in corso…");
      this.shadowRoot.querySelector(".group-panel")?.prepend(note);
    }
    if (dialog) {
      const status = document.createElement("p");
      status.role = "status";
      status.textContent = this.t("Operazione in corso…");
      dialog.append(status);
    }
    try {
      const result = await this._hass.callWS({type:"myhomeserver1/groups",entry_id:context.entryId,revision,action,include_areas:Boolean(this.showGroupAreas),
        ...(payload === undefined ? {} : {payload})});
      if (!this.contextCurrent(context)) return;
      this.groupDraft = this.groupReview = null;
      if (result.report) this.groupReview = {...result,revision};
      else if (result.path) this.notice = result.path;
      else {
        this.busy = false;
        if (result.reload) this.notice = "Configurazione salvata.";
        await this.load(context.entryId);
        return;
      }
    } catch (error) {
      if (!this.contextCurrent(context)) return;
      this.groupReview = this.groupDraft = null;
      const key = error.message || "";
      this.error = this.t(["invalid_groups","invalid_scope","invalid_icon","invalid_area","invalid_members","conflict","offline","busy","reload_failed"].includes(key) ? key : "failed");
    } finally {
      this.busy = false;
      this.render();
    }
  }

  bindGroups(root) {
    const g = this.data?.groups;
    clearTimeout(this.groupPoll);
    if (!g) return;
    if (this.view === "groups" && g.status === "running" && !this.loading) {
      const context = this.importContext();
      this.groupPoll = setTimeout(async () => {
        if (this.view !== "groups" || !this.isConnected || !this.contextCurrent(context)) return;
        try {
          const fresh = await this._hass.callWS({type:"myhomeserver1/get",entry_id:context.entryId});
          if (this.view !== "groups" || !this.contextCurrent(context) || !fresh.groups) return;
          this.data.groups = fresh.groups;
          if (fresh.groups.status !== "running") this.render();
          else {
            const bar = root.querySelector(".group-panel progress");
            if (bar) {
              if (fresh.groups.full) bar.value = fresh.groups.done;
              bar.previousElementSibling.textContent = this.t("Ricerca in corso…") + " " + fresh.groups.done + (fresh.groups.full ? "/255" : "");
            }
            this.bindGroups(root);
          }
        } catch { this.error = this.t("failed"); this.render(); }
      }, 3000);
    }
    const checkbox = root.querySelector("#group-areas");
    if (checkbox) checkbox.onchange = () => {
      if (this.busy) return;
      this.showGroupAreas = checkbox.checked;
      this.render();
    };
    const section = root.querySelector(".group-panel");
    const search = root.querySelector("#group-search"), type = root.querySelector("#group-type");
    if (search) search.oninput = type.onchange = () => {
      const cards = [...section.querySelectorAll(".group-row")];
      for (const card of cards) card.hidden = Boolean((type.value && card.dataset.kind !== type.value) ||
        !(card.textContent + " " + card.dataset.address).toLowerCase().includes(search.value.trim().toLowerCase()));
      root.querySelector("#no-group-match").hidden = !cards.length || cards.some(c => !c.hidden);
    };
    const file = root.querySelector("#group-file");
    if (file) file.onchange = async () => {
      const f = file.files[0], context = this.importContext();
      if (!f) return;
      try {
        if (f.size > 2097152) throw Error();
        const doc = JSON.parse(await f.text());
        if (!doc || Array.isArray(doc) || typeof doc !== "object") throw Error();
        if (this.contextCurrent(context)) await this.groupRequest("import",doc);
      } catch {
        if (this.contextCurrent(context)) { this.error = this.t("invalid_groups"); this.render(); }
      }
    };
    const form = root.querySelector("#group-form");
    if (form) form.onsubmit = event => {
      event.preventDefault();
      const f = form.elements;
      this.groupRequest(this.groupDraft.edit ? "edit" : "add",{where:f.where.value,name:f.name.value.trim(),
        icon:f.icon.value.trim(),area_id:f.area_id.value || null});
    };
    root.querySelectorAll("[data-group]").forEach(b => b.onclick = () => {
      if (this.busy || this.loading) return;
      const action = b.dataset.group, w = b.dataset.scope;
      const row = g.rows.find(r => r.where === w);
      if (action === "ignored") this.groupIgnored = !this.groupIgnored;
      else if (action === "close") this.groupDraft = this.groupReview = null;
      else if (["new","edit","configure"].includes(action)) {
        this.groupDraft = {where:w,name:w ? this.groupLabel(w) : "", icon:"mdi:lightbulb-group",...row,
          edit:action === "edit", fixed:!!w,revision:g.revision};
      } else if (action === "download") {
        const doc = {format:"myhomeserver1.groups",version:1,groups:g.rows.filter(r => this.visibleGroup(r)).map(r => this.groupPayload(r))};
        const url = URL.createObjectURL(new Blob([JSON.stringify(doc,null,2)],{type:"application/json"}));
        const link = document.createElement("a");
        link.href = url; link.download = "myhome-groups.json"; link.click();
        setTimeout(() => URL.revokeObjectURL(url),1000);
        return;
      } else if (action === "file") return file.click();
      else if (action === "read") {
        const name = prompt(this.t("Nome file JSON"));
        if (name) this.groupRequest(action,name.trim());
        return;
      } else if (action === "refresh") return this.groupRequest(action,this.groupPayload(row));
      else if (action === "commit") return this.groupRequest(action,this.groupReview.token);
      else {
        if (action === "delete" && !confirm(this.t("Eliminare {name}? Le personalizzazioni dell'entità potrebbero andare perse.",{name:row.name}))) return;
        return this.groupRequest(action,w || undefined);
      }
      this.render();
    });
  }

  busControls() {
    const t = key => escapeHtml(this.t(key));
    return `<details class="bus-controls">
      <summary>${t("Comandi collettivi")}</summary>
      <p>${t("Il comando raggiunge anche attuatori non configurati in Home Assistant. Il circuito luci può includere prese.")}</p>
      <form id="bus-form">
        <label>${t("Destinazione")}<select name="scope" required>
          <option value="group">${t("Gruppo MyHome")}</option>
          <option value="area">${t("Ambiente MyHome")}</option>
          <option value="general">${t("Generale")}</option>
        </select></label>
        <label>${t("Numero")}<input name="number" type="number" required min="1" max="255" step="1" placeholder="1–255"></label>
        <label>${t("Comando")}<select name="command" required>
          <option value="">—</option>
          <option value="lights_on">${t("Accendi luci")}</option>
          <option value="lights_off">${t("Spegni luci")}</option>
          <option value="shutters_open">${t("Apri tapparelle")}</option>
          <option value="shutters_close">${t("Chiudi tapparelle")}</option>
          <option value="shutters_stop">${t("Ferma tapparelle")}</option>
        </select></label>
        <button type="submit">${t("Invia comando")}</button>
      </form><p role="status" aria-live="polite"></p>
    </details>`;
  }

  bindBusControls(form) {
    if (!form) return;
    const context = this.importContext();
    const {scope, number, command} = form.elements;
    const feedback = form.nextElementSibling;
    scope.onchange = () => {
      number.value = "";
      number.disabled = scope.value === "general";
      number.parentElement.hidden = number.disabled;
      number.max = scope.value === "area" ? "9" : "255";
      number.placeholder = "1–" + number.max;
      command.value = "";
      feedback.textContent = "";
    };
    form.onsubmit = async event => {
      event.preventDefault();
      if (this.busSending || this.busy || !form.reportValidity() || !this.contextCurrent(context)) return;
      const data = {config_entry_id: context.entryId, scope: scope.value, command: command.value};
      if (scope.value !== "general") data.number = number.valueAsNumber;
      const target = scope.selectedOptions[0].textContent + (data.number ? " " + data.number : "");
      const gateway = this.data.title || this.data.gateway?.host || context.entryId;
      const description = gateway + " · " + target + " · " + command.selectedOptions[0].textContent;
      const warning = this.t("Il comando raggiunge anche attuatori non configurati in Home Assistant. Il circuito luci può includere prese.");
      feedback.textContent = "";
      if (!window.confirm([description, warning, this.t("Confermi l’invio?")].join("\n"))) return;
      if (!this.contextCurrent(context)) return;
      this.busSending = true;
      const button = form.querySelector("button");
      button.disabled = true;
      try {
        await this._hass.callWS({type:"call_service", domain:"myhomeserver1", service:"bus_command", service_data:data});
        feedback.textContent = description + " · " + this.t("Comando accettato dal gateway. Verifica gli stati dei singoli dispositivi.");
      } catch (error) {
        feedback.textContent = description + " · " + this.message(error);
      } finally {
        this.busSending = false;
        button.disabled = false;
      }
    };
  }

  visibleDevices() {
    return this.data.devices.filter((device) => {
      const state = this.statusKey(device);
      const areaName = (this.data.areas || []).find((item) => item.area_id === device.area_id)?.name || this.t("Non assegnata");
      return (!this.query.trim() || `${device.name} ${device.where} ${areaName}`.toLocaleLowerCase(this.locale).includes(this.query.trim().toLocaleLowerCase(this.locale)))
        && (!this.type || device.domain === this.type)
        && (!this.availability || (this.availability === "available") === (state !== "unavailable"))
        && (!this.area || device.area_id === this.area);
    });
  }

  devicesView() {
    const devices = this.visibleDevices();
    devices.sort((a, b) => String(a[this.sort]).localeCompare(String(b[this.sort]), this.locale, { numeric: true }));
    const groups = new Map();
    for (const device of devices) {
      const area = (this.data.areas || []).find((item) => item.area_id === device.area_id);
      const key = area?.area_id || "";
      if (!groups.has(key)) groups.set(key, { name: area?.name || this.t("Non assegnata"), devices: [] });
      groups.get(key).devices.push(device);
    }
    const rows = [...groups.entries()].sort((a, b) => a[1].name.localeCompare(b[1].name, this.locale)).map(([key, group]) => {
      const allSelected = group.devices.every(device => this.selection.has(device.where));
      const items = group.devices.map((device) => `<div class="room-device ${this.selection.has(device.where) ? "selected-row" : ""}" role="button" tabindex="0" aria-pressed="${this.selection.has(device.where)}" aria-label="${escapeHtml(this.t("Seleziona {name}, {area}", { name: device.name, area: group.name }))}" data-select-device="${escapeHtml(device.where)}"><div class="room-device-main"><ha-icon icon="mdi:${["cover", "cover_position"].includes(device.domain) ? "window-shutter" : device.domain === "dimmer" ? "brightness-6" : device.domain === "light" ? "lightbulb" : "power-socket-eu"}" aria-hidden="true"></ha-icon><div><strong>${escapeHtml(device.name)}</strong><small>${escapeHtml(device.domain === "cover_position" ? this.t("Tapparella evoluta") : device.domain === "cover" ? this.t("Tapparella") : device.domain === "dimmer" ? this.t("Dimmer") : device.domain === "light" ? this.t("Luce") : this.t("Interruttore"))}</small></div></div><span>${escapeHtml(this.t("Indirizzo {where}", { where: String(device.where) }))}</span><span class="pill" data-status="${this.statusKey(device)}" data-state="${escapeHtml(device.where)}">${escapeHtml(this.state(device))}</span><button data-edit="${escapeHtml(device.where)}" aria-label="${escapeHtml(this.t("Modifica {name}, {area}", { name: device.name, area: group.name }))}">${escapeHtml(this.t("Modifica"))}</button></div>`).join("");
      return `<section aria-label="${escapeHtml(group.name)}"><div class="room-head ${allSelected ? "room-selected" : ""}" role="button" tabindex="0" aria-pressed="${allSelected}" aria-label="${escapeHtml(this.t("Seleziona dispositivi visibili in {area}", { area: group.name }))}" data-select-room="${escapeHtml(key)}"><ha-icon icon="mdi:home-outline" aria-hidden="true"></ha-icon><strong>${escapeHtml(group.name)}</strong><span>· ${escapeHtml(this.plural("{count} dispositivo", "{count} dispositivi", group.devices.length))}</span><span class="selection-label" data-select="${escapeHtml(this.t("Seleziona stanza"))}" data-deselect="${escapeHtml(this.t("Deseleziona stanza"))}"><span>${escapeHtml(allSelected ? this.t("Deseleziona stanza") : this.t("Seleziona stanza"))}</span></span></div>${items}</section>`;
    }).join("");
    return `<div class="stats"><article><button class="stat-button" data-availability-filter="" aria-pressed="${this.availability === ""}"><strong>${this.numbers.format(this.data.devices.length)}</strong><span>${escapeHtml(this.t("Dispositivi"))}</span></button></article><article><button class="stat-button" data-availability-filter="available" aria-pressed="${this.availability === "available"}"><strong id="available-count">${this.numbers.format(this.data.devices.filter((d) => this.statusKey(d) !== "unavailable").length)}</strong><span>${escapeHtml(this.t("Disponibili"))}</span></button></article><article><button class="stat-button" data-availability-filter="unavailable" aria-pressed="${this.availability === "unavailable"}"><strong id="unavailable-count">${this.numbers.format(this.data.devices.filter((d) => this.statusKey(d) === "unavailable").length)}</strong><span>${escapeHtml(this.t("Non disponibili"))}</span></button></article></div>
      <section class="panel devices-panel"><div class="panel-head"><div><h2>${escapeHtml(this.t("Dispositivi"))}</h2><p>${escapeHtml(this.t("Consulta e organizza i dispositivi configurati, stanza per stanza."))}</p></div><div class="actions"><details class="transfer"><summary>${escapeHtml(this.t("Importa / esporta"))}</summary><div class="transfer-menu"><button data-action="download">${escapeHtml(this.t("Scarica JSON"))}</button><button data-action="export">${escapeHtml(this.t("Esporta sul Raspberry"))}</button><button data-action="import">${escapeHtml(this.t("Importa JSON"))}</button><button data-action="import-raspberry">${escapeHtml(this.t("Importa dal Raspberry"))}</button><input id="import-file" type="file" accept=".json,application/json" hidden></div></details><button class="primary" data-action="add">${escapeHtml(this.t("Aggiungi dispositivo"))}</button></div></div>
      ${this.busControls()}
      <div class="filters"><label><span class="sr">${escapeHtml(this.t("Cerca dispositivo"))}</span><input id="search" type="search" placeholder="${escapeHtml(this.t("Cerca nome, indirizzo o area"))}" value="${escapeHtml(this.query)}"></label>
      <label><span class="sr">${escapeHtml(this.t("Tipo"))}</span><select id="type"><option value="">${escapeHtml(this.t("Tutti i tipi"))}</option><option value="light" ${this.type === "light" ? "selected" : ""}>${escapeHtml(this.t("Luci"))}</option><option value="cover_position" ${this.type === "cover_position" ? "selected" : ""}>${escapeHtml(this.t("Tapparella evoluta"))}</option><option value="cover" ${this.type === "cover" ? "selected" : ""}>${escapeHtml(this.t("Tapparella"))}</option><option value="dimmer" ${this.type === "dimmer" ? "selected" : ""}>${escapeHtml(this.t("Dimmer"))}</option><option value="switch" ${this.type === "switch" ? "selected" : ""}>${escapeHtml(this.t("Interruttori"))}</option></select></label>
      <label><span class="sr">${escapeHtml(this.t("Disponibilità"))}</span><select id="availability"><option value="">${escapeHtml(this.t("Tutti gli stati"))}</option><option value="available" ${this.availability === "available" ? "selected" : ""}>${escapeHtml(this.t("Disponibili"))}</option><option value="unavailable" ${this.availability === "unavailable" ? "selected" : ""}>${escapeHtml(this.t("Non disponibili"))}</option></select></label>
      <label><span class="sr">${escapeHtml(this.t("Ordina"))}</span><select id="sort"><option value="name" ${this.sort === "name" ? "selected" : ""}>${escapeHtml(this.t("Ordina per nome"))}</option><option value="where" ${this.sort === "where" ? "selected" : ""}>${escapeHtml(this.t("Ordina per indirizzo"))}</option><option value="domain" ${this.sort === "domain" ? "selected" : ""}>${escapeHtml(this.t("Ordina per tipo"))}</option></select></label><label><span class="sr">${escapeHtml(this.t("Area"))}</span><select id="area"><option value="">${escapeHtml(this.t("Tutte le aree"))}</option>${(this.data.areas || []).map((item) => `<option value="${escapeHtml(item.area_id)}" ${this.area === item.area_id ? "selected" : ""}>${escapeHtml(item.name)}</option>`).join("")}</select></label></div>
      <div class="room-list">${rows || `<div class="empty"><strong>${escapeHtml(this.t("Nessun dispositivo trovato"))}</strong><p>${escapeHtml(this.t("Prova a cambiare ricerca o filtri."))}</p><button type="button" data-action="clear-filters">${escapeHtml(this.t("Cancella filtri"))}</button></div>`}</div><p class="caption" role="status" aria-live="polite">${escapeHtml(this.plural("{visible} di {count} dispositivo", "{visible} di {count} dispositivi", this.data.devices.length, { visible: devices.length }))}</p></section>${this.selectionBar(devices)}${this.bulkUndo ? `<div class="bulk-undo" role="status">${escapeHtml(this.t("Assegnazione completata."))} <button data-action="undo-bulk" ${this.busy ? "disabled" : ""}>${escapeHtml(this.t("Ripristina"))}</button></div>` : ""}`;
  }

  selectedLabel(count) {
    return this.plural("{count} dispositivo selezionato", "{count} dispositivi selezionati", count);
  }

  selectionBar(devices) {
    const visible = new Set(devices.map(device => device.where));
    const count = this.selection.size;
    const outside = [...this.selection].filter(where => !visible.has(where)).length;
    return `<div class="selection-bar" role="region" aria-label="${escapeHtml(this.t("Selezione dispositivi"))}" ${count ? "" : "hidden"}><div aria-live="polite" aria-atomic="true"><strong data-selection-count>${escapeHtml(this.selectedLabel(count))}</strong><small data-selection-outside>${escapeHtml(this.t("{count} fuori dai risultati", { count: outside }))}</small></div><button data-action="clear-selection">${escapeHtml(this.t("Deseleziona tutti"))}</button><button class="primary" data-action="assign-room">${escapeHtml(this.t("Assegna stanza"))}</button></div>`;
  }

  updateDeviceSelection() {
    const root = this.shadowRoot;
    const visible = new Set();
    root.querySelectorAll("[data-select-device]").forEach(row => {
      const where = row.dataset.selectDevice;
      visible.add(where);
      const selected = this.selection.has(where);
      row.classList.toggle("selected-row", selected);
      row.setAttribute("aria-pressed", String(selected));
    });
    root.querySelectorAll("[data-select-room]").forEach(room => {
      const rows = [...room.parentElement.querySelectorAll("[data-select-device]")];
      const selected = rows.length > 0 && rows.every(row => this.selection.has(row.dataset.selectDevice));
      room.classList.toggle("room-selected", selected);
      room.setAttribute("aria-pressed", String(selected));
      room.querySelector(".selection-label span").textContent = selected ? this.t("Deseleziona stanza") : this.t("Seleziona stanza");
    });
    const bar = root.querySelector(".selection-bar");
    if (!bar) return;
    const count = this.selection.size;
    const outside = [...this.selection].filter(where => !visible.has(where)).length;
    bar.querySelector("[data-selection-count]").textContent = this.selectedLabel(count);
    bar.querySelector("[data-selection-outside]").textContent = this.t("{count} fuori dai risultati", { count: outside });
    bar.hidden = count === 0;
  }

  bulkEditor() {
    if (!this.bulkDraft) return "";
    const selected = this.data.devices.filter(device => this.selection.has(device.where));
    return `<dialog aria-labelledby="bulk-title"><form id="bulk-form"><h2 id="bulk-title">${escapeHtml(this.t("Assegna a una stanza"))}</h2><p>${escapeHtml(this.t("Controlla la selezione e scegli la stanza di destinazione."))}</p><h3>${escapeHtml(this.selectedLabel(selected.length))}</h3><div class="bulk-review" data-bulk-review>${selected.map(device => `<div><span><strong>${escapeHtml(device.name)}</strong><small>${escapeHtml((this.data.areas || []).find(area => area.area_id === device.area_id)?.name || this.t("Non assegnata"))} · ${escapeHtml(device.where)}</small></span><button type="button" data-remove-selected="${escapeHtml(device.where)}" aria-label="${escapeHtml(this.t("Rimuovi {name}", { name: device.name }))}">${escapeHtml(this.t("Rimuovi"))}</button></div>`).join("")}</div><label>${escapeHtml(this.t("Stanza di destinazione"))}<select id="bulk-area" required><option value="">${escapeHtml(this.t("Seleziona una stanza"))}</option>${(this.data.areas || []).map(area => `<option value="${escapeHtml(area.area_id)}" ${this.bulkDraft.area === area.area_id ? "selected" : ""}>${escapeHtml(area.name)}</option>`).join("")}</select></label><p>${escapeHtml(this.t("I dispositivi già nella stanza scelta resteranno nella stessa posizione."))}</p><p class="error" role="alert">${escapeHtml(this.display(this.bulkDraft.error || ""))}</p><div class="actions"><button type="button" data-action="cancel-bulk" ${this.busy ? "disabled" : ""}>${escapeHtml(this.t("Annulla"))}</button><button class="primary" type="submit" ${this.busy || !selected.length ? "disabled" : ""}>${escapeHtml(this.t("Conferma assegnazione"))}</button></div></form></dialog>`;
  }

  async saveBulk(undo = false) {
    if (this.busy || this.loading || !this.data) return;
    const context = this.importContext();
    const draft = this.bulkDraft;
    const previous = this.bulkUndo;
    if (undo ? !previous || previous.entryId !== context.entryId || previous.revision !== context.revision : !draft || draft.entryId !== context.entryId || draft.revision !== context.revision || !this.selection.size || !(this.data.areas || []).some(area => area.area_id === draft.area)) {
      this.error = "Configurazione cambiata. Ricarica e riprova.";
      this.bulkUndo = null; this.bulkDraft = null; this.render(); return;
    }
    const affected = undo ? previous.affected : [...this.selection];
    if (affected.some(where => !this.data.devices.find(device => device.where === where)?.entity_id)) {
      const message = "Almeno un dispositivo selezionato non è presente nel registro delle entità. Ricarica e verifica prima di assegnare la stanza.";
      if (draft && !undo) draft.error = message; else this.error = message;
      this.render(); return;
    }
    const before = this.data.devices.map(device => this.serialized(device));
    const devices = before.map(device => {
      if (!affected.includes(device.where)) {
        const { area_id, ...unchanged } = device;
        return unchanged;
      }
      return { ...device, area_id: undo ? previous.devices.find(item => item.where === device.where).area_id : draft.area };
    });
    this.busy = true; this.error = ""; this.render();
    let saved = false;
    try {
      const result = await this._hass.callWS({ type: "myhomeserver1/save", entry_id: context.entryId, revision: context.revision, devices, confirm_empty: false });
      saved = true;
      if (!this.contextCurrent(context)) { this.bulkUndo = null; this.error = "Il gateway è cambiato; verifica la configurazione."; return; }
      this.bulkUndo = null; this.bulkDraft = null; this.selection.clear();
      const refreshed = await this._hass.callWS({ type: "myhomeserver1/get", entry_id: context.entryId });
      if (!this.contextCurrent(context)) { this.error = "Il gateway è cambiato; verifica la configurazione."; return; }
      this.data = refreshed;
      const verified = affected.every(where => {
        const actual = refreshed.devices.find(device => device.where === where);
        const expected = devices.find(device => device.where === where);
        return actual?.entity_id && expected && (actual.area_id || null) === (expected.area_id || null);
      });
      if (!verified || !result.revision || refreshed.revision !== result.revision) {
        this.error = "Salvataggio eseguito, ma le aree non sono state confermate o la configurazione è cambiata. Verifica i dispositivi prima di riprovare.";
        this.notice = ""; return;
      }
      if (!undo) this.bulkUndo = { entryId: context.entryId, revision: result.revision, devices: before, affected };
      this.notice = result.reloaded ? (undo ? "Assegnazione ripristinata." : "Assegnazione completata.") : "Configurazione salvata. Ricaricamento non riuscito.";
    } catch (error) {
      this.error = saved ? "Salvataggio eseguito, ma la rilettura non è riuscita. Ricarica e verifica le aree prima di riprovare." : this.message(error);
      if (saved) { this.bulkUndo = null; this.bulkDraft = null; this.selection.clear(); this.data = null; }
      if (draft && !undo && this.bulkDraft === draft) draft.error = this.error;
      if (undo || error?.code === "conflict") this.bulkUndo = null;
    } finally { this.busy = false; this.render(); }
  }

  bindDiscoveryPanel(root) {
    root.querySelector('[data-action="scan"]')?.addEventListener("click", () => this.scanDevices());
    root.querySelector('[data-action="scan-cancel"]')?.addEventListener("click", () => this.cancelScan());
    root.querySelectorAll("[data-discovery-select]").forEach(input => input.addEventListener("change", () => {
      if (input.checked) this.discoverySelection.add(input.dataset.discoverySelect);
      else this.discoverySelection.delete(input.dataset.discoverySelect);
      this.render();
    }));
    root.querySelector('[data-action="configure-selected"]')?.addEventListener("click", () => this.openDiscoveryEditor());
    root.querySelector("#show-ignored")?.addEventListener("change", (event) => {
      this.showIgnored = event.target.checked;
      this.render();
      this.shadowRoot.querySelector("#show-ignored")?.focus();
    });
    root.querySelectorAll("[data-ignore-where]").forEach((button) => button.addEventListener("click", () =>
      this.setDiscoveryIgnored(button.dataset.ignoreWho, button.dataset.ignoreWhere, button.dataset.ignoreValue === "true")
    ));
    root.querySelectorAll("[data-add-discovered]").forEach((button) => button.addEventListener("click", () => this.openEditor(null, button.dataset.addDiscovered)));
  }

  discoveryView() {
    const readOnly = this.data.discovery_writable === false;
    const discovered = (this.data.discovered || []).filter(item => Boolean(item.ignored) === this.showIgnored);
    const rows = discovered.map(item => {
      const timestamp = Number(item.last_seen_ts);
      const date = timestamp && Number.isFinite(timestamp) ? new Date(timestamp * 1000).toLocaleString(this.locale) : this.t("Non disponibile");
      const state = item.last_state === "ON" ? this.t("Acceso") : item.last_state === "OFF" ? this.t("Spento") : this.t("Non disponibile");
      const who = escapeHtml(item.who);
      const where = escapeHtml(item.where);
      const actions = item.ignored
        ? `<button data-ignore-where="${where}" data-ignore-who="${who}" data-ignore-value="false" aria-label="${escapeHtml(this.t("Ripristina indirizzo {where}", { where: String(item.where) }))}" ${readOnly || this.busy || this.loading ? "disabled" : ""}>${escapeHtml(this.t("Ripristina"))}</button>`
        : `<button data-add-discovered="${where}" ${this.busy || this.loading ? "disabled" : ""}>${escapeHtml(this.t("Aggiungi"))}</button><button data-ignore-where="${where}" data-ignore-who="${who}" data-ignore-value="true" aria-label="${escapeHtml(this.t("Ignora indirizzo {where}", { where: String(item.where) }))}" ${readOnly || this.busy || this.loading ? "disabled" : ""}>${escapeHtml(this.t("Ignora"))}</button>`;
      return `<div class="discovered"><div>${item.ignored ? "" : `<label><input type="checkbox" data-discovery-select="${where}" ${this.discoverySelection.has(item.where) ? "checked" : ""} ${this.busy || this.loading ? "disabled" : ""}> ${escapeHtml(this.t("Seleziona"))}</label> `}<strong>${escapeHtml(this.t("Indirizzo {where}", { where: String(item.where) }))}</strong>${item.ignored ? " · " + escapeHtml(this.t("Ignorato")) : ""}<p>${escapeHtml(this.t("WHO {who} · ultimo stato osservato {state} · rilevamenti {count} · origine {source}", { who: String(item.who), state, count: item.count, source: item.source === "scan" ? this.t("ricerca") : this.t("evento bus") }))}<br>${escapeHtml(this.t("Ultimo rilevamento {date}", { date }))}</p></div><div class="actions">${actions}</div></div>`;
    }).join("");
    return `<section class="panel discovery-panel"><div class="panel-head"><h2>${escapeHtml(this.t("Dispositivi scoperti"))}</h2><div class="actions"><button class="primary" data-action="scan" ${this.busy || this.loading || !this.data.connected ? "disabled" : ""}>${escapeHtml(this.t("Cerca dispositivi"))}</button>${this.scanning ? `<button data-action="scan-cancel" ${this.scanCancelling ? "disabled" : ""}>${escapeHtml(this.t("Annulla ricerca"))}</button>` : ""}</div></div><p>${escapeHtml(this.t("Gli indirizzi compaiono quando il gateway riceve eventi. La ricerca richiede lo stato dei dispositivi senza azionarli."))}</p><p class=discovery-error role=status hidden>${escapeHtml(this.t("Aggiornamento non riuscito. Riprovo tra poco."))}</p>
      ${readOnly ? `<p role="alert">${escapeHtml(this.t("Archivio degli scoperti non disponibile. I rilevamenti temporanei possono andare persi al riavvio."))}</p>` : `<p>${escapeHtml(this.t("I rilevamenti restano disponibili dopo il riavvio."))}</p>`}
      ${this.data.connected ? "" : `<p>${escapeHtml(this.t("Gateway non connesso. Mostro gli ultimi rilevamenti."))}</p>`}
      <label class="discovery-filter"><input id="show-ignored" type="checkbox" ${this.showIgnored ? "checked" : ""} ${this.busy || this.loading ? "disabled" : ""}> ${escapeHtml(this.t("Mostra ignorati"))}</label>
      ${this.scanning ? `<p role="status" aria-live="polite">${escapeHtml(this.t("Ricerca in corso…"))}</p><progress aria-label="${escapeHtml(this.t("Ricerca dispositivi in corso"))}"></progress>` : this.busy ? `<p role="status">${escapeHtml(this.t("Salvataggio…"))}</p>` : ""}
      ${!this.showIgnored && discovered.length ? `<button data-action="configure-selected" ${this.busy || this.loading || !this.discoverySelection.size ? "disabled" : ""}>${escapeHtml(this.t("Configura selezionati ({count})", { count: this.discoverySelection.size }))}</button>` : ""}
      ${rows || `<p class="empty">${escapeHtml(this.showIgnored ? this.t("Nessun dispositivo ignorato.") : this.t("Nessun nuovo dispositivo rilevato."))}</p>`}</section>`;
  }

  discoveryEditor() {
    const draft = this.discoveryDraft;
    if (!draft) return "";
    const rows = draft.devices.map((d, index) => `<fieldset ${this.busy || this.loading ? "disabled" : ""}><legend>${escapeHtml(this.t("Indirizzo {where}", { where: String(d.where) }))}</legend>
      <label>${escapeHtml(this.t("Nome"))}<input required maxlength="100" data-discovery-field="name" data-index="${index}" value="${escapeHtml(d.name)}"></label>
      <label>${escapeHtml(this.t("Tipo"))}<select required data-discovery-field="domain" data-index="${index}"><option value="">${escapeHtml(this.t("Seleziona tipo"))}</option><option value="light" ${d.domain === "light" ? "selected" : ""}>${escapeHtml(this.t("Luce"))}</option><option value="dimmer" ${d.domain === "dimmer" ? "selected" : ""}>${escapeHtml(this.t("Dimmer"))}</option><option value="switch" ${d.domain === "switch" ? "selected" : ""}>${escapeHtml(this.t("Interruttore"))}</option></select></label>
      <label>${escapeHtml(this.t("Area"))}<select data-discovery-field="area_id" data-index="${index}">${this.areaOptions(d.area_id)}</select></label></fieldset>`).join("");
    return `<section class="panel discovery-editor"><h2>${escapeHtml(this.t("Configura dispositivi selezionati"))}</h2><p>${escapeHtml(this.t("Scegli il tipo per ciascun indirizzo. La verifica richiede lo stato senza azionare i dispositivi."))}</p><form id="discovery-form"><p id="discovery-draft-notice" role="status" aria-live="polite">${draft.changed ? escapeHtml(this.t("Dati modificati. Ripeti la verifica prima di aggiungere.")) : ""}</p>${rows}<div class="actions"><button type="button" data-action="cancel-discovery-editor">${escapeHtml(this.t("Chiudi"))}</button><button class="primary" ${this.busy || this.loading ? "disabled" : ""}>${escapeHtml(this.t("Verifica dispositivi"))}</button></div></form></section>`;
  }

  openDiscoveryEditor() {
    if (this.busy || this.loading || !this.data) return;
    const where = [...this.discoverySelection].filter(address => (this.data.discovered || []).some(item => item.where === address && !item.ignored));
    if (!where.length) return;
    this.discoveryDraft = { entry_id: this.data.entry_id, revision: this.data.revision,
      devices: where.map(address => ({ where: address, name: "", domain: "", area_id: null })) };
    this.importDraft = null;
    this.render();
    this.shadowRoot.querySelector("#discovery-form input")?.focus();
  }

  async verifyDiscovery() {
    const draft = this.discoveryDraft;
    if (!draft || this.busy || this.loading) return;
    if (!this.data || draft.entry_id !== this.data.entry_id || draft.revision !== this.data.revision) {
      this.error = "Configurazione cambiata. Ricarica e seleziona nuovamente i dispositivi.";
      this.render();
      return;
    }
    const devices = draft.devices.map(d => ({ ...d, name: d.name.trim(), area_id: d.area_id || null }));
    if (devices.some(d => !d.name || !["light", "switch", "dimmer"].includes(d.domain))) {
      this.error = "Inserisci il nome e scegli il tipo per ogni dispositivo.";
      this.render();
      return;
    }
    await this.previewImport(devices, "discovery");
  }

  async scanDevices() {
    if (this.busy || this.loading || !this.data?.connected) return;
    const entryId = this.data.entry_id;
    this.busy = true;
    this.scanning = true;
    this.scanId = Date.now();
    this.scanCancelling = false;
    this.error = "";
    this.notice = "";
    this.render();
    try {
      const result = await this._hass.callWS({ type: "myhomeserver1/scan", entry_id: entryId, scan_id: this.scanId });
      this.scanning = false;
      await this.load(entryId);
      const outcomes = {
        complete: "Ricerca completata.",
        nack: "Ricerca rifiutata dal gateway.",
        timeout: "Tempo di risposta scaduto.",
        offline: "Gateway non disponibile.",
        cancelled: "Ricerca annullata.",
        incomplete: "Ricerca interrotta. Risultati parziali.",
      };
      const count = key => Number.isSafeInteger(result[key]) && result[key] >= 0 ? result[key] : 0;
      this.notice = () => this.t(outcomes[result.status] || "Ricerca terminata con esito sconosciuto.") + " " +
        this.t("Risposte: {responses}, nuovi: {added}, già configurati: {configured}, ignorati: {ignored}. I dispositivi senza risposta potrebbero essere presenti.", { responses: count("responded"), added: count("added"), configured: count("configured"), ignored: count("ignored") });
    } catch (error) {
      this.error = this.message(error);
    } finally {
      this.scanning = false;
      this.scanCancelling = false;
      this.busy = false;
      this.render();
    }
  }

  async cancelScan() {
    if (!this.scanning || this.scanCancelling || !this.data) return;
    const entryId = this.data.entry_id;
    this.scanCancelling = true;
    this.render();
    try {
      await this._hass.callWS({ type: "myhomeserver1/scan_cancel", entry_id: entryId, scan_id: this.scanId });
    } catch (error) {
      this.error = this.message(error);
      this.scanCancelling = false;
      this.render();
    }
  }

  async setDiscoveryIgnored(who, where, ignored) {
    if (this.busy || this.loading || !this.data) return;
    const entryId = this.data.entry_id;
    this.busy = true;
    this.notice = "";
    this.error = "";
    this.render();
    try {
      await this._hass.callWS({ type: "myhomeserver1/discovery_ignore", entry_id: entryId, who, where, ignored });
      await this.load(entryId);
      if (!this.error) this.notice = ignored ? "Indirizzo ignorato." : "Indirizzo ripristinato.";
    } catch (error) {
      this.error = this.message(error);
    } finally {
      this.busy = false;
      this.render();
      this.shadowRoot.querySelector("#show-ignored")?.focus();
    }
  }

  connectedCallback() {
    // HA can assign properties before the asynchronous module defines this element.
    // Replay them through the setters so own properties never shadow future updates.
    for (const key of ["panel", "narrow", "hass"]) {
      if (!Object.hasOwn(this, key)) continue;
      const value = this[key];
      delete this[key];
      this[key] = value;
    }
    this.startDiagnosticsLive();
    this.startDiscoveryLive();
  }

  disconnectedCallback() { clearTimeout(this.groupPoll); this.stopDiscoveryLive(); this.stopDiagnosticsLive(); this.closeMonitor(); }

  stopDiscoveryLive() {
    clearTimeout(this.discoverySession?.timer);
    this.discoverySession = null;
  }

  startDiscoveryLive() {
    if (this.discoverySession || this.view !== "discovery" || !this.isConnected ||
        !this.data || this.loading || !this._hass || this._hass.connected === false) return;
    const session = this.discoverySession = {};
    const entryId = this.data.entry_id;
    const poll = async () => {
      try {
        if (this.busy || this.loading || this.scanning) return;
        const result = await this._hass.callWS({type: "myhomeserver1/get", entry_id: entryId});
        if (session !== this.discoverySession || this.busy || this.loading || this.scanning ||
            result.entry_id !== entryId || this.data.entry_id !== entryId) return;
        const root = this.shadowRoot;
        const panel = root.querySelector(".discovery-panel");
        if (!panel) return;
        const error = panel.querySelector(".discovery-error");
        error.hidden = true;
        if (result.groups && !this.groupDraft && !this.groupReview &&
            JSON.stringify(this.data.groups) !== JSON.stringify(result.groups)) {
          this.data.groups = result.groups;
          const previous = root.querySelector(".group-panel");
          if (previous) {
            const expanded = [...previous.querySelectorAll("details[open]")].map(d => d.closest("article")?.dataset.address);
            previous.outerHTML = this.groupSection(true);
            for (const d of root.querySelectorAll(".group-panel article details"))
              d.open = expanded.includes(d.closest("article").dataset.address);
            this.bindGroups(root);
          }
        }
        const changed = this.data.connected !== result.connected ||
          this.data.discovery_writable !== result.discovery_writable ||
          JSON.stringify(this.data.discovered) !== JSON.stringify(result.discovered);
        if (!changed) return;
        // Keep the configuration revision and unsaved editors intact.
        this.data.connected = result.connected;
        this.data.discovered = result.discovered;
        this.data.discovery_writable = result.discovery_writable;
        const available = new Set((result.discovered || []).filter(d => !d.ignored).map(d => d.where));
        for (const where of this.discoverySelection) {
          if (!available.has(where)) this.discoverySelection.delete(where);
        }
        const gateway = root.querySelector(".gateway-status");
        gateway.textContent = this.gatewayStatus();
        gateway.classList.toggle("connected", Boolean(result.connected));
        const focus = root.activeElement;
        const template = document.createElement("template");
        template.innerHTML = this.discoveryView();
        const next = template.content.firstElementChild;
        this.bindDiscoveryPanel(next);
        panel.replaceWith(next);
        if (focus && panel.contains(focus)) {
          const target = [...next.querySelectorAll("button,input")].find(el =>
            el.id === focus.id && JSON.stringify(el.dataset) === JSON.stringify(focus.dataset));
          target?.focus({preventScroll: true});
        }
      } catch {
        if (session === this.discoverySession) {
          const error = this.shadowRoot.querySelector(".discovery-error");
          if (error) error.hidden = false;
        }
      } finally {
        if (session === this.discoverySession) session.timer = setTimeout(poll, 3000);
      }
    };
    poll();
  }

  stopDiagnosticsLive() {
    clearTimeout(this.liveTimer);
    this.liveTimer = null;
    this.liveGeneration++;
    this.liveRunning = false;
    this.liveError = "";
  }

  startDiagnosticsLive() {
    if (this.liveRunning || !this.isConnected || this.view !== "diagnostics" || !this.data || this.loading || !this._hass || this._hass.connected === false) return;
    this.liveRunning = true;
    const generation = this.liveGeneration;
    const entryId = this.data.entry_id;
    const poll = async () => {
      try {
        const result = await this._hass.callWS({type:"myhomeserver1/diagnostics_live", entry_id:entryId});
        if (generation !== this.liveGeneration || this.data?.entry_id !== entryId) return;
        this.data.diagnostics = result.diagnostics;
        this.data.connected = result.connected;
        this.liveError = "";
        this.updateDiagnosticsDisplay();
      } catch (_) {
        if (generation !== this.liveGeneration || this.data?.entry_id !== entryId) return;
        this.liveError = "Aggiornamento diagnostica non riuscito. Nuovo tentativo in corso.";
        this.updateDiagnosticsDisplay();
      } finally {
        if (generation === this.liveGeneration) this.liveTimer = setTimeout(poll, 1000);
      }
    };
    poll();
  }

  async closeMonitor() {
    clearTimeout(this.monitorTimer);
    this.monitorGeneration++;
    const session = this.monitor;
    const entryId = this.data?.entry_id;
    this.monitor = null;
    this.monitorEvents = [];
    this.monitorVisible = [];
    this.monitorAfter = 0;
    this.monitorPaused = false;
    if (session?.session_id && entryId && this._hass) {
      try { await this._hass.callWS({type:"myhomeserver1/monitor", entry_id:entryId, action:"clear", minutes:this.monitorDuration, session_id:session.session_id, after:0}); }
      catch (_) { /* Session expires on the server. */ }
    }
  }

  async monitorAction(action) {
    if (!this.data) return;
    if (this.monitorRequest) {
      if (action === "stop") this.monitorStopPending = true;
      return;
    }
    if (action !== "start" && !this.monitor?.session_id) return;
    this.monitorRequest = true;
    const entryId = this.data.entry_id;
    if (action === "start" && this.monitor?.session_id) {
      const closing = this.closeMonitor();
      const closeGeneration = this.monitorGeneration;
      await closing;
      if (closeGeneration !== this.monitorGeneration || this.view !== "diagnostics" || this.data?.entry_id !== entryId) {
        this.monitorRequest = false;
        return;
      }
    }
    if (action === "stop" || action === "clear") clearTimeout(this.monitorTimer);
    const generation = this.monitorGeneration;
    try {
      const result = await this._hass.callWS({type:"myhomeserver1/monitor", entry_id:entryId, action,
        minutes:this.monitorDuration, session_id:action === "start" ? "" : this.monitor.session_id, after:action === "start" ? 0 : this.monitorAfter});
      if (generation !== this.monitorGeneration || this.view !== "diagnostics" || this.data?.entry_id !== entryId) {
        if (action === "start" && result.session_id) this._hass.callWS({type:"myhomeserver1/monitor",entry_id:entryId,action:"clear",minutes:this.monitorDuration,session_id:result.session_id,after:0}).catch(() => {});
        return;
      }
      if (action === "start" || action === "clear") { this.monitorEvents = []; this.monitorAfter = 0; }
      this.monitor = action === "clear" ? null : result;
      if (action === "clear") this.monitorPaused = false;
      if (action !== "clear" && !result.active) this.monitorPaused = false;
      for (const event of result.events || []) {
        if (Number.isSafeInteger(event.seq) && event.seq > this.monitorAfter) {
          this.monitorEvents.push(event); this.monitorAfter = event.seq;
        }
      }
      this.monitorEvents = this.monitorEvents.slice(-500);
      if (!this.monitorPaused) this.monitorVisible = [...this.monitorEvents];
      this.error = "";
      if (result.active) {
        clearTimeout(this.monitorTimer);
        this.monitorTimer = setTimeout(() => this.monitorAction("poll"), 1000);
      }
    } catch (error) {
      if (generation === this.monitorGeneration) {
        this.error = this.message(error);
        clearTimeout(this.monitorTimer);
        if (this.monitor) this.monitor.active = false;
        this.monitorPaused = false;
        this.monitorVisible = [...this.monitorEvents];
        if (action === "clear") { this.monitor = null; this.monitorEvents = []; this.monitorVisible = []; this.monitorAfter = 0; }
      }
    } finally {
      this.monitorRequest = false;
      if (generation === this.monitorGeneration && this.view === "diagnostics") {
        if (action === "poll") this.updateMonitorDisplay();
        else this.render();
      }
      if (this.monitorStopPending) {
        this.monitorStopPending = false;
        clearTimeout(this.monitorTimer);
        if (this.monitor?.active) this.monitorAction("stop");
      }
    }
  }

  monitorView() {
    const m = this.monitor;
    const rows = this.monitorVisible.filter(e =>
      (!this.monitorWhere || String(e.where || "") === this.monitorWhere.trim()) &&
      (!this.monitorKind || e.kind === this.monitorKind));
    const details = [...rows].reverse().map(e => `<details data-monitor-seq="${escapeHtml(e.seq)}"><summary><time>${escapeHtml(new Date(e.ts * 1000).toLocaleTimeString(this.locale))}</time> · ${escapeHtml(e.where || "—")} ${escapeHtml(this.data.devices.find(d => d.where === e.where)?.name || "")} · ${escapeHtml(({event:this.t("Evento bus"),response:this.t("Risposta"),command:this.t("Comando"),error:this.t("Errore"),connection:this.t("Connessione")})[e.kind] || e.kind)} · ${escapeHtml(this.backend(e.detail))}</summary><p>${escapeHtml(e.channel)} · ${escapeHtml(e.direction)}</p><code>${escapeHtml(e.frame || this.t("Telegramma non disponibile"))}</code></details>`).join("");
    const status = !m ? this.t("Monitor fermo") : m.active ? (this.monitorPaused ? this.t("Vista in pausa") : this.t("In ascolto")) + " · " + this.numbers.format(Math.ceil(m.remaining_seconds || 0)) + " s" : this.t("Raccolta ferma");
    return `<section class="panel monitor-panel"><p id="monitor-error" class="error" role="alert">${escapeHtml(this.display(this.error))}</p><div class="panel-head"><h2>${escapeHtml(this.t("Monitor del bus"))}</h2><span id="monitor-status" role="status">${escapeHtml(status)}</span></div><p>${escapeHtml(this.t("Solo lettura. Apri una riga per vedere il telegramma."))}</p><div class="monitor-tools">
      <label>${escapeHtml(this.t("Indirizzo WHERE"))}<input id="monitor-where" maxlength="44" value="${escapeHtml(this.monitorWhere)}"></label>
      <label>${escapeHtml(this.t("Tipo"))}<select id="monitor-kind"><option value="">${escapeHtml(this.t("Tutti"))}</option>${Object.entries({event:this.t("Evento bus"),response:this.t("Risposta"),command:this.t("Comando"),error:this.t("Errore"),connection:this.t("Connessione")}).map(([v,n])=>`<option value="${v}" ${this.monitorKind===v?"selected":""}>${escapeHtml(n)}</option>`).join("")}</select></label>
      <label>${escapeHtml(this.t("Durata"))}<select id="monitor-duration" ${m?.active || this.monitorRequest ? "disabled" : ""}>${[15,30,60].map(n=>`<option value="${n}" ${n===this.monitorDuration?"selected":""}>${escapeHtml(this.t(n === 15 ? "15 minuti" : n === 30 ? "30 minuti" : "60 minuti"))}</option>`).join("")}</select></label>
      <button class="${m?.active ? "" : "primary"}" data-monitor="${m?.active ? "stop" : "start"}" ${this.monitorRequest && !m?.active ? "disabled" : ""}>${escapeHtml(m?.active ? this.t("Ferma") : this.t("Avvia"))}</button>
      <button data-monitor="pause" ${!m?.active ? "disabled" : ""}>${escapeHtml(this.monitorPaused ? this.t("Riprendi vista") : this.t("Pausa vista"))}</button>
      <button data-monitor="clear" ${!m || this.monitorRequest ? "disabled" : ""}>${escapeHtml(this.t("Svuota"))}</button><button data-monitor="export" ${!m ? "disabled" : ""}>${escapeHtml(this.t("Esporta sessione"))}</button></div>
      <p id="monitor-count">${escapeHtml(this.t("{shown} visualizzati · {kept} conservati · {lost} persi", { shown: rows.length, kept: this.monitorEvents.length, lost: m?.dropped || 0 }))}</p><div id="monitor-events">${details || `<p>${escapeHtml(this.t("Nessun evento corrisponde ai filtri."))}</p>`}</div><p>${escapeHtml(this.t("La pausa ferma solo la vista. L’esportazione include le ultime 500 righe, indipendentemente dai filtri."))}</p></section>`;
  }

  updateMonitorDisplay() {
    const current = this.shadowRoot.querySelector(".monitor-panel");
    if (!current) return;
    const temp = document.createElement("div");
    temp.innerHTML = this.monitorView();
    const fresh = temp.querySelector(".monitor-panel");
    for (const selector of ["#monitor-status", "#monitor-count", "#monitor-error"]) {
      const target = current.querySelector(selector);
      if (target) target.textContent = fresh.querySelector(selector).textContent;
    }
    const target = current.querySelector("#monitor-events");
    if (target) {
      const scroll = target.scrollTop;
      const open = new Set([...target.querySelectorAll("details[open]")].map(e => e.dataset.monitorSeq));
      const focusedSeq = this.shadowRoot.activeElement?.closest("#monitor-events details")?.dataset.monitorSeq;
      const content = fresh.querySelector("#monitor-events").innerHTML;
      if (target.dataset.content !== content) {
        target.innerHTML = content;
        target.dataset.content = content;
        target.querySelectorAll("details").forEach(e => { e.open = open.has(e.dataset.monitorSeq); });
        if (focusedSeq) [...target.querySelectorAll("details")].find(e => e.dataset.monitorSeq === focusedSeq)?.querySelector("summary")?.focus({preventScroll:true});
        target.scrollTop = scroll;
      }
    }
    const oldAction = current.querySelector('[data-monitor="stop"], [data-monitor="start"]');
    const newAction = fresh.querySelector('[data-monitor="stop"], [data-monitor="start"]');
    if (oldAction && newAction) {
      oldAction.dataset.monitor = newAction.dataset.monitor;
      oldAction.textContent = newAction.textContent;
      oldAction.disabled = newAction.disabled;
      oldAction.className = newAction.className;
    }
    const pause = current.querySelector('[data-monitor="pause"]');
    if (pause) {
      pause.textContent = this.monitorPaused ? this.t("Riprendi vista") : this.t("Pausa vista");
      pause.disabled = !this.monitor?.active;
    }
    const duration = current.querySelector("#monitor-duration");
    if (duration) duration.disabled = Boolean(this.monitor?.active || this.monitorRequest);
  }

  updateDiagnosticsDisplay() {
    const cards = this.shadowRoot.querySelector("#monitor-cards");
    if (cards) cards.innerHTML = this.monitorCards();
    const connection = this.shadowRoot.querySelector("#monitor-connection");
    if (connection) {
      const tempDiagnostics = document.createElement("div");
      tempDiagnostics.innerHTML = this.diagnosticsView();
      connection.innerHTML = tempDiagnostics.querySelector("#monitor-connection").innerHTML;
    }
    const gateway = this.shadowRoot.querySelector(".gateway-status");
    if (gateway) {
      gateway.textContent = this.gatewayStatus();
      gateway.classList.toggle("connected", Boolean(this.data.connected));
    }
    const error = this.shadowRoot.querySelector("#live-error");
    if (error) error.textContent = this.display(this.liveError);
  }

  gatewayStatus() {
    return this.data.connected ? this.t("Gateway connesso") : this.t("Gateway non connesso");
  }

  monitorCards() {
    const d = this.data.diagnostics || {};
    const c = d.counters || {};
    const cmdLabel = d.connections?.cmd ? this.t("Connesso") :
      d.cmd_status === "idle" ? this.t("Inattivo") :
      d.cmd_status === "error" ? this.t("Errore di connessione") : this.t("Non connesso");
    const anomaly = (c.nack || 0) + (c.timeout || 0) + (c.uncertain || 0);
    return `<article>EVT <b>${escapeHtml(d.connections?.evt ? this.t("Connesso") : this.t("Non connesso"))}</b><small>${escapeHtml(this.t("Riconnessioni {count}", { count: c.evt_reconnections ?? 0 }))}</small></article>
      <article>CMD <b>${escapeHtml(cmdLabel)}</b><small>${escapeHtml(this.t("Riconnessioni {count}", { count: c.cmd_reconnections ?? 0 }))} · ${escapeHtml(this.t("Errori {count}", { count: c.cmd_errors ?? 0 }))}</small><small>${escapeHtml(this.t("Chiusure senza richieste in attesa {count}", { count: c.cmd_idle_closes ?? 0 }))}</small></article>
      <article>${escapeHtml(this.t("Risposta media"))} <b>${d.response_mean_ms == null ? "—" : escapeHtml(this.numbers.format(d.response_mean_ms)) + " ms"}</b></article>
      <article>${escapeHtml(this.t("Anomalie"))} <b>${escapeHtml(this.numbers.format(anomaly))}</b><small>${escapeHtml(this.t("NACK, timeout ed esiti incerti"))}</small></article>`;
  }

  diagnosticsView() {
    const log = this.data.logging || {};
    const diag = this.data.diagnostics || {};
    const counters = diag.counters || {};
    return `<p id="live-error" class="error" role="status">${escapeHtml(this.display(this.liveError))}</p><div class="stats monitor-cards" id="monitor-cards">${this.monitorCards()}</div>` + this.monitorView() + `<div class="grid"><form class="panel" id="log-form"><div class="panel-head"><h2>${escapeHtml(this.t("Log per SSH"))}</h2><button type="button" data-action="refresh">${escapeHtml(this.t("Aggiorna"))}</button></div><p>${escapeHtml(this.t("Livello attuale"))} <strong>${escapeHtml(log.level === "protocol" ? this.t("Protocollo") : log.level === "detailed" ? this.t("Dettagliato") : this.t("Normale"))}</strong> · ${escapeHtml(this.t("tempo residuo {duration}", { duration: this.numbers.format(Math.ceil((log.remaining_seconds || 0) / 60)) + " min" }))}</p>
      <label>${escapeHtml(this.t("Livello"))}<select name="level"><option value="normal">${escapeHtml(this.t("Normale"))}</option><option value="detailed" ${log.level === "detailed" ? "selected" : ""}>${escapeHtml(this.t("Dettagliato"))}</option><option value="protocol" ${log.level === "protocol" ? "selected" : ""}>${escapeHtml(this.t("Protocollo"))}</option></select></label>
      <label>${escapeHtml(this.t("Durata"))}<select name="minutes"><option value="15">${escapeHtml(this.t("15 minuti"))}</option><option value="30">${escapeHtml(this.t("30 minuti"))}</option><option value="60">${escapeHtml(this.t("60 minuti"))}</option></select></label>
      <label>${escapeHtml(this.t("Dispositivo"))}<select name="where"><option value="">${escapeHtml(this.t("Tutti i dispositivi"))}</option>${this.data.devices.map((item) => `<option value="${escapeHtml(item.where)}" ${item.where === log.where ? "selected" : ""}>${escapeHtml(item.name)} · ${escapeHtml(item.where)}</option>`).join("")}</select></label>
      <button class="primary" ${this.busy ? "disabled" : ""}>${escapeHtml(this.t("Applica"))}</button></form>
      <section class="panel" id="monitor-connection"><h2>${escapeHtml(this.t("Connessione"))}</h2><p>${escapeHtml(this.gatewayStatus())}</p><div class="metric">${escapeHtml(this.t("Richieste"))} <strong>${escapeHtml(this.numbers.format(counters.requests ?? 0))}</strong></div><div class="metric">ACK <strong>${escapeHtml(this.numbers.format(counters.ack ?? 0))}</strong></div><div class="metric">NACK <strong>${escapeHtml(this.numbers.format(counters.nack ?? 0))}</strong></div><div class="metric">${escapeHtml(this.t("Timeout"))} <strong>${escapeHtml(this.numbers.format(counters.timeout ?? 0))}</strong></div><div class="metric">${escapeHtml(this.t("Risposta media"))} <strong>${diag.response_mean_ms == null ? "—" : escapeHtml(this.numbers.format(diag.response_mean_ms)) + " ms"}</strong></div></section></div>`;
  }

  renderPreservingGatewayForm() {
    const form = this.shadowRoot.querySelector("#gateway-form");
    const fields = ["host", "port", "password", "export_folder"];
    const values = form && Object.fromEntries(fields.map(name => [name, form.elements[name].value]));
    const focused = fields.find(name => form?.elements[name] === this.shadowRoot.activeElement);
    const selection = focused && [form.elements[focused].selectionStart, form.elements[focused].selectionEnd];
    this.render();
    const nextForm = this.shadowRoot.querySelector("#gateway-form");
    if (!values || !nextForm) return;
    fields.forEach(name => { nextForm.elements[name].value = values[name]; });
    if (focused) {
      const input = nextForm.elements[focused];
      input.focus();
      if (selection[0] !== null && selection[1] !== null) input.setSelectionRange(...selection);
    }
  }

  async discoverGateways(active, full = false) {
    if (this.busy || this.loading || this.gatewayDiscovering || !this.data) return;
    const entryId = this.data.entry_id;
    const form = this.shadowRoot.querySelector("#gateway-form");
    if (form) this.gatewayDraft = {...this.data.gateway, host: form.elements.host.value, port: form.elements.port.value, export_folder: form.elements.export_folder.value};
    this.gatewayDiscovering = true; this.renderPreservingGatewayForm();
    try {
      const result = await this._hass.callWS({type:"myhomeserver1/gateway_discovery", entry_id:entryId, active, ...(full ? {full} : {})});
      if (this.data?.entry_id !== entryId) return;
      this.gatewayCandidates = result.candidates || [];
      if (active) this.notice = this.gatewayCandidates.length ? "Seleziona un gateway e verifica le credenziali." : "Nessun gateway rilevato. Puoi inserire i dati manualmente.";
      this.error = "";
    } catch (error) { if (active) this.error = this.message(error); }
    finally { this.gatewayDiscovering = false; this.renderPreservingGatewayForm(); }
  }

  settingsView() {
    const gateway = this.gatewayDraft || this.data.gateway || {};
    return `<div class="grid"><section class="panel"><h2>${escapeHtml(this.t("Ricerca gateway"))}</h2><p>${escapeHtml(this.t("Rileva i gateway nella rete locale. Ogni candidato va verificato con la password OpenWebNet."))}</p><button type="button" data-action="discover-gateways" ${this.busy || this.gatewayDiscovering ? "disabled" : ""}>${escapeHtml(this.gatewayDiscovering ? this.t("Ricerca in corso…") : this.t("Cerca gateway"))}</button>${this.gatewayCandidates.map((candidate,index) => `<p><button type="button" data-gateway-candidate="${index}" ${this.busy || this.gatewayDiscovering ? "disabled" : ""}>${escapeHtml(candidate.name)} — ${escapeHtml(candidate.host)} (${escapeHtml(candidate.source === 'mdns' ? 'mDNS' : candidate.source)})</button></p>`).join("")}</section><form class="panel" id="gateway-form"><h2>${escapeHtml(this.t("Connessione al gateway"))}</h2>${this.data.setup_pending ? `<p>${escapeHtml(this.t("Completa la prima configurazione per attivare i dispositivi."))}</p>` : ""}
      <label>${escapeHtml(this.t("Host o indirizzo IP"))}<input name="host" required maxlength="253" value="${escapeHtml(gateway.host)}"></label>
      <label>${escapeHtml(this.t("Porta OpenWebNet"))}<input type="number" name="port" required min="1" max="65535" value="${escapeHtml(gateway.port || 20000)}"></label>
      <label>${escapeHtml(this.t("Password OpenWebNet"))}<input type="password" name="password" autocomplete="new-password" placeholder="${escapeHtml(gateway.password_configured ? this.t("Reinserisci se cambi host o porta") : this.t("Inserisci la password"))}"></label>
      <label>${escapeHtml(this.t("Cartella esportazioni dentro /config/myhome_exports/"))}<input name="export_folder" required value="${escapeHtml(gateway.export_folder || "myhomeserver1")}"></label>
      <p>${escapeHtml(this.t("La configurazione corrente è salvata nello storage di Home Assistant."))}</p>
      <div class="actions"><button type="button" data-action="verify-gateway" ${this.busy || this.gatewayDiscovering ? "disabled" : ""}>${escapeHtml(this.t("Verifica connessione"))}</button><button type="reset">${escapeHtml(this.t("Annulla"))}</button><button class="primary" ${this.busy || this.gatewayDiscovering ? "disabled" : ""}>${escapeHtml(this.t("Salva"))}</button></div></form></div>`;
  }

  async previewImport(devices, source = "file") {
    if (this.busy || this.loading) return;
    this.busy = true;
    try {
      const { entry_id, revision } = this.data;
      const result = await this._hass.callWS({ type: "myhomeserver1/preview", entry_id, revision, devices });
      if (source === "discovery" && this.discoveryDraft) this.discoveryDraft.changed = false;
      this.importDraft = { entry_id, revision, devices, results: result.results, completed: false, source };
      this.error = "";
    } catch (error) {
      this.error = this.message(error);
    } finally {
      this.busy = false;
      this.render();
    }
  }

  async commitImport() {
    const draft = this.importDraft;
    if (!draft || this.busy || this.loading || draft.entry_id !== this.data.entry_id || draft.revision !== this.data.revision) return;
    if (draft.source === "discovery" && (!this.discoveryDraft ||
      JSON.stringify(draft.devices) !== JSON.stringify(this.discoveryDraft.devices.map(d => ({ ...d, name: d.name.trim(), area_id: d.area_id || null }))))) {
      this.importDraft = null;
      this.error = "I dati sono cambiati. Ripeti la verifica.";
      this.render();
      return;
    }
    this.busy = true;
    this.render();
    try {
      const accepted = draft.results.filter(item => ["on", "off", "verified"].includes(item.status));
      const devices = accepted.map(item => draft.devices[item.index]);
      if (!devices.length) throw new Error("Nessun dispositivo verificato da importare.");
      const result = await this._hass.callWS({ type: "myhomeserver1/import", entry_id: draft.entry_id, revision: draft.revision, devices });
      const results = [...draft.results];
      for (const item of result.results) {
        const original = accepted[item.index];
        if (original) results[original.index] = { ...item, index: original.index };
      }
      this.importDraft = { ...draft, results, completed: true };
      if (result.saved) {
        await this.load(draft.entry_id);
        if (draft.source === "discovery") {
          this.discoveryDraft = null;
          this.discoverySelection.clear();
        }
      }
      this.notice = result.saved ? (result.reloaded ? "Importazione completata." : "Salvato, ma ricaricamento non riuscito.") : "Nessun dispositivo importato.";
      this.error = "";
    } catch (error) {
      this.error = this.message(error);
    } finally {
      this.busy = false;
      this.render();
    }
  }

  importView() {
    if (!this.importDraft) return "";
    const valid = this.importDraft.results.filter(item => ["on", "off", "verified"].includes(item.status)).length;
    const skipped = this.importDraft.results.filter(item => item.status === "skipped").length;
    const failed = this.importDraft.results.length - valid - skipped;
    const rows = this.importDraft.results.map(item => {
      const device = this.importDraft.devices[item.index] || {};
      const label = ["on", "off", "verified"].includes(item.status) ? this.t("Verificato") : item.status === "skipped" ? this.t("Saltato") : this.t("Non verificato");
      return `<li>${escapeHtml(this.t("Riga {number}", { number: Number(item.index) + 1 }))} · ${escapeHtml(device.name || this.t("Senza nome"))} · ${escapeHtml(item.where)} · ${escapeHtml(label)} · ${escapeHtml(this.backend(item.reason))}</li>`;
    }).join("");
    return `<section class="panel import-preview" aria-live="polite"><h2>${escapeHtml(this.importDraft.source === "discovery" ? this.t("Verifica dispositivi scoperti") : this.t("Esito della verifica"))}</h2><p>${escapeHtml(this.t("{valid} verificati · {skipped} saltati · {failed} non verificati. I dispositivi esistenti vengono conservati.", { valid, skipped, failed }))}</p><ul>${rows}</ul><div class="actions"><button data-action="close-import">${escapeHtml(this.t("Chiudi"))}</button>${this.importDraft.completed || !valid ? "" : `<button class="primary" data-action="commit-import" ${this.busy || this.loading ? "disabled" : ""}>${escapeHtml(this.importDraft.source === "discovery" ? this.t("Aggiungi i verificati") : this.t("Importa i verificati"))}</button>`}</div></section>`;
  }

  async gatewayAction(form, save) {
    if (!form.reportValidity()) return;
    if (this.busy || this.loading || this.gatewayDiscovering) return;
    const values = new FormData(form);
    const passwordInput = form.querySelector('[name="password"]');
    const payload = {
      type: "myhomeserver1/gateway",
      entry_id: this.data.entry_id,
      host: String(values.get("host")).trim(),
      port: Number(values.get("port")),
      password: String(values.get("password")),
      export_folder: String(values.get("export_folder")).trim(),
      save,
    };
    passwordInput.value = "";
    this.gatewayDraft = { ...this.data.gateway, host: payload.host, port: payload.port, export_folder: payload.export_folder };
    this.busy = true;
    try {
      await this._hass.callWS(payload);
      if (save) {
        this.gatewayDraft = null;
        await this.load(this.data.entry_id);
      }
      const remindPassword = !save && Boolean(values.get("password"));
      this.notice = save ? "Connessione salvata." : () => this.t("Connessione verificata.") + (remindPassword ? " " + this.t("Reinserisci la nuova password per salvarla.") : "");
      this.error = "";
    } catch (error) {
      this.error = this.message(error);
    } finally {
      payload.password = "";
      this.busy = false;
      this.render();
    }
  }

  editor() {
    if (!this.editing) return "";
    const device = this.editing.device;
    const advanced = `<label>${escapeHtml(this.t("Tipo"))}<select name="domain"><option value="light" ${device.domain === "light" ? "selected" : ""}>${escapeHtml(this.t("Luce"))}</option><option value="cover_position" ${device.domain === "cover_position" ? "selected" : ""}>${escapeHtml(this.t("Tapparella evoluta"))}</option><option value="cover" ${device.domain === "cover" ? "selected" : ""}>${escapeHtml(this.t("Tapparella"))}</option><option value="dimmer" ${device.domain === "dimmer" ? "selected" : ""}>${escapeHtml(this.t("Dimmer"))}</option><option value="switch" ${device.domain === "switch" ? "selected" : ""}>${escapeHtml(this.t("Interruttore"))}</option></select></label>
      <label>${escapeHtml(this.t("Indirizzo WHERE"))}<input name="where" required value="${escapeHtml(device.where)}"></label>`;
    return `<dialog aria-labelledby="edit-title"><form id="edit-form"><h2 id="edit-title">${escapeHtml(this.editing.original ? this.t("Modifica dispositivo") : this.t("Aggiungi dispositivo"))}</h2>
      ${this.editing.original ? `<p class="device-identity"><strong>${escapeHtml(device.name)}</strong><br>${escapeHtml(device.domain === "cover_position" ? this.t("Tapparella evoluta") : device.domain === "cover" ? this.t("Tapparella") : device.domain === "dimmer" ? this.t("Dimmer") : device.domain === "light" ? this.t("Luce") : this.t("Interruttore"))} · ${escapeHtml(this.t("Indirizzo {where}", { where: String(device.where) }))}</p>` : ""}
      <label>${escapeHtml(this.t("Nome dispositivo"))}<input name="name" required maxlength="100" value="${escapeHtml(device.name)}" aria-describedby="edit-error"></label>
      ${this.editing.original && this.data.groups?.rows.some(g => this.visibleGroup(g) && g.members.includes(this.editing.original)) ?
        `<p>${escapeHtml(this.t("Gruppi"))} · ${escapeHtml(this.data.groups.rows.filter(g => this.visibleGroup(g) && g.members.includes(this.editing.original)).map(g => g.name).join(", "))}</p>` : ""}
      <label>${escapeHtml(this.t("Area"))}<select name="area_id">${this.areaOptions(device.area_id)}</select></label>
      ${this.editing.original ? `<details><summary>${escapeHtml(this.t("Impostazioni avanzate"))}</summary>${advanced}</details>` : advanced}
      <p class="error" role="alert" id="edit-error">${escapeHtml(this.display(this.editError))}</p>
      <div class="actions">${this.editing.original ? `<button type="button" data-action="delete">${escapeHtml(this.t("Elimina"))}</button>` : ""}<button type="button" data-action="cancel">${escapeHtml(this.t("Annulla"))}</button><button class="primary" ${this.busy ? "disabled" : ""}>${escapeHtml(this.t("Salva modifiche"))}</button></div></form></dialog>`;
  }

  render() {
    this.lang = this.locale;
    if (this.data?.setup_pending) this.view = "settings";
    const root = this.shadowRoot;
    const sameDevices = this.view === "devices" && this.data && this.renderedView === this.view &&
      this.renderedEntry === this.data.entry_id && this.renderedGeneration === this.entryGeneration;
    const active = sameDevices ? root.activeElement : null;
    let focusSelector = null;
    if (active && !this.editing) {
      if (active.id && ["search", "type", "availability", "area", "sort"].includes(active.id)) focusSelector = `#${active.id}`;
      else if (active.hasAttribute("data-availability-filter")) focusSelector = `[data-availability-filter="${active.dataset.availabilityFilter}"]`;
      else if (active.matches(".transfer summary")) focusSelector = ".transfer summary";
      else if (active.closest(".transfer-menu") && active.dataset.action) focusSelector = `[data-action="${active.dataset.action}"]`;
    }
    const selection = active?.id === "search" ? [active.selectionStart, active.selectionEnd, active.selectionDirection] : null;
    const transferOpen = sameDevices && root.querySelector(".transfer")?.open;
    this.renderedView = this.view;
    this.renderedEntry = this.data?.entry_id;
    this.renderedGeneration = this.entryGeneration;
    this.filteredAddresses = this.view === "devices" && this.data && this.availability ? this.data.devices.filter(device =>
      (this.availability === "available") === (this.statusKey(device) !== "unavailable")
    ).map(device => device.where).join(",") : null;
    const oldLog = root.querySelector("#log-form");
    const logDraft = oldLog ? Object.fromEntries([...oldLog.querySelectorAll("select")].map(e => [e.name, e.value])) : null;
    const monitorFocused = root.activeElement?.id === "monitor-where";
    const monitorCursor = monitorFocused ? root.activeElement.selectionStart : null;
    const openMonitorRows = new Set([...root.querySelectorAll("#monitor-events details[open]")].map(e => e.dataset.monitorSeq));
    root.innerHTML = `<style>
      .room-device[role=button],.room-head[role=button]{cursor:pointer}.room-device[role=button]:focus-visible,.room-head[role=button]:focus-visible{outline:3px solid #1458b8;outline-offset:-3px}.room-device.selected-row,.room-head.room-selected{background:var(--secondary-background-color,#e8f5f8)}.room-head .selection-label{margin-left:auto;font-weight:700;color:var(--primary-color,#1768de)}.selection-bar{position:fixed;z-index:4;bottom:20px;left:50%;transform:translateX(-50%);width:min(650px,calc(100% - 24px));display:flex;align-items:center;gap:12px;flex-wrap:wrap;padding:12px;background:#173e4a;color:white;border-radius:12px;box-shadow:0 12px 35px #0005}.selection-bar strong,.selection-bar small,.bulk-review small{display:block}.selection-bar .primary{margin-left:auto}.bulk-review{max-height:40vh;overflow:auto;border:1px solid var(--divider-color,#ddd);border-radius:8px}.bulk-review>div{display:flex;justify-content:space-between;align-items:center;gap:10px;padding:8px;border-bottom:1px solid var(--divider-color,#ddd)}.bulk-undo{position:fixed;bottom:100px;left:50%;transform:translateX(-50%);padding:10px;background:#173e4a;color:white;border-radius:8px;z-index:5}
      .pill[data-status="on"]{background:#d7f0dc;color:#165c26}.pill[data-status="off"]{background:#dce7f1;color:#294a66}.pill[data-status="unavailable"]{background:#fff0d4;color:#744600}
      .stats.monitor-cards{grid-template-columns:repeat(4,minmax(0,1fr))}.monitor-cards b,.monitor-cards small{display:block}.monitor-cards b{font-size:19px;margin-top:6px}.monitor-cards small{color:var(--secondary-text-color,#526672)}@media(max-width:960px){.stats.monitor-cards{grid-template-columns:repeat(2,minmax(0,1fr))}}.monitor-tools{display:flex;align-items:end;gap:10px;flex-wrap:wrap;margin:18px 0}.monitor-tools label{display:block}.monitor-tools input,.monitor-tools select{display:block}#monitor-events{max-height:380px;overflow:auto}#monitor-events details{border-top:1px solid var(--divider-color,#ddd);padding:12px 0}#monitor-events summary{cursor:pointer}#monitor-events code{display:block;overflow-wrap:anywhere;padding:10px}.discovery-editor{margin:0 0 24px}.discovery-editor fieldset{margin:16px 0;border:1px solid var(--divider-color,#dce5eb);border-radius:8px}.discovery-editor label{display:block;margin:12px 0}.discovery-editor label input,.discovery-editor label select{display:block;width:100%;margin-top:5px}.discovery-filter{display:block;margin:20px 0}.discovered{padding:12px 0;border-bottom:1px solid var(--divider-color,#dce5eb)}.discovered p{margin:6px 0}.import-preview{margin:0 0 24px}.import-preview ul{padding-inline-start:24px;overflow-wrap:anywhere}
      @media(max-width:700px){.discovered{align-items:flex-start;flex-direction:column}.discovered .actions{justify-content:flex-start}.devices-panel>.panel-head{align-items:stretch;flex-direction:column}.devices-panel>.panel-head .actions{display:grid;grid-template-columns:repeat(2,minmax(0,1fr));gap:8px}.devices-panel>.panel-head .actions button{min-width:0;white-space:normal;font-size:13px}.devices-panel>.panel-head .actions .primary{grid-column:1/-1}}
      :host{display:block;color:var(--primary-text-color,#202b32);background:var(--primary-background-color,#f3f6f8);min-height:100vh;font:15px/1.5 var(--paper-font-body1_-_font-family,Arial,sans-serif)}
      *{box-sizing:border-box} .layout{display:flex;min-height:100vh} nav{width:205px;padding:24px 12px;background:var(--card-background-color,#fff);border-right:1px solid var(--divider-color,#dce5eb);flex-shrink:0} nav strong{display:block;font-size:20px;margin:0 12px 25px} nav button{display:block;width:100%;text-align:left;margin-bottom:8px;border:0;background:transparent} nav button.active{background:var(--primary-color,#03a9f4);color:white} main{max-width:1300px;width:100%;min-width:0;padding:36px 5%;margin:0 auto} h1{font-size:30px;margin:4px 0 8px} h2{font-size:19px;margin:0} p{color:var(--secondary-text-color,#526672)} button,.button,input,select{font:inherit;border:1px solid var(--divider-color,#b9c9d2);border-radius:8px;padding:10px;background:var(--card-background-color,#fff);color:var(--primary-text-color,#202b32)} button,.button{cursor:pointer} button:focus-visible,input:focus-visible,select:focus-visible,a:focus-visible{outline:3px solid var(--primary-color,#03a9f4);outline-offset:2px}.primary{background:var(--primary-color,#03a9f4);color:var(--text-primary-color,#fff);border-color:transparent}.button{display:inline-block;text-decoration:none}.stats,.grid{display:grid;grid-template-columns:repeat(3,1fr);gap:16px;margin:24px 0}.grid{grid-template-columns:repeat(2,minmax(0,1fr))}.stats article,.panel{background:var(--card-background-color,#fff);border:1px solid var(--divider-color,#dce5eb);border-radius:14px;padding:22px}.stats strong{display:block;font-size:26px}.stats span,.caption{color:var(--secondary-text-color,#526672)}.panel-head,.discovered,.metric{display:flex;justify-content:space-between;align-items:center;gap:16px}.filters{display:flex;gap:10px;margin:20px 0}.filters label:first-child{flex:1}.filters input,.filters select{width:100%}table{width:100%;border-collapse:collapse;text-align:left}th,td{padding:14px 8px;border-bottom:1px solid var(--divider-color,#dce5eb)}th{font-size:11px;text-transform:uppercase;color:var(--secondary-text-color,#526672)}.pill{background:var(--secondary-background-color,#edf4f7);padding:4px 10px;border-radius:20px}.caption{font-size:12px}.empty{padding:20px}.grid label,dialog label{display:block;margin:18px 0}.grid label input,.grid label select,dialog input,dialog select{display:block;width:100%;margin-top:5px}.metric{padding:12px 0;border-bottom:1px solid var(--divider-color,#dce5eb)}.error{color:var(--error-color,#b3261e)}.notice{color:var(--success-color,#218751)}dialog[open]{position:fixed;z-index:10;inset:0;width:min(480px,95vw);max-height:90vh;overflow:auto;background:var(--card-background-color,#fff);color:inherit;border:1px solid var(--divider-color,#ddd);border-radius:14px;padding:24px;box-shadow:0 8px 60px #0006}.actions{display:flex;gap:10px;justify-content:flex-end;flex-wrap:wrap}.sr{position:absolute;width:1px;height:1px;overflow:hidden;clip-path:inset(50%)} @media(max-width:700px){.layout{display:block}nav{width:auto;display:flex;gap:4px;overflow:auto;padding:10px}nav strong{display:none}nav button{white-space:nowrap;margin:0;width:auto}main{padding:20px 14px}.stats{gap:6px}.stats article{padding:12px 8px}.stats span{font-size:12px}.grid{grid-template-columns:1fr}.filters{display:grid;grid-template-columns:1fr 1fr}.filters label:first-child{grid-column:span 2}table,tbody,tr,td{display:block;width:100%}thead{display:none}tr{border:1px solid var(--divider-color,#ddd);border-radius:10px;margin-bottom:10px;padding:10px}td{display:flex;justify-content:space-between;gap:10px;border:0;padding:5px}td[data-label]:before{content:attr(data-label);font-size:11px;color:var(--secondary-text-color,#526672)}}
    
      /* Visual layer: retain Home Assistant theme variables for dark mode. */
      :host{font-family:Inter,Segoe UI,Arial,sans-serif;background:var(--primary-background-color,#f5f7fa)}
      nav{width:232px;background:#14243c;color:#fff;border:0;padding:27px 16px}nav strong{margin:0 10px 38px;letter-spacing:-.3px}nav strong::before{content:"M";display:inline-grid;place-items:center;width:36px;height:36px;margin-right:11px;border-radius:9px;background:#2c7af1;color:#fff}nav button{color:#bdcbdd;font-weight:600;border-radius:6px;padding:12px}nav button.active{background:#294260;color:#fff}nav ha-icon{--mdc-icon-size:19px;vertical-align:middle;margin-right:12px}
      main{max-width:1800px;padding:0 42px 32px}.page-header{min-height:113px;display:flex;align-items:center;justify-content:space-between;border-bottom:1px solid var(--divider-color,#e4e9f0);gap:16px}.page-header h1{font-size:26px;letter-spacing:-.7px;margin:6px 0}.crumb{font-size:10px;font-weight:700;letter-spacing:1px;color:var(--secondary-text-color,#6d7a8d)}.gateway-status{font-size:12px;padding:8px 11px;background:var(--card-background-color,#fff);border:1px solid var(--divider-color,#e4e9f0);border-radius:6px;white-space:nowrap}.gateway-status::before{content:"";display:inline-block;width:7px;height:7px;border-radius:50%;background:#c78c21;margin-right:7px}.gateway-status.connected::before{background:#36c998}
      .stats,.grid{gap:16px;margin:24px 0}.stats article,.panel{border-radius:8px;border-color:var(--divider-color,#e4e9f0)}.stats article{padding:19px 21px}.stat-button{display:block;width:100%;text-align:left;padding:0;border:0;background:transparent}.stat-button[aria-pressed="true"] span{color:inherit;font-weight:700;text-decoration:underline;text-decoration-thickness:2px;text-underline-offset:4px}.stats strong{font-size:25px}.panel{padding:22px}.panel-head p{font-size:12px;margin:5px 0}.filters{flex-wrap:wrap}.filters label{min-width:120px}.filters label:first-child{min-width:200px}th{background:var(--secondary-background-color,#f5f7fa);letter-spacing:.7px}td{font-size:13px}td ha-icon{--mdc-icon-size:20px;vertical-align:middle;color:var(--primary-color,#1768de);margin-right:8px}.pill{font-size:12px;font-weight:600}button:hover,summary:hover{border-color:var(--primary-color,#1768de)}button:disabled{opacity:.55;cursor:not-allowed}.transfer{position:relative}.transfer summary{list-style:none;cursor:pointer;border:1px solid var(--divider-color,#b9c9d2);border-radius:8px;padding:10px}.transfer summary::-webkit-details-marker{display:none}.transfer summary:focus-visible{outline:3px solid var(--primary-color,#03a9f4);outline-offset:2px}.transfer-menu{position:absolute;z-index:5;right:0;top:calc(100% + 5px);width:230px;padding:6px;background:var(--card-background-color,#fff);border:1px solid var(--divider-color,#dce5eb);border-radius:8px;box-shadow:0 8px 24px #0003}.transfer-menu button{display:block;width:100%;text-align:left;border:0}
      .room-list{border-top:1px solid var(--divider-color,#dce5eb)}.room-head{display:flex;align-items:center;gap:8px;padding:12px;background:var(--secondary-background-color,#f5f7fa);font-size:13px}.room-head span,.room-device small{color:var(--secondary-text-color,#526672)}.room-head ha-icon{--mdc-icon-size:18px}.room-device{display:grid;grid-template-columns:minmax(180px,1.6fr) minmax(100px,.7fr) minmax(120px,.7fr) auto;align-items:center;gap:16px;padding:14px 12px;border-bottom:1px solid var(--divider-color,#dce5eb);font-size:13px}.room-device-main{display:flex;align-items:center;gap:12px;min-width:0}.room-device-main strong{overflow-wrap:anywhere}.room-device-main ha-icon{flex-shrink:0;color:var(--primary-color,#1768de)}.room-device small{display:block;margin-top:3px}.room-device .pill{justify-self:start}.device-identity{padding:14px;background:var(--secondary-background-color,#f5f7fa);border-radius:8px}dialog summary{cursor:pointer} @container (max-width:700px){.room-device{grid-template-columns:1fr auto;gap:8px}.room-device-main,.room-device>span{grid-column:1}.room-device>button{grid-column:2;grid-row:1 / span 3}.room-device>span{margin-left:36px}}
      :host{container-type:inline-size}
      table,thead,tbody,tr,th,td,td strong{color:inherit}
      th{color:var(--secondary-text-color,#526672)}
      .primary{background:#1458b8;border-color:#1458b8;color:#fff}
      .primary:hover{background:#104a9b;border-color:#104a9b}
      button:focus-visible,input:focus-visible,select:focus-visible,a:focus-visible,.transfer summary:focus-visible{outline:2px solid #fff;outline-offset:2px;box-shadow:0 0 0 5px #1458b8}
      @container (max-width:900px){
        .layout{display:block}nav{width:auto;padding:10px;display:grid;grid-template-columns:repeat(2,minmax(0,1fr));gap:4px;overflow:visible}nav strong{display:none}nav button{width:100%;margin:0;padding:9px;white-space:normal}nav ha-icon{margin-right:5px}
        main{padding:0 14px 24px}.page-header{min-height:90px}.page-header h1{font-size:23px}.gateway-status{white-space:normal}.grid{grid-template-columns:1fr}
        .filters{display:grid;grid-template-columns:repeat(2,minmax(0,1fr))}.filters label{min-width:0}.filters label:first-child{grid-column:span 2;min-width:0}
        .devices-panel>.panel-head{align-items:stretch;flex-direction:column}.devices-panel>.panel-head .actions{display:grid;grid-template-columns:repeat(2,minmax(0,1fr));gap:8px}.devices-panel>.panel-head .actions button{min-width:0;white-space:normal}.devices-panel>.panel-head .actions .primary,.transfer{grid-column:1/-1}.transfer summary{text-align:center}.transfer-menu{left:0;right:auto;max-width:100%}
        table,tbody,tr,td{display:block;width:100%}thead{display:none}tr{border:1px solid var(--divider-color,#ddd);border-radius:10px;margin-bottom:10px;padding:10px}td{display:flex;justify-content:space-between;gap:10px;border:0;padding:5px;overflow-wrap:anywhere}td[data-label]:before{content:attr(data-label);font-size:11px;color:var(--secondary-text-color,#526672)}td:first-child{justify-content:flex-start;align-items:center}td:first-child ha-icon{flex-shrink:0}
      }
      @media(max-width:700px){nav{width:auto;padding:10px;display:grid;grid-template-columns:repeat(2,minmax(0,1fr));overflow:visible}nav strong{display:none}nav button{width:100%;padding:9px;white-space:normal;margin:0}nav ha-icon{margin-right:5px}main{padding:0 14px 24px}.page-header{min-height:90px}.page-header h1{font-size:23px}.gateway-status{white-space:normal}.stats article{padding:12px 8px}.filters label{min-width:0}.transfer{grid-column:1/-1}.transfer summary{text-align:center}.transfer-menu{left:0;right:auto;max-width:100%}td:first-child{justify-content:flex-start;align-items:center}td:first-child ha-icon{flex-shrink:0}}
      .selection-bar[hidden]{display:none}
      .room-head .selection-label{display:grid;flex:0 0 100px;min-width:0;line-height:1.3}
      .room-head .selection-label::before,.room-head .selection-label::after,.room-head .selection-label>span{grid-area:1 / 1;overflow-wrap:anywhere;color:inherit}
      .room-head .selection-label::before{content:attr(data-select);visibility:hidden}
      .room-head .selection-label::after{content:attr(data-deselect);visibility:hidden}
      @container (max-width:700px){
        .room-head{display:grid;grid-template-columns:18px minmax(0,1fr) 100px;gap:4px 8px}
        .room-head>ha-icon{grid-column:1;grid-row:1;align-self:start}
        .room-head>strong{grid-column:2;grid-row:1;min-width:0;overflow-wrap:anywhere}
        .room-head>span:not(.selection-label){grid-column:2;grid-row:2;min-width:0;overflow-wrap:anywhere}
        .room-head .selection-label{grid-column:3;grid-row:1 / span 2;width:100%;margin-left:0}
      }
      @container (max-width:480px){
        .filters label{grid-column:1/-1}
        .filters select{width:100%}
      }
      .ha-mobile-header{display:none;position:sticky;top:0;z-index:6;align-items:center;gap:12px;padding:4px 14px;background:#14243c;color:#fff;min-height:56px;border-bottom:1px solid #294260}
      .ha-mobile-header button{display:inline-flex;align-items:center;justify-content:center;flex-shrink:0;width:44px;height:44px;padding:0;border:1px solid #789bcf;border-radius:8px;background:#294260;color:#fff}
      .ha-mobile-header button ha-icon{--mdc-icon-size:24px}.ha-mobile-header strong{font-size:20px;letter-spacing:-.3px}
      :host([data-ha-narrow="true"]) .ha-mobile-header{display:flex}
      @media(max-width:870px){:host(:not([data-ha-narrow])) .ha-mobile-header{display:flex}}
      @media(max-width:700px){
        main.devices-content{padding-bottom:calc(180px + env(safe-area-inset-bottom))}
        .selection-bar{display:grid;grid-template-columns:repeat(2,minmax(0,1fr));gap:8px;bottom:max(12px,env(safe-area-inset-bottom));padding:12px}
        .selection-bar>div{grid-column:1 / -1}
        .selection-bar button{min-width:0;width:100%;margin:0;padding:10px 4px;font-size:13px}
        .selection-bar .primary{margin:0}
      }
      .group-areas{display:flex;align-items:center;gap:8px;margin:12px 0;cursor:pointer}
      #group-areas{width:18px;height:18px;min-height:0;margin:0;accent-color:var(--primary-color)}
      .group-panel{margin-top:20px;overflow-wrap:anywhere}
      .group-panel summary{cursor:pointer;color:var(--primary-color);padding:8px 0}
      .group-panel progress{width:100%;accent-color:var(--primary-color)}
      .group-row:not([hidden]),.group-tools{display:flex;align-items:center;justify-content:space-between;gap:12px;flex-wrap:wrap;padding:16px 0;border-top:1px solid var(--divider-color)}
      .group-row small,.group-row strong{display:inline-block;margin:4px 8px}
      .group-tools>*{flex:1 1 190px;min-width:0;max-width:100%}
      .group-panel .actions{flex-wrap:wrap}
      .group-row .pill{white-space:normal}
      #group-form label{display:grid;gap:6px;margin:12px 0}
      #group-form select,#group-form input{min-width:0;width:100%}
      dialog:has(#group-title){overflow-wrap:anywhere;max-height:85vh;overflow:auto}
      .bus-controls{margin:14px 0;padding:12px;border:1px solid var(--divider-color);border-radius:8px}
      .bus-controls summary{cursor:pointer;font-weight:600;color:var(--primary-color)}
      #bus-form{display:flex;flex-wrap:wrap;gap:12px;align-items:end}
      #bus-form label:not([hidden]){display:grid;gap:6px;min-width:0;flex:1 1 155px}
      #bus-form label[hidden]{display:none}
      #bus-form input,#bus-form select{min-width:0;width:100%}
      .bus-controls p{overflow-wrap:anywhere}
    </style><header class="ha-mobile-header"><button type="button" data-action="ha-menu" aria-label="${escapeHtml(this.t("Apri menu Home Assistant"))}" title="${escapeHtml(this.t("Apri menu Home Assistant"))}"><ha-icon icon="mdi:menu" aria-hidden="true"></ha-icon></button><strong>MyHome</strong></header><div class="layout"><nav aria-label="MyHome"><strong>MyHome</strong>${[["devices","Dispositivi","view-dashboard-outline"],["groups","Gruppi","lightbulb-group-outline"],["discovery","Scoperti","radar"],["diagnostics","Diagnostica","pulse"],["settings","Impostazioni","cog-outline"]].map(([key,title,icon]) => `<button data-view="${key}" ${this.scanning || this.gatewayDiscovering || (this.data?.setup_pending && key !== "settings") ? "disabled" : ""} class="${this.view === key ? "active" : ""}" ${this.view === key ? 'aria-current="page"' : ""}><ha-icon icon="mdi:${icon}" aria-hidden="true"></ha-icon>${escapeHtml(this.t(title))}</button>`).join("")}</nav><main class="${this.view === "devices" ? "devices-content" : ""}"><header class="page-header"><div><div class="crumb">${escapeHtml(this.t("MYHOME / GESTIONE"))}</div><h1>${escapeHtml(this.t(({devices:"Dispositivi",groups:"Gruppi",discovery:"Dispositivi scoperti",diagnostics:"Diagnostica",settings:"Impostazioni"})[this.view] || "MyHome"))}</h1></div>${this.data ? `<span class="gateway-status ${this.data.connected ? "connected" : ""}">${escapeHtml(this.data.setup_pending ? this.t("Da configurare") : this.gatewayStatus())}</span>` : ""}</header>
    ${this.error ? `<p class="error" role="alert">${escapeHtml(this.display(this.error))}</p>` : ""}${this.notice ? `<p class="notice" role="status">${escapeHtml(this.display(this.notice))}</p>` : ""}
    ${this.loading && !this.data ? `<p>${escapeHtml(this.t("Caricamento in corso…"))}</p>` : !this.data ? `<button data-action="retry">${escapeHtml(this.t("Riprova"))}</button>` : `${this.data.entries?.length > 1 ? `<label>${escapeHtml(this.t("Gateway"))} <select id="entry" ${this.scanning || this.gatewayDiscovering ? "disabled" : ""}>${this.data.entries.map((entry) => `<option value="${escapeHtml(entry.entry_id)}" ${entry.entry_id === this.data.entry_id ? "selected" : ""}>${escapeHtml(entry.title === "MyHome - Da configurare" ? this.t("MyHome - Da configurare") : entry.title)}</option>`).join("")}</select></label>` : ""}${this.view === "devices" ? this.devicesView() : this.view === "groups" ? this.groupSection(false) : this.view === "discovery" ? this.discoveryView() + this.groupSection(true) : this.view === "diagnostics" ? this.diagnosticsView() : this.settingsView()}`}${this.editor()}${this.bulkEditor()}${this.groupDialog()}</main></div>`;
    if (this.importDraft?.source !== "discovery" && this.importDraft && this.view === "devices") {
      root.querySelector(".stats").insertAdjacentHTML("afterend", this.importView());
    }
    if (this.view === "discovery") {
      const panel = root.querySelector(".discovery-panel");
      if (this.discoveryDraft) panel.insertAdjacentHTML("beforebegin", this.discoveryEditor());
      if (this.importDraft?.source === "discovery") panel.insertAdjacentHTML("beforebegin", this.importView());
    }
    this.bindGroups(root);
    this.bindBusControls(root.querySelector("#bus-form"));
    if (transferOpen && root.querySelector(".transfer")) root.querySelector(".transfer").open = true;
    if (focusSelector) {
      const target = root.querySelector(focusSelector);
      if (target) {
        target.focus();
        if (selection) target.setSelectionRange(...selection);
      }
    }
    root.querySelectorAll("#monitor-events details").forEach(row => { row.open = openMonitorRows.has(row.dataset.monitorSeq); });
    if (monitorFocused) {
      const field = root.querySelector("#monitor-where");
      if (field) { field.focus(); field.setSelectionRange(monitorCursor, monitorCursor); }
    }
    if (logDraft) root.querySelectorAll("#log-form select").forEach(e => {
      if ([...e.options].some(o => o.value === logDraft[e.name])) e.value = logDraft[e.name];
    });
    if (!this.editing && this.returnFocusWhere) {
      const trigger = [...root.querySelectorAll("[data-edit]")].find(button => button.dataset.edit === this.returnFocusWhere);
      (trigger || root.querySelector("#search"))?.focus();
      this.returnFocusWhere = null;
    }
    const modal = root.querySelector("dialog");
    if (modal) {
      modal.showModal();
      modal.addEventListener("cancel", (event) => {
        event.preventDefault();
        if (!this.busy) { this.returnFocusWhere = this.editing?.original; this.editing = null; this.bulkDraft = this.groupDraft = this.groupReview = null; this.render(); }
      });
    }
    root.querySelector('[data-action="ha-menu"]')?.addEventListener("click", () => {
      this.dispatchEvent(new Event("hass-toggle-menu", { bubbles: true, composed: true }));
    });
    const toggleSelection = (element, action) => {
      element.addEventListener("click", event => { if (!this.busy && !event.target.closest("button")) action(); });
      element.addEventListener("keydown", event => { if (event.target === element && (event.key === "Enter" || event.key === " ")) { event.preventDefault(); if (!this.busy) action(); } });
    };
    root.querySelectorAll("[data-select-device]").forEach(element => toggleSelection(element, () => {
      const where = element.dataset.selectDevice;
      this.selection.has(where) ? this.selection.delete(where) : this.selection.add(where);
      this.updateDeviceSelection();
    }));
    root.querySelectorAll("[data-select-room]").forEach(element => toggleSelection(element, () => {
      const visible = [...element.parentElement.querySelectorAll("[data-select-device]")].map(row => row.dataset.selectDevice);
      const remove = visible.every(where => this.selection.has(where));
      visible.forEach(where => remove ? this.selection.delete(where) : this.selection.add(where));
      this.updateDeviceSelection();
    }));
    root.querySelector('[data-action="clear-selection"]')?.addEventListener("click", (event) => {
      if (this.busy) return;
      const previous = root.querySelector(".selected-row") || root.querySelector("[data-select-device]");
      this.selection.clear();
      this.updateDeviceSelection();
      if (event.detail === 0) (previous || root.querySelector("#search"))?.focus({ preventScroll: true });
    });
    root.querySelector('[data-action="assign-room"]')?.addEventListener("click", () => { if (this.busy || this.loading) return; this.bulkDraft = { entryId: this.data.entry_id, revision: this.data.revision, area: "", error: "" }; this.render(); root.querySelector("#bulk-area")?.focus(); });
    root.querySelector('[data-action="cancel-bulk"]')?.addEventListener("click", () => { if (!this.busy) { this.bulkDraft = null; this.render(); root.querySelector('[data-action="assign-room"]')?.focus(); } });
    root.querySelectorAll("[data-remove-selected]").forEach(button => button.addEventListener("click", () => { if (this.busy) return; this.selection.delete(button.dataset.removeSelected); if (!this.selection.size) this.bulkDraft = null; this.render(); (root.querySelector("[data-remove-selected]") || root.querySelector("#search"))?.focus(); }));
    root.querySelector("#bulk-area")?.addEventListener("change", event => { this.bulkDraft.area = event.target.value; });
    root.querySelector("#bulk-form")?.addEventListener("submit", event => { event.preventDefault(); if (event.currentTarget.reportValidity()) this.saveBulk(); });
    root.querySelector('[data-action="undo-bulk"]')?.addEventListener("click", () => this.saveBulk(true));
    root.querySelectorAll("[data-view]").forEach((button) => button.addEventListener("click", () => { if(this.view === "diagnostics" && button.dataset.view !== "diagnostics") { this.stopDiagnosticsLive(); this.closeMonitor(); } this.stopDiscoveryLive(); this.view = button.dataset.view; this.notice = ""; this.render(); this.startDiscoveryLive(); this.startDiagnosticsLive(); }));
    root.querySelectorAll("[data-monitor]").forEach(button => button.addEventListener("click", () => {
      const action = button.dataset.monitor;
      if (action === "pause") { this.monitorPaused = !this.monitorPaused; if (!this.monitorPaused) this.monitorVisible = [...this.monitorEvents]; this.render(); }
      else if (action === "export" && this.monitor) {
        const { started_at, ended_at, dropped } = this.monitor;
        const blob = new Blob([JSON.stringify({started_at,ended_at,dropped,events:this.monitorEvents},null,2)], {type:"application/json"});
        const url = URL.createObjectURL(blob); const link = document.createElement("a");
        link.href = url; link.download = "myhome-monitor.json"; link.click(); setTimeout(() => URL.revokeObjectURL(url), 1000);
      } else this.monitorAction(action);
    }));
    root.querySelector("#monitor-duration")?.addEventListener("change", event => { this.monitorDuration = Number(event.target.value); });
    root.querySelector("#monitor-kind")?.addEventListener("change", event => { this.monitorKind = event.target.value; this.render(); });
    root.querySelector("#monitor-where")?.addEventListener("input", event => {
      this.monitorWhere = event.target.value; const pos = event.target.selectionStart; this.render();
      const input = this.shadowRoot.querySelector("#monitor-where"); input.focus(); input.setSelectionRange(pos,pos);
    });
    root.querySelector('[data-action="refresh"]')?.addEventListener("click", () => { if (!this.busy) this.load(this.data.entry_id); });
    root.querySelector('[data-action="retry"]')?.addEventListener("click", () => this.load());
    root.querySelector("#entry")?.addEventListener("change", (event) => {
      if (!this.busy && !this.loading) this.load(event.target.value);
      else event.target.value = this.data.entry_id;
    });
    root.querySelectorAll("[data-availability-filter]").forEach(button => button.addEventListener("click", () => { const filter = button.dataset.availabilityFilter; this.availability = filter; this.render(); root.querySelector(`[data-availability-filter="${filter}"]`)?.focus(); }));
    root.querySelector("#search")?.addEventListener("input", (event) => {
      const cursor = event.target.selectionStart;
      this.query = event.target.value;
      this.render();
      const input = this.shadowRoot.querySelector("#search");
      input.focus();
      input.setSelectionRange(cursor, cursor);
    });
    for (const key of ["type", "availability", "area", "sort"]) {
      root.querySelector("#" + key)?.addEventListener("change", (event) => { this[key === "search" ? "query" : key] = event.target.value; this.render(); });
    }
    root.querySelector('[data-action="clear-filters"]')?.addEventListener("click", () => {
      this.query = ""; this.type = ""; this.availability = ""; this.area = ""; this.sort = "name";
      this.render(); this.shadowRoot.querySelector("#search")?.focus();
    });
    root.querySelectorAll(".transfer-menu button").forEach(button => button.addEventListener("click", () => {
      const transfer = root.querySelector(".transfer");
      if (transfer) { transfer.open = false; transfer.querySelector("summary")?.focus(); }
    }));
    root.querySelector('[data-action="download"]')?.addEventListener("click", () => {
      const file = new Blob([JSON.stringify(this.data.devices.map(this.serialized), null, 2)], { type: "application/json" });
      const url = URL.createObjectURL(file);
      const link = document.createElement("a");
      link.href = url;
      link.download = "myhome-devices.json";
      link.click();
      setTimeout(() => URL.revokeObjectURL(url), 1000);
    });
    root.querySelector('[data-action="export"]')?.addEventListener("click", async () => {
      const context = this.importContext();
      if (!this.contextCurrent(context)) return;
      try {
        const result = await this._hass.callWS({ type: "myhomeserver1/export", entry_id: context.entryId, revision: context.revision });
        if (!this.contextCurrent(context)) { this.discardStaleResult(true); return; }
        const path = result.path;
        this.notice = () => this.t("Esportato in {path}", { path });
        this.error = "";
      } catch (error) {
        if (!this.contextCurrent(context)) { this.discardStaleResult(true); return; }
        this.error = this.message(error);
      }
      this.render();
    });
    let fileContext = null;
    root.querySelector('[data-action="import"]')?.addEventListener("click", () => {
      fileContext = this.importContext();
      if (this.contextCurrent(fileContext)) root.querySelector("#import-file").click();
    });
    root.querySelector('[data-action="import-raspberry"]')?.addEventListener("click", async () => {
      const context = this.importContext();
      if (!this.contextCurrent(context)) return;
      const filename = prompt(this.t("Nome del file JSON nella cartella di esportazione"));
      if (!filename) return;
      try {
        const result = await this._hass.callWS({ type: "myhomeserver1/read_export", entry_id: context.entryId, filename });
        if (!this.contextCurrent(context)) { this.discardStaleResult(); return; }
        await this.previewImport(result.devices);
      } catch (error) {
        if (!this.contextCurrent(context)) { this.discardStaleResult(); return; }
        this.error = this.message(error); this.render();
      }
    });
    root.querySelector("#import-file")?.addEventListener("change", async event => {
      const file = event.target.files[0];
      if (!file) return;
      const context = fileContext;
      if (!this.contextCurrent(context)) { this.discardStaleResult(); return; }
      try {
        if (file.size > 2097152) throw new Error("Il file supera 2 MB.");
        const text = await file.text();
        if (!this.contextCurrent(context)) { this.discardStaleResult(); return; }
        const content = JSON.parse(text);
        const devices = Array.isArray(content) ? content : content.devices;
        if (!Array.isArray(devices)) throw new Error("Il file deve contenere una lista di dispositivi.");
        await this.previewImport(devices);
      } catch (error) {
        if (!this.contextCurrent(context)) { this.discardStaleResult(); return; }
        this.error = this.message(error); this.render();
      }
    });
    root.querySelector('[data-action="close-import"]')?.addEventListener("click", () => { this.importDraft = null; this.render(); });
    root.querySelector('[data-action="commit-import"]')?.addEventListener("click", () => this.commitImport());
    root.querySelector('[data-action="add"]')?.addEventListener("click", () => this.openEditor());
    root.querySelectorAll("[data-edit]").forEach((button) => button.addEventListener("click", () => this.openEditor(button.dataset.edit)));
    this.bindDiscoveryPanel(root);
    root.querySelector('[data-action="cancel-discovery-editor"]')?.addEventListener("click", () => {
      if (this.busy) return;
      this.discoveryDraft = null;
      this.render();
    });
    root.querySelectorAll("[data-discovery-field]").forEach(input => input.addEventListener("input", () => {
      if (this.discoveryDraft) this.discoveryDraft.devices[Number(input.dataset.index)][input.dataset.discoveryField] = input.value;
      if (this.importDraft?.source === "discovery" && !this.importDraft.completed) {
        this.importDraft = null;
        root.querySelector(".import-preview")?.remove();
        this.discoveryDraft.changed = true;
        root.querySelector("#discovery-draft-notice").textContent = this.t("Dati modificati. Ripeti la verifica prima di aggiungere.");
      }
    }));
    root.querySelector("#discovery-form")?.addEventListener("submit", event => {
      event.preventDefault();
      if (event.currentTarget.reportValidity()) this.verifyDiscovery();
    });
    root.querySelector('[data-action="cancel"]')?.addEventListener("click", () => { if (this.busy) return; this.returnFocusWhere = this.editing?.original; this.editing = null; this.error = ""; this.render(); });
    root.querySelector('[data-action="delete"]')?.addEventListener("click", () => {
      const name = this.editing.device.name;
      if (confirm(this.t("Eliminare {name}? Le personalizzazioni dell'entità potrebbero andare perse.", { name }))) this.save(this.data.devices.filter((d) => d.where !== this.editing.original).map(this.serialized));
    });
    root.querySelector("#edit-form")?.addEventListener("submit", async (event) => {
      event.preventDefault();
      if (this.busy || this.loading) return;
      const values = new FormData(event.currentTarget);
      const device = { name: String(values.get("name")).trim(), domain: values.get("domain"), where: String(values.get("where")).trim(), area_id: values.get("area_id") || null };
      if (!device.name || !device.where || this.data.devices.some((d) => d.where === device.where && d.where !== this.editing.original)) {
        this.showEditError("Inserisci nome e indirizzo univoci.");
        return;
      }
      const devices = this.data.devices.filter((d) => d.where !== this.editing.original).map(this.serialized);
      devices.push(device);
      const original = this.data.devices.find(item => item.where === this.editing.original);
      this.editing.device = device;
      if (original && original.where === device.where && original.domain === device.domain) {
        this.save(devices);
        return;
      }
      this.busy = true;
      const editing = this.editing;
      const submit = root.querySelector('#edit-form button[type="submit"], #edit-form button.primary');
      this.showEditError("Verifica del dispositivo in corso…");
      submit.disabled = true;
      const request = {
        type: "myhomeserver1/preview", entry_id: this.data.entry_id,
        revision: this.data.revision, devices: [device],
        ...(original ? { replace_where: original.where } : {}),
      };
      try {
        const result = await this._hass.callWS(request);
        if (this.editing !== editing || !this.data || editing.entryId !== this.data.entry_id || editing.revision !== this.data.revision) return;
        const status = result.results?.[0]?.status;
        if (result.can_save && ["on", "off", "verified"].includes(status)) {
          this.busy = false;
          return await this.save(devices);
        } else {
          this.showEditError(result.results?.[0]?.reason || "Il dispositivo non ha risposto.");
        }
      } catch (error) {
        this.showEditError(this.message(error));
      } finally {
        this.busy = false;
        const currentSubmit = root.querySelector("#edit-form button.primary");
        if (currentSubmit) currentSubmit.disabled = false;
      }
    });
    root.querySelector('[data-action="discover-gateways"]')?.addEventListener("click", () => this.discoverGateways(true, true));
    root.querySelectorAll("[data-gateway-candidate]").forEach(button => button.addEventListener("click", () => {
      const candidate = this.gatewayCandidates[Number(button.dataset.gatewayCandidate)];
      const form = root.querySelector("#gateway-form");
      if (candidate && form) { form.elements.host.value = candidate.host; form.elements.port.value = candidate.port; form.elements.password.value = ""; form.elements.password.focus(); }
    }));
    root.querySelector("#gateway-form")?.addEventListener("reset", (event) => {
      event.preventDefault();
      if (this.busy || this.loading) return;
      this.gatewayDraft = null;
      this.notice = "";
      this.error = "";
      this.render();
    });
    root.querySelector("#gateway-form")?.addEventListener("submit", (event) => {
      event.preventDefault();
      this.gatewayAction(event.currentTarget, true);
    });
    root.querySelector('[data-action="verify-gateway"]')?.addEventListener("click", () => {
      this.gatewayAction(root.querySelector("#gateway-form"), false);
    });
    root.querySelector("#log-form")?.addEventListener("submit", (event) => { event.preventDefault(); this.configureLogging(event.currentTarget); });
  }

  serialized(device) {
    return { where: device.where, domain: device.domain, name: device.name, area_id: device.area_id || null };
  }

  showEditError(message) {
    this.editError = message;
    const field = this.shadowRoot.querySelector("#edit-error");
    if (field) field.textContent = this.display(message);
  }

  openEditor(where = null, discovered = "") {
    if (this.busy || this.loading || !this.data) return;
    this.editError = "";
    const device = this.data.devices.find((item) => item.where === where);
    this.editing = { entryId: this.data.entry_id, revision: this.data.revision, original: where, device: device || { where: discovered, name: "", domain: "light", area_id: null } };
    this.error = "";
    this.render();
    this.shadowRoot.querySelector('input[name="name"]')?.focus();
  }
}

if (!customElements.get("myhomeserver1-panel")) {
  customElements.define("myhomeserver1-panel", MyHomeServer1Panel);
}
