/* JARVIS Mobile Companion — thin client where ALL memory, history, routines,
 * taught tasks, and AI execution stay on the JARVIS PC.
 */
(() => {
  const KEY_STORAGE = 'jarvis_phone_key';
  const GEMINI_KEY_STORAGE = 'jarvis_gemini_key';
  const RBAC_TOKEN_STORAGE = 'jarvis_rbac_session';
  const PREFS_STORAGE = 'jarvis_phone_prefs'; // visual & voice prefs only, never memory/keys

  const defaultPrefs = {
    lang: navigator.language || 'pt-BR',
    autoSpeak: false,
    handsFree: false,
    look: 'reactor',
    theme: 'indigo',
  };

  let phoneKey = '';
  let geminiKey = '';
  let rbacToken = '';
  let lastChallenge = '';
  let localSession = null;
  try { rbacToken = localStorage.getItem(RBAC_TOKEN_STORAGE) || ''; } catch (_) {}
  try { geminiKey = localStorage.getItem(GEMINI_KEY_STORAGE) || ''; } catch (_) {}
  let prefs = loadPrefs();
  let ws = null;
  let wsTimer = null;
  let recognition = null;
  let listening = false;
  let cameraStream = null;
  let cameraFacing = 'environment';

  const $ = (id) => document.getElementById(id);

  function loadPrefs() {
    try {
      return Object.assign({}, defaultPrefs, JSON.parse(localStorage.getItem(PREFS_STORAGE) || '{}'));
    } catch (_) {
      return Object.assign({}, defaultPrefs);
    }
  }

  function savePrefs() {
    try { localStorage.setItem(PREFS_STORAGE, JSON.stringify(prefs)); } catch (_) {}
  }

  function applyAppearance() {
    document.body.setAttribute('data-theme', prefs.theme || 'indigo');
    const orb = $('core-btn');
    if (orb) orb.setAttribute('data-look', prefs.look || 'reactor');
    document.querySelectorAll('[data-pick-look]').forEach((el) => {
      el.classList.toggle('selected', el.getAttribute('data-pick-look') === prefs.look);
    });
    document.querySelectorAll('[data-pick-theme]').forEach((el) => {
      el.classList.toggle('selected', el.getAttribute('data-pick-theme') === prefs.theme);
    });
  }

  function getKeyFromHash() {
    const m = (window.location.hash || '').match(/key=([^&]+)/);
    if (!m) return '';
    const k = decodeURIComponent(m[1]).trim();
    history.replaceState(null, '', window.location.pathname + window.location.search);
    return k;
  }

  function setStatus(state, label) {
    $('status-pill').className = 'pill' + (state ? ' ' + state : '');
    $('status-text').textContent = label;
  }

  function addMsg(kind, text) {
    const el = document.createElement('div');
    el.className = 'msg msg-' + kind;
    el.textContent = text;
    const feed = $('feed');
    feed.appendChild(el);
    feed.scrollTop = feed.scrollHeight;
    if (window.JarvisMindMap && (kind === 'u' || kind === 'me' || kind === 'user' || kind === 'j' || kind === 'ai' || kind === 'jarvis')) {
      const role = (kind === 'u' || kind === 'me' || kind === 'user') ? 'user' : 'assistant';
      try {
        window.JarvisMindMap.learnFromTurn(role, text, { api: (typeof api === 'function' ? api : null) });
      } catch (_) {}
    }
  }

  function speakText(text, forceSpeak) {
    if (!text) return;
    if (!forceSpeak && !prefs.autoSpeak) return;
    // Prefer native Android offline TTS when inside APK (works with zero internet)
    if (window.JarvisAndroid && typeof window.JarvisAndroid.speakOffline === 'function') {
      try {
        window.JarvisAndroid.speakOffline(String(text), prefs.lang || 'pt-BR');
        return;
      } catch (_) {}
    }
    if (!('speechSynthesis' in window)) return;
    try {
      window.speechSynthesis.cancel();
      const u = new SpeechSynthesisUtterance(text);
      u.lang = prefs.lang || 'pt-BR';
      u.rate = 0.96;
      u.pitch = 0.88;
      const orb = $('core-btn');
      u.onstart = () => orb && orb.classList.add('speaking');
      u.onend = () => orb && orb.classList.remove('speaking');
      u.onerror = () => orb && orb.classList.remove('speaking');
      window.speechSynthesis.speak(u);
    } catch (_) {}
  }

  function headers(extra) {
    const base = { 'X-Jarvis-Phone': phoneKey };
    if (rbacToken) base['X-Jarvis-Session'] = rbacToken;
    return Object.assign(base, extra || {});
  }

  function getServerBase() {
    let base = '';
    try {
      if (window.JarvisAndroid && typeof window.JarvisAndroid.getServerBaseUrl === 'function') {
        base = String(window.JarvisAndroid.getServerBaseUrl() || '').trim();
      }
    } catch (_) {}
    if (!base) {
      try { base = String(localStorage.getItem('jarvis_server_base_url') || '').trim(); } catch (_) {}
    }
    return base.replace(/\/+$/, '');
  }

  function resolveApiUrl(path) {
    if (!path || /^https?:\/\//i.test(path)) return path;
    const base = getServerBase();
    if (window.location.protocol === 'file:' && base) {
      return base + path;
    }
    return path;
  }

  async function api(path, opts) {
    const o = Object.assign({}, opts || {});
    o.headers = headers(o.headers);
    const res = await fetch(resolveApiUrl(path), o);
    if (res.status === 401) {
      setStatus('error', 'REVOGADO');
      showPair('Chave inválida ou revogada pelo PC. Conecte novamente.');
      throw new Error('Unauthorized');
    }
    const data = await res.json().catch(() => ({}));
    if (!res.ok) throw new Error(data.error || ('HTTP ' + res.status));
    return data;
  }

  function disconnectWS() {
    if (wsTimer) { clearTimeout(wsTimer); wsTimer = null; }
    if (ws) {
      const prev = ws;
      ws = null;
      prev.onclose = null;
      try { prev.close(); } catch (_) {}
    }
  }

  function connectWS() {
    if (!phoneKey) return;
    disconnectWS();
    let url = '';
    const base = getServerBase();
    if (window.location.protocol === 'file:' && base) {
      url = base.replace(/^http/i, 'ws') + '/ws?phone_key=' + encodeURIComponent(phoneKey);
    } else if (window.location.host) {
      const proto = window.location.protocol === 'https:' ? 'wss:' : 'ws:';
      url = proto + '//' + window.location.host + '/ws?phone_key=' + encodeURIComponent(phoneKey);
    } else {
      return;
    }
    try {
      const sock = new WebSocket(url);
      ws = sock;
      sock.onmessage = (ev) => {
        try {
          const msg = JSON.parse(ev.data);
          if (msg.type === 'jarvis' && msg.text) {
            addMsg('j', msg.text);
            speakText(msg.text);
          } else if (msg.type === 'sys' && msg.text) {
            addMsg('sys', msg.text);
          }
        } catch (_) {}
      };
      sock.onclose = (ev) => {
        if (ws !== sock) return;
        ws = null;
        if (ev && ev.code === 4001) {
          setStatus('error', 'REVOGADO');
          showPair('Sessão revogada pelo PC. Conecte novamente.');
          return;
        }
        wsTimer = setTimeout(() => { if (phoneKey) connectWS(); }, 4000);
      };
    } catch (_) {}
  }

  function stopCamera() {
    if (cameraStream) {
      cameraStream.getTracks().forEach((t) => t.stop());
      cameraStream = null;
    }
    const v = $('vision-video');
    if (v) { v.srcObject = null; v.classList.add('hidden'); }
    const ph = $('vision-placeholder');
    if (ph) ph.classList.remove('hidden');
  }

  async function startCamera(facing) {
    stopCamera();
    cameraFacing = facing || cameraFacing;
    const msgEl = $('vision-status');
    if (!navigator.mediaDevices || !navigator.mediaDevices.getUserMedia) {
      msgEl.textContent = 'Câmera indisponível neste navegador (HTTPS necessário).';
      return;
    }
    try {
      cameraStream = await navigator.mediaDevices.getUserMedia({
        video: { facingMode: { ideal: cameraFacing } },
        audio: false,
      });
      const v = $('vision-video');
      v.srcObject = cameraStream;
      v.classList.remove('hidden');
      $('vision-placeholder').classList.add('hidden');
      msgEl.textContent = cameraFacing === 'user' ? 'Câmera frontal ativa.' : 'Câmera traseira ativa.';
    } catch (err) {
      msgEl.textContent = 'Permissão de câmera negada ou erro: ' + err.message;
    }
  }

  async function captureAndAsk() {
    const v = $('vision-video');
    const msgEl = $('vision-status');
    const question = $('vision-question').value.trim() || 'Descreva o que você vê nesta imagem.';
    if (!cameraStream || !v.videoWidth) {
      $('vision-file-input').click();
      return;
    }
    const canvas = document.createElement('canvas');
    const scale = Math.min(1, 1280 / v.videoWidth);
    canvas.width = Math.round(v.videoWidth * scale);
    canvas.height = Math.round(v.videoHeight * scale);
    canvas.getContext('2d').drawImage(v, 0, 0, canvas.width, canvas.height);
    canvas.toBlob(async (blob) => {
      if (!blob) return;
      await sendSnapshotBlob(blob, 'vision.jpg', question);
    }, 'image/jpeg', 0.85);
    msgEl.textContent = 'Enviando imagem ao PC…';
  }

  async function sendSnapshotBlob(blob, filename, question) {
    if ((!pcOnline || !phoneKey) && geminiKey && window.JarvisMobileAgent && window.JarvisMobileAgent.askGeminiVision) {
      $('vision-status').textContent = 'Analisando imagem com Gemini…';
      try {
        const b64 = await new Promise((resolve, reject) => {
          const r = new FileReader();
          r.onload = () => resolve(String(r.result || '').split(',')[1] || '');
          r.onerror = reject;
          r.readAsDataURL(blob);
        });
        const ans = await window.JarvisMobileAgent.askGeminiVision(geminiKey, b64, question);
        $('vision-status').textContent = 'Análise concluída via Gemini!';
        addMsg('u', '📷 ' + question);
        addMsg('j', '[Gemini Visão] ' + (ans || 'Imagem analisada.'));
        speakText(ans || '');
        $('vision-question').value = '';
        return;
      } catch (err) {
        $('vision-status').textContent = 'Falha na análise Gemini: ' + err.message;
        return;
      }
    }
    const fd = new FormData();
    fd.append('file', blob, filename);
    fd.append('question', question);
    try {
      await fetch('/api/phone/snapshot', { method: 'POST', headers: headers(), body: fd }).then(async (r) => {
        if (r.status === 401) throw new Error('Unauthorized');
        if (!r.ok) throw new Error('HTTP ' + r.status);
      });
      $('vision-status').textContent = 'Imagem enviada para análise no PC!';
      addMsg('u', '📷 ' + question);
      addMsg('sys', 'Imagem enviada ao PC.');
      $('vision-question').value = '';
    } catch (err) {
      $('vision-status').textContent = 'Falha ao enviar imagem: ' + err.message;
    }
  }

  // ── Voice (Real-time Gemini Live + SpeechRecognition fallback) ──
  async function toggleVoice() {
    if (window.JarvisGeminiLive && window.JarvisGeminiLive.isActive()) {
      window.JarvisGeminiLive.stop();
      listening = false;
      $('core-btn').classList.remove('listening');
      $('core-label').textContent = 'FALAR';
      $('core-hint').textContent = 'Sessão Gemini Live encerrada. Toque para falar novamente.';
      return;
    }
    if ((!pcOnline || !phoneKey) && geminiKey && navigator.onLine && window.JarvisGeminiLive) {
      $('core-hint').textContent = 'Conectando ao Gemini Live (áudio bidirecional)…';
      const ok = await window.JarvisGeminiLive.start(geminiKey, {
        voiceName: prefs.voiceName || 'Charon',
        onState(st) {
          if (st === 'listening') {
            listening = true;
            $('core-btn').classList.add('listening');
            $('core-label').textContent = 'LIVE';
            $('core-hint').textContent = 'Gemini Live ativo! Fale naturalmente — toque para encerrar.';
            setStatus('online', 'GEMINI LIVE');
          } else {
            listening = false;
            $('core-btn').classList.remove('listening');
            $('core-label').textContent = 'FALAR';
          }
        },
        onUserText(txt) {
          addMsg('u', txt);
        },
        onText(txt) {
          addMsg('j', '[Gemini Live] ' + txt);
        },
        onTool(name, res) {
          addMsg('sys', `Ação local (${name}): ${res}`);
        },
        onError(err) {
          addMsg('sys', 'Gemini Live: ' + err);
          $('core-hint').textContent = err;
        },
      });
      if (ok) return;
    }
    // Offline voice fallback on Android APK (SpeechRecognizer -> local Gemma -> offline TTS)
    if (window.JarvisAndroid && typeof window.JarvisAndroid.startOfflineVoice === 'function' && (!navigator.onLine || !geminiKey)) {
      if (listening) {
        try { window.JarvisAndroid.stopOfflineVoice(); } catch (_) {}
        listening = false;
        $('core-btn').classList.remove('listening');
        $('core-label').textContent = 'FALAR';
        return;
      }
      listening = true;
      $('core-btn').classList.add('listening');
      $('core-label').textContent = 'OFFLINE';
      $('core-hint').textContent = 'Ouvindo offline (Gemma local)…';
      const cbName = '__jarvisOfflineStt_' + Date.now();
      window[cbName] = (res) => {
        try { delete window[cbName]; } catch (_) { window[cbName] = undefined; }
        listening = false;
        $('core-btn').classList.remove('listening');
        $('core-label').textContent = 'FALAR';
        if (res && res.ok && res.text) {
          $('core-hint').textContent = 'Processando offline com Gemma…';
          sendCommand(res.text, { forceSpeak: true });
        } else {
          $('core-hint').textContent = (res && res.error) || 'Não entendi. Toque para falar novamente.';
        }
      };
      window.JarvisAndroid.startOfflineVoice(prefs.lang || 'pt-BR', cbName);
      return;
    }

    const SR = window.SpeechRecognition || window.webkitSpeechRecognition;
    if (!SR) {
      $('core-hint').textContent = 'Ditado por voz não suportado neste navegador.';
      $('text-input').focus();
      return;
    }
    if (listening && recognition) {
      recognition.stop();
      return;
    }
    recognition = new SR();
    recognition.lang = prefs.lang || 'pt-BR';
    recognition.interimResults = false;
    recognition.onstart = () => {
      listening = true;
      $('core-btn').classList.add('listening');
      $('core-label').textContent = 'OUVINDO';
      $('core-hint').textContent = 'Fale agora… toque para parar';
    };
    recognition.onresult = (ev) => {
      const t = ev.results[0][0].transcript;
      if (t) sendCommand(t);
    };
    recognition.onerror = (ev) => {
      $('core-hint').textContent = 'Microfone: ' + ev.error;
    };
    recognition.onend = () => {
      listening = false;
      $('core-btn').classList.remove('listening');
      $('core-label').textContent = 'FALAR';
      $('core-hint').textContent = 'Toque no núcleo para falar ou digite abaixo';
      if (prefs.handsFree && phoneKey && $('tab-hud').classList.contains('active')) {
        setTimeout(() => { if (prefs.handsFree && !listening) toggleVoice(); }, 900);
      }
    };
    recognition.start();
  }

  let pcOnline = false;
  let reconnectTimer = null;

  async function _sendRawToPC(cmd) {
    await api('/api/phone/command', {
      method: 'POST',
      headers: { 'Content-Type': 'application/json' },
      body: JSON.stringify({ text: cmd }),
    });
  }

  async function onPCReconnected() {
    const agent = window.JarvisMobileAgent;
    connectWS();
    await loadLanguages();
    await runSync(false);
    if (agent && typeof agent.flushPendingQueue === 'function') {
      const sent = await agent.flushPendingQueue(_sendRawToPC);
      if (sent > 0) {
        addMsg('sys', `Reconectado ao Jarvis no PC! ${sent} comando(s) da fila offline enviado(s).`);
      }
    }
    renderSyncSnapshot();
  }

  // ── Actions backed by Jarvis PC ──
  async function checkStatus() {
    if (!phoneKey) {
      pcOnline = false;
      return false;
    }
    const wasOnline = pcOnline;
    try {
      const data = await api('/api/phone/status');
      pcOnline = true;
      const mode = (data.transport || 'lan').toUpperCase();
      setStatus('online', mode === 'LAN' ? 'ONLINE' : mode);
      $('conn-meta').textContent =
        `Origem: ${window.location.origin} | Transporte: ${mode} | Memória: PC` +
        (data.public_url ? ` | Túnel: ${data.public_url}` : '');
      if (!wasOnline) {
        onPCReconnected().catch(() => {});
      }
      return true;
    } catch (err) {
      pcOnline = false;
      if (err.message !== 'Unauthorized') {
        const gemmaOn = window.JarvisMobileAgent && window.JarvisMobileAgent.getConfig().gemmaEnabled;
        setStatus('error', gemmaOn ? 'GEMMA OFFLINE' : 'OFFLINE');
        $('conn-meta').textContent = gemmaOn
          ? 'PC inacessível. Modo offline ativo com Gemma local (reconexão automática em segundo plano).'
          : 'PC inacessível (' + err.message + ').';
      }
      return false;
    }
  }

  async function loadHistory() {
    try {
      const data = await api('/api/phone/history?limit=60');
      const feed = $('feed');
      feed.innerHTML = '';
      if (!data.history || !data.history.length) {
        addMsg('sys', 'Conectado ao PC. Toda a memória e histórico ficam no seu PC.');
        return;
      }
      data.history.forEach((m) => {
        if (m.type === 'jarvis' && m.text) addMsg('j', m.text);
        else if (m.type === 'user' && m.text) addMsg('u', m.text);
        else if (m.text) addMsg('sys', m.text);
      });
    } catch (_) {}
  }

  async function sendCommand(text, opts) {
    const clean = (text || '').trim();
    if (!clean) return;
    const forceSpeak = Boolean(opts && opts.forceSpeak);
    addMsg('u', clean);
    const webMatch = clean.match(/^(?:pesquis(?:e|ar)|busqu(?:e|ar)|procur(?:e|ar))\s+(?:na\s+(?:internet|web)\s+)?(?:sobre\s+|por\s+)?(.+)$/i);
    if (webMatch && webMatch[1] && window.JarvisMindMap && typeof window.JarvisMindMap.webSearchAndLearn === 'function') {
      try {
        const wres = await window.JarvisMindMap.webSearchAndLearn(webMatch[1].trim(), pcOnline && phoneKey ? api : null);
        const reply = (wres.learned ? 'Aprendi com a pesquisa: ' : '') + (wres.summary || 'Nenhum resultado encontrado.');
        addMsg('j', '[Web] ' + reply);
        if (forceSpeak) speakText(reply, true);
        renderSyncSnapshot();
        return;
      } catch (_) {}
    }
    const agent = window.JarvisMobileAgent;
    const delegatePC = phoneKey ? async (cmd) => {
      await _sendRawToPC(cmd);
    } : null;
    if (agent) {
      try {
        const res = await agent.handleCommand(clean, delegatePC, { pcOnline });
        if (res.reply) {
          const tag = res.handledBy === 'gemma-mobile' ? '[Móvel · Gemma] ' :
                      res.handledBy === 'local-mobile' ? '[Móvel · Local] ' :
                      res.handledBy === 'gemini-mobile' ? '[Gemini] ' :
                      res.handledBy === 'offline-queued' ? '[Fila Offline] ' : '';
          addMsg('j', tag + res.reply);
          const isOffline = (typeof navigator !== 'undefined' && !navigator.onLine) || !geminiKey;
          if (isOffline || forceSpeak) {
            speakText(res.reply, forceSpeak || isOffline);
          }
        } else if (res.handledBy === 'pc-jarvis') {
          addMsg('sys', 'Delegado ao Jarvis no PC…');
        }
        renderSyncSnapshot();
        return;
      } catch (err) {
        addMsg('sys', 'Erro ao processar comando: ' + err.message);
        return;
      }
    }
    try {
      await _sendRawToPC(clean);
    } catch (err) {
      addMsg('sys', 'Erro ao enviar ao PC: ' + err.message);
    }
  }

  let syncTimer = null;

  function renderSyncSnapshot() {
    const agent = window.JarvisMobileAgent;
    if (!agent) return;
    const m = agent.getMemory();
    const pending = agent.pendingSyncCount();
    const stEl = $('sync-status');
    if (stEl) {
      const when = m.last_sync ? m.last_sync.replace('T', ' ') : 'ainda não sincronizado';
      stEl.textContent = `Última sincronização: ${when} · Pendentes no celular: ${pending}`;
    }
    const agBox = $('pc-agenda-box');
    if (agBox) {
      const snap = m.pc_snapshot || {};
      const ag = (snap.agenda || []).slice(0, 5);
      const run = (snap.running_tasks || []).length;
      const done = (snap.completed_tasks || []).length;
      agBox.textContent = `PC: ${ag.length} item(ns) de agenda/rotinas · ${run} tarefa(s) em execução · ${done} concluída(s).`;
    }
  }

  async function runSync(showToast) {
    const agent = window.JarvisMobileAgent;
    if (!agent || !phoneKey) return;
    try {
      const data = await agent.syncWithPC(api);
      renderSyncSnapshot();
      if (showToast) {
        const r = data.received || {};
        addMsg('sys', `Sincronizado! Enviado ao PC: ${r.memories || 0} mem., ${r.events || 0} eventos, ${r.mobile_tasks || 0} tarefas móvel.`);
      }
      if ($('tab-memory').classList.contains('active')) {
        loadMemory($('mem-search').value.trim());
        loadTasks();
      }
    } catch (err) {
      if (showToast && $('sync-status')) {
        $('sync-status').textContent = 'Falha na sincronização: ' + err.message;
      }
    }
  }

  async function loadVoiceIdStatus() {
    const el = $('vid-status');
    if (!el) return;
    if (!phoneKey || !pcOnline) {
      if (window.JarvisMobileAgent && window.JarvisMobileAgent.localVoiceStatus) {
        const st = window.JarvisMobileAgent.localVoiceStatus();
        if ($('vid-enabled')) $('vid-enabled').checked = !!st.enabled;
        el.textContent = st.enrolled
          ? `[Local] Voice ID cadastrada (${st.samples} amostra(s), ${st.users.length} usuário(s)).`
          : '[Local] Nenhuma voz cadastrada. Grave uma amostra de fala abaixo.';
      }
      return;
    }
    try {
      const st = await api('/api/phone/voice-id/status');
      $('vid-enabled').checked = !!st.enabled;
      el.textContent = st.enrolled
        ? `Cadastrada (${st.samples} amostra(s) · motor: ${st.backend}). Frase sugerida: "${(st.lines || [])[0] || ''}"`
        : `Não cadastrada (motor local: ${st.backend}). Grave uma amostra de fala.`;
    } catch (err) {
      el.textContent = 'Voice ID indisponível: ' + err.message;
    }
  }

  async function loadBrief() {
    if (!phoneKey || !pcOnline) {
      const m = window.JarvisMobileAgent ? window.JarvisMobileAgent.getMemory() : { memories: [], mobile_tasks: [] };
      const now = new Date();
      const summary = `Hoje é ${now.toLocaleDateString('pt-BR')}, ${now.toLocaleTimeString('pt-BR', { hour: '2-digit', minute: '2-digit' })}. Modo Gemini Live ativo no celular com ${m.memories.length} memória(s) e ${m.mobile_tasks.length} tarefa(s) locais.`;
      addMsg('j', '☀️ Resumo do Dia: ' + summary);
      speakText(summary);
      return;
    }
    try {
      const data = await api('/api/phone/brief');
      addMsg('j', '☀️ Resumo do Dia: ' + data.summary);
      speakText(data.summary);
    } catch (err) {
      addMsg('sys', 'Falha ao obter resumo: ' + err.message);
    }
  }

  async function loadMemory(q) {
    const box = $('memory-list');
    if (!phoneKey || !pcOnline) {
      const query = (q || '').toLowerCase();
      const m = window.JarvisMobileAgent ? window.JarvisMobileAgent.getMemory() : { memories: [] };
      const items = (m.memories || []).filter((it) => !query || `${it.category} ${it.key} ${it.value}`.toLowerCase().includes(query));
      box.innerHTML = '';
      if (!items.length) {
        box.innerHTML = '<div class="card-sub">Nenhuma memória local salva ainda. Adicione acima para testar.</div>';
        return;
      }
      items.forEach((it) => {
        const el = document.createElement('div');
        el.className = 'item';
        const top = document.createElement('div');
        top.className = 'item-top';
        const keySpan = document.createElement('span');
        keySpan.className = 'item-key';
        keySpan.textContent = it.key;
        const right = document.createElement('div');
        right.style.display = 'flex'; right.style.gap = '6px'; right.style.alignItems = 'center';
        const badge = document.createElement('span');
        badge.className = 'badge'; badge.textContent = it.category + ' · local';
        const del = document.createElement('button');
        del.className = 'btn btn-danger btn-sm'; del.textContent = 'Esquecer';
        del.onclick = () => {
          window.JarvisMobileAgent.deleteLocalMemory(it.category, it.key);
          loadMemory($('mem-search').value.trim());
        };
        right.append(badge, del);
        top.append(keySpan, right);
        const val = document.createElement('div');
        val.className = 'item-val'; val.textContent = it.value;
        el.append(top, val);
        box.appendChild(el);
      });
      return;
    }
    try {
      const data = await api('/api/phone/memory' + (q ? '?q=' + encodeURIComponent(q) : ''));
      box.innerHTML = '';
      if (!data.items.length) {
        box.innerHTML = '<div class="card-sub">Nenhuma memória encontrada no PC.</div>';
        return;
      }
      data.items.forEach((m) => {
        const el = document.createElement('div');
        el.className = 'item';
        const top = document.createElement('div');
        top.className = 'item-top';
        const keySpan = document.createElement('span');
        keySpan.className = 'item-key';
        keySpan.textContent = m.key;
        const right = document.createElement('div');
        right.style.display = 'flex'; right.style.gap = '6px'; right.style.alignItems = 'center';
        const badge = document.createElement('span');
        badge.className = 'badge'; badge.textContent = m.category;
        const del = document.createElement('button');
        del.className = 'btn btn-danger btn-sm'; del.textContent = 'Esquecer';
        del.onclick = async () => {
          await api(`/api/phone/memory/${encodeURIComponent(m.category)}/${encodeURIComponent(m.key)}`, { method: 'DELETE' });
          loadMemory($('mem-search').value.trim());
        };
        right.append(badge, del);
        top.append(keySpan, right);
        const val = document.createElement('div');
        val.className = 'item-val'; val.textContent = m.value;
        el.append(top, val);
        box.appendChild(el);
      });
    } catch (err) {
      box.textContent = 'Erro: ' + err.message;
    }
  }

  async function loadRoutines() {
    try {
      const data = await api('/api/phone/routines');
      const box = $('routines-list');
      box.innerHTML = '';
      if (!data.routines.length) {
        box.innerHTML = '<div class="card-sub">Nenhuma rotina salva no PC ainda.</div>';
        return;
      }
      data.routines.forEach((r) => {
        const el = document.createElement('div');
        el.className = 'item';
        const top = document.createElement('div');
        top.className = 'item-top';
        const name = document.createElement('span');
        name.className = 'item-key'; name.textContent = r.name;
        const acts = document.createElement('div');
        acts.className = 'btn-row';
        const runBtn = document.createElement('button');
        runBtn.className = 'btn btn-primary btn-sm'; runBtn.textContent = 'Executar';
        runBtn.onclick = async () => {
          await api(`/api/phone/routines/${encodeURIComponent(r.id)}/run`, { method: 'POST' });
          switchTab('hud');
          addMsg('sys', `Rotina "${r.name}" enviada ao PC.`);
        };
        const delBtn = document.createElement('button');
        delBtn.className = 'btn btn-danger btn-sm'; delBtn.textContent = 'Excluir';
        delBtn.onclick = async () => {
          await api(`/api/phone/routines/${encodeURIComponent(r.id)}`, { method: 'DELETE' });
          loadRoutines();
        };
        acts.append(runBtn, delBtn);
        top.append(name, acts);
        const val = document.createElement('div');
        val.className = 'item-val'; val.textContent = (r.steps || []).join(' → ');
        el.append(top, val);
        box.appendChild(el);
      });
    } catch (err) {
      $('routines-list').textContent = 'Erro: ' + err.message;
    }
  }

  async function loadTaught() {
    try {
      const data = await api('/api/phone/taught');
      const box = $('taught-list');
      box.innerHTML = '';
      if (!data.tasks.length) {
        box.innerHTML = '<div class="card-sub">Nenhuma tarefa ensinada no PC ainda.</div>';
        return;
      }
      data.tasks.forEach((t) => {
        const el = document.createElement('div');
        el.className = 'item';
        const top = document.createElement('div');
        top.className = 'item-top';
        const name = document.createElement('span');
        name.className = 'item-key'; name.textContent = t.name + (t.app ? ` (${t.app})` : '');
        const acts = document.createElement('div');
        acts.className = 'btn-row';
        const runBtn = document.createElement('button');
        runBtn.className = 'btn btn-primary btn-sm'; runBtn.textContent = 'Repetir';
        runBtn.onclick = async () => {
          await api(`/api/phone/taught/${encodeURIComponent(t.id)}/run`, { method: 'POST' });
          switchTab('hud');
          addMsg('sys', `Tarefa ensinada "${t.name}" enviada ao PC.`);
        };
        const delBtn = document.createElement('button');
        delBtn.className = 'btn btn-danger btn-sm'; delBtn.textContent = 'Esquecer';
        delBtn.onclick = async () => {
          await api(`/api/phone/taught/${encodeURIComponent(t.id)}`, { method: 'DELETE' });
          loadTaught();
        };
        acts.append(runBtn, delBtn);
        top.append(name, acts);
        const val = document.createElement('div');
        val.className = 'item-val'; val.textContent = (t.steps || []).join(' → ');
        el.append(top, val);
        box.appendChild(el);
      });
    } catch (err) {
      $('taught-list').textContent = 'Erro: ' + err.message;
    }
  }

  async function loadTasks() {
    try {
      const data = await api('/api/phone/tasks');
      const box = $('tasks-list');
      box.innerHTML = '';
      if (!data.tasks || !data.tasks.length) {
        box.innerHTML = '<div class="card-sub">Nenhuma tarefa em segundo plano recente.</div>';
        return;
      }
      data.tasks.forEach((t) => {
        const el = document.createElement('div');
        el.className = 'item';
        el.innerHTML = '';
        const top = document.createElement('div'); top.className = 'item-top';
        const k = document.createElement('span'); k.className = 'item-key'; k.textContent = t.agent || t.id;
        const b = document.createElement('span'); b.className = 'badge'; b.textContent = t.status || 'info';
        top.append(k, b);
        const v = document.createElement('div'); v.className = 'item-val'; v.textContent = t.prompt;
        el.append(top, v);
        box.appendChild(el);
      });
    } catch (_) {}
  }

  // ── Navigation ──
  function switchTab(tab) {
    document.querySelectorAll('.tab-panel').forEach((p) => p.classList.toggle('active', p.id === 'tab-' + tab));
    document.querySelectorAll('.nav-btn').forEach((b) => b.classList.toggle('active', b.getAttribute('data-tab') === tab));
    if (tab === 'vision') startCamera(cameraFacing);
    else stopCamera();
    if (tab === 'memory') {
      renderSyncSnapshot();
      loadMemory($('mem-search').value.trim());
      loadTasks();
      renderMindMap(true);
    }
    if (tab === 'routines') { loadRoutines(); loadTaught(); }
    if (tab === 'settings') { checkStatus(); loadVoiceIdStatus(); loadRbacSession(); }
  }

  function showPair(errText) {
    disconnectWS();
    stopCamera();
    $('app-view').classList.add('hidden');
    $('pair-view').classList.remove('hidden');
    const err = $('pair-error');
    if (errText) { err.textContent = errText; err.classList.remove('hidden'); }
    else { err.classList.add('hidden'); }
  }

  async function showApp() {
    $('pair-view').classList.add('hidden');
    $('app-view').classList.remove('hidden');
    applyAppearance();
    renderSyncSnapshot();
    const ok = await checkStatus();
    if (ok) {
      await loadLanguages();
      await loadHistory();
      await runSync(false);
      await loadVoiceIdStatus();
      await loadRbacSession();
      connectWS();
    } else {
      addMsg('sys', 'Sem conexão com o servidor do Jarvis. Usando agente móvel Gemma offline — reconectará automaticamente quando disponível.');
    }
    if (geminiKey) {
      maybeAutoInstallGemma();
    }
    if (window.JarvisHeadlines && typeof window.JarvisHeadlines.runSessionBriefing === 'function') {
      window.__jarvisApi = api;
      window.JarvisHeadlines.runSessionBriefing(ok && phoneKey ? api : null, addMsg, speakText, false).catch(() => {});
    }
    if (syncTimer) clearInterval(syncTimer);
    syncTimer = setInterval(() => {
      if (phoneKey && pcOnline && window.JarvisMobileAgent && window.JarvisMobileAgent.getConfig().autoSync) {
        runSync(false);
        if (window.JarvisHeadlines) window.JarvisHeadlines.syncAndGetLocation(api).catch(() => {});
      }
    }, 60000);
    if (reconnectTimer) clearInterval(reconnectTimer);
    reconnectTimer = setInterval(() => {
      if (phoneKey && !pcOnline) {
        checkStatus();
      }
    }, 15000);
  }

  window.addEventListener('online', () => {
    if (phoneKey) checkStatus();
  });
  window.addEventListener('offline', () => {
    pcOnline = false;
    const gemmaOn = window.JarvisMobileAgent && window.JarvisMobileAgent.getConfig().gemmaEnabled;
    setStatus('error', gemmaOn ? 'GEMMA OFFLINE' : 'OFFLINE');
    if ($('conn-meta')) {
      $('conn-meta').textContent = 'Sem internet/rede. Executando tarefas offline via Gemma local.';
    }
  });

  const DEFAULT_GEMMA_URL = 'https://huggingface.co/unsloth/gemma-4-E4B-it-GGUF/resolve/main/gemma-4-E4B-it-Q4_K_M.gguf';
  const DEFAULT_GEMMA_FILE = 'gemma-4-E4B-it-Q4_K_M.gguf';

  function maybeAutoInstallGemma() {
    if ($('gemma-dl-url') && !$('gemma-dl-url').value.trim()) {
      $('gemma-dl-url').value = DEFAULT_GEMMA_URL;
    }
    if (!window.JarvisAndroid || !window.JarvisAndroid.getGemmaModelStatus || !window.JarvisAndroid.downloadGemmaModel) {
      return;
    }
    if (typeof navigator !== 'undefined' && !navigator.onLine) return;
    try {
      const st = JSON.parse(window.JarvisAndroid.getGemmaModelStatus());
      if (!st.installed && !st.downloading) {
        if ($('gemma-dl-status')) {
          $('gemma-dl-status').textContent = 'Iniciando download automático do Gemma 4 E4B em segundo plano…';
        }
        addMsg('sys', 'Baixando Gemma 4 E4B em segundo plano. Ele será instalado e configurado automaticamente ao concluir.');
        window.JarvisAndroid.downloadGemmaModel(DEFAULT_GEMMA_URL, DEFAULT_GEMMA_FILE);
      }
    } catch (_) {}
  }

  // ── Event wiring ──
  if ($('gemini-login-btn')) {
    $('gemini-login-btn').onclick = async () => {
      const val = ($('gemini-login-input') && $('gemini-login-input').value.trim()) || '';
      if (!val || val.length < 12) {
        const err = $('pair-error');
        if (err) { err.textContent = 'Cole uma chave de API do Gemini Live válida.'; err.classList.remove('hidden'); }
        return;
      }
      geminiKey = val;
      try { localStorage.setItem(GEMINI_KEY_STORAGE, geminiKey); } catch (_) {}
      if ($('gemini-login-input')) $('gemini-login-input').value = '';
      setStatus('online', 'GEMINI LIVE');
      await showApp();
      maybeAutoInstallGemma();
    };
  }

  $('pair-save-btn').onclick = async () => {
    const val = $('pair-key-input').value.trim();
    if (!val) return;
    phoneKey = val;
    localStorage.setItem(KEY_STORAGE, phoneKey);
    $('pair-key-input').value = '';
    await showApp();
  };

  $('send-btn').onclick = () => { sendCommand($('text-input').value); $('text-input').value = ''; };
  $('text-input').addEventListener('keydown', (e) => {
    if (e.key === 'Enter') { sendCommand($('text-input').value); $('text-input').value = ''; }
  });
  $('core-btn').onclick = toggleVoice;
  $('cam-btn').onclick = () => switchTab('vision');

  document.querySelectorAll('.nav-btn').forEach((btn) => {
    btn.onclick = () => switchTab(btn.getAttribute('data-tab'));
  });
  document.querySelectorAll('.chip[data-cmd]').forEach((btn) => {
    btn.onclick = () => sendCommand(btn.getAttribute('data-cmd'));
  });
  $('brief-chip').onclick = loadBrief;

  // Vision
  $('vision-flip-btn').onclick = () => startCamera(cameraFacing === 'environment' ? 'user' : 'environment');
  $('vision-capture-btn').onclick = captureAndAsk;
  $('vision-file-btn').onclick = () => $('vision-file-input').click();
  $('vision-file-input').addEventListener('change', (e) => {
    const file = e.target.files && e.target.files[0];
    if (!file) return;
    const q = $('vision-question').value.trim() || 'Descreva o que você vê nesta foto.';
    sendSnapshotBlob(file, file.name, q);
    e.target.value = '';
  });

  // Memory
  $('mem-search-btn').onclick = () => loadMemory($('mem-search').value.trim());
  $('mem-add-btn').onclick = async () => {
    const status = $('mem-status');
    status.textContent = '';
    try {
      const cat = $('mem-cat').value;
      const key = $('mem-key').value.trim();
      const val = $('mem-val').value.trim();
      if (window.JarvisMobileAgent) {
        const localRes = window.JarvisMobileAgent.addMemory(key, val, cat);
        if (!localRes.ok) throw new Error(localRes.error);
      }
      if (phoneKey) {
        await api('/api/phone/memory', {
          method: 'POST',
          headers: { 'Content-Type': 'application/json' },
          body: JSON.stringify({ category: cat, key, value: val }),
        });
        await runSync(false);
      }
      $('mem-key').value = '';
      $('mem-val').value = '';
      status.className = 'ok-text';
      status.textContent = 'Salvo no agente móvel e sincronizado com o PC.';
      loadMemory($('mem-search').value.trim());
    } catch (err) {
      status.className = 'err-text';
      status.textContent = err.message;
    }
  };
  $('clear-hist-btn').onclick = async () => {
    await api('/api/phone/history', { method: 'DELETE' });
    loadHistory();
  };

  // Routines
  $('rt-add-btn').onclick = async () => {
    const status = $('rt-status');
    try {
      await api('/api/phone/routines', {
        method: 'POST',
        headers: { 'Content-Type': 'application/json' },
        body: JSON.stringify({
          name: $('rt-name').value.trim(),
          trigger: $('rt-trigger').value.trim() || $('rt-name').value.trim(),
          steps: $('rt-steps').value.trim(),
        }),
      });
      $('rt-name').value = ''; $('rt-trigger').value = ''; $('rt-steps').value = '';
      status.className = 'ok-text'; status.textContent = 'Rotina salva no PC.';
      loadRoutines();
    } catch (err) {
      status.className = 'err-text'; status.textContent = err.message;
    }
  };

  // Taught tasks
  $('tt-add-btn').onclick = async () => {
    const status = $('tt-status');
    try {
      await api('/api/phone/taught', {
        method: 'POST',
        headers: { 'Content-Type': 'application/json' },
        body: JSON.stringify({
          name: $('tt-name').value.trim(),
          app: $('tt-app').value.trim(),
          steps: $('tt-steps').value.trim(),
        }),
      });
      $('tt-name').value = ''; $('tt-app').value = ''; $('tt-steps').value = '';
      status.className = 'ok-text'; status.textContent = 'Tarefa ensinada salva no PC.';
      loadTaught();
    } catch (err) {
      status.className = 'err-text'; status.textContent = err.message;
    }
  };

  async function loadLanguages() {
    const sel = $('pref-lang');
    try {
      const data = await api('/api/phone/languages');
      if (Array.isArray(data.languages) && data.languages.length) {
        sel.innerHTML = '';
        data.languages.forEach((l) => {
          const opt = document.createElement('option');
          opt.value = l.code;
          opt.textContent = `${l.name} (${l.code})`;
          sel.appendChild(opt);
        });
        const cur = (data.current || prefs.lang || 'pt').split('-')[0].toLowerCase();
        sel.value = cur;
        prefs.lang = cur;
        savePrefs();
      }
    } catch (_) {}
  }

  // Settings
  $('pref-lang').value = (prefs.lang || 'pt').split('-')[0].toLowerCase();
  if ($('pref-voice')) {
    $('pref-voice').value = prefs.voiceName || 'Charon';
    $('pref-voice').onchange = (e) => {
      prefs.voiceName = e.target.value || 'Charon';
      savePrefs();
    };
  }
  $('pref-autospeak').checked = !!prefs.autoSpeak;
  $('pref-handsfree').checked = !!prefs.handsFree;
  $('pref-lang').onchange = async (e) => {
    const code = e.target.value;
    prefs.lang = code;
    savePrefs();
    try {
      await api('/api/phone/language', {
        method: 'POST',
        headers: { 'Content-Type': 'application/json' },
        body: JSON.stringify({ code }),
      });
    } catch (_) {}
  };
  $('pref-autospeak').onchange = (e) => { prefs.autoSpeak = e.target.checked; savePrefs(); };
  $('pref-handsfree').onchange = (e) => { prefs.handsFree = e.target.checked; savePrefs(); };
  document.querySelectorAll('[data-pick-look]').forEach((el) => {
    el.onclick = () => { prefs.look = el.getAttribute('data-pick-look'); savePrefs(); applyAppearance(); };
  });
  document.querySelectorAll('[data-pick-theme]').forEach((el) => {
    el.onclick = () => { prefs.theme = el.getAttribute('data-pick-theme'); savePrefs(); applyAppearance(); };
  });
  $('settings-refresh-btn').onclick = checkStatus;
  $('forget-key-btn').onclick = () => {
    localStorage.removeItem(KEY_STORAGE);
    phoneKey = '';
    setStatus('', 'OFFLINE');
    showPair('');
  };

  // Bidirectional sync button
  if ($('sync-now-btn')) $('sync-now-btn').onclick = () => runSync(true);

  // Gemma mobile agent settings
  if (window.JarvisMobileAgent) {
    const aCfg = window.JarvisMobileAgent.getConfig();
    if ($('pref-prefer-local')) $('pref-prefer-local').checked = !!aCfg.preferLocal;
    if ($('pref-gemma-enabled')) $('pref-gemma-enabled').checked = !!aCfg.gemmaEnabled;
    if ($('pref-gemma-url')) $('pref-gemma-url').value = aCfg.gemmaUrl || '';
    if ($('pref-gemma-model')) $('pref-gemma-model').value = aCfg.gemmaModel || 'gemma3:4b';
    if ($('pref-gemma-save')) {
      $('pref-gemma-save').onclick = () => {
        window.JarvisMobileAgent.updateConfig({
          preferLocal: $('pref-prefer-local').checked,
          gemmaEnabled: $('pref-gemma-enabled').checked,
          gemmaUrl: $('pref-gemma-url').value.trim(),
          gemmaModel: $('pref-gemma-model').value.trim() || 'gemma3:4b',
        });
        $('gemma-cfg-status').textContent = 'Configurações do agente móvel salvas.';
      };
    }
  }

  function refreshGemmaModelStatus() {
    const el = $('gemma-dl-status');
    if (!el) return;
    if (!window.JarvisAndroid || !window.JarvisAndroid.getGemmaModelStatus) {
      el.textContent = 'Instalação direta do modelo Gemma disponível no APK Android.';
      return;
    }
    try {
      const st = JSON.parse(window.JarvisAndroid.getGemmaModelStatus());
      if (st.downloading) {
        el.textContent = `Baixando modelo Gemma… ${st.progress || 0}%`;
      } else if (st.installed) {
        const mb = ((st.size_bytes || 0) / (1024 * 1024)).toFixed(1);
        el.textContent = `Instalado: ${st.filename} (${mb} MB).`;
      } else {
        el.textContent = 'Nenhum arquivo Gemma baixado neste aparelho ainda. Cole uma URL HTTPS (.gguf/.task) para instalar.';
      }
    } catch (_) {
      el.textContent = 'Não foi possível consultar o modelo Gemma local.';
    }
  }

  window.__jarvisGemmaProgress = (ev) => {
    const el = $('gemma-dl-status');
    if (!el || !ev) return;
    if (ev.error) {
      el.textContent = 'Falha no download: ' + ev.error;
    } else if (ev.done) {
      const mb = ((ev.size_bytes || 0) / (1024 * 1024)).toFixed(1);
      const modelLabel = String(ev.filename || 'gemma-local').replace(/\.(gguf|task|bin)$/i, '');
      if (window.JarvisMobileAgent) {
        window.JarvisMobileAgent.updateConfig({
          gemmaEnabled: true,
          preferLocal: true,
          gemmaModel: modelLabel,
          installedModelFile: ev.filename || '',
          installedModelPath: ev.path || '',
        });
      }
      if ($('pref-gemma-enabled')) $('pref-gemma-enabled').checked = true;
      if ($('pref-prefer-local')) $('pref-prefer-local').checked = true;
      if ($('pref-gemma-model')) $('pref-gemma-model').value = modelLabel;
      if ($('gemma-cfg-status')) {
        $('gemma-cfg-status').textContent = `Gemma (${modelLabel}) instalado e configurado automaticamente.`;
      }
      el.textContent = `Instalado e configurado automaticamente: ${ev.filename} (${mb} MB).`;
    } else if (ev.downloading) {
      el.textContent = `Baixando e preparando modelo Gemma… ${ev.progress || 0}%`;
    }
  };

  function refreshDeviceContextStatus(showToast) {
    const el = $('ctx-status');
    if (!el) return;
    const bridge = window.JarvisAndroid;
    if (!bridge || !window.JarvisMobileAgent || !window.JarvisMobileAgent.ingestDeviceContext) {
      el.textContent = 'Leitura nativa de contexto e notificações de outros apps disponível no APK Android.';
      return;
    }
    const notifOn = bridge.isNotificationAccessEnabled ? bridge.isNotificationAccessEnabled() : false;
    const res = window.JarvisMobileAgent.ingestDeviceContext();
    if (res && res.ok) {
      const bat = res.device && res.device.battery_percent >= 0 ? `${res.device.battery_percent}%` : '?';
      el.textContent =
        `Notificações: ${notifOn ? 'ATIVO' : 'desativado'} · ` +
        `${res.apps_count} apps · ${res.notifications_count} notif. · ${res.calendar_count} eventos · Bateria ${bat}.`;
      if (showToast && res.added_events > 0) {
        addMsg('sys', `${res.added_events} nova(s) informação(ões) do celular/outros apps integrada(s) à memória.`);
      }
      renderSyncSnapshot();
    }
  }

  if ($('ctx-notif-btn')) {
    $('ctx-notif-btn').onclick = () => {
      if (window.JarvisAndroid && window.JarvisAndroid.openNotificationAccessSettings) {
        window.JarvisAndroid.openNotificationAccessSettings();
      } else if ($('ctx-status')) {
        $('ctx-status').textContent = 'Disponível apenas no APK Android.';
      }
    };
  }
  if ($('ctx-sync-btn')) {
    $('ctx-sync-btn').onclick = () => refreshDeviceContextStatus(true);
  }
  refreshDeviceContextStatus(false);

  // Background wake-word ("Jarvis" on any screen / locked)
  window.__jarvisBgCommand = (payload) => {
    const cmd = payload && payload.command ? String(payload.command).trim() : '';
    if (!cmd) return;
    sendCommand(cmd, { forceSpeak: true });
  };
  if ($('bg-listen-toggle')) {
    if (window.JarvisAndroid && window.JarvisAndroid.isBackgroundListening) {
      $('bg-listen-toggle').checked = !!window.JarvisAndroid.isBackgroundListening();
    }
    $('bg-listen-toggle').onchange = (e) => {
      const el = $('bg-listen-status');
      if (!window.JarvisAndroid || !window.JarvisAndroid.setBackgroundListening) {
        if (el) el.textContent = 'Escuta em segundo plano disponível apenas no APK Android.';
        e.target.checked = false;
        return;
      }
      const msg = window.JarvisAndroid.setBackgroundListening(!!e.target.checked);
      if (el) el.textContent = msg;
    };
  }
  if ($('bg-battery-btn')) {
    $('bg-battery-btn').onclick = () => {
      if (window.JarvisAndroid && window.JarvisAndroid.requestBatteryOptimizationExemption) {
        window.JarvisAndroid.requestBatteryOptimizationExemption();
      } else if ($('bg-listen-status')) {
        $('bg-listen-status').textContent = 'Disponível apenas no APK Android.';
      }
    };
  }

  if ($('gemma-dl-btn')) {
    $('gemma-dl-btn').onclick = () => {
      const url = ($('gemma-dl-url') && $('gemma-dl-url').value.trim()) || '';
      if (!window.JarvisAndroid || !window.JarvisAndroid.downloadGemmaModel) {
        if ($('gemma-dl-status')) $('gemma-dl-status').textContent = 'Download nativo disponível apenas no APK Android.';
        return;
      }
      if (!url || !url.startsWith('https://')) {
        if ($('gemma-dl-status')) $('gemma-dl-status').textContent = 'Informe uma URL HTTPS válida (.gguf ou .task).';
        return;
      }
      const fname = url.split('/').pop().split('?')[0] || 'gemma-local.gguf';
      window.JarvisAndroid.downloadGemmaModel(url, fname);
    };
  }

  if ($('gemma-dl-del-btn')) {
    $('gemma-dl-del-btn').onclick = () => {
      if (window.JarvisAndroid && window.JarvisAndroid.deleteGemmaModel) {
        const msg = window.JarvisAndroid.deleteGemmaModel();
        if ($('gemma-dl-status')) $('gemma-dl-status').textContent = msg;
      }
    };
  }

  refreshGemmaModelStatus();

  // Voice ID controls
  if ($('vid-enabled')) {
    $('vid-enabled').onchange = async (e) => {
      try {
        await api('/api/phone/voice-id/toggle', {
          method: 'POST',
          headers: { 'Content-Type': 'application/json' },
          body: JSON.stringify({ enabled: e.target.checked }),
        });
        loadVoiceIdStatus();
      } catch (err) {
        $('vid-status').textContent = 'Erro: ' + err.message;
      }
    };
  }
  if ($('vid-enroll-btn')) {
    $('vid-enroll-btn').onclick = async () => {
      const el = $('vid-status');
      el.textContent = 'Gravando sua voz por 2,5 segundos… fale agora!';
      try {
        const wav = await window.JarvisMobileAgent.recordWav(2.5);
        if (!phoneKey || !pcOnline) {
          const out = await window.JarvisMobileAgent.enrollLocalVoice('Criador', 5, wav, '');
          el.textContent = `[Local] Amostra cadastrada! Total: ${out.samples} amostra(s).`;
          loadVoiceIdStatus();
          return;
        }
        const fd = new FormData();
        fd.append('file', wav, 'enroll.wav');
        const res = await fetch('/api/phone/voice-id/enroll', { method: 'POST', headers: headers(), body: fd });
        const data = await res.json();
        if (!res.ok) throw new Error(data.error || ('HTTP ' + res.status));
        el.textContent = `Amostra cadastrada! Total: ${data.samples} amostra(s).`;
        loadVoiceIdStatus();
      } catch (err) {
        el.textContent = 'Falha ao cadastrar voz: ' + err.message;
      }
    };
  }
  if ($('vid-verify-btn')) {
    $('vid-verify-btn').onclick = async () => {
      const el = $('vid-status');
      el.textContent = 'Gravando para verificar por 2,5 segundos… fale agora!';
      try {
        const wav = await window.JarvisMobileAgent.recordWav(2.5);
        if (!phoneKey || !pcOnline) {
          const data = await window.JarvisMobileAgent.identifyLocalVoice(wav);
          el.textContent = data.matched
            ? `[Local] Voz confirmada: ${data.user.name} (score: ${data.score})`
            : `[Local] Voz não reconhecida (score: ${data.score}, tentativa ${data.attempts}/3).`;
          return;
        }
        const fd = new FormData();
        fd.append('file', wav, 'verify.wav');
        const res = await fetch('/api/phone/voice-id/verify', { method: 'POST', headers: headers(), body: fd });
        const data = await res.json();
        if (!res.ok) throw new Error(data.error || ('HTTP ' + res.status));
        el.textContent = data.verified
          ? `Voz confirmada! (score: ${data.score ?? 'curto'})`
          : `Voz não reconhecida (score: ${data.score}, mínimo: ${data.threshold}).`;
      } catch (err) {
        el.textContent = 'Falha ao verificar voz: ' + err.message;
      }
    };
  }
  if ($('vid-forget-btn')) {
    $('vid-forget-btn').onclick = async () => {
      try {
        if (!phoneKey || !pcOnline) {
          window.JarvisMobileAgent.forgetLocalVoice();
          loadVoiceIdStatus();
          return;
        }
        await api('/api/phone/voice-id', { method: 'DELETE' });
        loadVoiceIdStatus();
      } catch (err) {
        $('vid-status').textContent = 'Erro: ' + err.message;
      }
    };
  }

  // ── RBAC 5-Level Access Control + 3-attempt Voice ID + Biometric Fallback ──
  function setRbacToken(tok) {
    rbacToken = tok || '';
    try {
      if (rbacToken) localStorage.setItem(RBAC_TOKEN_STORAGE, rbacToken);
      else localStorage.removeItem(RBAC_TOKEN_STORAGE);
    } catch (_) {}
  }

  async function loadRbacSession() {
    const info = $('rbac-session-info');
    const byokStatus = $('rbac-byok-status');
    const lockBtn = $('rbac-lock-btn');
    const bioBtn = $('rbac-bio-btn');
    const voiceBtn = $('rbac-voice-login-btn');
    if (!info) return;
    if (!phoneKey || !pcOnline) {
      const st = window.JarvisMobileAgent.localVoiceStatus();
      if (localSession) {
        info.textContent = `[Local] Sessão ativa: ${localSession.name} · Nível ${localSession.level} · via ${localSession.auth_method}`;
        if (lockBtn) lockBtn.style.display = '';
        if (bioBtn) bioBtn.style.display = 'none';
      } else {
        info.textContent = st.users.length === 0
          ? '[Local] Nenhum usuário cadastrado ainda. Use o formulário abaixo para gravar voz + digital.'
          : `[Local] Sem sessão ativa · Tentativas de voz: ${st.attempts}/3`;
        if (lockBtn) lockBtn.style.display = 'none';
        if (bioBtn) bioBtn.style.display = st.attempts >= 3 ? '' : 'none';
      }
      if (byokStatus) {
        byokStatus.textContent = geminiKey
          ? 'Chave Gemini Live ativa neste aparelho (modo teste standalone).'
          : 'Sem chave Gemini Live salva neste aparelho.';
      }
      return;
    }
    try {
      const data = await api('/api/phone/auth/session');
      if (data.authenticated && data.session) {
        const s = data.session;
        const lvName = (s.level_info && s.level_info.name) || '';
        info.textContent = `Sessão ativa: ${s.name || s.user_id} · Nível ${s.level}${lvName ? ' (' + lvName + ')' : ''} · via ${s.auth_method}`;
        if (byokStatus) {
          if (s.api_key_source === 'byok') {
            byokStatus.textContent = 'Chave própria (BYOK) ativa e criptografada no PC.';
          } else if (s.api_key_source === 'creator_primary') {
            byokStatus.textContent = 'Usando chave principal do criador (exclusivo Nível 5).';
          } else if (s.execution_mode === 'local') {
            byokStatus.textContent = 'Sem chave própria: restrito a modelos locais (Ollama / LM Studio).';
          } else {
            byokStatus.textContent = 'Sem chave própria: chamadas remotas ao Gemini bloqueadas. Cole sua chave abaixo.';
          }
        }
        if (lockBtn) lockBtn.style.display = '';
        if (bioBtn) bioBtn.style.display = 'none';
        if (voiceBtn) voiceBtn.textContent = 'Trocar por Voz (2,5s)';
      } else {
        const attempts = data.voice_attempts || 0;
        const maxAtt = data.max_voice_attempts || 3;
        const usersCount = data.users_count || 0;
        info.textContent = usersCount === 0
          ? 'Nenhum usuário RBAC cadastrado. Use o formulário abaixo para criar o Nível 5 inicial.'
          : `Sem sessão ativa · Tentativas de voz: ${attempts}/${maxAtt}`;
        if (byokStatus) {
          byokStatus.textContent = 'Autentique-se primeiro para salvar ou remover sua chave individual (BYOK).';
        }
        if (lockBtn) lockBtn.style.display = 'none';
        if (bioBtn) bioBtn.style.display = data.fallback_required ? '' : 'none';
        if (voiceBtn) voiceBtn.textContent = 'Entrar por Voz (2,5s)';
      }
    } catch (err) {
      info.textContent = 'RBAC indisponível: ' + err.message;
    }
  }

  function runAndroidBiometricSign(challenge) {
    return new Promise((resolve, reject) => {
      if (!window.JarvisAndroid || typeof window.JarvisAndroid.signBiometricChallenge !== 'function') {
        reject(new Error('BiometricPrompt nativo disponível apenas no app Android.'));
        return;
      }
      const cbName = '__jarvisBioCb_' + Date.now();
      window[cbName] = (res) => {
        try { delete window[cbName]; } catch (_) { window[cbName] = undefined; }
        if (res && res.ok) resolve(res);
        else reject(new Error((res && res.error) || 'Falha biométrica no dispositivo.'));
      };
      window.JarvisAndroid.signBiometricChallenge(challenge, cbName);
    });
  }

  async function triggerBiometricFallback(challenge) {
    const msg = $('rbac-msg');
    if (msg) msg.textContent = 'Acionando impressão digital (BiometricPrompt)…';
    try {
      const ch = challenge || lastChallenge || ('local-' + Date.now());
      if (!phoneKey || !pcOnline) {
        await runAndroidBiometricSign(ch);
        const st = window.JarvisMobileAgent.localVoiceStatus();
        const u = st.users[0] || { name: 'Criador', level: 5 };
        localSession = { name: u.name, level: u.level, auth_method: 'biometric_prompt' };
        if (msg) msg.textContent = `[Local] Digital confirmada via Android Keystore! Nível ${u.level}.`;
        await loadRbacSession();
        return;
      }
      let uid = '';
      try { uid = localStorage.getItem('jarvis_rbac_last_user') || ''; } catch (_) {}
      if (!uid) {
        uid = (window.prompt('Informe seu usuário (user_id) para validar a digital:', '') || '').trim();
      }
      if (!uid) throw new Error('Usuário obrigatório para o fallback biométrico.');
      const signed = await runAndroidBiometricSign(ch);
      const data = await api('/api/phone/auth/biometric-fallback', {
        method: 'POST',
        headers: { 'Content-Type': 'application/json' },
        body: JSON.stringify({
          user_id: uid,
          challenge: ch,
          signature_b64: signed.signature_b64,
        }),
      });
      if (data.session_token) setRbacToken(data.session_token);
      try { localStorage.setItem('jarvis_rbac_last_user', uid); } catch (_) {}
      if (msg) msg.textContent = `Sessão liberada por digital! Nível ${data.session.level}.`;
      await loadRbacSession();
    } catch (err) {
      if (msg) msg.textContent = 'Fallback biométrico negado: ' + err.message;
    }
  }

  if ($('rbac-voice-login-btn')) {
    $('rbac-voice-login-btn').onclick = async () => {
      const msg = $('rbac-msg');
      if (msg) msg.textContent = 'Gravando voz para login (2,5s)… fale agora!';
      try {
        const wav = await window.JarvisMobileAgent.recordWav(2.5);
        if (!phoneKey || !pcOnline) {
          const data = await window.JarvisMobileAgent.identifyLocalVoice(wav);
          if (data.matched) {
            localSession = { name: data.user.name, level: data.user.level, auth_method: 'voice_id_local' };
            if (msg) msg.textContent = `[Local] Bem-vindo, ${data.user.name}! Nível ${data.user.level} (score ${data.score}).`;
            await loadRbacSession();
          } else if (data.fallback_required) {
            if ($('rbac-bio-btn')) $('rbac-bio-btn').style.display = '';
            if (msg) msg.textContent = '[Local] 3 falhas de voz. Acionando impressão digital…';
            await triggerBiometricFallback('local-' + Date.now());
          } else {
            if (msg) msg.textContent = `[Local] Voz não reconhecida (${data.attempts || 0}/3, score ${data.score}).`;
            await loadRbacSession();
          }
          return;
        }
        const fd = new FormData();
        fd.append('file', wav, 'login.wav');
        const res = await fetch('/api/phone/auth/voice-login', { method: 'POST', headers: headers(), body: fd });
        const data = await res.json().catch(() => ({}));
        if (res.ok && data.ok) {
          if (data.session_token) setRbacToken(data.session_token);
          if (msg) msg.textContent = `Bem-vindo, ${data.session.name || data.session.user_id}! Nível ${data.session.level}.`;
          await loadRbacSession();
          return;
        }
        if (data.fallback_required && data.challenge) {
          lastChallenge = data.challenge;
          if ($('rbac-bio-btn')) $('rbac-bio-btn').style.display = '';
          if (msg) msg.textContent = '3 falhas de voz. Acionando fallback por impressão digital…';
          await triggerBiometricFallback(data.challenge);
        } else {
          if (msg) msg.textContent = data.error || `Voz não reconhecida (${data.attempts || 0}/${data.max_attempts || 3}).`;
          await loadRbacSession();
        }
      } catch (err) {
        if (msg) msg.textContent = 'Falha no login por voz: ' + err.message;
      }
    };
  }

  if ($('rbac-bio-btn')) {
    $('rbac-bio-btn').onclick = () => triggerBiometricFallback(lastChallenge);
  }

  if ($('rbac-lock-btn')) {
    $('rbac-lock-btn').onclick = async () => {
      const msg = $('rbac-msg');
      if (!phoneKey || !pcOnline) {
        localSession = null;
        if (msg) msg.textContent = '[Local] Sessão bloqueada manualmente.';
        await loadRbacSession();
        return;
      }
      try {
        await api('/api/phone/auth/lock', { method: 'POST' });
        setRbacToken('');
        lastChallenge = '';
        if (msg) msg.textContent = 'Sessão bloqueada manualmente.';
        await loadRbacSession();
      } catch (err) {
        if (msg) msg.textContent = 'Erro ao bloquear: ' + err.message;
      }
    };
  }

  if ($('rbac-byok-save-btn')) {
    $('rbac-byok-save-btn').onclick = async () => {
      const msg = $('rbac-msg');
      const input = $('rbac-byok-input');
      const key = (input && input.value.trim()) || '';
      if (!key) {
        if (msg) msg.textContent = 'Cole sua gemini_api_key antes de salvar.';
        return;
      }
      geminiKey = key;
      try { localStorage.setItem(GEMINI_KEY_STORAGE, geminiKey); } catch (_) {}
      if (!phoneKey || !pcOnline) {
        if (input) input.value = '';
        if (msg) msg.textContent = '[Local] Chave Gemini Live salva neste aparelho.';
        await loadRbacSession();
        return;
      }
      try {
        await api('/api/phone/auth/api-key', {
          method: 'POST',
          headers: { 'Content-Type': 'application/json' },
          body: JSON.stringify({ gemini_api_key: key }),
        });
        if (input) input.value = '';
        if (msg) msg.textContent = 'Chave individual (BYOK) enviada e criptografada no PC.';
        await loadRbacSession();
      } catch (err) {
        if (msg) msg.textContent = 'Erro ao salvar chave BYOK: ' + err.message;
      }
    };
  }

  if ($('rbac-byok-remove-btn')) {
    $('rbac-byok-remove-btn').onclick = async () => {
      const msg = $('rbac-msg');
      geminiKey = '';
      try { localStorage.removeItem(GEMINI_KEY_STORAGE); } catch (_) {}
      if (!phoneKey || !pcOnline) {
        if (msg) msg.textContent = '[Local] Chave Gemini Live removida deste aparelho.';
        await loadRbacSession();
        return;
      }
      try {
        await api('/api/phone/auth/api-key', {
          method: 'POST',
          headers: { 'Content-Type': 'application/json' },
          body: JSON.stringify({ delete: true }),
        });
        if (msg) msg.textContent = 'Chave individual (BYOK) removida do PC.';
        await loadRbacSession();
      } catch (err) {
        if (msg) msg.textContent = 'Erro ao remover chave BYOK: ' + err.message;
      }
    };
  }

  if ($('rbac-enroll-btn')) {
    $('rbac-enroll-btn').onclick = async () => {
      const msg = $('rbac-msg');
      const name = ($('rbac-new-name') && $('rbac-new-name').value.trim()) || '';
      const level = parseInt(($('rbac-new-level') && $('rbac-new-level').value) || '1', 10);
      const rawContacts = ($('rbac-new-contacts') && $('rbac-new-contacts').value.trim()) || '';
      const newApiKey = ($('rbac-new-api-key') && $('rbac-new-api-key').value.trim()) || '';
      if (!name) {
        if (msg) msg.textContent = 'Informe o nome do usuário antes de cadastrar.';
        return;
      }
      if (msg) msg.textContent = 'Gravando amostra vocal (2,5s) e obtendo chave biométrica…';
      try {
        const wav = await window.JarvisMobileAgent.recordWav(2.5);
        let pubPem = '';
        if (window.JarvisAndroid && typeof window.JarvisAndroid.getBiometricPublicKey === 'function') {
          pubPem = window.JarvisAndroid.getBiometricPublicKey() || '';
        }
        if (newApiKey) {
          geminiKey = newApiKey;
          try { localStorage.setItem(GEMINI_KEY_STORAGE, geminiKey); } catch (_) {}
        }
        if (!phoneKey || !pcOnline) {
          const out = await window.JarvisMobileAgent.enrollLocalVoice(name, level, wav, pubPem);
          if (msg) msg.textContent = `[Local] ${out.user.name} cadastrado (Nível ${out.user.level}${pubPem ? ' · Digital vinculada' : ''}).`;
          if ($('rbac-new-name')) $('rbac-new-name').value = '';
          if ($('rbac-new-contacts')) $('rbac-new-contacts').value = '';
          if ($('rbac-new-api-key')) $('rbac-new-api-key').value = '';
          await loadRbacSession();
          await loadVoiceIdStatus();
          return;
        }
        const fd = new FormData();
        fd.append('file', wav, 'enroll.wav');
        fd.append('name', name);
        fd.append('level', String(level));
        if (rawContacts) fd.append('allowed_contacts', rawContacts);
        if (newApiKey) fd.append('gemini_api_key', newApiKey);
        if (pubPem) fd.append('biometric_public_key_pem', pubPem);
        const res = await fetch('/api/phone/auth/enroll', { method: 'POST', headers: headers(), body: fd });
        const data = await res.json().catch(() => ({}));
        if (!res.ok) throw new Error(data.error || ('HTTP ' + res.status));
        if (msg) msg.textContent = `Usuário ${data.user.name || data.user.user_id} cadastrado (Nível ${data.user.level}).`;
        if ($('rbac-new-name')) $('rbac-new-name').value = '';
        if ($('rbac-new-contacts')) $('rbac-new-contacts').value = '';
        if ($('rbac-new-api-key')) $('rbac-new-api-key').value = '';
        await loadRbacSession();
      } catch (err) {
        if (msg) msg.textContent = 'Falha ao cadastrar usuário: ' + err.message;
      }
    };
  }

  async function renderMindMap(syncRemote) {
    if (!window.JarvisMindMap) return;
    const canvas = $('mindmap-canvas');
    const detail = $('mindmap-detail');
    const filter = ($('mindmap-filter') && $('mindmap-filter').value) || '';
    if (!canvas) return;
    if (syncRemote && typeof api === 'function' && phoneKey) {
      await window.JarvisMindMap.syncFromPC(api).catch(() => {});
    }
    window.JarvisMindMap.render(canvas, detail, filter);
  }

  if ($('mindmap-zoom-in')) $('mindmap-zoom-in').onclick = () => window.JarvisMindMap && window.JarvisMindMap.zoomBy(1.22);
  if ($('mindmap-zoom-out')) $('mindmap-zoom-out').onclick = () => window.JarvisMindMap && window.JarvisMindMap.zoomBy(0.82);
  if ($('mindmap-reset')) $('mindmap-reset').onclick = () => window.JarvisMindMap && window.JarvisMindMap.resetView();
  if ($('mindmap-refresh')) $('mindmap-refresh').onclick = () => renderMindMap(true);
  if ($('mindmap-filter')) $('mindmap-filter').oninput = () => renderMindMap(false);

  if ('serviceWorker' in navigator && window.location.protocol.startsWith('http')) {
    navigator.serviceWorker.register('/sw.js').catch(() => {});
  }

  applyAppearance();
  const fromHash = getKeyFromHash();
  if (fromHash) {
    phoneKey = fromHash;
    localStorage.setItem(KEY_STORAGE, phoneKey);
  } else {
    phoneKey = (localStorage.getItem(KEY_STORAGE) || '').trim();
    if (!phoneKey && window.JarvisAndroid && typeof window.JarvisAndroid.getPairingKey === 'function') {
      try {
        const nativeKey = String(window.JarvisAndroid.getPairingKey() || '').trim();
        if (nativeKey) {
          phoneKey = nativeKey;
          localStorage.setItem(KEY_STORAGE, phoneKey);
        }
      } catch (_) {}
    }
  }
  if (phoneKey || geminiKey) showApp();
  else showPair('');
})();
