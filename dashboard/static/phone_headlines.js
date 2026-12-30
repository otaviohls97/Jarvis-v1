/* JARVIS GPS Location Tracking & Session Headlines Briefing
 * - Always resolves current GPS location (native Android LocationManager + Geocoder
 *   or browser Geolocation API) and syncs to POST /api/phone/location.
 * - Jarvis Creator (Level 5) can also read every Jarvis Companion device's GPS
 *   location via GET /api/creator/locations.
 * - Automatically presents 10 live headlines at the start of every session:
 *     2 Global Economy, 2 Brazil Economy, 2 Science & Tech (Global/Brazil),
 *     2 International Relations, and 2 Local City headlines (via GPS).
 */
(function () {
  'use strict';

  const LOC_CACHE_KEY = 'jarvis_last_location_v1';
  const BRIEFED_SESSION_KEY = 'jarvis_session_briefed_v1';

  function loadCachedLocation() {
    try {
      const d = JSON.parse(localStorage.getItem(LOC_CACHE_KEY) || 'null');
      return (d && typeof d === 'object') ? d : null;
    } catch (_) {
      return null;
    }
  }

  function saveCachedLocation(loc) {
    try { localStorage.setItem(LOC_CACHE_KEY, JSON.stringify(loc)); } catch (_) {}
  }

  async function reverseGeocode(lat, lon) {
    try {
      const url = `https://nominatim.openstreetmap.org/reverse?format=jsonv2&lat=${encodeURIComponent(lat)}&lon=${encodeURIComponent(lon)}&accept-language=pt-BR`;
      const resp = await fetch(url);
      if (!resp.ok) return {};
      const data = await resp.json();
      const addr = data.address || {};
      return {
        city: addr.city || addr.town || addr.municipality || addr.village || addr.county || '',
        state: addr.state || '',
        country: addr.country || '',
      };
    } catch (_) {
      return {};
    }
  }

  function getBrowserGps() {
    return new Promise((resolve) => {
      if (!navigator.geolocation) return resolve(null);
      navigator.geolocation.getCurrentPosition(
        (pos) => resolve({
          ok: true,
          lat: pos.coords.latitude,
          lon: pos.coords.longitude,
          accuracy: pos.coords.accuracy || 0,
          city: '',
          state: '',
          country: '',
        }),
        () => resolve(null),
        { enableHighAccuracy: true, timeout: 7000, maximumAge: 120000 }
      );
    });
  }

  async function syncAndGetLocation(apiFn) {
    let loc = null;
    if (window.JarvisAndroid && typeof window.JarvisAndroid.getGpsLocation === 'function') {
      try {
        const raw = JSON.parse(window.JarvisAndroid.getGpsLocation() || '{}');
        if (raw && raw.ok && typeof raw.lat === 'number' && typeof raw.lon === 'number') {
          loc = raw;
        }
      } catch (_) {}
    }
    if (!loc) loc = await getBrowserGps();
    if (!loc) return loadCachedLocation();

    if (!loc.city && loc.lat && loc.lon) {
      const geo = await reverseGeocode(loc.lat, loc.lon);
      loc.city = geo.city || loc.city || '';
      loc.state = geo.state || loc.state || '';
      loc.country = geo.country || loc.country || '';
    }
    loc.app_type = window.JARVIS_CREATOR_MODE ? 'creator' : 'companion';
    loc.updated_at = new Date().toISOString();
    saveCachedLocation(loc);

    if (typeof apiFn === 'function') {
      try {
        const saved = await apiFn('/api/phone/location', {
          method: 'POST',
          body: JSON.stringify({
            lat: loc.lat,
            lon: loc.lon,
            city: loc.city || '',
            state: loc.state || '',
            country: loc.country || '',
            accuracy: loc.accuracy || 0,
            app_type: loc.app_type,
          }),
        });
        if (saved && saved.ok && saved.location) {
          saveCachedLocation(saved.location);
          return saved.location;
        }
      } catch (_) {}
    }
    return loc;
  }

  async function getCompanionLocations(apiFn) {
    if (!window.JARVIS_CREATOR_MODE) {
      return { ok: false, error: 'Acesso à localização do Companion restrito ao Jarvis Creator.', locations: [] };
    }
    if (typeof apiFn !== 'function') {
      return { ok: false, error: 'Conecte ao Jarvis PC para consultar o GPS do Companion.', locations: [] };
    }
    try {
      const data = await apiFn('/api/creator/locations');
      return (data && data.ok) ? data : { ok: false, locations: [] };
    } catch (err) {
      return { ok: false, error: err.message, locations: [] };
    }
  }

  async function fetchRssFallback(query, limit) {
    try {
      const rssUrl = `https://news.google.com/rss/search?q=${encodeURIComponent(query)}&hl=pt-BR&gl=BR&ceid=BR:pt-419`;
      const api = `https://api.rss2json.com/v1/api.json?rss_url=${encodeURIComponent(rssUrl)}`;
      const r = await fetch(api);
      if (!r.ok) return [];
      const data = await r.json();
      return (data.items || []).slice(0, limit).map((it) => ({
        title: String(it.title || '').slice(0, 200),
        source: String(it.author || '').slice(0, 60),
        link: String(it.link || ''),
        pubDate: String(it.pubDate || ''),
      }));
    } catch (_) {
      return [];
    }
  }

  async function fetchHeadlines(apiFn, explicitCity) {
    const loc = loadCachedLocation();
    const city = String(explicitCity || (loc && loc.city) || 'Brasil').trim() || 'Brasil';

    if (typeof apiFn === 'function') {
      try {
        const data = await apiFn('/api/phone/headlines?city=' + encodeURIComponent(city));
        if (data && data.ok && Array.isArray(data.categories)) return data;
      } catch (_) {}
    }

    // Standalone fallback directly from mobile when PC is offline
    const specs = [
      ['economia_mundial', 'Economia Mundial', 'economia mundial mercado financeiro global'],
      ['economia_brasil', 'Economia no Brasil', 'economia Brasil dólar inflação Selic'],
      ['ciencia_tech', 'Ciência e Tecnologia', 'ciência tecnologia inovação Brasil mundo'],
      ['relacoes_internacionais', 'Relações Internacionais', 'relações internacionais geopolítica diplomacia'],
      ['local', `Notícias de ${city}`, `${city} notícias hoje`],
    ];
    const lists = await Promise.all(specs.map((s) => fetchRssFallback(s[2], 2)));
    const categories = specs.map((s, i) => ({ id: s[0], label: s[1], items: lists[i] }));
    const speech = [`Principais manchetes agora (local: ${city}):`];
    for (const c of categories) {
      if (c.items.length) {
        speech.push(`${c.label}: ${c.items.map((x) => x.title.split(' - ')[0]).join('; ')}.`);
      }
    }
    return {
      ok: true,
      city,
      updated_at: new Date().toISOString(),
      categories,
      total: categories.reduce((acc, c) => acc + c.items.length, 0),
      speech_summary: speech.join(' '),
    };
  }

  function formatBriefingText(data) {
    if (!data || !Array.isArray(data.categories)) return '';
    const lines = [`📰 Principais manchetes — Local: ${data.city || 'Brasil'}`];
    for (const cat of data.categories) {
      lines.push(`\n• ${cat.label}:`);
      if (!cat.items || !cat.items.length) {
        lines.push('  (sem manchetes disponíveis agora)');
      } else {
        for (const it of cat.items) {
          lines.push(`  - ${it.title}`);
        }
      }
    }
    return lines.join('\n');
  }

  async function runSessionBriefing(apiFn, addMsgFn, speakFn, force) {
    if (!force) {
      try {
        if (sessionStorage.getItem(BRIEFED_SESSION_KEY) === '1') return null;
        sessionStorage.setItem(BRIEFED_SESSION_KEY, '1');
      } catch (_) {}
    }
    const loc = await syncAndGetLocation(apiFn);
    const data = await fetchHeadlines(apiFn, loc && loc.city);
    if (data && data.total > 0) {
      const formatted = formatBriefingText(data);
      if (typeof addMsgFn === 'function') addMsgFn('j', formatted);
      if (typeof speakFn === 'function' && data.speech_summary) {
        speakFn(data.speech_summary, false);
      }
    }
    return data;
  }

  window.JarvisHeadlines = {
    loadCachedLocation,
    syncAndGetLocation,
    getCompanionLocations,
    fetchHeadlines,
    formatBriefingText,
    runSessionBriefing,
  };
})();
