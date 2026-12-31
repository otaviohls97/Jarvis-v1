package com.jarvis.creator;

import android.app.Notification;
import android.app.NotificationChannel;
import android.app.NotificationManager;
import android.app.PendingIntent;
import android.app.Service;
import android.content.Context;
import android.content.Intent;
import android.content.IntentFilter;
import android.content.pm.PackageManager;
import android.content.pm.ResolveInfo;
import android.content.pm.ServiceInfo;
import android.hardware.camera2.CameraCharacteristics;
import android.hardware.camera2.CameraManager;
import android.media.AudioAttributes;
import android.media.AudioFormat;
import android.media.AudioFocusRequest;
import android.media.AudioManager;
import android.media.AudioRecord;
import android.media.MediaRecorder;
import android.os.BatteryManager;
import android.os.Build;
import android.os.Bundle;
import android.os.Handler;
import android.os.IBinder;
import android.os.Looper;
import android.os.PowerManager;
import android.provider.AlarmClock;
import android.speech.RecognitionListener;
import android.speech.RecognizerIntent;
import android.speech.SpeechRecognizer;
import android.speech.tts.TextToSpeech;
import android.speech.tts.UtteranceProgressListener;

import java.io.BufferedReader;
import java.io.InputStreamReader;
import java.net.HttpURLConnection;
import java.net.URL;
import java.nio.charset.StandardCharsets;
import java.text.SimpleDateFormat;
import java.util.ArrayList;
import java.util.Date;
import java.util.HashSet;
import java.util.List;
import java.util.Locale;
import java.util.Set;
import java.util.regex.Matcher;
import java.util.regex.Pattern;

import org.json.JSONArray;
import org.json.JSONObject;

/**
 * Always-on foreground microphone service for Jarvis Creator.
 *
 * Key guarantees:
 * - Uses passive AudioRecord energy gating (requests NO audio focus) so music
 *   apps (Spotify, YouTube Music, Deezer, etc.) are NEVER paused periodically.
 * - Ducks background music via AUDIOFOCUS_GAIN_TRANSIENT_MAY_DUCK only when
 *   Jarvis is actively responding or waiting for a follow-up after "Jarvis",
 *   and restores the original volume immediately when speaking finishes.
 * - Operates completely headlessly with the screen off or phone locked; NEVER
 *   turns on the screen or unlocks the device to respond.
 * - Polls Jarvis PC for decisive fingerprint verification requests and retries
 *   any pending first-launch Creator binding automatically.
 */
public class JarvisBackgroundService extends Service {
    public static final String ACTION_BG_COMMAND = "com.jarvis.creator.BG_COMMAND";
    public static final String EXTRA_COMMAND = "command";
    private static final String CHANNEL_ID = "jarvis_creator_bg_channel";
    private static final String FP_CHANNEL_ID = "jarvis_creator_fp_channel";
    private static final int NOTIF_ID = 4201;
    private static final long FP_POLL_INTERVAL_MS = 12000L;

    private static final int SAMPLE_RATE = 16000;
    private static final int FRAME_MS = 40;
    private static final int FRAME_SAMPLES = (SAMPLE_RATE * FRAME_MS) / 1000;
    private static final double MIN_TRIGGER_RMS = 1400.0;
    private static final double NOISE_MULTIPLIER = 3.2;
    private static final int SUSTAIN_FRAMES_REQUIRED = 4; // ~160ms sustained speech
    private static final long TRIGGER_COOLDOWN_MS = 5500L;
    private static final long FOLLOW_UP_WINDOW_MS = 10000L;
    private static final long DUCK_SAFETY_TIMEOUT_MS = 22000L;

    private static volatile boolean running = false;

    private final Handler handler = new Handler(Looper.getMainLooper());
    private PowerManager.WakeLock wakeLock;
    private AudioManager audioManager;
    private AudioAttributes assistantAudioAttrs;
    private AudioFocusRequest duckFocusRequest;
    private boolean audioDucked = false;
    private final Runnable duckSafetyRunnable = this::restoreAudio;
    private final Set<String> seenFpRequests = new HashSet<>();
    private final Runnable fpPollRunnable = new Runnable() {
        @Override
        public void run() {
            if (stopping || !running) return;
            new Thread(JarvisBackgroundService.this::pollPcCreatorTasks, "jarvis-fp-poll").start();
            handler.postDelayed(this, FP_POLL_INTERVAL_MS);
        }
    };

    private Thread vadThread;
    private volatile boolean vadActive = false;
    private volatile boolean recognizing = false;
    private volatile boolean speaking = false;
    private volatile boolean stopping = false;
    private long lastTriggerMs = 0L;
    private long followUpUntilMs = 0L;

    private SpeechRecognizer recognizer;
    private TextToSpeech tts;
    private volatile boolean ttsReady = false;
    private boolean pendingFollowUpListen = false;

    public static boolean isRunning() {
        return running;
    }

