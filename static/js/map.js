/* ==========================================================
 *  map.js — Modulo mappa Leaflet per l'MVP Prezzi Carburanti
 *  Dipendenze: Leaflet.js (caricato via CDN prima di questo file)
 *  Comunicazione: riceve dati solo da stationsUpdated / FuelUI
 * ========================================================== */
(function () {
  'use strict';

  /* ── Costanti colori ──────────────────────────────────── */
  var COLOR_BEST   = '#0b6e4f';   // --primary (verde)
  var COLOR_NORMAL = '#3a7bd5';   // blu standard
  var COLOR_NO_PRICE = '#888';    // grigio per chi non ha prezzo

  /* ── Inizializzazione mappa ───────────────────────────── */
  var map = L.map('map', {
    center: [41.1171, 16.8719],   // Puglia / Bari
    zoom: 9,
    zoomControl: true
  });

  L.tileLayer('https://{s}.tile.openstreetmap.org/{z}/{x}/{y}.png', {
    attribution:
      '&copy; <a href="https://www.openstreetmap.org/copyright">OpenStreetMap</a> contributors',
    maxZoom: 19
  }).addTo(map);

  /* Layer group dedicato ai marker — viene svuotato ad ogni aggiornamento */
  var markersLayer = L.layerGroup().addTo(map);

  /* ── Costruzione sicura del popup (DOM API, niente innerHTML) ── */
  function buildPopupContent(station) {
    var container = document.createElement('div');
    container.className = 'map-popup';

    // Nome
    var elName = document.createElement('strong');
    elName.textContent = station.nome || 'Senza nome';
    container.appendChild(elName);

    // Bandiera
    if (station.bandiera) {
      var elBrand = document.createElement('em');
      elBrand.textContent = ' — ' + station.bandiera;
      container.appendChild(elBrand);
    }

    container.appendChild(document.createElement('br'));

    // Indirizzo + Comune + (Provincia)
    var addressParts = [];
    if (station.indirizzo) addressParts.push(station.indirizzo);
    if (station.comune)    addressParts.push(station.comune);
    if (station.provincia) addressParts.push('(' + station.provincia + ')');

    if (addressParts.length) {
      var elAddr = document.createElement('span');
      elAddr.textContent = addressParts.join(', ');
      container.appendChild(elAddr);
      container.appendChild(document.createElement('br'));
    }

    // Prezzo
    var elPrice = document.createElement('span');
    elPrice.style.fontWeight = 'bold';
    if (station.prezzo !== null && station.prezzo !== undefined) {
      elPrice.textContent = station.prezzo.toFixed(3) + ' €/l';
    } else {
      elPrice.textContent = 'n.d.';
    }
    container.appendChild(elPrice);

    return container;
  }

  /* ── Rendering dei distributori sulla mappa ────────────── */
  function renderStations(stations) {
    // Svuota i marker precedenti
    markersLayer.clearLayers();

    if (!Array.isArray(stations) || stations.length === 0) {
      return;
    }

    // Filtra: solo distributori con coordinate valide
    var valid = stations.filter(function (s) {
      return Number.isFinite(s.lat) && Number.isFinite(s.lon);
    });

    if (valid.length === 0) {
      return;
    }

    // Trova il prezzo minimo tra chi ha prezzo !== null
    var minPrice = Infinity;
    valid.forEach(function (s) {
      if (s.prezzo !== null && s.prezzo !== undefined && Number.isFinite(s.prezzo)) {
        if (s.prezzo < minPrice) {
          minPrice = s.prezzo;
        }
      }
    });
    var hasMinPrice = Number.isFinite(minPrice);

    // Bounds per fitBounds
    var boundsCoords = [];

    valid.forEach(function (s) {
      var isBest =
        hasMinPrice &&
        s.prezzo !== null &&
        s.prezzo !== undefined &&
        s.prezzo === minPrice;

      var hasPrice =
        s.prezzo !== null &&
        s.prezzo !== undefined &&
        Number.isFinite(s.prezzo);

      var color  = isBest ? COLOR_BEST : (hasPrice ? COLOR_NORMAL : COLOR_NO_PRICE);
      var radius = isBest ? 10 : 7;

      var marker = L.circleMarker([s.lat, s.lon], {
        radius: radius,
        fillColor: color,
        color: isBest ? '#064a35' : '#2a5ba0',
        weight: isBest ? 2.5 : 1.5,
        opacity: 1,
        fillOpacity: 0.85
      });

      marker.bindPopup(buildPopupContent(s), { maxWidth: 280 });
      markersLayer.addLayer(marker);
      boundsCoords.push([s.lat, s.lon]);
    });

    // Adatta la vista
    if (boundsCoords.length > 0) {
      var bounds = L.latLngBounds(boundsCoords);
      map.fitBounds(bounds, { padding: [30, 30], maxZoom: 15 });
    }
  }

  /* ── Collegamento con ui.js ────────────────────────────── */

  // 1. Ascolta aggiornamenti futuri
  document.addEventListener('stationsUpdated', function (e) {
    renderStations(e.detail);
  });

  // 2. Se ui.js ha già caricato i dati prima di noi, renderizza subito
  if (window.FuelUI && typeof window.FuelUI.getStations === 'function') {
    var cached = window.FuelUI.getStations();
    if (cached && cached.length) {
      renderStations(cached);
    }
  }

})();
