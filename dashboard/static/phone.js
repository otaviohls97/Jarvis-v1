/* JARVIS Mobile Companion — thin client where ALL memory, history, routines,
 * taught tasks, and AI execution stay on the JARVIS PC.
 */
(() => {
  const KEY_STORAGE = 'jarvis_phone_key';
  const PREFS_STORAGE = 'jarvis_phone_prefs'; // visual & voice prefs only, never memory/keys

  const defaultPrefs = {
    lang: navigator.language || 'pt-BR',
    autoSpeak: false,
    handsFree: false,
    look: 'reactor',
    theme: 'indigo',
  };

  let phoneKey = '';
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
  }

  function speakText(text) {
    if (!prefs.autoSpeak || !('speechSynthesis' in window) || !text) return;
    try {
      window.speechSynthesis.cancel();
      const u = new SpeechSynthesisUtterance(text);
      u.lang = prefs.lang || 'pt-BR';
      const orb = $('core-btn');
      u.onstart = () => orb && orb.classList.add('speaking');
      u.onend = () => orb && orb.classList.remove('speaking');
      u.onerror = () => orb && orb.classList.remove('speaking');
      window.speechSynthesis.speak(u);
    } catch (_) {}
  }

  function headers(extra) {
    return Object.assign({ 'X-Jarvis-Phone': phoneKey }, extra || {});
  }

  async function api(path, opts) {
    const o = Object.assign({}, opts || {});
    o.headers = headers(o.headers);
    const res = await fetch(path, o);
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
    const proto = window.location.protocol === 'https:' ? 'wss:' : 'ws:';
    const url = proto + '//' + window.location.host + '/ws?phone_key=' + encodeURIComponent(phoneKey);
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

  // ── Voice ──
  function toggleVoice() {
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

  // ── Actions backed by Jarvis PC ──
  async function checkStatus() {
    if (!phoneKey) return false;
    try {
      const data = await api('/api/phone/status');
      const mode = (data.transport || 'lan').toUpperCase();
      setStatus('online', mode === 'LAN' ? 'ONLINE' : mode);
      $('conn-meta').textContent =
        `Origem: ${window.location.origin} | Transporte: ${mode} | Memória: PC` +
        (data.public_url ? ` | Túnel: ${data.public_url}` : '');
      return true;
    } catch (err) {
      if (err.message !== 'Unauthorized') {
        setStatus('error', 'OFFLINE');
        $('conn-meta').textContent = 'PC inacessível (' + err.message + ').';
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

  async function sendCommand(text) {
    const clean = (text || '').trim();
    if (!clean) return;
    addMsg('u', clean);
    try {
      await api('/api/phone/command', {
        method: 'POST',
        headers: { 'Content-Type': 'application/json' },
        body: JSON.stringify({ text: clean }),
      });
    } catch (err) {
      addMsg('sys', 'Erro ao enviar ao PC: ' + err.message);
    }
  }

  async function loadBrief() {
    try {
      const data = await api('/api/phone/brief');
      addMsg('j', '☀️ Resumo do Dia: ' + data.summary);
      speakText(data.summary);
    } catch (err) {
      addMsg('sys', 'Falha ao obter resumo: ' + err.message);
    }
  }

  async function loadMemory(q) {
    try {
      const data = await api('/api/phone/memory' + (q ? '?q=' + encodeURIComponent(q) : ''));
      const box = $('memory-list');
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
      $('memory-list').textContent = 'Erro: ' + err.message;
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
    if (tab === 'memory') { loadMemory($('mem-search').value.trim()); loadTasks(); }
    if (tab === 'routines') { loadRoutines(); loadTaught(); }
    if (tab === 'settings') checkStatus();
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
    const ok = await checkStatus();
    if (ok) {
      await loadLanguages();
      await loadHistory();
      connectWS();
    }
  }

  // ── Event wiring ──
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
      await api('/api/phone/memory', {
        method: 'POST',
        headers: { 'Content-Type': 'application/json' },
        body: JSON.stringify({
          category: $('mem-cat').value,
          key: $('mem-key').value.trim(),
          value: $('mem-val').value.trim(),
        }),
      });
      $('mem-key').value = '';
      $('mem-val').value = '';
      status.className = 'ok-text';
      status.textContent = 'Salvo na memória do PC.';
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

  if ('serviceWorker' in navigator) {
    navigator.serviceWorker.register('/sw.js').catch(() => {});
  }

  applyAppearance();
  const fromHash = getKeyFromHash();
  if (fromHash) {
    phoneKey = fromHash;
    localStorage.setItem(KEY_STORAGE, phoneKey);
  } else {
    phoneKey = (localStorage.getItem(KEY_STORAGE) || '').trim();
  }
  if (phoneKey) showApp();
  else showPair('');
})();