    @Override
    public void onCreate() {
        super.onCreate();
        running = true;
        stopping = false;
        audioManager = (AudioManager) getSystemService(Context.AUDIO_SERVICE);
        if (Build.VERSION.SDK_INT >= Build.VERSION_CODES.LOLLIPOP) {
            assistantAudioAttrs = new AudioAttributes.Builder()
                    .setUsage(AudioAttributes.USAGE_ASSISTANT)
                    .setContentType(AudioAttributes.CONTENT_TYPE_SPEECH)
                    .build();
        }
        createNotificationChannel();
        acquireWakeLock();
        initTts();
    }

    @Override
    public int onStartCommand(Intent intent, int flags, int startId) {
        Notification notif = buildNotification();
        if (Build.VERSION.SDK_INT >= 34) {
            startForeground(NOTIF_ID, notif, ServiceInfo.FOREGROUND_SERVICE_TYPE_MICROPHONE);
        } else {
            startForeground(NOTIF_ID, notif);
        }
        startPassiveMonitor();
        handler.removeCallbacks(fpPollRunnable);
        handler.postDelayed(fpPollRunnable, 3000L);
        return START_STICKY;
    }

    @Override
    public IBinder onBind(Intent intent) {
        return null;
    }

    private void createNotificationChannel() {
        if (Build.VERSION.SDK_INT >= Build.VERSION_CODES.O) {
            NotificationChannel ch = new NotificationChannel(
                    CHANNEL_ID,
                    "Jarvis Creator em segundo plano",
                    NotificationManager.IMPORTANCE_LOW
            );
            ch.setDescription("Escuta ativa sem pausar música e sem acender a tela.");
            NotificationManager nm = (NotificationManager) getSystemService(Context.NOTIFICATION_SERVICE);
            if (nm != null) {
                nm.createNotificationChannel(ch);
                NotificationChannel fpCh = new NotificationChannel(
                        FP_CHANNEL_ID,
                        "Verificação de Impressão Digital",
                        NotificationManager.IMPORTANCE_HIGH
                );
                fpCh.setDescription("Alertas decisivos do Jarvis PC solicitando impressão digital do criador.");
                nm.createNotificationChannel(fpCh);
            }
        }
    }

    private Notification buildNotification() {
        Intent open = new Intent(this, MainActivity.class);
        open.addFlags(Intent.FLAG_ACTIVITY_NEW_TASK | Intent.FLAG_ACTIVITY_SINGLE_TOP);
        int piFlags = Build.VERSION.SDK_INT >= Build.VERSION_CODES.M
                ? PendingIntent.FLAG_IMMUTABLE | PendingIntent.FLAG_UPDATE_CURRENT
                : PendingIntent.FLAG_UPDATE_CURRENT;
        PendingIntent pi = PendingIntent.getActivity(this, 0, open, piFlags);

        Notification.Builder b = Build.VERSION.SDK_INT >= Build.VERSION_CODES.O
                ? new Notification.Builder(this, CHANNEL_ID)
                : new Notification.Builder(this);
        b.setContentTitle("Jarvis Creator ativo em segundo plano")
                .setContentText("Diga \"Jarvis\" a qualquer momento (não pausa música)")
                .setSmallIcon(R.drawable.ic_jarvis)
                .setContentIntent(pi)
                .setOngoing(true);
        return b.build();
    }

    private void acquireWakeLock() {
        try {
            PowerManager pm = (PowerManager) getSystemService(Context.POWER_SERVICE);
            if (pm != null && (wakeLock == null || !wakeLock.isHeld())) {
                // PARTIAL_WAKE_LOCK keeps CPU alive while keeping the screen OFF
                wakeLock = pm.newWakeLock(PowerManager.PARTIAL_WAKE_LOCK, "jarvis_creator:bg_voice");
                wakeLock.setReferenceCounted(false);
                wakeLock.acquire();
            }
        } catch (Exception ignored) {
        }
    }

    // ── Audio ducking (lowers music without pausing, restores when done) ──

    private synchronized void duckAudio() {
        if (audioManager == null) return;
        handler.removeCallbacks(duckSafetyRunnable);
        handler.postDelayed(duckSafetyRunnable, DUCK_SAFETY_TIMEOUT_MS);
        if (audioDucked) return;
        try {
            int result;
            if (Build.VERSION.SDK_INT >= Build.VERSION_CODES.O) {
                duckFocusRequest = new AudioFocusRequest.Builder(AudioManager.AUDIOFOCUS_GAIN_TRANSIENT_MAY_DUCK)
                        .setAudioAttributes(assistantAudioAttrs)
                        .setAcceptsDelayedFocusGain(false)
                        .setWillPauseWhenDucked(false)
                        .setOnAudioFocusChangeListener(change -> {})
                        .build();
                result = audioManager.requestAudioFocus(duckFocusRequest);
            } else {
                result = audioManager.requestAudioFocus(
                        change -> {},
                        AudioManager.STREAM_MUSIC,
                        AudioManager.AUDIOFOCUS_GAIN_TRANSIENT_MAY_DUCK
                );
            }
            if (result == AudioManager.AUDIOFOCUS_REQUEST_GRANTED) {
                audioDucked = true;
            }
        } catch (Exception ignored) {
        }
    }

