/**
 * ui.js — Logica dell'interfaccia (filtri, lista distributori, segnalazioni, upload CSV).
 *
 * Contratto con il modulo mappa:
 *   ogni volta che i risultati filtrati cambiano viene emesso su `document`
 *   l'evento custom "stationsUpdated" con `event.detail` = array dei distributori.
 *
 *   document.addEventListener('stationsUpdated', (e) => {
 *     const stations = e.detail; // [{ id, nome, bandiera, indirizzo, prezzo, lat, lon, ... }]
 *   });
 *
 * API usate — URL e nomi dei parametri configurabili in `API` qui sotto:
 *   GET    http://127.0.0.1:4444/v1/data?t=<com|prov>&l=<luogo>   (API dati; filtro carburante lato client)
 *          -> { "distributori": [ { nome, bandiera, indirizzo, comune, provincia,
 *                                   coordinate: { latitudine, longitudine },
 *                                   prezzi: [ { tipo, self, prezzo }, ... ] } ] }
 *   GET    /api/reports?station_id=...
 *   POST   /api/reports            { station_id, testo }
 *   PUT    /api/reports/<id>       { testo }
 *   DELETE /api/reports/<id>
 *   POST   /api/upload-csv         multipart/form-data, campo "file"
 */
(function () {
  'use strict';

  /**
   * Configurazione API dati: è l'UNICO punto da modificare se cambia URL o parametri.
   * `api.py` fa bind su 127.0.0.1:4444 e invia `Access-Control-Allow-Origin: *`.
   * Se l'app Flask fa da proxy su `/v1/data`, cambiare `stations` in '/v1/data'.
   */
  const API = {
    stations: 'http://127.0.0.1:4444/v1/data',
    params: { tipo: 't', luogo: 'l' },
  };

  const currentUser = {
    username: document.body.dataset.username || null,
    role: document.body.dataset.role || null,
  };
  const isLogged = Boolean(currentUser.username);
  const isAdmin = currentUser.role === 'admin';

  const els = {
    form: document.getElementById('filters-form'),
    tipo: document.getElementById('filter-tipo'),
    luogo: document.getElementById('filter-luogo'),
    carburante: document.getElementById('filter-carburante'),
    list: document.getElementById('stations-list'),
    count: document.getElementById('results-count'),
    status: document.getElementById('results-status'),
    uploadForm: document.getElementById('upload-form'),
    uploadFile: document.getElementById('csv-file'),
    uploadStatus: document.getElementById('upload-status'),
  };

  // ---------------------------------------------------------------- utils

  function escapeHtml(value) {
    return String(value ?? '')
      .replace(/&/g, '&amp;')
      .replace(/</g, '&lt;')
      .replace(/>/g, '&gt;')
      .replace(/"/g, '&quot;')
      .replace(/'/g, '&#39;');
  }

  function formatPrice(value) {
    const n = Number(value);
    return Number.isFinite(n) ? n.toFixed(3) + ' €/l' : 'n.d.';
  }

  function setStatus(el, message, type) {
    if (!el) return;
    el.textContent = message || '';
    el.className = 'status' + (type ? ' status-' + type : '');
  }

  const MAX_CSV_BYTES = 20 * 1024 * 1024; // 20 MB

  function getCsrfToken() {
    const meta = document.querySelector('meta[name="csrf-token"]');
    return meta ? meta.getAttribute('content') || '' : '';
  }

  async function apiFetch(url, options = {}) {
    const method = (options.method || 'GET').toUpperCase();
    const csrfHeaders = {};
    if (['POST', 'PUT', 'PATCH', 'DELETE'].includes(method)) {
      const token = getCsrfToken();
      if (token) csrfHeaders['X-CSRFToken'] = token;
    }
    const res = await fetch(url, {
      credentials: 'same-origin',
      headers: { Accept: 'application/json', ...csrfHeaders, ...(options.headers || {}) },
      ...options,
    });
    let data = null;
    const ct = res.headers.get('content-type') || '';
    if (ct.includes('application/json')) data = await res.json();
    if (!res.ok) {
      const msg = (data && (data.error || data.message)) || `Errore ${res.status}`;
      throw new Error(msg);
    }
    return data;
  }

  function jsonBody(method, payload) {
    return {
      method,
      headers: { 'Content-Type': 'application/json' },
      body: JSON.stringify(payload),
    };
  }

  /** Restituisce il primo valore definito e non vuoto tra le chiavi indicate. */
  function pick(obj, keys) {
    for (const k of keys) {
      if (obj[k] !== undefined && obj[k] !== null && obj[k] !== '') return obj[k];
    }
    return null;
  }

  /** Converte numeri anche in formato italiano ("1,859") o stringa; null se non valido. */
  function toNumber(v) {
    if (v === null || v === undefined || v === '') return null;
    const n = typeof v === 'number' ? v : parseFloat(String(v).replace(',', '.'));
    return Number.isFinite(n) ? n : null;
  }

  /**
   * Unisce in un unico oggetto le forme "chiave: valore" che l'API potrebbe usare:
   *   { a: 1, b: 2 }            -> { a: 1, b: 2 }
   *   [ { a: 1 }, { b: 2 } ]    -> { a: 1, b: 2 }
   *   [ ["a", 1], ["b", 2] ]    -> { a: 1, b: 2 }
   *   [ {carburante|descCarburante|tipo: "a", prezzo: 1}, ... ] -> { a: 1 }
   */
  function toKeyValue(value) {
    if (!value) return {};
    if (!Array.isArray(value)) return typeof value === 'object' ? { ...value } : {};
    const out = {};
    for (const item of value) {
      if (Array.isArray(item) && item.length >= 2) {
        out[item[0]] = item[1];
      } else if (item && typeof item === 'object') {
        const label = pick(item, ['carburante', 'descCarburante', 'tipo', 'nome']);
        const price = pick(item, ['prezzo', 'price', 'valore']);
        if (label !== null && price !== null) {
          // se lo stesso carburante compare più volte (es. self/servito) tiene il prezzo più basso
          const n = toNumber(price);
          if (!(label in out) || (n !== null && n < toNumber(out[label]))) out[label] = price;
        } else {
          Object.assign(out, item);
        }
      }
    }
    return out;
  }

  /**
   * Coordinate -> { lat, lon }. Accetta:
   *   coordinate: { latitudine, longitudine }   (formato atteso)
   *   coordinate: { latitudine, altitudine }    ("altitudine" trattata come longitudine, come nella bozza dell'API)
   *   coordinate: [ lat, lon ]  oppure campi lat/lon al primo livello.
   */
  function parseCoords(s) {
    const c = pick(s, ['coordinate', 'coordinates', 'coords']);
    if (Array.isArray(c) && c.length >= 2 && !c.some((x) => x && typeof x === 'object')) {
      return { lat: toNumber(c[0]), lon: toNumber(c[1]) };
    }
    const o = { ...s, ...toKeyValue(c) };
    return {
      lat: toNumber(pick(o, ['latitudine', 'lat', 'latitude', 'Latitudine'])),
      lon: toNumber(pick(o, ['longitudine', 'lon', 'lng', 'longitude', 'Longitudine', 'altitudine'])),
    };
  }

  /** Prezzi -> { "<tipo carburante>": number } (scarta i valori non numerici). */
  function parsePrices(s) {
    const raw = toKeyValue(pick(s, ['prezzi', 'prices', 'carburanti']));
    const out = {};
    for (const [tipo, v] of Object.entries(raw)) {
      const n = toNumber(v);
      if (n !== null) out[tipo] = n;
    }
    return out;
  }

  /**
   * Prezzo per il carburante scelto: prima corrispondenza esatta (senza maiuscole),
   * altrimenti il prezzo più basso tra i tipi che CONTENGONO il nome (o "diesel" per Gasolio,
   * es. "Blue Diesel", "Hi-Q Diesel" nei dataset MIMIT).
   */
  function priceFor(prezzi, carburante) {
    const wanted = String(carburante || '').toLowerCase();
    const entries = Object.entries(prezzi);
    const exact = entries.find(([tipo]) => tipo.toLowerCase() === wanted);
    if (exact) return exact[1];
    const keywords = wanted === 'gasolio' ? ['gasolio', 'diesel'] : [wanted];
    const partial = entries
      .filter(([tipo]) => keywords.some((kw) => tipo.toLowerCase().includes(kw)))
      .map(([, v]) => v);
    return partial.length ? Math.min(...partial) : null;
  }

  /**
   * Normalizza un distributore in un formato unico per lista e mappa:
   *   { id, nome, bandiera, indirizzo, comune, provincia, lat, lon,
   *     prezzi: { tipo: number }, ...campi originali }
   * Il campo `prezzo` (carburante selezionato) viene aggiunto da applyFuelFilter().
   */
  function normalizeStation(s) {
    const base = {
      nome: pick(s, ['nome', 'nome_impianto', 'Nome Impianto', 'name']) || '',
      bandiera: pick(s, ['bandiera', 'Bandiera', 'brand']) || '',
      indirizzo: pick(s, ['indirizzo', 'Indirizzo', 'address']) || '',
      comune: pick(s, ['comune', 'Comune']) || '',
      provincia: pick(s, ['provincia', 'Provincia']) || '',
    };
    // L'API non prevede (ancora) un id: se manca se ne costruisce uno stabile dai dati,
    // usato come station_id per le segnalazioni.
    const id = pick(s, ['id', 'id_impianto', 'idImpianto'])
      ?? [base.nome, base.indirizzo, base.comune, base.provincia].join('|').toLowerCase();
    return { ...s, ...base, id: String(id), ...parseCoords(s), prezzi: parsePrices(s) };
  }

  /** Estrae l'array di distributori dalla risposta. */
  function extractStations(data) {
    if (Array.isArray(data)) return data;
    if (!data) return [];
    return data.distributori || data.stations || data.results || data.data || [];
  }

  // ------------------------------------------------------------- stations

  let allStations = [];      // tutti i distributori dell'ultima risposta (normalizzati)
  let currentStations = [];  // quelli che hanno il carburante selezionato, con `prezzo`

  function emitStationsUpdated(stations) {
    document.dispatchEvent(new CustomEvent('stationsUpdated', { detail: stations }));
  }

  /** Aggiorna il placeholder in base al tipo di luogo. */
  function updateLuogoPlaceholder() {
    els.luogo.placeholder = els.tipo.value === 'prov'
      ? 'Sigla della provincia (es. BA)'
      : 'Nome del comune (es. Bari)';
  }

  /** Richiede i dati per il luogo scelto e poi applica il filtro carburante. */
  async function loadStations() {
    const tipo = els.tipo.value;
    let luogo = els.luogo.value.trim();
    if (tipo === 'prov') {
      luogo = luogo.toUpperCase();
      els.luogo.value = luogo;
    }

    if (!luogo) {
      allStations = [];
      applyFuelFilter('Inserisci un comune o una sigla di provincia e premi Cerca.');
      return;
    }
    if (tipo === 'prov' && !/^[A-Z]{2}$/.test(luogo)) {
      allStations = [];
      applyFuelFilter('La provincia va indicata con la sigla di 2 lettere (es. BA).', 'error');
      return;
    }

    const params = new URLSearchParams();
    params.set(API.params.tipo, tipo);
    params.set(API.params.luogo, luogo);

    setStatus(els.status, 'Caricamento…', 'info');
    els.list.innerHTML = '';
    try {
      const data = await apiFetch(API.stations + '?' + params.toString());
      allStations = extractStations(data).map(normalizeStation);
      applyFuelFilter();
    } catch (err) {
      allStations = [];
      applyFuelFilter('Impossibile caricare i distributori: ' + err.message, 'error');
    }
  }

  /**
   * Filtro carburante lato client (l'API restituisce tutti i prezzi):
   * tiene i distributori che hanno il carburante scelto, aggiunge `prezzo`,
   * ordina per prezzo, aggiorna la lista ed emette `stationsUpdated`.
   */
  function applyFuelFilter(message, type) {
    const carburante = els.carburante.value;
    currentStations = allStations
      .map((s) => ({ ...s, prezzo: priceFor(s.prezzi, carburante) }))
      .filter((s) => s.prezzo !== null)
      .sort((a, b) => a.prezzo - b.prezzo);
    renderStations(currentStations);
    if (message) {
      setStatus(els.status, message, type || 'info');
    } else if (!currentStations.length) {
      setStatus(els.status, allStations.length
        ? `Nessun distributore con ${carburante} in questa zona.`
        : 'Nessun distributore trovato.', null);
    } else {
      setStatus(els.status, '', null);
    }
    emitStationsUpdated(currentStations);
  }

  function renderStations(stations) {
    els.count.textContent = stations.length ? `${stations.length} risultati` : '';
    els.list.innerHTML = stations.map(stationTemplate).join('');
  }

  function stationTemplate(s) {
    const addr = [s.indirizzo, s.comune].filter(Boolean).map(escapeHtml).join(', ');
    return `
      <li class="station" data-station-id="${escapeHtml(s.id)}">
        <div class="station-main">
          <div class="station-info">
            <h3 class="station-name">${escapeHtml(s.nome || 'Distributore')}</h3>
            <div class="station-brand">${escapeHtml(s.bandiera)}</div>
            <div class="station-address muted">${addr}${s.provincia ? ' (' + escapeHtml(s.provincia) + ')' : ''}</div>
          </div>
          <div class="station-price">${formatPrice(s.prezzo)}</div>
        </div>
        <div class="station-actions">
          <button type="button" class="btn btn-small btn-outline" data-action="toggle-reports">Segnalazioni</button>
        </div>
        <div class="reports" hidden>
          <ul class="reports-list"></ul>
          ${isLogged ? `
            <form class="report-form" data-action="create-report">
              <textarea name="testo" rows="2" maxlength="1000" aria-label="Scrivi una segnalazione" placeholder="Scrivi una segnalazione…" required></textarea>
              <button type="submit" class="btn btn-small">Invia</button>
            </form>` : '<p class="muted small"><a href="/login">Accedi</a> per inviare una segnalazione.</p>'}
        </div>
      </li>`;
  }

  // -------------------------------------------------------------- reports

  function canEdit(report) {
    if (!isLogged) return false;
    const author = report.username ?? report.autore ?? report.user;
    return isAdmin || (author && author === currentUser.username);
  }

  function reportTemplate(r) {
    const author = r.username ?? r.autore ?? r.user ?? 'anonimo';
    const date = r.created_at ?? r.data ?? '';
    return `
      <li class="report" data-report-id="${escapeHtml(r.id)}">
        <div class="report-meta small muted">
          <strong>${escapeHtml(author)}</strong>${date ? ' · ' + escapeHtml(date) : ''}
        </div>
        <div class="report-text">${escapeHtml(r.testo ?? r.text ?? '')}</div>
        ${canEdit(r) ? `
          <div class="report-actions">
            <button type="button" class="link-btn" data-action="edit-report">Modifica</button>
            <button type="button" class="link-btn danger" data-action="delete-report">Elimina</button>
          </div>` : ''}
      </li>`;
  }

  async function loadReports(stationEl) {
    const stationId = stationEl.dataset.stationId;
    const list = stationEl.querySelector('.reports-list');
    list.innerHTML = '<li class="muted small">Caricamento…</li>';
    try {
      const data = await apiFetch('/api/reports?station_id=' + encodeURIComponent(stationId));
      const reports = Array.isArray(data) ? data : (data && data.reports) || [];
      list.innerHTML = reports.length
        ? reports.map(reportTemplate).join('')
        : '<li class="muted small">Nessuna segnalazione.</li>';
    } catch (err) {
      list.innerHTML = `<li class="status-error small">Errore: ${escapeHtml(err.message)}</li>`;
    }
  }

  async function createReport(stationEl, form) {
    const testo = form.testo.value.trim();
    if (!testo) return;
    const btn = form.querySelector('button[type="submit"]');
    btn.disabled = true;
    try {
      await apiFetch('/api/reports', jsonBody('POST', {
        station_id: stationEl.dataset.stationId,
        testo,
      }));
      form.reset();
      await loadReports(stationEl);
    } catch (err) {
      alert('Impossibile inviare la segnalazione: ' + err.message);
    } finally {
      btn.disabled = false;
    }
  }

  function startEditReport(reportEl) {
    if (reportEl.querySelector('.report-edit-form')) return;
    const textEl = reportEl.querySelector('.report-text');
    const actionsEl = reportEl.querySelector('.report-actions');
    const form = document.createElement('form');
    form.className = 'report-edit-form';
    form.dataset.action = 'update-report';
    form.innerHTML = `
      <textarea name="testo" rows="2" maxlength="1000" aria-label="Modifica segnalazione" required></textarea>
      <div class="report-actions">
        <button type="submit" class="btn btn-small">Salva</button>
        <button type="button" class="btn btn-small btn-outline" data-action="cancel-edit">Annulla</button>
      </div>`;
    form.testo.value = textEl.textContent;
    textEl.hidden = true;
    if (actionsEl) actionsEl.hidden = true;
    reportEl.appendChild(form);
    form.testo.focus();
  }

  function cancelEditReport(reportEl) {
    const form = reportEl.querySelector('.report-edit-form');
    if (form) form.remove();
    reportEl.querySelector('.report-text').hidden = false;
    const actions = reportEl.querySelector('.report-actions');
    if (actions) actions.hidden = false;
  }

  async function updateReport(stationEl, reportEl, form) {
    const testo = form.testo.value.trim();
    if (!testo) return;
    try {
      await apiFetch('/api/reports/' + encodeURIComponent(reportEl.dataset.reportId), jsonBody('PUT', { testo }));
      await loadReports(stationEl);
    } catch (err) {
      alert('Impossibile modificare la segnalazione: ' + err.message);
    }
  }

  async function deleteReport(stationEl, reportEl) {
    if (!confirm('Eliminare questa segnalazione?')) return;
    try {
      await apiFetch('/api/reports/' + encodeURIComponent(reportEl.dataset.reportId), { method: 'DELETE' });
      await loadReports(stationEl);
    } catch (err) {
      alert('Impossibile eliminare la segnalazione: ' + err.message);
    }
  }

  // ----------------------------------------------------------- upload CSV

  async function uploadCsv(e) {
    e.preventDefault();
    const file = els.uploadFile.files[0];
    if (!file) return;
    if (!file.name.toLowerCase().endsWith('.csv')) {
      setStatus(els.uploadStatus, 'Errore: selezionare un file con estensione .csv.', 'error');
      return;
    }
    if (file.size === 0 || file.size > MAX_CSV_BYTES) {
      setStatus(els.uploadStatus, 'Errore: dimensione del file CSV non valida (max 20 MB).', 'error');
      return;
    }
    const fd = new FormData();
    fd.append('file', file);
    const btn = els.uploadForm.querySelector('button[type="submit"]');
    btn.disabled = true;
    setStatus(els.uploadStatus, 'Caricamento in corso…', 'info');
    try {
      const data = await apiFetch('/api/upload-csv', { method: 'POST', body: fd });
      setStatus(els.uploadStatus, (data && (data.message || data.status)) || 'CSV caricato con successo.', 'success');
      els.uploadForm.reset();
      loadStations();
    } catch (err) {
      setStatus(els.uploadStatus, 'Errore upload: ' + err.message, 'error');
    } finally {
      btn.disabled = false;
    }
  }

  // --------------------------------------------------------------- events

  els.form.addEventListener('submit', (e) => {
    e.preventDefault();
    loadStations();
  });
  els.carburante.addEventListener('change', () => applyFuelFilter());
  els.tipo.addEventListener('change', updateLuogoPlaceholder);
  updateLuogoPlaceholder();

  // Delegazione eventi sulla lista distributori
  els.list.addEventListener('click', (e) => {
    const btn = e.target.closest('[data-action]');
    if (!btn || btn.tagName === 'FORM') return;
    const stationEl = btn.closest('.station');
    const reportEl = btn.closest('.report');

    switch (btn.dataset.action) {
      case 'toggle-reports': {
        const box = stationEl.querySelector('.reports');
        box.hidden = !box.hidden;
        if (!box.hidden) loadReports(stationEl);
        break;
      }
      case 'edit-report':
        startEditReport(reportEl);
        break;
      case 'cancel-edit':
        cancelEditReport(reportEl);
        break;
      case 'delete-report':
        deleteReport(stationEl, reportEl);
        break;
    }
  });

  els.list.addEventListener('submit', (e) => {
    const form = e.target;
    e.preventDefault();
    const stationEl = form.closest('.station');
    if (form.dataset.action === 'create-report') {
      createReport(stationEl, form);
    } else if (form.dataset.action === 'update-report') {
      updateReport(stationEl, form.closest('.report'), form);
    }
  });

  if (els.uploadForm) els.uploadForm.addEventListener('submit', uploadCsv);

  // API pubblica minima, utile al modulo mappa
  window.FuelUI = {
    getStations: () => currentStations.slice(),
    reload: loadStations,
  };

  loadStations();
})();
