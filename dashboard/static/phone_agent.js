/* dashboard/static/phone_agent.js — Separate Mobile Agent for Jarvis Companion.
 *
 * Acts as a mobile arm of Jarvis with:
 * 1. Its own local memory module (memories, daily events, local tasks, PC snapshot).
 * 2. Local execution via Gemma (Ollama/OpenAI-compatible local Gemma endpoint) +
 *    instant on-device command engine for zero-latency offline actions.
 * 3. Smart task router: executes lightweight tasks locally on the phone whenever
 *    possible and delegates heavy/desktop tasks to Jarvis on the PC.
 * 4. Bidirectional sync with Jarvis PC (PC agenda, running tasks, completed tasks
 *    -> Mobile; all mobile daily memories, events, and tasks -> PC).
 * 5. Browser 16 kHz mono WAV recorder for local Voice ID enrollment & verification.
 */
(() => {
  const MEM_KEY = 'jarvis_mobile_memory_v1';
  const CFG_KEY = 'jarvis_mobile_agent_cfg_v1';

  const SECRET_RE = [
    /\b(?:sk|pk|AIza|ghp|gho|xoxb|xoxp)[-_A-Za-z0-9]{12,}\b/,
    /\b(?:\d[ -]*?){13,19}\b/,
    /\b(?:senha|password|pin|cvv|otp|código de verificação)\s*[:=]?\s*\S{3,}/i,
  ];

  const PC_KEYWORDS = [
    /\bno\s+pc\b/i, /\bno\s+computador\b/i, /\bdesktop\b/i,
    /\babr(?:ir|a)\s+(?:o\s+|a\s+)?(?:chrome|vscode|spotify|steam|app|programa|arquivo)/i,
    /\bfechar\s+/i, /\bminimizar\b/i, /\bmaximizar\b/i, /\bmonitor\b/i,
    /\bpdf\b/i, /\bdocx?\b/i, /\bxlsx?\b/i, /\bpptx?\b/i, /\bplanilha\b/i,
    /\bnavegador\b/i, /\bplaywright\b/i, /\blanggraph\b/i, /\bcrewai\b/i,
    /\btelegram\b/i, /\bwhatsapp\b/i, /\bn8n\b/i, /\bchatwoot\b/i, /\bpostiz\b/i,
    /\bpesquis(?:a|e)\s+profunda\b/i, /\bc[oó]digo\b/i, /\bprogramar\b/i,
    /\bcpu\b/i, /\bram\b/i, /\bgpu\b/i, /\bdisco\b/i,
  ];

  function hasSecret(text) {
    return SECRET_RE.some((re) => re.test(text || ''));
  }

  function nowIso() {
    return new Date().toISOString().slice(0, 19);
  }

  function uid(prefix) {
    return `${prefix}_${Date.now().toString(36)}_${Math.random().toString(36).slice(2, 6)}`;
  }

  function defaultMemory() {
    return {
      memories: [],       // [{category, key, value, updated, synced}]
      events: [],         // [{id, text, source, timestamp, synced}]
      mobile_tasks: [],   // [{id, title, status, agent, updated, synced}]
      pending_pc_queue: [], // [{id, text, created_at}] — sent automatically when PC reconnects
      pc_snapshot: {
        pc_memories: [],
        agenda: [],
        running_tasks: [],
        completed_tasks: [],
        routines: [],
        voice_id: { enabled: false, enrolled: false, samples: 0 },
      },
      last_sync: '',
    };
  }

  function defaultCfg() {
    return {
      gemmaEnabled: true,
      gemmaUrl: 'http://127.0.0.1:11434',
      gemmaModel: 'gemma3:4b',
      preferLocal: true,
      autoSync: true,
    };
  }

  function loadJson(key, fallback) {
    try {
      const raw = JSON.parse(localStorage.getItem(key) || 'null');
      return raw && typeof raw === 'object' ? Object.assign(fallback(), raw) : fallback();
    } catch (_) {
      return fallback();
    }
  }

  function saveJson(key, data) {
    try { localStorage.setItem(key, JSON.stringify(data)); } catch (_) {}
  }

  let mem = loadJson(MEM_KEY, defaultMemory);
  let cfg = loadJson(CFG_KEY, defaultCfg);

  function persistMem() { saveJson(MEM_KEY, mem); }
  function persistCfg() { saveJson(CFG_KEY, cfg); }

  function addMemory(key, value, category = 'notes') {
    const k = String(key || '').trim();
    const v = String(value || '').trim();
    if (!k || !v) return { ok: false, error: 'Chave e valor são obrigatórios.' };
    if (hasSecret(`${k} ${v}`)) {
      return { ok: false, error: 'Senhas, tokens, códigos e cartões não são salvos na memória.' };
    }
    const existingIdx = mem.memories.findIndex((m) => m.category === category && m.key === k);
    const entry = { category, key: k, value: v, updated: nowIso(), synced: false };
    if (existingIdx >= 0) mem.memories[existingIdx] = entry;
    else mem.memories.unshift(entry);
    mem.memories = mem.memories.slice(0, 200);
    recordEvent(`Memória salva: ${k} = ${v}`, 'mobile-memory');
    persistMem();
    return { ok: true, entry };
  }

  function recordEvent(text, source = 'mobile-agent') {
    const clean = String(text || '').trim();
    if (!clean || hasSecret(clean)) return;
    mem.events.unshift({
      id: uid('ev'),
      text: clean.slice(0, 260),
      source,
      timestamp: nowIso(),
      synced: false,
    });
    mem.events = mem.events.slice(0, 250);
    persistMem();
  }

  function addMobileTask(title, status = 'completed', agent = 'gemma-mobile') {
    const clean = String(title || '').trim();
    if (!clean || hasSecret(clean)) return null;
    const task = {
      id: uid('mt'),
      title: clean.slice(0, 200),
      status,
      agent,
      updated: nowIso(),
      synced: false,
    };
    mem.mobile_tasks.unshift(task);
    mem.mobile_tasks = mem.mobile_tasks.slice(0, 150);
    persistMem();
    return task;
  }

  function needsPC(text) {
    if (!cfg.preferLocal) return true;
    const clean = String(text || '').trim();
    if (PC_KEYWORDS.some((re) => re.test(clean))) return true;
    // Very long complex analytical prompts prefer PC power
    if (clean.length > 280) return true;
    return false;
  }

  function buildLocalContext() {
    const lines = ['Você é o agente móvel local do Jarvis (rodando via Gemma no celular). Responda em português de forma breve e útil.'];
    if (mem.pc_snapshot.agenda.length) {
      lines.push('Agenda/rotinas sincronizadas do PC: ' + mem.pc_snapshot.agenda.slice(0, 6).map((a) => a.title).join('; '));
    }
    if (mem.pc_snapshot.running_tasks.length) {
      lines.push('Tarefas em execução no PC: ' + mem.pc_snapshot.running_tasks.slice(0, 5).map((t) => t.prompt || t.agent).join('; '));
    }
    if (mem.pc_snapshot.completed_tasks.length) {
      lines.push('Tarefas concluídas no PC: ' + mem.pc_snapshot.completed_tasks.slice(0, 5).map((t) => t.prompt || t.agent).join('; '));
    }
    if (mem.memories.length) {
      lines.push('Memórias do celular hoje: ' + mem.memories.slice(0, 8).map((m) => `${m.key}=${m.value}`).join('; '));
    }
    return lines.join('\n');
  }

  async function callLocalGemma(prompt) {
    if (!cfg.gemmaEnabled || !cfg.gemmaUrl) return null;
    const base = cfg.gemmaUrl.replace(/\/+$/, '');
    const model = cfg.gemmaModel || 'gemma3:4b';
    const ctx = buildLocalContext();

    // 1. Ollama /api/generate
    const ctrl1 = new AbortController();
    const timer1 = setTimeout(() => ctrl1.abort(), 8000);
    try {
      const resp = await fetch(`${base}/api/generate`, {
        method: 'POST',
        headers: { 'Content-Type': 'application/json' },
        body: JSON.stringify({
          model,
          prompt: `${ctx}\n\nUsuário: ${prompt}\nAssistente:`,
          stream: false,
        }),
        signal: ctrl1.signal,
      });
      if (resp.ok) {
        const data = await resp.json();
        const answer = String(data.response || '').trim();
        if (answer) return answer;
      }
    } catch (_) {
      // Fallback to OpenAI-compatible endpoint below
    } finally {
      clearTimeout(timer1);
    }

    // 2. OpenAI-compatible /v1/chat/completions (LM Studio, llama.cpp, vLLM, Gemma server)
    const ctrl2 = new AbortController();
    const timer2 = setTimeout(() => ctrl2.abort(), 8000);
    try {
      const resp = await fetch(`${base}/v1/chat/completions`, {
        method: 'POST',
        headers: { 'Content-Type': 'application/json' },
        body: JSON.stringify({
          model,
          messages: [
            { role: 'system', content: ctx },
            { role: 'user', content: prompt },
          ],
          temperature: 0.4,
        }),
        signal: ctrl2.signal,
      });
      if (resp.ok) {
        const data = await resp.json();
        const msg = data.choices && data.choices[0] && data.choices[0].message;
        const answer = String((msg && msg.content) || '').trim();
        if (answer) return answer;
      }
    } catch (_) {
      return null;
    } finally {
      clearTimeout(timer2);
    }
    return null;
  }

  async function probeGemma() {
    if (!cfg.gemmaEnabled || !cfg.gemmaUrl) {
      return { online: false, reason: 'disabled', url: cfg.gemmaUrl || '' };
    }
    const base = cfg.gemmaUrl.replace(/\/+$/, '');
    for (const [apiType, path] of [['ollama', '/api/tags'], ['openai', '/v1/models']]) {
      const ctrl = new AbortController();
      const timer = setTimeout(() => ctrl.abort(), 3000);
      try {
        const resp = await fetch(`${base}${path}`, { signal: ctrl.signal });
        if (resp.ok) {
          return { online: true, apiType, url: base, model: cfg.gemmaModel || 'gemma3:4b' };
        }
      } catch (_) {
        // try next endpoint
      } finally {
        clearTimeout(timer);
      }
    }
    return { online: false, reason: 'unreachable', url: base, model: cfg.gemmaModel || 'gemma3:4b' };
  }

  function enqueuePCCommand(text) {
    const clean = String(text || '').trim();
    if (!clean || hasSecret(clean)) return null;
    if (!Array.isArray(mem.pending_pc_queue)) mem.pending_pc_queue = [];
    const item = { id: uid('pq'), text: clean.slice(0, 1000), created_at: nowIso() };
    mem.pending_pc_queue.push(item);
    mem.pending_pc_queue = mem.pending_pc_queue.slice(-50);
    recordEvent(`Enfileirado para o PC (offline): ${clean}`, 'offline-queue');
    persistMem();
    return item;
  }

  async function flushPendingQueue(delegateToPC) {
    if (!delegateToPC || !Array.isArray(mem.pending_pc_queue) || !mem.pending_pc_queue.length) {
      return 0;
    }
    let sent = 0;
    const remaining = [];
    for (const item of mem.pending_pc_queue) {
      try {
        await delegateToPC(item.text);
        sent += 1;
      } catch (_) {
        remaining.push(item);
      }
    }
    mem.pending_pc_queue = remaining;
    if (sent > 0) {
      recordEvent(`Enviados ${sent} comando(s) da fila offline ao Jarvis no PC`, 'pc-sync');
    }
    persistMem();
    return sent;
  }

  function tryInstantLocal(text) {
    const clean = String(text || '').trim();
    const lower = clean.toLowerCase();

    // Remember locally (will sync to PC automatically)
    const remMatch = clean.match(/(?:lembr(?:e|ar)\s+(?:que|de)?\s*)(.+)/i);
    if (remMatch) {
      const body = remMatch[1].trim();
      const kv = body.split(/\s*[:=]\s*|\s+(?:é|fica|em)\s+/i);
      const k = (kv[0] || `nota_${Date.now().toString(36)}`).slice(0, 40).trim();
      const v = kv.length > 1 ? kv.slice(1).join(' ').trim() : body;
      const res = addMemory(k, v, 'notes');
      if (!res.ok) return res.error;
      addMobileTask(`Memória salva: ${k}`, 'completed', 'local-mobile');
      return `Salvei na memória móvel (${k}: ${v}). Assim que conectar ao PC, envio para o Jarvis.`;
    }

    if (/^(?:que\s+)?horas?\s+(?:são|é)|^hora\b/.test(lower)) {
      const now = new Date();
      return `Agora são ${now.toLocaleTimeString('pt-BR', { hour: '2-digit', minute: '2-digit' })} (${now.toLocaleDateString('pt-BR')}).`;
    }

    if (/agenda|compromisso/.test(lower)) {
      const ag = mem.pc_snapshot.agenda || [];
      if (!ag.length) return 'Nenhuma agenda ou rotina sincronizada do PC ainda.';
      return 'Agenda e rotinas do PC:\n• ' + ag.slice(0, 8).map((a) => a.title).join('\n• ');
    }

    if (/tarefas?\s+conclu[ií]d|o\s+que\s+(?:foi|j[aá])\s+(?:feito|conclu)/.test(lower)) {
      const donePc = (mem.pc_snapshot.completed_tasks || []).map((t) => `[PC] ${t.prompt || t.agent}`);
      const doneMob = (mem.mobile_tasks || []).filter((t) => t.status === 'completed').map((t) => `[Móvel] ${t.title}`);
      const all = donePc.concat(doneMob);
      if (!all.length) return 'Nenhuma tarefa concluída registrada ainda.';
      return 'Tarefas concluídas:\n• ' + all.slice(0, 8).join('\n• ');
    }

    if (/tarefas?\s+em\s+execu|tarefas?\s+rodando|minhas\s+tarefas/.test(lower)) {
      const runPc = (mem.pc_snapshot.running_tasks || []).map((t) => `[PC · ${t.status}] ${t.prompt || t.agent}`);
      const runMob = (mem.mobile_tasks || []).filter((t) => t.status === 'running').map((t) => `[Móvel] ${t.title}`);
      const all = runPc.concat(runMob);
      if (!all.length) return 'Não há tarefas em execução no momento.';
      return 'Tarefas em execução:\n• ' + all.slice(0, 8).join('\n• ');
    }

    if (/o\s+que\s+voc[eê]\s+lembra|minhas\s+mem[oó]rias/.test(lower)) {
      const mob = mem.memories.slice(0, 6).map((m) => `[Móvel] ${m.key}: ${m.value}`);
      const pc = (mem.pc_snapshot.pc_memories || []).slice(0, 6).map((m) => `[PC] ${m.key}: ${m.value}`);
      const all = mob.concat(pc);
      if (!all.length) return 'Ainda não há memórias salvas.';
      return 'Memórias sincronizadas:\n• ' + all.join('\n• ');
    }

    return null;
  }

  async function handleCommand(text, delegateToPC, opts) {
    const clean = String(text || '').trim();
    if (!clean) return { handledBy: 'none', reply: '' };
    const options = opts && typeof opts === 'object' ? opts : {};
    const pcOnline = options.pcOnline !== false && Boolean(delegateToPC);

    // 1. Instant local mobile command (zero latency, works offline)
    const instant = tryInstantLocal(clean);
    if (instant !== null) {
      recordEvent(`Comando local: ${clean}`, 'local-mobile');
      return { handledBy: 'local-mobile', reply: instant };
    }

    // 2. Smart routing: run via local Gemma whenever offline OR when task does not require PC
    if (!pcOnline || !needsPC(clean)) {
      const gemmaReply = await callLocalGemma(clean);
      if (gemmaReply) {
        addMobileTask(clean, 'completed', `gemma:${cfg.gemmaModel}`);
        recordEvent(`Gemma executou (${pcOnline ? 'local' : 'offline'}): ${clean}`, 'gemma-mobile');
        return { handledBy: 'gemma-mobile', reply: gemmaReply };
      }
    }

    // 3. Connected to Jarvis PC: delegate heavy/desktop tasks or Gemma fallback
    if (pcOnline) {
      recordEvent(`Delegado ao PC: ${clean}`, 'pc-delegate');
      try {
        await delegateToPC(clean);
        return { handledBy: 'pc-jarvis', reply: '' };
      } catch (_) {
        // Network dropped mid-request: queue for auto-sync and try Gemma offline
        const gemmaFallback = await callLocalGemma(clean);
        if (gemmaFallback) {
          addMobileTask(clean, 'completed', `gemma:${cfg.gemmaModel}`);
          return { handledBy: 'gemma-mobile', reply: gemmaFallback };
        }
        enqueuePCCommand(clean);
        return {
          handledBy: 'offline-queued',
          reply: 'Sem conexão com o servidor do Jarvis agora. Salvei seu pedido na fila e enviarei assim que reconectar.',
        };
      }
    }

    // 4. Completely offline from PC and Gemma unavailable: try Gemini with user's own key if online
    const userGeminiKey = (() => {
      try { return localStorage.getItem('jarvis_gemini_key') || ''; } catch (_) { return ''; }
    })();
    if (userGeminiKey && typeof navigator !== 'undefined' && navigator.onLine) {
      try {
        const r = await fetch(
          'https://generativelanguage.googleapis.com/v1beta/models/gemini-2.5-flash:generateContent?key=' + encodeURIComponent(userGeminiKey),
          {
            method: 'POST',
            headers: { 'Content-Type': 'application/json' },
            body: JSON.stringify({
              contents: [{ parts: [{ text: `${buildLocalContext()}\n\n${clean}` }] }],
            }),
          }
        );
        if (r.ok) {
          const d = await r.json();
          const part = d.candidates && d.candidates[0] && d.candidates[0].content && d.candidates[0].content.parts && d.candidates[0].content.parts[0];
          const txt = String((part && part.text) || '').trim();
          if (txt) {
            addMobileTask(clean, 'completed', 'gemini-direct');
            recordEvent(`Gemini respondeu (sem PC): ${clean}`, 'gemini-mobile');
            return { handledBy: 'gemini-mobile', reply: txt };
          }
        }
      } catch (_) {}
    }

    // 5. No PC, no Gemma, no Gemini: queue so nothing is lost
    enqueuePCCommand(clean);
    return {
      handledBy: 'offline-queued',
      reply: 'Sem conexão com o PC e Gemma local indisponível. Salvei na fila e enviarei automaticamente ao reconectar.',
    };
  }

  async function syncWithPC(apiFn) {
    const payload = {
      memories: mem.memories.filter((m) => !m.synced).map(({ category, key, value, updated }) => ({
        category, key, value, updated,
      })),
      events: mem.events.filter((e) => !e.synced).map(({ id, text, source, timestamp }) => ({
        id, text, source, timestamp,
      })),
      mobile_tasks: mem.mobile_tasks.filter((t) => !t.synced).map(({ id, title, status, agent, updated }) => ({
        id, title, status, agent, updated,
      })),
    };
    const data = await apiFn('/api/phone/sync', {
      method: 'POST',
      headers: { 'Content-Type': 'application/json' },
      body: JSON.stringify(payload),
    });
    // Mark pushed items as synced
    mem.memories.forEach((m) => { m.synced = true; });
    mem.events.forEach((e) => { e.synced = true; });
    mem.mobile_tasks.forEach((t) => { t.synced = true; });
    // Store PC awareness snapshot locally
    mem.pc_snapshot = {
      pc_memories: Array.isArray(data.pc_memories) ? data.pc_memories : [],
      agenda: Array.isArray(data.agenda) ? data.agenda : [],
      running_tasks: Array.isArray(data.running_tasks) ? data.running_tasks : [],
      completed_tasks: Array.isArray(data.completed_tasks) ? data.completed_tasks : [],
      routines: Array.isArray(data.routines) ? data.routines : [],
      voice_id: data.voice_id || { enabled: false, enrolled: false, samples: 0 },
    };
    mem.last_sync = data.synced_at || nowIso();
    persistMem();
    return data;
  }

  // ── 16 kHz mono WAV recorder for browser Voice ID enrollment/verify ────────
  function encodeWav16k(samples, sourceRate) {
    const targetRate = 16000;
    const ratio = sourceRate / targetRate;
    const outLen = Math.max(1, Math.round(samples.length / ratio));
    const resampled = new Float32Array(outLen);
    for (let i = 0; i < outLen; i++) {
      const idx = Math.min(samples.length - 1, Math.floor(i * ratio));
      resampled[i] = samples[idx];
    }
    const buffer = new ArrayBuffer(44 + outLen * 2);
    const view = new DataView(buffer);
    const writeStr = (off, s) => { for (let i = 0; i < s.length; i++) view.setUint8(off + i, s.charCodeAt(i)); };
    writeStr(0, 'RIFF');
    view.setUint32(4, 36 + outLen * 2, true);
    writeStr(8, 'WAVE');
    writeStr(12, 'fmt ');
    view.setUint32(16, 16, true);
    view.setUint16(20, 1, true); // PCM
    view.setUint16(22, 1, true); // mono
    view.setUint32(24, targetRate, true);
    view.setUint32(28, targetRate * 2, true);
    view.setUint16(32, 2, true);
    view.setUint16(34, 16, true);
    writeStr(36, 'data');
    view.setUint32(40, outLen * 2, true);
    let offset = 44;
    for (let i = 0; i < outLen; i++, offset += 2) {
      const s = Math.max(-1, Math.min(1, resampled[i]));
      view.setInt16(offset, s < 0 ? s * 0x8000 : s * 0x7fff, true);
    }
    return new Blob([buffer], { type: 'audio/wav' });
  }

  async function recordWav(seconds = 2.5) {
    const stream = await navigator.mediaDevices.getUserMedia({ audio: true });
    const AudioCtx = window.AudioContext || window.webkitAudioContext;
    const ctx = new AudioCtx();
    const src = ctx.createMediaStreamSource(stream);
    const proc = ctx.createScriptProcessor(4096, 1, 1);
    const chunks = [];
    proc.onaudioprocess = (ev) => {
      chunks.push(new Float32Array(ev.inputBuffer.getChannelData(0)));
    };
    src.connect(proc);
    proc.connect(ctx.destination);
    await new Promise((r) => setTimeout(r, seconds * 1000));
    proc.disconnect();
    src.disconnect();
    stream.getTracks().forEach((t) => t.stop());
    const total = chunks.reduce((acc, c) => acc + c.length, 0);
    const merged = new Float32Array(total);
    let pos = 0;
    chunks.forEach((c) => { merged.set(c, pos); pos += c.length; });
    const blob = encodeWav16k(merged, ctx.sampleRate);
    try { await ctx.close(); } catch (_) {}
    return blob;
  }

  window.JarvisMobileAgent = {
    getMemory: () => mem,
    getConfig: () => cfg,
    updateConfig(partial) {
      cfg = Object.assign({}, cfg, partial || {});
      persistCfg();
      return cfg;
    },
    addMemory,
    recordEvent,
    addMobileTask,
    needsPC,
    probeGemma,
    enqueuePCCommand,
    flushPendingQueue,
    handleCommand,
    syncWithPC,
    recordWav,
    pendingSyncCount() {
      return (
        mem.memories.filter((m) => !m.synced).length +
        mem.events.filter((e) => !e.synced).length +
        mem.mobile_tasks.filter((t) => !t.synced).length +
        (Array.isArray(mem.pending_pc_queue) ? mem.pending_pc_queue.length : 0)
      );
    },
  };
})();