    private synchronized void restoreAudio() {
        handler.removeCallbacks(duckSafetyRunnable);
        if (audioManager == null || !audioDucked) return;
        try {
            if (Build.VERSION.SDK_INT >= Build.VERSION_CODES.O && duckFocusRequest != null) {
                audioManager.abandonAudioFocusRequest(duckFocusRequest);
                duckFocusRequest = null;
            } else {
                audioManager.abandonAudioFocus(change -> {});
            }
        } catch (Exception ignored) {
        } finally {
            audioDucked = false;
        }
    }

    // ── TTS (Jarvis deep male voice with ducking + auto volume restore) ────

    private void initTts() {
        tts = new TextToSpeech(this, status -> {
            ttsReady = (status == TextToSpeech.SUCCESS);
            if (ttsReady && tts != null) {
                try {
                    if (Build.VERSION.SDK_INT >= Build.VERSION_CODES.LOLLIPOP && assistantAudioAttrs != null) {
                        tts.setAudioAttributes(assistantAudioAttrs);
                    }
                    tts.setOnUtteranceProgressListener(new UtteranceProgressListener() {
                        @Override
                        public void onStart(String utteranceId) {
                            speaking = true;
                            duckAudio();
                        }

                        @Override
                        public void onDone(String utteranceId) {
                            onSpeechFinished();
                        }

                        @Override
                        @Deprecated
                        public void onError(String utteranceId) {
                            onSpeechFinished();
                        }

                        @Override
                        public void onError(String utteranceId, int errorCode) {
                            onSpeechFinished();
                        }
                    });
                } catch (Exception ignored) {
                }
            }
        });
    }

    private void onSpeechFinished() {
        speaking = false;
        handler.post(() -> {
            if (pendingFollowUpListen && !stopping) {
                pendingFollowUpListen = false;
                // Keep music ducked while capturing the follow-up command
                runSingleRecognition(true);
            } else {
                restoreAudio();
                startPassiveMonitor();
            }
        });
    }

    private void speak(String text, boolean listenFollowUpAfter) {
        if (text == null || text.trim().isEmpty() || tts == null || !ttsReady) {
            if (listenFollowUpAfter && !stopping) {
                handler.post(() -> runSingleRecognition(true));
            } else {
                restoreAudio();
                startPassiveMonitor();
            }
            return;
        }
        try {
            pendingFollowUpListen = listenFollowUpAfter;
            speaking = true;
            stopPassiveMonitor();
            duckAudio();

            Locale ptBr = new Locale("pt", "BR");
            tts.setLanguage(ptBr);
            if (Build.VERSION.SDK_INT >= Build.VERSION_CODES.LOLLIPOP && tts.getVoices() != null) {
                for (android.speech.tts.Voice v : tts.getVoices()) {
                    if (v.getLocale() != null && "pt".equalsIgnoreCase(v.getLocale().getLanguage())) {
                        String n = v.getName().toLowerCase(Locale.ROOT);
                        if (n.contains("male") || n.contains("ptd") || n.contains("pte") || n.contains("ricardo") || n.contains("felipe")) {
                            tts.setVoice(v);
                            break;
                        }
                    }
                }
            }
            tts.setPitch(0.80f);
            tts.setSpeechRate(0.93f);
            tts.speak(text.trim(), TextToSpeech.QUEUE_FLUSH, null, "jarvis_bg_utt");
        } catch (Exception ignored) {
            onSpeechFinished();
        }
    }

    // ── Passive AudioRecord VAD (ZERO audio focus, never pauses music) ─────

    private synchronized void startPassiveMonitor() {
        if (stopping || !running || recognizing || speaking || vadActive) return;
        if (checkSelfPermission(android.Manifest.permission.RECORD_AUDIO) != PackageManager.PERMISSION_GRANTED) {
            handler.postDelayed(this::startPassiveMonitor, 5000);
            return;
        }
        vadActive = true;
        vadThread = new Thread(this::runPassiveVadLoop, "jarvis-passive-vad");
        vadThread.setDaemon(true);
        vadThread.start();
    }

    private synchronized void stopPassiveMonitor() {
        vadActive = false;
        Thread t = vadThread;
        vadThread = null;
        if (t != null && t != Thread.currentThread()) {
            t.interrupt();
        }
    }

