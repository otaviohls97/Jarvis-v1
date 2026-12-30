/* JARVIS Synaptic Mind Map & Continuous Conversation Learning Engine
 * Mirrors memory/associative_memory.py on Android (Jarvis Creator & Companion):
 * - Builds a local synaptic graph (nodes + Dice-similarity & same-session links)
 * - Learns automatically from every conversation turn (chat, voice, Gemini Live, Gemma)
 * - Extracts durable facts (identity, preferences, projects, wishes, notes) into memory
 * - Injects relevant cross-session recall context into future prompts
 * - Renders an interactive glowing Canvas mind map with animated synaptic pulses
 */
(function () {
  'use strict';

  const GRAPH_KEY = 'jarvis_synaptic_graph_v1';
  const SESSION_KEY = 'jarvis_mindmap_session_id';
  const MAX_NODES = 180;
  const MIN_SIMILARITY = 0.12;
  const MAX_LINKS_PER_NODE = 6;

  const STOP_WORDS = new Set(
    ('a o os as um uma uns umas de da do das dos em no na nos nas por para ' +
     'com sem sobre que se e ou mas como mais menos muito pouco eu tu voce ' +
     'voces ele ela eles elas meu minha meus minhas seu sua seus suas isto ' +
     'isso aquilo the an and or but if then than this that these those of ' +
     'in on at to for from with without about is are was were be been being ' +
     'you your i we they he she it me my our their his her as by').split(/\s+/)
  );

  const SECRET_RE = /\b(?:sk|pk|AIza|ghp|gho|xoxb|xoxp)[-_A-Za-z0-9]{12,}\b|\b(?:\d[ -]*?){13,19}\b|\b(?:senha|password|pin|cvv|otp|código de verificação)\s*[:=]?\s*\S{3,}/i;

  const CAT_COLORS = {
    identity: '#38bdf8',      // cyan
    preferences: '#34d399',   // emerald
    projects: '#a78bfa',      // violet
    relationships: '#fbbf24', // amber
    wishes: '#f472b6',        // pink
    notes: '#60a5fa',         // sky
    conversation: '#94a3b8',  // slate-blue
    paths: '#2dd4bf',         // teal
  };

  const FACT_PATTERNS = [
    { cat: 'identity', key: 'nome', re: /\b(?:meu nome é|me chamo|pode me chamar de|my name is)\s+([^.,;!\n]{2,50})/i },
    { cat: 'identity', key: 'localizacao', re: /\b(?:moro em|vivo em|estou em|i live in)\s+([^.,;!\n]{2,60})/i },
    { cat: 'preferences', key: 'preferencia', re: /\b(?:eu gosto de|eu adoro|eu prefiro|prefiro que|i like|i prefer)\s+([^.,;!\n]{3,90})/i },
    { cat: 'projects', key: 'projeto', re: /\b(?:meu projeto|estou trabalhando em|estou criando|estou desenvolvendo)\s+([^.,;!\n]{3,90})/i },
    { cat: 'wishes', key: 'objetivo', re: /\b(?:eu quero|meu objetivo é|pretendo|preciso lembrar de)\s+([^.,;!\n]{3,90})/i },
    { cat: 'notes', key: 'lembrete', re: /\b(?:lembre(?:-se)? que|não esqueça que|anota aí|anote que|salve na memória)\s+([^.,;!\n]{3,120})/i },
  ];

  function sessionId() {
    try {
      let sid = sessionStorage.getItem(SESSION_KEY);
      if (!sid) {
        sid = 'ses_' + Date.now().toString(36) + '_' + Math.random().toString(36).slice(2, 6);
        sessionStorage.setItem(SESSION_KEY, sid);
      }
      return sid;
    } catch (_) {
      return 'ses_mobile';
    }
  }

  function tokenize(text) {
    const clean = String(text || '')
      .normalize('NFKC')
      .toLowerCase()
      .replace(/[^a-z0-9áàâãéêíóôõúçüñ]+/g, ' ');
    const words = clean.split(/\s+/).filter((w) => w.length > 2);
    const filtered = words.filter((w) => !STOP_WORDS.has(w));
    return Array.from(new Set((filtered.length ? filtered : words).slice(0, 80)));
  }

  function loadGraph() {
    try {
      const raw = JSON.parse(localStorage.getItem(GRAPH_KEY) || 'null');
      if (raw && Array.isArray(raw.nodes) && Array.isArray(raw.links)) {
        return raw;
      }
    } catch (_) {}
    return { nodes: [], links: [], updated_at: '' };
  }

  function saveGraph(g) {
    try {
      if (g.nodes.length > MAX_NODES) {
        // Keep facts first, then newest conversations
        g.nodes.sort((a, b) => {
          const af = a.category === 'conversation' ? 1 : 0;
          const bf = b.category === 'conversation' ? 1 : 0;
          if (af !== bf) return af - bf;
          return String(b.updated || '').localeCompare(String(a.updated || ''));
        });
        g.nodes = g.nodes.slice(0, MAX_NODES);
        const keep = new Set(g.nodes.map((n) => n.id));
        g.links = g.links.filter((l) => keep.has(l.source_id) && keep.has(l.target_id));
      }
      g.updated_at = new Date().toISOString();
      localStorage.setItem(GRAPH_KEY, JSON.stringify(g));
    } catch (_) {}
  }

  function rebuildLinksForNode(g, node) {
    const nid = node.id;
    const terms = new Set(tokenize(`${node.key || ''} ${node.value || ''}`));
    g.links = g.links.filter((l) => l.source_id !== nid && l.target_id !== nid);
    if (!terms.size) return;

    const scored = [];
    for (const other of g.nodes) {
      if (other.id === nid) continue;
      if (node.session_id && node.category === 'conversation' && other.category === 'conversation'
          && other.session_id === node.session_id) {
        // Link recent same-session turns
        const pair = [nid, other.id].sort();
        g.links.push({ source_id: pair[0], target_id: pair[1], kind: 'same-session', similarity: 1.0 });
      }
      const otherTerms = tokenize(`${other.key || ''} ${other.value || ''}`);
      if (!otherTerms.length) continue;
      let common = 0;
      for (const t of otherTerms) {
        if (terms.has(t)) common++;
      }
      if (!common) continue;
      const sim = (2 * common) / (terms.size + otherTerms.length);
      if (sim >= MIN_SIMILARITY) {
        scored.push({ otherId: other.id, sim: Math.round(sim * 1000) / 1000 });
      }
    }
    scored.sort((a, b) => b.sim - a.sim);
    for (const s of scored.slice(0, MAX_LINKS_PER_NODE)) {
      const pair = [nid, s.otherId].sort();
      if (!g.links.some((l) => l.source_id === pair[0] && l.target_id === pair[1] && l.kind === 'similar')) {
        g.links.push({ source_id: pair[0], target_id: pair[1], kind: 'similar', similarity: s.sim });
      }
    }
  }

  function upsertNode(nodeData) {
    const id = String(nodeData.id || '');
    const value = String(nodeData.value || '').trim();
    if (!id || !value || SECRET_RE.test(value)) return null;
    const g = loadGraph();
    const clean = {
      id,
      category: String(nodeData.category || 'notes'),
      key: String(nodeData.key || 'nota').slice(0, 80),
      value: value.slice(0, 420),
      updated: String(nodeData.updated || new Date().toISOString()),
      session_id: String(nodeData.session_id || ''),
    };
    const idx = g.nodes.findIndex((n) => n.id === id);
    if (idx >= 0) {
      g.nodes[idx] = clean;
    } else {
      g.nodes.unshift(clean);
    }
    rebuildLinksForNode(g, clean);
    saveGraph(g);
    return clean;
  }

  function ingestLocalMemoriesAndPaths() {
    let added = 0;
    try {
      const agent = window.JarvisMobileAgent || window.JarvisPhoneAgent;
      if (agent && (typeof agent.getMemory === 'function' || typeof agent.loadMemory === 'function')) {
        const mem = typeof agent.getMemory === 'function' ? agent.getMemory() : agent.loadMemory();
        const list = Array.isArray(mem.memories) ? mem.memories : [];
        for (const m of list.slice(0, 80)) {
          if (!m || !m.key || !m.value) continue;
          const cat = m.category || 'notes';
          upsertNode({
            id: `fact:${cat}:${m.key}`,
            category: cat,
            key: m.key,
            value: m.value,
            updated: m.updated || '',
          });
          added++;
        }
      }
    } catch (_) {}

    try {
      if (window.JarvisAndroid && typeof window.JarvisAndroid.getLearnedPaths === 'function') {
        const paths = JSON.parse(window.JarvisAndroid.getLearnedPaths() || '[]');
        for (const p of paths.slice(0, 25)) {
          if (!p || (!p.app && !p.target)) continue;
          upsertNode({
            id: `path:${p.id || p.app + ':' + p.target}`,
            category: 'paths',
            key: `${p.app || 'app'} · ${p.action || 'ação'}`,
            value: p.target || p.screen || '',
            updated: p.timestamp || '',
          });
          added++;
        }
      }
    } catch (_) {}
    return added;
  }

  function extractFactsFromText(text) {
    const clean = String(text || '').trim();
    if (!clean || clean.length < 8 || SECRET_RE.test(clean)) return [];
    const found = [];
    for (const rule of FACT_PATTERNS) {
      const m = clean.match(rule.re);
      if (m && m[1]) {
        const val = m[1].trim().replace(/[.,;!?]+$/, '');
        if (val.length >= 2) {
          const suffix = rule.key === 'lembrete' || rule.key === 'preferencia'
            ? '_' + Math.abs(hashStr(val)).toString(36).slice(0, 4)
            : '';
          found.push({ category: rule.cat, key: rule.key + suffix, value: val });
        }
      }
    }
    return found;
  }

  function hashStr(s) {
    let h = 0;
    for (let i = 0; i < s.length; i++) h = ((h << 5) - h + s.charCodeAt(i)) | 0;
    return h;
  }

  let lastLearnedText = '';
  let lastLearnedAt = 0;

  function learnFromTurn(role, text, opts) {
    const clean = String(text || '').trim();
    if (!clean || clean.length < 4 || SECRET_RE.test(clean)) return null;
    const now = Date.now();
    // Deduplicate identical consecutive echoes
    if (clean === lastLearnedText && now - lastLearnedAt < 4000) return null;
    lastLearnedText = clean;
    lastLearnedAt = now;

    const r = (role === 'assistant' || role === 'model') ? 'assistant' : 'user';
    const sid = sessionId();
    const node = upsertNode({
      id: `turn:${now.toString(36)}_${Math.random().toString(36).slice(2, 5)}`,
      category: 'conversation',
      key: r === 'user' ? 'Você' : 'Jarvis',
      value: clean,
      updated: new Date(now).toISOString(),
      session_id: sid,
    });

    // Extract durable facts from user messages and store in long-term mobile memory
    if (r === 'user') {
      const facts = extractFactsFromText(clean);
      for (const f of facts) {
        upsertNode({
          id: `fact:${f.category}:${f.key}`,
          category: f.category,
          key: f.key,
          value: f.value,
          updated: new Date(now).toISOString(),
        });
        try {
          if (window.JarvisPhoneAgent && typeof window.JarvisPhoneAgent.addMemory === 'function') {
            window.JarvisPhoneAgent.addMemory(f.category, f.key, f.value);
          }
        } catch (_) {}
      }
    }

    // Forward to PC associative memory if API callback is provided
    const apiFn = opts && typeof opts.api === 'function' ? opts.api : null;
    if (apiFn) {
      apiFn('/api/phone/memory/learn', {
        method: 'POST',
        body: JSON.stringify({ role: r, text: clean.slice(0, 1200), session_id: sid }),
      }).catch(() => {});
    }

    if (activeCanvas) {
      render(activeCanvas, activeDetailEl, activeFilter);
    }
    return node;
  }

  function buildRecallContext(query, limit) {
    const cap = Math.max(1, Math.min(12, limit || 6));
    const g = loadGraph();
    if (!g.nodes.length) return '';
    const qTerms = new Set(tokenize(query || ''));
    const ranked = g.nodes.map((n) => {
      let score = 0.05;
      if (qTerms.size) {
        const nTerms = tokenize(`${n.key} ${n.value}`);
        let common = 0;
        for (const t of nTerms) if (qTerms.has(t)) common++;
        if (nTerms.length) score = common / Math.sqrt(qTerms.size * nTerms.length);
      }
      // Boost durable facts over raw conversation turns
      if (n.category !== 'conversation') score += 0.15;
      return { node: n, score };
    });
    ranked.sort((a, b) => {
      if (Math.abs(b.score - a.score) > 0.01) return b.score - a.score;
      return String(b.node.updated || '').localeCompare(String(a.node.updated || ''));
    });
    const top = ranked.slice(0, cap).filter((x) => x.score > 0.05);
    if (!top.length) return '';
    const lines = top.map((x) => `- [${x.node.category}] ${x.node.key}: ${x.node.value}`);
    return `\n[MEMÓRIA SINÁPTICA DE SESSÕES ANTERIORES]:\n${lines.join('\n')}\n`;
  }

  async function syncFromPC(apiFn) {
    ingestLocalMemoriesAndPaths();
    if (typeof apiFn !== 'function') return loadGraph();
    try {
      const data = await apiFn('/api/phone/memory/graph?limit=160');
      if (data && data.ok && Array.isArray(data.nodes)) {
        const g = loadGraph();
        const byId = new Map(g.nodes.map((n) => [n.id, n]));
        for (const n of data.nodes) {
          if (!n || !n.id) continue;
          const prev = byId.get(n.id);
          if (!prev || String(n.updated || '') >= String(prev.updated || '')) {
            byId.set(n.id, {
              id: n.id,
              category: n.category || 'notes',
              key: n.key || n.item_key || 'nota',
              value: n.value || '',
              updated: n.updated || '',
              session_id: n.session_id || '',
            });
          }
        }
        g.nodes = Array.from(byId.values());
        const linkKeys = new Set(g.links.map((l) => `${l.source_id}|${l.target_id}|${l.kind}`));
        for (const lk of (data.links || [])) {
          const k = `${lk.source_id}|${lk.target_id}|${lk.kind}`;
          if (!linkKeys.has(k) && byId.has(lk.source_id) && byId.has(lk.target_id)) {
            g.links.push(lk);
            linkKeys.add(k);
          }
        }
        saveGraph(g);
      }
    } catch (_) {}
    return loadGraph();
  }

  // ── Interactive Synaptic Canvas Renderer ──────────────────────────────────

  let activeCanvas = null;
  let activeDetailEl = null;
  let activeFilter = '';
  let layoutNodes = [];
  let layoutLinks = [];
  let selectedId = null;
  let panX = 0;
  let panY = 0;
  let zoom = 1;
  let dragging = false;
  let dragMoved = false;
  let lastPointer = { x: 0, y: 0 };
  let animRaf = 0;
  let pulsePhase = 0;

  function ensureCanvasBound(canvas) {
    if (canvas.__jarvisMapBound) return;
    canvas.__jarvisMapBound = true;

    canvas.addEventListener('pointerdown', (e) => {
      dragging = true;
      dragMoved = false;
      lastPointer = { x: e.clientX, y: e.clientY };
      canvas.setPointerCapture(e.pointerId);
    });
    canvas.addEventListener('pointermove', (e) => {
      if (!dragging) return;
      const dx = e.clientX - lastPointer.x;
      const dy = e.clientY - lastPointer.y;
      if (Math.abs(dx) + Math.abs(dy) > 3) dragMoved = true;
      panX += dx;
      panY += dy;
      lastPointer = { x: e.clientX, y: e.clientY };
    });
    canvas.addEventListener('pointerup', (e) => {
      dragging = false;
      if (!dragMoved) {
        const rect = canvas.getBoundingClientRect();
        const sx = e.clientX - rect.left;
        const sy = e.clientY - rect.top;
        const cx = rect.width / 2 + panX;
        const cy = rect.height / 2 + panY;
        const wx = (sx - cx) / zoom;
        const wy = (sy - cy) / zoom;
        let hit = null;
        let best = 24;
        for (const n of layoutNodes) {
          const d = Math.hypot(n.x - wx, n.y - wy);
          if (d < best) { best = d; hit = n; }
        }
        selectedId = hit ? hit.id : null;
        updateDetail(hit);
      }
    });
    canvas.addEventListener('wheel', (e) => {
      e.preventDefault();
      zoom = Math.max(0.45, Math.min(2.6, zoom * (e.deltaY > 0 ? 0.9 : 1.1)));
    }, { passive: false });
  }

  function updateDetail(node) {
    if (!activeDetailEl) return;
    if (!node) {
      const g = loadGraph();
      activeDetailEl.innerHTML =
        `<span style="color:#94a3b8;">Toque em um nó para ver as sinapses. ` +
        `<strong style="color:#38bdf8;">${g.nodes.length}</strong> nós · ` +
        `<strong style="color:#34d399;">${g.links.length}</strong> sinapses.</span>`;
      return;
    }
    const related = layoutLinks
      .filter((l) => l.source.id === node.id || l.target.id === node.id)
      .map((l) => {
        const other = l.source.id === node.id ? l.target : l.source;
        const pct = Math.round((l.similarity || 0) * 100);
        return `<span style="display:inline-block;margin:2px 4px 0 0;padding:2px 7px;border-radius:99px;background:#1e293b;color:${CAT_COLORS[other.category] || '#cbd5e1'};font-size:11px;">${escapeHtml(other.key)} (${pct}%)</span>`;
      })
      .slice(0, 6)
      .join('');
    activeDetailEl.innerHTML =
      `<div style="color:${CAT_COLORS[node.category] || '#38bdf8'};font-weight:700;font-size:12px;">` +
      `[${escapeHtml(node.category)}] ${escapeHtml(node.key)}</div>` +
      `<div style="color:#e2e8f0;font-size:12px;margin:3px 0;">${escapeHtml(node.value)}</div>` +
      (related ? `<div style="margin-top:4px;">${related}</div>` : '');
  }

  function escapeHtml(s) {
    return String(s || '').replace(/[&<>"']/g, (c) => ({
      '&': '&amp;', '<': '&lt;', '>': '&gt;', '"': '&quot;', "'": '&#39;',
    }[c]));
  }

  function render(canvas, detailEl, filterQuery) {
    if (!canvas) return;
    activeCanvas = canvas;
    activeDetailEl = detailEl || activeDetailEl;
    activeFilter = String(filterQuery || '').trim().toLowerCase();
    ensureCanvasBound(canvas);
    ingestLocalMemoriesAndPaths();

    const g = loadGraph();
    const filtered = activeFilter
      ? g.nodes.filter((n) => `${n.category} ${n.key} ${n.value}`.toLowerCase().includes(activeFilter))
      : g.nodes;
    const subset = filtered.slice(0, 65);
    const keep = new Set(subset.map((n) => n.id));

    const prevPos = new Map(layoutNodes.map((n) => [n.id, { x: n.x, y: n.y }]));
    const radiusBase = Math.min(canvas.clientWidth || 320, canvas.clientHeight || 260) * 0.34;
    layoutNodes = subset.map((n, idx) => {
      const old = prevPos.get(n.id);
      const angle = (idx / Math.max(1, subset.length)) * Math.PI * 2;
      const ring = n.category === 'conversation' ? 1.15 : (n.category === 'paths' ? 0.92 : 0.65);
      return {
        ...n,
        x: old ? old.x : Math.cos(angle) * radiusBase * ring,
        y: old ? old.y : Math.sin(angle) * radiusBase * ring,
        vx: 0,
        vy: 0,
      };
    });
    const nodeMap = new Map(layoutNodes.map((n) => [n.id, n]));
    layoutLinks = g.links
      .filter((l) => keep.has(l.source_id) && keep.has(l.target_id))
      .map((l) => ({
        source: nodeMap.get(l.source_id),
        target: nodeMap.get(l.target_id),
        kind: l.kind,
        similarity: l.similarity || 0.2,
      }));

    // Quick force-directed stabilization (45 iterations)
    for (let step = 0; step < 45; step++) {
      for (let i = 0; i < layoutNodes.length; i++) {
        const a = layoutNodes[i];
        a.vx += -a.x * 0.004;
        a.vy += -a.y * 0.004;
        for (let j = i + 1; j < layoutNodes.length; j++) {
          const b = layoutNodes[j];
          let dx = b.x - a.x;
          let dy = b.y - a.y;
          let dist = Math.hypot(dx, dy) || 0.1;
          if (dist < 110) {
            const f = (1 - dist / 110) * 1.8;
            dx /= dist; dy /= dist;
            a.vx -= dx * f; a.vy -= dy * f;
            b.vx += dx * f; b.vy += dy * f;
          }
        }
      }
      for (const l of layoutLinks) {
        const dx = l.target.x - l.source.x;
        const dy = l.target.y - l.source.y;
        const dist = Math.hypot(dx, dy) || 0.1;
        const targetDist = l.kind === 'same-session' ? 54 : 76;
        const f = (dist - targetDist) * 0.035;
        const ux = dx / dist, uy = dy / dist;
        l.source.vx += ux * f; l.source.vy += uy * f;
        l.target.vx -= ux * f; l.target.vy -= uy * f;
      }
      for (const n of layoutNodes) {
        n.x += n.vx * 0.65;
        n.y += n.vy * 0.65;
        n.vx *= 0.5;
        n.vy *= 0.5;
      }
    }

    updateDetail(selectedId ? nodeMap.get(selectedId) : null);
    if (!animRaf) drawLoop();
  }

  function drawLoop() {
    if (!activeCanvas || !document.body.contains(activeCanvas)) {
      animRaf = 0;
      return;
    }
    const dpr = window.devicePixelRatio || 1;
    const w = activeCanvas.clientWidth || 320;
    const h = activeCanvas.clientHeight || 260;
    if (activeCanvas.width !== Math.round(w * dpr) || activeCanvas.height !== Math.round(h * dpr)) {
      activeCanvas.width = Math.round(w * dpr);
      activeCanvas.height = Math.round(h * dpr);
    }
    const ctx = activeCanvas.getContext('2d');
    ctx.setTransform(dpr, 0, 0, dpr, 0, 0);
    ctx.fillStyle = '#050811';
    ctx.fillRect(0, 0, w, h);

    // Subtle radial neural core glow
    const grad = ctx.createRadialGradient(w / 2, h / 2, 10, w / 2, h / 2, Math.max(w, h) * 0.55);
    grad.addColorStop(0, 'rgba(56,189,248,0.11)');
    grad.addColorStop(1, 'rgba(5,8,17,0)');
    ctx.fillStyle = grad;
    ctx.fillRect(0, 0, w, h);

    ctx.save();
    ctx.translate(w / 2 + panX, h / 2 + panY);
    ctx.scale(zoom, zoom);

    pulsePhase = (pulsePhase + 0.012) % 1;

    // Draw synapses (edges) + animated neural pulses
    for (let i = 0; i < layoutLinks.length; i++) {
      const l = layoutLinks[i];
      const highlight = selectedId && (l.source.id === selectedId || l.target.id === selectedId);
      ctx.beginPath();
      ctx.moveTo(l.source.x, l.source.y);
      ctx.lineTo(l.target.x, l.target.y);
      if (highlight) {
        ctx.strokeStyle = 'rgba(56,189,248,0.85)';
        ctx.lineWidth = 2.0;
      } else if (l.kind === 'same-session') {
        ctx.strokeStyle = 'rgba(148,163,184,0.34)';
        ctx.lineWidth = 1.1;
      } else {
        ctx.strokeStyle = `rgba(56,189,248,${Math.min(0.45, 0.14 + l.similarity * 0.5)})`;
        ctx.lineWidth = 1.0;
      }
      ctx.stroke();

      // Traveling synaptic pulse dot
      if (highlight || i % 3 === 0) {
        const t = (pulsePhase + i * 0.17) % 1;
        const px = l.source.x + (l.target.x - l.source.x) * t;
        const py = l.source.y + (l.target.y - l.source.y) * t;
        ctx.beginPath();
        ctx.arc(px, py, highlight ? 2.4 : 1.4, 0, Math.PI * 2);
        ctx.fillStyle = highlight ? '#7dd3fc' : 'rgba(56,189,248,0.65)';
        ctx.fill();
      }
    }

    // Draw nodes
    ctx.font = '10px system-ui, -apple-system, sans-serif';
    ctx.textAlign = 'center';
    for (const n of layoutNodes) {
      const color = CAT_COLORS[n.category] || '#38bdf8';
      const isSel = n.id === selectedId;
      const r = isSel ? 9 : (n.category === 'conversation' ? 4.8 : 6.6);
      ctx.beginPath();
      ctx.arc(n.x, n.y, r + 4, 0, Math.PI * 2);
      ctx.fillStyle = isSel ? 'rgba(56,189,248,0.32)' : 'rgba(15,23,42,0.5)';
      ctx.fill();

      ctx.beginPath();
      ctx.arc(n.x, n.y, r, 0, Math.PI * 2);
      ctx.fillStyle = color;
      ctx.fill();

      if (isSel || n.category !== 'conversation' || layoutNodes.length <= 24) {
        const label = String(n.key || '').slice(0, 16);
        ctx.fillStyle = isSel ? '#ffffff' : 'rgba(226,232,240,0.86)';
        ctx.fillText(label, n.x, n.y - r - 5);
      }
    }

    if (!layoutNodes.length) {
      ctx.fillStyle = '#64748b';
      ctx.font = '12px system-ui, sans-serif';
      ctx.fillText('Converse com o Jarvis para gerar sinapses…', 0, 0);
    }

    ctx.restore();
    animRaf = requestAnimationFrame(drawLoop);
  }

  function resetView() {
    panX = 0;
    panY = 0;
    zoom = 1;
  }

  function zoomBy(factor) {
    zoom = Math.max(0.45, Math.min(2.6, zoom * factor));
  }

  async function webSearchAndLearn(query, apiFn) {
    const q = String(query || '').trim();
    if (!q) return { ok: false, query: '', results: [], summary: 'Informe o que deseja pesquisar.', learned: false };

    let results = [];
    let summary = '';

    // 1. Prefer Jarvis PC web search when connected (also learns into PC associative.sqlite3)
    if (typeof apiFn === 'function') {
      try {
        const pc = await apiFn('/api/phone/web-search', {
          method: 'POST',
          body: JSON.stringify({ query: q, max_results: 5, learn: true, session_id: sessionId() }),
        });
        if (pc && pc.ok && Array.isArray(pc.results) && pc.results.length) {
          results = pc.results;
          summary = String(pc.summary || '');
        }
      } catch (_) {}
    }

    // 2. Direct mobile fallback: DuckDuckGo Instant Answer API
    if (!results.length) {
      try {
        const url = `https://api.duckduckgo.com/?q=${encodeURIComponent(q)}&format=json&no_html=1&skip_disambig=1`;
        const resp = await fetch(url);
        if (resp.ok) {
          const data = await resp.json();
          if (data.AbstractText) {
            results.push({
              title: data.Heading || q,
              snippet: String(data.AbstractText).slice(0, 380),
              url: data.AbstractURL || '',
              source: 'duckduckgo',
            });
          }
          for (const topic of (data.RelatedTopics || []).slice(0, 4)) {
            if (topic && topic.Text) {
              results.push({
                title: String(topic.Text).split(' - ')[0].slice(0, 100),
                snippet: String(topic.Text).slice(0, 260),
                url: topic.FirstURL || '',
                source: 'duckduckgo',
              });
            }
          }
        }
      } catch (_) {}
    }

    // 3. Direct mobile fallback: Wikipedia PT REST summary
    if (!results.length) {
      try {
        const wurl = `https://pt.wikipedia.org/api/rest_v1/page/summary/${encodeURIComponent(q.replace(/\s+/g, '_'))}`;
        const wresp = await fetch(wurl);
        if (wresp.ok) {
          const wdata = await wresp.json();
          if (wdata.extract) {
            results.push({
              title: wdata.title || q,
              snippet: String(wdata.extract).slice(0, 400),
              url: (wdata.content_urls && wdata.content_urls.desktop && wdata.content_urls.desktop.page) || '',
              source: 'wikipedia-pt',
            });
          }
        }
      } catch (_) {}
    }

    if (!summary) {
      summary = results.length
        ? results.slice(0, 3).map((r) => `${r.title}: ${r.snippet}`).join(' | ').slice(0, 700)
        : `Não encontrei resultados diretos para "${q}".`;
    }

    // Learn automatically into mobile synaptic graph & long-term memory
    let learned = false;
    if (results.length && !SECRET_RE.test(`${q} ${summary}`)) {
      const memKey = 'web_' + Math.abs(hashStr(q)).toString(36).slice(0, 6);
      upsertNode({
        id: `fact:notes:${memKey}`,
        category: 'notes',
        key: `web: ${q.slice(0, 40)}`,
        value: summary.slice(0, 360),
        updated: new Date().toISOString(),
      });
      learnFromTurn('assistant', `[Pesquisa web: ${q}] ${summary}`, { api: apiFn });
      try {
        const agent = window.JarvisMobileAgent || window.JarvisPhoneAgent;
        if (agent && typeof agent.addMemory === 'function') {
          agent.addMemory(`web: ${q.slice(0, 36)}`, summary.slice(0, 280), 'notes');
        }
      } catch (_) {}
      learned = true;
    }

    return { ok: true, query: q, results, summary, learned };
  }

  function stats() {
    const g = loadGraph();
    return { nodes: g.nodes.length, links: g.links.length };
  }

  window.JarvisMindMap = {
    loadGraph,
    learnFromTurn,
    buildRecallContext,
    ingestLocalMemoriesAndPaths,
    syncFromPC,
    webSearchAndLearn,
    render,
    resetView,
    zoomBy,
    stats,
  };
})();
