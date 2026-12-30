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
import android.media.AudioManager;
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

import java.text.SimpleDateFormat;
import java.util.ArrayList;
import java.util.Date;
import java.util.List;
import java.util.Locale;
import java.util.regex.Matcher;
import java.util.regex.Pattern;

/**
 * Foreground microphone service keeping Jarvis responsive to "Jarvis" wake
 * commands even when the user is on another screen or the phone is locked.
 */
public class JarvisBackgroundService extends Service {
    public static final String ACTION_BG_COMMAND = "com.jarvis.creator.BG_COMMAND";
    public static final String EXTRA_COMMAND = "command";
    private static final String CHANNEL_ID = "jarvis_creator_bg_channel";
    private static final int NOTIF_ID = 4201;

    private static volatile boolean running = false;

    private final Handler handler = new Handler(Looper.getMainLooper());
    private PowerManager.WakeLock wakeLock;
    private SpeechRecognizer recognizer;
    private TextToSpeech tts;
    private volatile boolean ttsReady = false;
    private volatile boolean stopping = false;
    private long followUpUntilMs = 0L;

    public static boolean isRunning() {
        return running;
    }

    @Override
    public void onCreate() {
        super.onCreate();
        running = true;
        stopping = false;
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
        handler.postDelayed(this::startListening, 350);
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
                    "Jarvis em segundo plano",
                    NotificationManager.IMPORTANCE_LOW
            );
            ch.setDescription("Permite chamar o Jarvis em qualquer tela ou com o celular bloqueado.");
            NotificationManager nm = (NotificationManager) getSystemService(Context.NOTIFICATION_SERVICE);
            if (nm != null) nm.createNotificationChannel(ch);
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
                .setContentText("Diga \"Jarvis\" a qualquer momento")
                .setSmallIcon(R.drawable.ic_jarvis)
                .setContentIntent(pi)
                .setOngoing(true);
        return b.build();
    }

    private void acquireWakeLock() {
        try {
            PowerManager pm = (PowerManager) getSystemService(Context.POWER_SERVICE);
            if (pm != null && (wakeLock == null || !wakeLock.isHeld())) {
                wakeLock = pm.newWakeLock(PowerManager.PARTIAL_WAKE_LOCK, "jarvis:bg_voice");
                wakeLock.setReferenceCounted(false);
                wakeLock.acquire();
            }
        } catch (Exception ignored) {
        }
    }

    private void initTts() {
        tts = new TextToSpeech(this, status -> ttsReady = (status == TextToSpeech.SUCCESS));
    }

    private void speak(String text) {
        if (text == null || text.trim().isEmpty() || tts == null || !ttsReady) return;
        try {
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
        }
    }

    private void startListening() {
        if (stopping || !running) return;
        if (!SpeechRecognizer.isRecognitionAvailable(this)) {
            handler.postDelayed(this::startListening, 8000);
            return;
        }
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
                    if (!stopping) {
                        handler.postDelayed(JarvisBackgroundService.this::startListening, 1200);
                    }
                }

                @Override
                public void onResults(Bundle results) {
                    ArrayList<String> list = results != null
                            ? results.getStringArrayList(SpeechRecognizer.RESULTS_RECOGNITION)
                            : null;
                    if (list != null && !list.isEmpty()) {
                        handleTranscript(list.get(0));
                    }
                    if (!stopping) {
                        handler.postDelayed(JarvisBackgroundService.this::startListening, 450);
                    }
                }
            });

            Intent intent = new Intent(RecognizerIntent.ACTION_RECOGNIZE_SPEECH);
            intent.putExtra(RecognizerIntent.EXTRA_LANGUAGE_MODEL, RecognizerIntent.LANGUAGE_MODEL_FREE_FORM);
            intent.putExtra(RecognizerIntent.EXTRA_LANGUAGE, "pt-BR");
            intent.putExtra(RecognizerIntent.EXTRA_PREFER_OFFLINE, true);
            intent.putExtra(RecognizerIntent.EXTRA_MAX_RESULTS, 1);
            recognizer.startListening(intent);
        } catch (Exception e) {
            if (!stopping) {
                handler.postDelayed(this::startListening, 3000);
            }
        }
    }

    private void handleTranscript(String raw) {
        String text = raw == null ? "" : raw.trim();
        if (text.isEmpty()) return;
        String lower = text.toLowerCase(Locale.ROOT);
        long now = System.currentTimeMillis();
        boolean hasWake = lower.contains("jarvis");
        boolean inFollowUp = now < followUpUntilMs;
        if (!hasWake && !inFollowUp) return;

        String command = text;
        if (hasWake) {
            command = text.replaceFirst("(?i).*?jarvis[\\s,.:;-]*", "").trim();
        }
        if (command.isEmpty()) {
            followUpUntilMs = now + 12000L;
            speak("Sim, senhor. Como posso ajudar?");
            return;
        }
        followUpUntilMs = 0L;

        // 1. Try instant local/native action directly so it responds even when locked
        String instant = tryNativeAction(command);
        if (instant != null) {
            speak(instant);
            forwardToUi(command);
            return;
        }

        // 2. Otherwise forward command to MainActivity/WebView (Gemma / Gemini Live / PC)
        forwardToUi(command);
        wakeScreenAndOpenIfNeeded();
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
                AudioManager am = (AudioManager) getSystemService(Context.AUDIO_SERVICE);
                int max = am.getStreamMaxVolume(AudioManager.STREAM_MUSIC);
                am.setStreamVolume(AudioManager.STREAM_MUSIC, Math.round((p / 100f) * max), 0);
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

    private void wakeScreenAndOpenIfNeeded() {
        try {
            Intent i = new Intent(this, MainActivity.class);
            i.addFlags(Intent.FLAG_ACTIVITY_NEW_TASK | Intent.FLAG_ACTIVITY_SINGLE_TOP);
            startActivity(i);
        } catch (Exception ignored) {
        }
    }

    @Override
    public void onDestroy() {
        stopping = true;
        running = false;
        handler.removeCallbacksAndMessages(null);
        if (recognizer != null) {
            try { recognizer.destroy(); } catch (Exception ignored) {}
            recognizer = null;
        }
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