    private void runPassiveVadLoop() {
        int minBuf = AudioRecord.getMinBufferSize(
                SAMPLE_RATE,
                AudioFormat.CHANNEL_IN_MONO,
                AudioFormat.ENCODING_PCM_16BIT
        );
        if (minBuf <= 0) minBuf = SAMPLE_RATE;
        int bufSize = Math.max(minBuf, FRAME_SAMPLES * 4);

        AudioRecord record = null;
        try {
            record = createAudioRecord(bufSize);
            if (record == null || record.getState() != AudioRecord.STATE_INITIALIZED) {
                vadActive = false;
                if (!stopping) {
                    handler.postDelayed(this::startPassiveMonitor, 5000);
                }
                return;
            }
            record.startRecording();
            short[] frame = new short[FRAME_SAMPLES];
            double noiseFloor = 250.0;
            int speechFrames = 0;

            while (vadActive && !stopping && !recognizing && !speaking) {
                int read = record.read(frame, 0, frame.length);
                if (read <= 0) {
                    Thread.sleep(25);
                    continue;
                }
                double sumSq = 0.0;
                for (int i = 0; i < read; i++) {
                    double s = frame[i];
                    sumSq += s * s;
                }
                double rms = Math.sqrt(sumSq / read);

                // Track ambient noise floor slowly (music / room noise)
                if (rms < noiseFloor * 1.8) {
                    noiseFloor = noiseFloor * 0.96 + rms * 0.04;
                } else {
                    noiseFloor = noiseFloor * 0.992 + rms * 0.008;
                }
                double threshold = Math.max(MIN_TRIGGER_RMS, noiseFloor * NOISE_MULTIPLIER);

                if (rms >= threshold) {
                    speechFrames++;
                    long now = System.currentTimeMillis();
                    if (speechFrames >= SUSTAIN_FRAMES_REQUIRED && (now - lastTriggerMs) > TRIGGER_COOLDOWN_MS) {
                        speechFrames = 0;
                        lastTriggerMs = now;
                        break;
                    }
                } else {
                    speechFrames = Math.max(0, speechFrames - 1);
                }
            }
        } catch (InterruptedException ignored) {
            return;
        } catch (Exception ignored) {
            vadActive = false;
            if (!stopping) {
                handler.postDelayed(this::startPassiveMonitor, 4000);
            }
            return;
        } finally {
            if (record != null) {
                try { record.stop(); } catch (Exception ignored) {}
                try { record.release(); } catch (Exception ignored) {}
            }
        }

        boolean shouldRecognize = vadActive && !stopping && !recognizing && !speaking;
        vadActive = false;
        if (shouldRecognize) {
            handler.post(() -> runSingleRecognition(false));
        }
    }

    private AudioRecord createAudioRecord(int bufSize) {
        try {
            AudioRecord r = new AudioRecord(
                    MediaRecorder.AudioSource.VOICE_RECOGNITION,
                    SAMPLE_RATE,
                    AudioFormat.CHANNEL_IN_MONO,
                    AudioFormat.ENCODING_PCM_16BIT,
                    bufSize
            );
            if (r.getState() == AudioRecord.STATE_INITIALIZED) return r;
            r.release();
        } catch (Exception ignored) {
        }
        try {
            AudioRecord r = new AudioRecord(
                    MediaRecorder.AudioSource.MIC,
                    SAMPLE_RATE,
                    AudioFormat.CHANNEL_IN_MONO,
                    AudioFormat.ENCODING_PCM_16BIT,
                    bufSize
            );
            if (r.getState() == AudioRecord.STATE_INITIALIZED) return r;
            r.release();
        } catch (Exception ignored) {
        }
        return null;
    }

    // ── Single-shot SpeechRecognizer (triggered only on voice activity) ────

    private void runSingleRecognition(boolean isFollowUp) {
        if (stopping || !running || recognizing || speaking) return;
        if (!SpeechRecognizer.isRecognitionAvailable(this)) {
            if (isFollowUp) restoreAudio();
            startPassiveMonitor();
            return;
        }
        stopPassiveMonitor();
        recognizing = true;

        try {
            if (recognizer != null) {
                try { recognizer.destroy(); } catch (Exception ignored) {}
                recognizer = null;
            }
            recognizer = SpeechRecognizer.createSpeechRecognizer(this);
            recognizer.setRecognitionListener(new RecognitionListener() {
                @Override public void onReadyForSpeech(Bundle params) {}
                @Override public void onBeginningOfSpeech() {}
                @Override public void onRmsChanged(float rmsdB) {}
                @Override public void onBufferReceived(byte[] buffer) {}
                @Override public void onEndOfSpeech() {}
                @Override public void onPartialResults(Bundle partialResults) {}
                @Override public void onEvent(int eventType, Bundle params) {}

                @Override
                public void onError(int error) {
                    recognizing = false;
                    destroyRecognizer();
                    if (!speaking) {
                        if (isFollowUp) restoreAudio();
                        handler.postDelayed(JarvisBackgroundService.this::startPassiveMonitor, 600);
                    }
                }

                @Override
                public void onResults(Bundle results) {
                    recognizing = false;
                    destroyRecognizer();
                    ArrayList<String> list = results != null
                            ? results.getStringArrayList(SpeechRecognizer.RESULTS_RECOGNITION)
                            : null;
                    boolean handled = false;
                    if (list != null && !list.isEmpty()) {
                        handled = handleTranscript(list.get(0));
                    }
                    if (!handled && !speaking) {
                        if (isFollowUp) restoreAudio();
                        handler.postDelayed(JarvisBackgroundService.this::startPassiveMonitor, 400);
                    }
                }
            });

            Intent intent = new Intent(RecognizerIntent.ACTION_RECOGNIZE_SPEECH);
            intent.putExtra(RecognizerIntent.EXTRA_LANGUAGE_MODEL, RecognizerIntent.LANGUAGE_MODEL_FREE_FORM);
            intent.putExtra(RecognizerIntent.EXTRA_LANGUAGE, "pt-BR");
            intent.putExtra(RecognizerIntent.EXTRA_PREFER_OFFLINE, true);
            intent.putExtra(RecognizerIntent.EXTRA_MAX_RESULTS, 1);
            intent.putExtra(RecognizerIntent.EXTRA_SPEECH_INPUT_COMPLETE_SILENCE_LENGTH_MILLIS, 1300L);
            intent.putExtra(RecognizerIntent.EXTRA_SPEECH_INPUT_POSSIBLY_COMPLETE_SILENCE_LENGTH_MILLIS, 1100L);
            recognizer.startListening(intent);
        } catch (Exception e) {
            recognizing = false;
            destroyRecognizer();
            if (isFollowUp) restoreAudio();
            handler.postDelayed(this::startPassiveMonitor, 2000);
        }
    }

