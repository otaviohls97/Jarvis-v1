/* dashboard/static/phone_live.js — Real-time Gemini Live bidirectional voice client.
 *
 * Mirrors the desktop Jarvis voice loop directly on the phone:
 * - Connects via WebSocket to Gemini Live BidiGenerateContent using the user's BYOK key.
 * - Streams 16 kHz mono PCM microphone audio in real time.
 * - Plays back 24 kHz PCM voice responses continuously with low latency.
 * - Executes native Android device-control tool calls (apps, volume, flashlight,
 *   battery, alarms, dialer, memory) via window.JarvisAndroid / JarvisMobileAgent.
 */
(() => {
  const WS_BASE = 'wss://generativelanguage.googleapis.com/ws/google.ai.generativelanguage.v1beta.GenerativeService.BidiGenerateContent';
  const DEFAULT_MODEL = 'models/gemini-2.5-flash-native-audio-preview-09-2025';
  const INPUT_RATE = 16000;
  const OUTPUT_RATE = 24000;

  let ws = null;
  let micStream = null;
  let micCtx = null;
  let micProc = null;
  let playCtx = null;
  let nextPlayTime = 0;
  let activeSources = [];
  let active = false;
  let callbacks = {};

  function stopPlayback() {
    for (const s of activeSources) {
      try { s.stop(); } catch (_) {}
    }
    activeSources = [];
    if (playCtx) nextPlayTime = playCtx.currentTime;
  }

  function floatToPcm16(samples, srcRate, dstRate) {
    const ratio = srcRate / dstRate;
    const len = Math.max(1, Math.round(samples.length / ratio));
    const out = new Int16Array(len);
    for (let i = 0; i < len; i++) {
      const idx = Math.min(samples.length - 1, Math.floor(i * ratio));
      const s = Math.max(-1, Math.min(1, samples[idx]));
      out[i] = s < 0 ? s * 0x8000 : s * 0x7fff;
    }
    return out;
  }

  function arrayBufferToBase64(buf) {
    const bytes = new Uint8Array(buf);
    let bin = '';
    const chunk = 0x8000;
    for (let i = 0; i < bytes.length; i += chunk) {
      bin += String.fromCharCode.apply(null, bytes.subarray(i, i + chunk));
    }
    return btoa(bin);
  }

  function base64ToPcm24Float(b64) {
    const bin = atob(b64);
    const len = Math.floor(bin.length / 2);
    const floats = new Float32Array(len);
    for (let i = 0; i < len; i++) {
      let lo = bin.charCodeAt(i * 2);
      let hi = bin.charCodeAt(i * 2 + 1);
      let val = (hi << 8) | lo;
      if (val >= 0x8000) val -= 0x10000;
      floats[i] = val / 32768;
    }
    return floats;
  }

  function playPcmChunk(b64) {
    if (!playCtx) {
      const AC = window.AudioContext || window.webkitAudioContext;
      playCtx = new AC({ sampleRate: OUTPUT_RATE });
      nextPlayTime = playCtx.currentTime;
    }
    if (playCtx.state === 'suspended') playCtx.resume().catch(() => {});
    const data = base64ToPcm24Float(b64);
    if (!data.length) return;
    const buf = playCtx.createBuffer(1, data.length, OUTPUT_RATE);
    buf.getChannelData(0).set(data);
    const src = playCtx.createBufferSource();
    src.buffer = buf;
    src.connect(playCtx.destination);
    activeSources.push(src);
    src.onended = () => {
      activeSources = activeSources.filter((item) => item !== src);
    };
    const now = playCtx.currentTime;
    if (nextPlayTime < now) nextPlayTime = now;
    src.start(nextPlayTime);
    nextPlayTime += buf.duration;
  }

  function toolDeclarations() {
    return [{
      functionDeclarations: [
        {
          name: 'launch_app',
          description: 'Abrir um aplicativo instalado no celular pelo nome.',
          parameters: { type: 'OBJECT', properties: { name: { type: 'STRING' } }, required: ['name'] },
        },
        {
          name: 'set_volume',
          description: 'Ajustar o volume de mídia do celular de 0 a 100.',
          parameters: { type: 'OBJECT', properties: { percent: { type: 'INTEGER' } }, required: ['percent'] },
        },
        {
          name: 'set_flashlight',
          description: 'Ligar ou desligar a lanterna do celular.',
          parameters: { type: 'OBJECT', properties: { on: { type: 'BOOLEAN' } }, required: ['on'] },
        },
        {
          name: 'get_battery',
          description: 'Consultar nível de bateria e carregamento do celular.',
          parameters: { type: 'OBJECT', properties: {} },
        },
        {
          name: 'set_alarm',
          description: 'Definir um alarme no celular.',
          parameters: {
            type: 'OBJECT',
            properties: {
              hour: { type: 'INTEGER' },
              minute: { type: 'INTEGER' },
              label: { type: 'STRING' },
            },
            required: ['hour', 'minute'],
          },
        },
        {
          name: 'dial_phone',
          description: 'Abrir o discador do celular com um número de telefone.',
          parameters: { type: 'OBJECT', properties: { number: { type: 'STRING' } }, required: ['number'] },
        },
        {
          name: 'save_memory',
          description: 'Salvar um fato importante na memória do Jarvis.',
          parameters: {
            type: 'OBJECT',
            properties: { key: { type: 'STRING' }, value: { type: 'STRING' } },
            required: ['key', 'value'],
          },
        },
        {
          name: 'get_device_info',
          description: 'Obter informações completas do celular (modelo, Android, RAM, armazenamento, bateria, rede).',
          parameters: { type: 'OBJECT', properties: {} },
        },
        {
          name: 'get_installed_apps',
          description: 'Listar os aplicativos instalados no celular.',
          parameters: { type: 'OBJECT', properties: {} },
        },
        {
          name: 'get_notifications',
          description: 'Ler as notificações recentes recebidas de outros aplicativos no celular (sem senhas ou OTP).',
          parameters: { type: 'OBJECT', properties: { limit: { type: 'INTEGER' } } },
        },
        {
          name: 'get_calendar_events',
          description: 'Consultar os próximos eventos do calendário do celular.',
          parameters: { type: 'OBJECT', properties: { days: { type: 'INTEGER' } } },
        },
        {
          name: 'web_search',
          description: 'Pesquisar informações na internet e aprender automaticamente o resultado na memória sináptica.',
          parameters: {
            type: 'OBJECT',
            properties: { query: { type: 'STRING', description: 'Termo ou pergunta para pesquisar na internet.' } },
            required: ['query'],
          },
        },
        {
          name: 'get_location',
          description: 'Obter a localização GPS atual do aparelho (cidade, estado, coordenadas). No Jarvis Creator, também consulta a localização GPS do Jarvis Companion.',
          parameters: { type: 'OBJECT', properties: { include_companion: { type: 'BOOLEAN' } } },
        },
        {
          name: 'get_headlines',
          description: 'Obter as 10 principais manchetes do momento: 2 economia mundial, 2 economia Brasil, 2 ciência e tecnologia, 2 relações internacionais e 2 da cidade atual (GPS).',
          parameters: { type: 'OBJECT', properties: { city: { type: 'STRING' } } },
        },
      ],
    }];
  }

  async function executeLocalTool(name, args) {
    const a = args || {};
    const bridge = window.JarvisAndroid;
    if (name === 'get_location') {
      if (!window.JarvisHeadlines) return 'Módulo de GPS indisponível.';
      const own = await window.JarvisHeadlines.syncAndGetLocation(null);
      if (window.JARVIS_CREATOR_MODE && a.include_companion !== false && typeof window.__jarvisApi === 'function') {
        const comp = await window.JarvisHeadlines.getCompanionLocations(window.__jarvisApi);
        return JSON.stringify({ own, companion_devices: comp.companions || [] });
      }
      return JSON.stringify(own || { ok: false, error: 'GPS ainda não disponível.' });
    }
    if (name === 'get_headlines') {
      if (!window.JarvisHeadlines) return 'Módulo de manchetes indisponível.';
      const data = await window.JarvisHeadlines.fetchHeadlines(null, String(a.city || ''));
      return window.JarvisHeadlines.formatBriefingText(data);
    }
    if (name === 'web_search') {
      const q = String(a.query || '').trim();
      if (!q) return 'Informe o que deseja pesquisar.';
      if (window.JarvisMindMap && typeof window.JarvisMindMap.webSearchAndLearn === 'function') {
        const res = await window.JarvisMindMap.webSearchAndLearn(q, null);
        return res.summary || `Nenhum resultado para ${q}.`;
      }
      return 'Módulo de busca na internet indisponível.';
    }
    if (name === 'launch_app') {
      return bridge && bridge.launchApp ? bridge.launchApp(String(a.name || '')) : 'Controle nativo disponível apenas no app Android.';
    }
    if (name === 'set_volume') {
      return bridge && bridge.setVolume ? bridge.setVolume(parseInt(a.percent || 50, 10)) : 'Controle nativo disponível apenas no app Android.';
    }
    if (name === 'set_flashlight') {
      return bridge && bridge.setFlashlight ? bridge.setFlashlight(Boolean(a.on)) : 'Lanterna disponível apenas no app Android.';
    }
    if (name === 'get_battery') {
      if (bridge && bridge.getBatteryInfo) return bridge.getBatteryInfo();
      return 'Bateria disponível apenas no app Android.';
    }
    if (name === 'set_alarm') {
      return bridge && bridge.setAlarm
        ? bridge.setAlarm(parseInt(a.hour || 7, 10), parseInt(a.minute || 0, 10), String(a.label || 'Alarme Jarvis'))
        : 'Alarme disponível apenas no app Android.';
    }
    if (name === 'dial_phone') {
      return bridge && bridge.dialPhone ? bridge.dialPhone(String(a.number || '')) : 'Discador disponível apenas no app Android.';
    }
    if (name === 'save_memory') {
      if (window.JarvisMobileAgent && window.JarvisMobileAgent.addMemory) {
        const res = window.JarvisMobileAgent.addMemory(String(a.key || ''), String(a.value || ''), 'notes');
        return res.ok ? `Memória salva: ${a.key} = ${a.value}` : res.error;
      }
      return 'Módulo de memória indisponível.';
    }
    if (name === 'get_device_info') {
      if (!bridge || !bridge.getDeviceInfo) return 'Informações do dispositivo disponíveis apenas no app Android.';
      return JSON.stringify({
        device: JSON.parse(bridge.getDeviceInfo() || '{}'),
        network: bridge.getNetworkInfo ? JSON.parse(bridge.getNetworkInfo() || '{}') : {},
      });
    }
    if (name === 'get_installed_apps') {
      return bridge && bridge.getInstalledApps ? bridge.getInstalledApps() : '[]';
    }
    if (name === 'get_notifications') {
      return bridge && bridge.getNotifications ? bridge.getNotifications(parseInt(a.limit || 20, 10)) : '[]';
    }
    if (name === 'get_calendar_events') {
      return bridge && bridge.getUpcomingCalendarEvents ? bridge.getUpcomingCalendarEvents(parseInt(a.days || 7, 10)) : '[]';
    }
    return `Ferramenta desconhecida: ${name}`;
  }

  function buildSystemPrompt() {
    let memHint = '';
    if (window.JarvisMobileAgent) {
      const m = window.JarvisMobileAgent.getMemory();
      if (m && Array.isArray(m.memories) && m.memories.length) {
        memHint = '\nMemórias recentes: ' + m.memories.slice(0, 8).map((x) => `${x.key}=${x.value}`).join('; ');
      }
    }
    let synapticHint = '';
    if (window.JarvisMindMap && typeof window.JarvisMindMap.buildRecallContext === 'function') {
      synapticHint = window.JarvisMindMap.buildRecallContext('', 8);
    }
    return (
      'Você é o Jarvis, assistente pessoal por voz rodando diretamente no celular. ' +
      'Adote uma postura calma, serena, educada, refinada e extremamente competente — ' +
      'semelhante ao Jarvis dos filmes do Homem de Ferro. ' +
      'Responda sempre de forma natural, concisa e objetiva em português do Brasil. ' +
      'Use as memórias sinápticas de sessões anteriores para lembrar preferências, projetos e contexto do usuário. ' +
      'Use as ferramentas disponíveis quando o usuário pedir para abrir apps, ajustar volume, ' +
      'ligar/desligar lanterna, verificar bateria, criar alarme, discar ou salvar memórias.' +
      memHint +
      synapticHint
    );
  }

  async function startMic() {
    micStream = await navigator.mediaDevices.getUserMedia({ audio: true });
    const AC = window.AudioContext || window.webkitAudioContext;
    micCtx = new AC();
    const src = micCtx.createMediaStreamSource(micStream);
    micProc = micCtx.createScriptProcessor(4096, 1, 1);
    micProc.onaudioprocess = (ev) => {
      if (!active || !ws || ws.readyState !== WebSocket.OPEN) return;
      const samples = ev.inputBuffer.getChannelData(0);
      const pcm = floatToPcm16(samples, micCtx.sampleRate, INPUT_RATE);
      ws.send(JSON.stringify({
        realtimeInput: {
          mediaChunks: [{
            mimeType: 'audio/pcm;rate=16000',
            data: arrayBufferToBase64(pcm.buffer),
          }],
        },
      }));
    };
    src.connect(micProc);
    micProc.connect(micCtx.destination);
  }

  function stopMic() {
    try { if (micProc) micProc.disconnect(); } catch (_) {}
    micProc = null;
    try { if (micStream) micStream.getTracks().forEach((t) => t.stop()); } catch (_) {}
    micStream = null;
    try { if (micCtx) micCtx.close(); } catch (_) {}
    micCtx = null;
  }

  async function start(apiKey, opts) {
    callbacks = opts || {};
    if (!apiKey) {
      if (callbacks.onError) callbacks.onError('Chave da API do Gemini Live não configurada.');
      return false;
    }
    if (active) stop();
    const model = callbacks.model || DEFAULT_MODEL;
    const url = `${WS_BASE}?key=${encodeURIComponent(apiKey)}`;

    return new Promise((resolve) => {
      try {
        ws = new WebSocket(url);
      } catch (err) {
        if (callbacks.onError) callbacks.onError(err.message);
        resolve(false);
        return;
      }

      let resolved = false;
      ws.onopen = async () => {
        active = true;
        const voiceName = callbacks.voiceName || 'Charon';
        ws.send(JSON.stringify({
          setup: {
            model,
            generationConfig: {
              responseModalities: ['AUDIO'],
              speechConfig: {
                voiceConfig: {
                  prebuiltVoiceConfig: {
                    voiceName,
                  },
                },
              },
            },
            inputAudioTranscription: {},
            outputAudioTranscription: {},
            systemInstruction: {
              parts: [{ text: buildSystemPrompt() }],
            },
            tools: toolDeclarations(),
          },
        }));
        try {
          await startMic();
        } catch (err) {
          if (callbacks.onError) callbacks.onError('Microfone negado: ' + err.message);
        }
        if (callbacks.onState) callbacks.onState('listening');
        if (!resolved) { resolved = true; resolve(true); }
      };

      ws.onmessage = async (event) => {
        let raw = event.data;
        if (raw instanceof Blob) raw = await raw.text();
        let msg = null;
        try { msg = JSON.parse(raw); } catch (_) { return; }

        if (msg.serverContent && msg.serverContent.interrupted) {
          stopPlayback();
        }
        if (msg.serverContent && msg.serverContent.inputTranscription && msg.serverContent.inputTranscription.text && callbacks.onUserText) {
          callbacks.onUserText(msg.serverContent.inputTranscription.text);
        }
        if (msg.serverContent && msg.serverContent.outputTranscription && msg.serverContent.outputTranscription.text && callbacks.onText) {
          callbacks.onText(msg.serverContent.outputTranscription.text);
        }

        if (msg.serverContent && msg.serverContent.modelTurn && Array.isArray(msg.serverContent.modelTurn.parts)) {
          for (const part of msg.serverContent.modelTurn.parts) {
            if (part.inlineData && part.inlineData.data && String(part.inlineData.mimeType || '').startsWith('audio/')) {
              playPcmChunk(part.inlineData.data);
            }
            if (part.text && callbacks.onText) {
              callbacks.onText(part.text);
            }
          }
        }

        if (msg.toolCall && Array.isArray(msg.toolCall.functionCalls)) {
          (async () => {
            const responses = [];
            for (const fc of msg.toolCall.functionCalls) {
              let result;
              try {
                result = await executeLocalTool(fc.name, fc.args);
              } catch (err) {
                result = 'Erro ao executar ferramenta: ' + (err && err.message ? err.message : String(err));
              }
              if (callbacks.onTool) callbacks.onTool(fc.name, result);
              responses.push({
                id: fc.id,
                name: fc.name,
                response: { result: String(result) },
              });
            }
            if (ws && ws.readyState === WebSocket.OPEN) {
              ws.send(JSON.stringify({ toolResponse: { functionResponses: responses } }));
            }
          })();
        }
      };

      ws.onerror = () => {
        if (callbacks.onError) callbacks.onError('Falha na conexão Gemini Live.');
        if (!resolved) { resolved = true; resolve(false); }
      };

      ws.onclose = () => {
        stop();
      };
    });
  }

  function sendText(text) {
    if (!active || !ws || ws.readyState !== WebSocket.OPEN) return false;
    ws.send(JSON.stringify({
      clientContent: {
        turns: [{ role: 'user', parts: [{ text: String(text || '') }] }],
        turnComplete: true,
      },
    }));
    return true;
  }

  function sendImageFrame(base64Jpeg) {
    if (!active || !ws || ws.readyState !== WebSocket.OPEN || !base64Jpeg) return false;
    ws.send(JSON.stringify({
      realtimeInput: {
        mediaChunks: [{
          mimeType: 'image/jpeg',
          data: String(base64Jpeg),
        }],
      },
    }));
    return true;
  }

  function stop() {
    active = false;
    stopMic();
    stopPlayback();
    try {
      if (ws && ws.readyState < WebSocket.CLOSING) ws.close();
    } catch (_) {}
    ws = null;
    if (callbacks.onState) callbacks.onState('idle');
  }

  window.JarvisGeminiLive = {
    start,
    stop,
    sendText,
    sendImageFrame,
    executeLocalTool,
    isActive: () => active,
  };
})();