    private void destroyRecognizer() {
        if (recognizer != null) {
            try { recognizer.destroy(); } catch (Exception ignored) {}
            recognizer = null;
        }
    }

    private boolean handleTranscript(String raw) {
        String text = raw == null ? "" : raw.trim();
        if (text.isEmpty()) return false;
        String lower = text.toLowerCase(Locale.ROOT);
        long now = System.currentTimeMillis();
        boolean hasWake = lower.contains("jarvis");
        boolean inFollowUp = now < followUpUntilMs;
        if (!hasWake && !inFollowUp) return false;

        // Duck music immediately once the user has called Jarvis
        duckAudio();

        String command = text;
        if (hasWake) {
            command = text.replaceFirst("(?i).*?jarvis[\\s,.:;-]*", "").trim();
        }
        if (command.isEmpty()) {
            followUpUntilMs = now + FOLLOW_UP_WINDOW_MS;
            speak("Sim, senhor. Como posso ajudar?", true);
            return true;
        }
        followUpUntilMs = 0L;

        // 1. Instant local/native action directly in background (screen stays OFF)
        String instant = tryNativeAction(command);
        if (instant != null) {
            speak(instant, false);
            forwardToUi(command);
            return true;
        }

        // 2. Forward headlessly to MainActivity/WebView (Gemma / Gemini Live / PC).
        //    NEVER wakes the screen or unlocks the phone!
        forwardToUi(command);
        handler.postDelayed(() -> {
            if (!speaking) {
                restoreAudio();
                startPassiveMonitor();
            }
        }, 12000L);
        return true;
    }

    private String tryNativeAction(String command) {
        String lower = command.toLowerCase(Locale.ROOT);
        if (lower.matches(".*(?:que\\s+)?horas?\\s+(?:são|é).*|^hora\\b.*")) {
            SimpleDateFormat f = new SimpleDateFormat("HH:mm", new Locale("pt", "BR"));
            return "Agora são " + f.format(new Date()) + ", senhor.";
        }
        if (lower.contains("bateria")) {
            try {
                Intent bi = registerReceiver(null, new IntentFilter(Intent.ACTION_BATTERY_CHANGED));
                int level = bi != null ? bi.getIntExtra(BatteryManager.EXTRA_LEVEL, -1) : -1;
                int scale = bi != null ? bi.getIntExtra(BatteryManager.EXTRA_SCALE, 100) : 100;
                int pct = (level >= 0 && scale > 0) ? Math.round((level * 100f) / scale) : -1;
                if (pct >= 0) return "Bateria em " + pct + " por cento.";
            } catch (Exception ignored) {}
        }
        if (lower.contains("lanterna")) {
            boolean on = !(lower.contains("deslig") || lower.contains("apag") || lower.contains("desativ"));
            try {
                CameraManager cm = (CameraManager) getSystemService(Context.CAMERA_SERVICE);
                for (String id : cm.getCameraIdList()) {
                    CameraCharacteristics cc = cm.getCameraCharacteristics(id);
                    Boolean hasFlash = cc.get(CameraCharacteristics.FLASH_INFO_AVAILABLE);
                    Integer facing = cc.get(CameraCharacteristics.LENS_FACING);
                    if (Boolean.TRUE.equals(hasFlash)
                            && facing != null && facing == CameraCharacteristics.LENS_FACING_BACK) {
                        cm.setTorchMode(id, on);
                        return on ? "Lanterna ligada." : "Lanterna desligada.";
                    }
                }
            } catch (Exception ignored) {}
        }
        Matcher vm = Pattern.compile("volume\\s+(?:em|para|no|a)?\\s*(\\d{1,3})").matcher(lower);
        if (vm.find()) {
            try {
                int p = Math.max(0, Math.min(100, Integer.parseInt(vm.group(1))));
                if (audioManager != null) {
                    int max = audioManager.getStreamMaxVolume(AudioManager.STREAM_MUSIC);
                    audioManager.setStreamVolume(AudioManager.STREAM_MUSIC, Math.round((p / 100f) * max), 0);
                }
                return "Volume ajustado para " + p + " por cento.";
            } catch (Exception ignored) {}
        }
        Matcher am = Pattern.compile("alarme\\s+(?:para\\s+(?:as\\s+)?)?(\\d{1,2})[:h](\\d{2})?").matcher(lower);
        if (am.find()) {
            try {
                int h = Integer.parseInt(am.group(1));
                int m = am.group(2) != null ? Integer.parseInt(am.group(2)) : 0;
                Intent i = new Intent(AlarmClock.ACTION_SET_ALARM)
                        .putExtra(AlarmClock.EXTRA_HOUR, Math.max(0, Math.min(23, h)))
                        .putExtra(AlarmClock.EXTRA_MINUTES, Math.max(0, Math.min(59, m)))
                        .putExtra(AlarmClock.EXTRA_MESSAGE, "Alarme Jarvis")
                        .putExtra(AlarmClock.EXTRA_SKIP_UI, true)
                        .addFlags(Intent.FLAG_ACTIVITY_NEW_TASK);
                startActivity(i);
                return String.format(Locale.ROOT, "Alarme definido para %02d e %02d.", h, m);
            } catch (Exception ignored) {}
        }
        Matcher om = Pattern.compile("^(?:abr(?:ir|a)|inici(?:ar|e))\\s+(?:o\\s+|a\\s+)?(?:app\\s+|aplicativo\\s+)?(.+)$").matcher(lower);
        if (om.find()) {
            String target = om.group(1).trim();
            try {
                PackageManager pm = getPackageManager();
                Intent main = new Intent(Intent.ACTION_MAIN, null);
                main.addCategory(Intent.CATEGORY_LAUNCHER);
                List<ResolveInfo> apps = pm.queryIntentActivities(main, 0);
                for (ResolveInfo ri : apps) {
                    String label = String.valueOf(ri.loadLabel(pm)).toLowerCase(Locale.ROOT);
                    if (label.contains(target)) {
                        Intent launch = pm.getLaunchIntentForPackage(ri.activityInfo.packageName);
                        if (launch != null) {
                            launch.addFlags(Intent.FLAG_ACTIVITY_NEW_TASK);
                            startActivity(launch);
                            return "Abrindo " + ri.loadLabel(pm) + ".";
                        }
                    }
                }
            } catch (Exception ignored) {}
        }
        return null;
    }

    private void forwardToUi(String command) {
        Intent b = new Intent(ACTION_BG_COMMAND);
        b.setPackage(getPackageName());
        b.putExtra(EXTRA_COMMAND, command);
        sendBroadcast(b);
    }

    // ── PC Creator binding retry & decisive fingerprint notifications ──────

    private void pollPcCreatorTasks() {
        try {
            android.content.SharedPreferences prefs = getSharedPreferences(CreatorSetupActivity.PREFS, MODE_PRIVATE);
            String baseUrl = prefs.getString(CreatorSetupActivity.KEY_SERVER_BASE, "").trim();
            if (baseUrl.isEmpty()) return;
            String pairingKey = prefs.getString(CreatorSetupActivity.KEY_PAIRING_KEY, "").trim();

            // 1. Retry pending Creator binding payload if onboarding happened offline
            String pendingBind = prefs.getString(CreatorSetupActivity.KEY_PENDING_BIND, "");
            if (pendingBind != null && !pendingBind.isEmpty()) {
                if (CreatorSetupActivity.postBind(baseUrl, pairingKey, pendingBind)) {
                    prefs.edit()
                            .remove(CreatorSetupActivity.KEY_PENDING_BIND)
                            .putBoolean(CreatorSetupActivity.KEY_BOUND_PC, true)
                            .apply();
                }
            }

            // 2. Poll pending decisive fingerprint verification requests from PC
            HttpURLConnection conn = null;
            try {
                URL url = new URL(baseUrl + "/api/creator/verify-fingerprint/pending");
                conn = (HttpURLConnection) url.openConnection();
                conn.setRequestMethod("GET");
                conn.setConnectTimeout(6000);
                conn.setReadTimeout(8000);
                if (!pairingKey.isEmpty()) {
                    conn.setRequestProperty("X-Jarvis-Phone", pairingKey);
                }
                if (conn.getResponseCode() == 200) {
                    BufferedReader br = new BufferedReader(new InputStreamReader(conn.getInputStream(), StandardCharsets.UTF_8));
                    StringBuilder sb = new StringBuilder();
                    String line;
                    while ((line = br.readLine()) != null) sb.append(line);
                    br.close();
                    JSONObject obj = new JSONObject(sb.toString());
                    JSONArray reqs = obj.optJSONArray("requests");
                    if (reqs != null) {
                        for (int i = 0; i < reqs.length(); i++) {
                            JSONObject r = reqs.optJSONObject(i);
                            if (r == null) continue;
                            String reqId = r.optString("request_id", "");
                            String challenge = r.optString("challenge", "");
                            String reason = r.optString("reason", "Confirmação biométrica necessária.");
                            String actionName = r.optString("action_name", "");
                            if (!reqId.isEmpty() && !challenge.isEmpty()) {
                                boolean isNew;
                                synchronized (seenFpRequests) {
                                    isNew = seenFpRequests.add(reqId);
                                }
                                if (isNew) {
                                    showFingerprintNotification(reqId, challenge, reason, actionName);
                                }
                            }
                        }
                    }
                }
            } finally {
                if (conn != null) conn.disconnect();
            }
            // 3. Poll pending Companion access requests (Levels 1–4) for Creator approval
            HttpURLConnection accConn = null;
            try {
                URL url = new URL(baseUrl + "/api/creator/access-requests/pending");
                accConn = (HttpURLConnection) url.openConnection();
                accConn.setRequestMethod("GET");
                accConn.setConnectTimeout(6000);
                accConn.setReadTimeout(8000);
                if (!pairingKey.isEmpty()) accConn.setRequestProperty("X-Jarvis-Phone", pairingKey);
                if (accConn.getResponseCode() == 200) {
                    BufferedReader br = new BufferedReader(new InputStreamReader(accConn.getInputStream(), StandardCharsets.UTF_8));
                    StringBuilder sb = new StringBuilder();
                    String line;
                    while ((line = br.readLine()) != null) sb.append(line);
                    br.close();
                    JSONObject obj = new JSONObject(sb.toString());
                    JSONArray reqs = obj.optJSONArray("requests");
                    if (reqs != null) {
                        for (int i = 0; i < reqs.length(); i++) {
                            JSONObject r = reqs.optJSONObject(i);
                            if (r == null) continue;
                            String reqId = r.optString("request_id", "");
                            String challenge = r.optString("challenge", "");
                            String userName = r.optString("name", "Usuário");
                            String userEmail = r.optString("email", "");
                            int reqLevel = r.optInt("requested_level", 1);
                            if (!reqId.isEmpty() && !challenge.isEmpty()) {
                                boolean isNew;
                                synchronized (seenFpRequests) {
                                    isNew = seenFpRequests.add("acc:" + reqId);
                                }
                                if (isNew) {
                                    showAccessRequestNotification(reqId, challenge, userName, userEmail, reqLevel);
                                }
                            }
                        }
                    }
                }
            } finally {
                if (accConn != null) accConn.disconnect();
            }

            // 4. Sync learned navigation paths from AccessibilityService to PC
            try {
                android.content.SharedPreferences pathPrefs =
                        getSharedPreferences(JarvisAccessibilityService.PREFS_PATHS, MODE_PRIVATE);
                String rawPaths = pathPrefs.getString(JarvisAccessibilityService.KEY_PATHS, "[]");
                JSONArray paths = new JSONArray(rawPaths);
                if (paths.length() > 0) {
                    JSONObject body = new JSONObject();
                    body.put("paths", paths);
                    HttpURLConnection pc = (HttpURLConnection) new URL(baseUrl + "/api/creator/paths").openConnection();
                    pc.setRequestMethod("POST");
                    pc.setConnectTimeout(6000);
                    pc.setReadTimeout(8000);
                    pc.setDoOutput(true);
                    pc.setRequestProperty("Content-Type", "application/json; charset=UTF-8");
                    if (!pairingKey.isEmpty()) pc.setRequestProperty("X-Jarvis-Phone", pairingKey);
                    try (java.io.OutputStream os = pc.getOutputStream()) {
                        os.write(body.toString().getBytes(StandardCharsets.UTF_8));
                    }
                    pc.getResponseCode();
                    pc.disconnect();
                }
            } catch (Exception ignored) {
            }

            // 5. Send queued Companion OTP SMS messages natively using Creator's SEND_SMS
            if (checkSelfPermission(android.Manifest.permission.SEND_SMS) == PackageManager.PERMISSION_GRANTED) {
                HttpURLConnection smsConn = null;
                try {
                    URL url = new URL(baseUrl + "/api/creator/sms-queue/pending");
                    smsConn = (HttpURLConnection) url.openConnection();
                    smsConn.setRequestMethod("GET");
                    smsConn.setConnectTimeout(6000);
                    smsConn.setReadTimeout(8000);
                    if (!pairingKey.isEmpty()) smsConn.setRequestProperty("X-Jarvis-Phone", pairingKey);
                    if (smsConn.getResponseCode() == 200) {
                        BufferedReader br = new BufferedReader(new InputStreamReader(smsConn.getInputStream(), StandardCharsets.UTF_8));
                        StringBuilder sb = new StringBuilder();
                        String line;
                        while ((line = br.readLine()) != null) sb.append(line);
                        br.close();
                        JSONObject obj = new JSONObject(sb.toString());
                        JSONArray msgs = obj.optJSONArray("messages");
                        if (msgs != null && msgs.length() > 0) {
                            android.telephony.SmsManager sms = android.telephony.SmsManager.getDefault();
                            for (int i = 0; i < msgs.length(); i++) {
                                JSONObject m = msgs.optJSONObject(i);
                                if (m == null) continue;
                                String sid = m.optString("sms_id", "");
                                String phone = m.optString("phone", "");
                                String text = m.optString("text", "");
                                if (sid.isEmpty() || phone.isEmpty() || text.isEmpty()) continue;
                                boolean sentOk = false;
                                String errMsg = "";
                                try {
                                    sms.sendTextMessage(phone, null, text, null, null);
                                    sentOk = true;
                                } catch (Exception sendEx) {
                                    errMsg = sendEx.getMessage() == null ? "send_error" : sendEx.getMessage();
                                }
                                try {
                                    JSONObject ack = new JSONObject();
                                    ack.put("sms_id", sid);
                                    ack.put("sent", sentOk);
                                    ack.put("error", errMsg);
                                    HttpURLConnection ac = (HttpURLConnection) new URL(baseUrl + "/api/creator/sms-queue/ack").openConnection();
                                    ac.setRequestMethod("POST");
                                    ac.setConnectTimeout(6000);
                                    ac.setReadTimeout(8000);
                                    ac.setDoOutput(true);
                                    ac.setRequestProperty("Content-Type", "application/json; charset=UTF-8");
                                    if (!pairingKey.isEmpty()) ac.setRequestProperty("X-Jarvis-Phone", pairingKey);
                                    try (java.io.OutputStream os = ac.getOutputStream()) {
                                        os.write(ack.toString().getBytes(StandardCharsets.UTF_8));
                                    }
                                    ac.getResponseCode();
                                    ac.disconnect();
                                } catch (Exception ignored) {
                                }
                            }
                        }
                    }
                } finally {
                    if (smsConn != null) smsConn.disconnect();
                }
            }
        } catch (Exception ignored) {
        }
    }

    private void showAccessRequestNotification(String requestId, String challenge, String userName, String userEmail, int reqLevel) {
        try {
            Intent open = new Intent(this, AccessApprovalActivity.class);
            open.putExtra(AccessApprovalActivity.EXTRA_REQUEST_ID, requestId);
            open.putExtra(AccessApprovalActivity.EXTRA_CHALLENGE, challenge);
            open.putExtra(AccessApprovalActivity.EXTRA_USER_NAME, userName);
            open.putExtra(AccessApprovalActivity.EXTRA_USER_EMAIL, userEmail);
            open.putExtra(AccessApprovalActivity.EXTRA_REQ_LEVEL, reqLevel);
            open.addFlags(Intent.FLAG_ACTIVITY_NEW_TASK | Intent.FLAG_ACTIVITY_CLEAR_TOP);
            int piFlags = Build.VERSION.SDK_INT >= Build.VERSION_CODES.M
                    ? PendingIntent.FLAG_IMMUTABLE | PendingIntent.FLAG_UPDATE_CURRENT
                    : PendingIntent.FLAG_UPDATE_CURRENT;
            PendingIntent pi = PendingIntent.getActivity(this, ("acc:" + requestId).hashCode(), open, piFlags);

            Notification.Builder b = Build.VERSION.SDK_INT >= Build.VERSION_CODES.O
                    ? new Notification.Builder(this, FP_CHANNEL_ID)
                    : new Notification.Builder(this);
            b.setContentTitle("Jarvis Companion: Autorizar " + userName)
                    .setContentText("Solicitou Nível " + reqLevel + (userEmail.isEmpty() ? "" : " (" + userEmail + ")"))
                    .setSmallIcon(R.drawable.ic_jarvis)
                    .setContentIntent(pi)
                    .setAutoCancel(true);
            NotificationManager nm = (NotificationManager) getSystemService(Context.NOTIFICATION_SERVICE);
            if (nm != null) nm.notify(("acc:" + requestId).hashCode(), b.build());
        } catch (Exception ignored) {
        }
    }

    private void showFingerprintNotification(String requestId, String challenge, String reason, String actionName) {
        try {
            Intent confirm = new Intent(this, FingerprintConfirmActivity.class);
            confirm.putExtra(FingerprintConfirmActivity.EXTRA_REQUEST_ID, requestId);
            confirm.putExtra(FingerprintConfirmActivity.EXTRA_CHALLENGE, challenge);
            confirm.putExtra(FingerprintConfirmActivity.EXTRA_REASON, reason);
            confirm.putExtra(FingerprintConfirmActivity.EXTRA_ACTION_NAME, actionName);
            confirm.addFlags(Intent.FLAG_ACTIVITY_NEW_TASK | Intent.FLAG_ACTIVITY_CLEAR_TOP);
            int piFlags = Build.VERSION.SDK_INT >= Build.VERSION_CODES.M
                    ? PendingIntent.FLAG_IMMUTABLE | PendingIntent.FLAG_UPDATE_CURRENT
                    : PendingIntent.FLAG_UPDATE_CURRENT;
            PendingIntent pi = PendingIntent.getActivity(this, requestId.hashCode(), confirm, piFlags);

            Notification.Builder b = Build.VERSION.SDK_INT >= Build.VERSION_CODES.O
                    ? new Notification.Builder(this, FP_CHANNEL_ID)
                    : new Notification.Builder(this);
            String title = actionName.isEmpty()
                    ? "Jarvis PC: Confirme sua Impressão Digital"
                    : "Jarvis PC: " + actionName;
            b.setContentTitle(title)
                    .setContentText(reason)
                    .setSmallIcon(R.drawable.ic_jarvis)
                    .setContentIntent(pi)
                    .setAutoCancel(true);
            NotificationManager nm = (NotificationManager) getSystemService(Context.NOTIFICATION_SERVICE);
            if (nm != null) {
                nm.notify(requestId.hashCode(), b.build());
            }
        } catch (Exception ignored) {
        }
    }

    @Override
    public void onDestroy() {
        stopping = true;
        running = false;
        stopPassiveMonitor();
        handler.removeCallbacksAndMessages(null);
        destroyRecognizer();
        restoreAudio();
        if (tts != null) {
            try { tts.stop(); tts.shutdown(); } catch (Exception ignored) {}
            tts = null;
            ttsReady = false;
        }
        if (wakeLock != null && wakeLock.isHeld()) {
            try { wakeLock.release(); } catch (Exception ignored) {}
        }
        super.onDestroy();
    }
}
