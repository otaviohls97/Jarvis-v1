package com.jarvis.creator;

import android.Manifest;
import android.annotation.SuppressLint;
import android.app.Activity;
import android.app.ActivityManager;
import android.app.AlertDialog;
import android.content.ClipData;
import android.content.ClipboardManager;
import android.content.Context;
import android.content.DialogInterface;
import android.content.Intent;
import android.content.IntentFilter;
import android.content.SharedPreferences;
import android.content.pm.PackageInfo;
import android.content.pm.PackageManager;
import android.content.pm.ResolveInfo;
import android.database.Cursor;
import android.hardware.biometrics.BiometricPrompt;
import android.hardware.camera2.CameraCharacteristics;
import android.hardware.camera2.CameraManager;
import android.media.AudioAttributes;
import android.media.AudioFocusRequest;
import android.media.AudioManager;
import android.net.ConnectivityManager;
import android.net.Network;
import android.net.NetworkCapabilities;
import android.net.Uri;
import android.os.BatteryManager;
import android.os.Build;
import android.os.Bundle;
import android.os.CancellationSignal;
import android.os.Environment;
import android.os.StatFs;
import android.os.VibrationEffect;
import android.os.Vibrator;
import android.provider.AlarmClock;
import android.provider.CalendarContract;
import android.provider.Settings;
import android.security.keystore.KeyGenParameterSpec;
import android.security.keystore.KeyProperties;
import android.util.Base64;
import android.view.Gravity;
import android.view.ViewGroup;
import android.webkit.JavascriptInterface;
import android.webkit.PermissionRequest;
import android.webkit.ValueCallback;
import android.webkit.WebChromeClient;
import android.webkit.WebResourceError;
import android.webkit.WebResourceRequest;
import android.webkit.WebSettings;
import android.webkit.WebView;
import android.webkit.WebViewClient;
import android.widget.EditText;
import android.widget.FrameLayout;
import android.widget.LinearLayout;
import android.widget.TextView;
import android.widget.Toast;

import org.json.JSONArray;
import org.json.JSONObject;

import java.io.File;
import java.io.FileOutputStream;
import java.io.InputStream;
import java.net.HttpURLConnection;
import java.net.URL;
import java.nio.charset.StandardCharsets;
import java.security.KeyPair;
import java.security.KeyPairGenerator;
import java.security.KeyStore;
import java.security.PrivateKey;
import java.security.PublicKey;
import java.security.Signature;
import java.security.spec.ECGenParameterSpec;
import android.speech.RecognitionListener;
import android.speech.RecognizerIntent;
import android.speech.SpeechRecognizer;
import android.speech.tts.TextToSpeech;
import android.speech.tts.UtteranceProgressListener;
import java.util.ArrayList;
import java.util.List;
import java.util.Locale;

public class MainActivity extends Activity {
    private static final String PREFS = "jarvis_creator";
    private static final String KEY_SERVER_URL = "server_url";
    private static final String BIOMETRIC_KEY_ALIAS = "jarvis_biometric_key";
    private static final String KEYSTORE_PROVIDER = "AndroidKeyStore";
    private static final int REQ_PERMS = 1001;
    private static final int REQ_FILE_CHOOSER = 1002;
    private static final String LAUNCHER_URL = "file:///android_asset/phone.html";

    private WebView webView;
    private ValueCallback<Uri[]> fileCallback;
    private SharedPreferences prefs;
    private TextToSpeech offlineTts;
    private volatile boolean offlineTtsReady = false;
    private AudioManager audioManager;
    private AudioAttributes assistantAudioAttrs;
    private AudioFocusRequest duckFocusRequest;
    private boolean audioDucked = false;
    private final android.os.Handler audioHandler = new android.os.Handler(android.os.Looper.getMainLooper());
    private final Runnable duckSafetyRunnable = this::restoreAudio;
    private SpeechRecognizer offlineStt;
    private android.content.BroadcastReceiver bgCommandReceiver;

    @SuppressLint({"SetJavaScriptEnabled", "AddJavascriptInterface"})
    @Override
    protected void onCreate(Bundle savedInstanceState) {
        super.onCreate(savedInstanceState);
        prefs = getSharedPreferences(PREFS, MODE_PRIVATE);
        if (!prefs.getBoolean(CreatorSetupActivity.KEY_SETUP_DONE, false)) {
            startActivity(new Intent(this, CreatorSetupActivity.class));
            finish();
            return;
        }
        audioManager = (AudioManager) getSystemService(Context.AUDIO_SERVICE);
        if (Build.VERSION.SDK_INT >= Build.VERSION_CODES.LOLLIPOP) {
            assistantAudioAttrs = new AudioAttributes.Builder()
                    .setUsage(AudioAttributes.USAGE_ASSISTANT)
                    .setContentType(AudioAttributes.CONTENT_TYPE_SPEECH)
                    .build();
        }

        FrameLayout root = new FrameLayout(this);
        root.setBackgroundColor(0xFF07090F);

        webView = new WebView(this);
        webView.setBackgroundColor(0xFF07090F);
        WebSettings ws = webView.getSettings();
        ws.setJavaScriptEnabled(true);
        ws.setDomStorageEnabled(true);
        ws.setDatabaseEnabled(true);
        ws.setMediaPlaybackRequiresUserGesture(false);
        ws.setAllowFileAccess(true);
        ws.setMixedContentMode(WebSettings.MIXED_CONTENT_COMPATIBILITY_MODE);
        ws.setCacheMode(WebSettings.LOAD_DEFAULT);

        webView.addJavascriptInterface(new NativeBridge(), "JarvisAndroid");

        webView.setWebViewClient(new WebViewClient() {
            @Override
            public void onReceivedSslError(WebView view, android.webkit.SslErrorHandler handler, android.net.http.SslError error) {
                try {
                    String host = Uri.parse(error.getUrl()).getHost();
                    if (SslHelper.isPrivateLanHost(host)) {
                        handler.proceed();
                        return;
                    }
                } catch (Exception ignored) {
                }
                handler.cancel();
            }

            @Override
            public void onReceivedError(WebView view, WebResourceRequest request, WebResourceError error) {
                if (request.isForMainFrame() && !LAUNCHER_URL.equals(request.getUrl().toString())) {
                    Toast.makeText(MainActivity.this,
                            "Não foi possível conectar ao PC. Verifique o endereço.",
                            Toast.LENGTH_LONG).show();
                    view.loadUrl(LAUNCHER_URL);
                }
            }
        });

        webView.setWebChromeClient(new WebChromeClient() {
            @Override
            public void onPermissionRequest(final PermissionRequest request) {
                runOnUiThread(() -> request.grant(request.getResources()));
            }

            @Override
            public boolean onShowFileChooser(WebView view, ValueCallback<Uri[]> callback,
                                             FileChooserParams params) {
                if (fileCallback != null) {
                    fileCallback.onReceiveValue(null);
                }
                fileCallback = callback;
                try {
                    Intent intent = params.createIntent();
                    startActivityForResult(intent, REQ_FILE_CHOOSER);
                    return true;
                } catch (Exception e) {
                    fileCallback = null;
                    return false;
                }
            }
        });

        // Floating subtle button to reconfigure PC URL anytime
        TextView cfgBtn = new TextView(this);
        cfgBtn.setText("PC");
        cfgBtn.setTextColor(0xFFE2E8F0);
        cfgBtn.setTextSize(10f);
        cfgBtn.setBackgroundColor(0x991E293B);
        cfgBtn.setPadding(18, 10, 18, 10);
        cfgBtn.setOnClickListener(v -> showServerDialog());
        FrameLayout.LayoutParams badgeParams = new FrameLayout.LayoutParams(
                ViewGroup.LayoutParams.WRAP_CONTENT,
                ViewGroup.LayoutParams.WRAP_CONTENT,
                Gravity.TOP | Gravity.END
        );
        badgeParams.setMargins(0, 18, 18, 0);

        root.addView(webView, new FrameLayout.LayoutParams(
                ViewGroup.LayoutParams.MATCH_PARENT,
                ViewGroup.LayoutParams.MATCH_PARENT
        ));
        root.addView(cfgBtn, badgeParams);
        setContentView(root);

        requestRuntimePermissions();
        registerBgReceiver();
        ensureBackgroundServiceIfEnabled();

        String saved = prefs.getString(KEY_SERVER_URL, "").trim();
        if (saved.isEmpty()) {
            webView.loadUrl(LAUNCHER_URL);
        } else {
            webView.loadUrl(saved);
        }
    }

    private void ensureBackgroundServiceIfEnabled() {
        try {
            if (!prefs.getBoolean("bg_listen_enabled", true)) return;
            if (checkSelfPermission(Manifest.permission.RECORD_AUDIO) != PackageManager.PERMISSION_GRANTED) return;
            if (JarvisBackgroundService.isRunning()) return;
            Intent svc = new Intent(this, JarvisBackgroundService.class);
            if (Build.VERSION.SDK_INT >= Build.VERSION_CODES.O) {
                startForegroundService(svc);
            } else {
                startService(svc);
            }
        } catch (Exception ignored) {
        }
    }

    @Override
    public void onRequestPermissionsResult(int requestCode, String[] permissions, int[] grantResults) {
        super.onRequestPermissionsResult(requestCode, permissions, grantResults);
        if (requestCode == REQ_PERMS) {
            ensureBackgroundServiceIfEnabled();
        }
    }

    private void registerBgReceiver() {
        bgCommandReceiver = new android.content.BroadcastReceiver() {
            @Override
            public void onReceive(Context context, Intent intent) {
                String cmd = intent != null ? intent.getStringExtra(JarvisBackgroundService.EXTRA_COMMAND) : null;
                if (cmd != null && !cmd.trim().isEmpty()) {
                    try {
                        JSONObject payload = new JSONObject();
                        payload.put("command", cmd.trim());
                        invokeJsCallback("window.__jarvisBgCommand", payload);
                    } catch (Exception ignored) {
                    }
                }
            }
        };
        IntentFilter filter = new IntentFilter(JarvisBackgroundService.ACTION_BG_COMMAND);
        if (Build.VERSION.SDK_INT >= 33) {
            registerReceiver(bgCommandReceiver, filter, Context.RECEIVER_NOT_EXPORTED);
        } else {
            registerReceiver(bgCommandReceiver, filter);
        }
    }

    private void requestRuntimePermissions() {
        List<String> wanted = new ArrayList<>();
        wanted.add(Manifest.permission.CAMERA);
        wanted.add(Manifest.permission.RECORD_AUDIO);
        wanted.add(Manifest.permission.READ_CALENDAR);
        wanted.add(Manifest.permission.ACCESS_FINE_LOCATION);
        wanted.add(Manifest.permission.ACCESS_COARSE_LOCATION);
        wanted.add(Manifest.permission.SEND_SMS);
        if (Build.VERSION.SDK_INT >= 33) {
            wanted.add("android.permission.POST_NOTIFICATIONS");
        }
        List<String> missing = new ArrayList<>();
        for (String p : wanted) {
            if (checkSelfPermission(p) != PackageManager.PERMISSION_GRANTED) {
                missing.add(p);
            }
        }
        if (!missing.isEmpty()) {
            requestPermissions(missing.toArray(new String[0]), REQ_PERMS);
        }
    }

    private String normalizeTarget(String rawUrl, String pairingKey) {
        String u = rawUrl == null ? "" : rawUrl.trim();
        if (u.isEmpty()) return "";
        if (!u.startsWith("http://") && !u.startsWith("https://")) {
            u = "https://" + u;
        }
        while (u.endsWith("/")) {
            u = u.substring(0, u.length() - 1);
        }
        if (!u.contains("/phone")) {
            u = u + "/phone";
        }
        String k = pairingKey == null ? "" : pairingKey.trim();
        if (!k.isEmpty() && !u.contains("#key=")) {
            u = u + "#key=" + Uri.encode(k);
        }
        return u;
    }

    private void showServerDialog() {
        LinearLayout box = new LinearLayout(this);
        box.setOrientation(LinearLayout.VERTICAL);
        box.setPadding(40, 20, 40, 10);

        EditText urlInput = new EditText(this);
        urlInput.setHint("https://meu-pc.tailnet.ts.net");
        urlInput.setText(prefs.getString(KEY_SERVER_URL, ""));
        box.addView(urlInput);

        new AlertDialog.Builder(this)
                .setTitle("Servidor JARVIS (PC)")
                .setMessage("Informe o endereço Tailscale, Cloudflare ou IP local do seu PC:")
                .setView(box)
                .setPositiveButton("Conectar", (d, w) -> {
                    String target = normalizeTarget(urlInput.getText().toString(), "");
                    if (!target.isEmpty()) {
                        prefs.edit().putString(KEY_SERVER_URL, target).apply();
                        webView.loadUrl(target);
                    }
                })
                .setNeutralButton("Tela inicial", (d, w) -> {
                    prefs.edit().remove(KEY_SERVER_URL).apply();
                    webView.loadUrl(LAUNCHER_URL);
                })
                .setNegativeButton("Cancelar", null)
                .show();
    }

    @Override
    protected void onActivityResult(int requestCode, int resultCode, Intent data) {
        if (requestCode == REQ_FILE_CHOOSER && fileCallback != null) {
            Uri[] result = null;
            if (resultCode == RESULT_OK && data != null) {
                result = WebChromeClient.FileChooserParams.parseResult(resultCode, data);
            }
            fileCallback.onReceiveValue(result);
            fileCallback = null;
        }
        super.onActivityResult(requestCode, resultCode, data);
    }

    @Override
    public void onBackPressed() {
        if (webView != null && webView.canGoBack()) {
            webView.goBack();
        } else {
            super.onBackPressed();
        }
    }

    private synchronized KeyPair ensureBiometricKeyPair() throws Exception {
        KeyStore ks = KeyStore.getInstance(KEYSTORE_PROVIDER);
        ks.load(null);
        if (ks.containsAlias(BIOMETRIC_KEY_ALIAS)) {
            KeyStore.Entry entry = ks.getEntry(BIOMETRIC_KEY_ALIAS, null);
            if (entry instanceof KeyStore.PrivateKeyEntry) {
                KeyStore.PrivateKeyEntry pke = (KeyStore.PrivateKeyEntry) entry;
                return new KeyPair(pke.getCertificate().getPublicKey(), pke.getPrivateKey());
            }
        }
        KeyPairGenerator kpg = KeyPairGenerator.getInstance(
                KeyProperties.KEY_ALGORITHM_EC, KEYSTORE_PROVIDER);
        KeyGenParameterSpec.Builder builder = new KeyGenParameterSpec.Builder(
                BIOMETRIC_KEY_ALIAS,
                KeyProperties.PURPOSE_SIGN | KeyProperties.PURPOSE_VERIFY)
                .setAlgorithmParameterSpec(new ECGenParameterSpec("secp256r1"))
                .setDigests(KeyProperties.DIGEST_SHA256)
                .setUserAuthenticationRequired(true);
        if (Build.VERSION.SDK_INT >= Build.VERSION_CODES.N) {
            builder.setInvalidatedByBiometricEnrollment(true);
        }
        kpg.initialize(builder.build());
        return kpg.generateKeyPair();
    }

    private String toPemPublicKey(PublicKey publicKey) {
        String b64 = Base64.encodeToString(publicKey.getEncoded(), Base64.NO_WRAP);
        StringBuilder sb = new StringBuilder();
        sb.append("-----BEGIN PUBLIC KEY-----\n");
        for (int i = 0; i < b64.length(); i += 64) {
            sb.append(b64, i, Math.min(i + 64, b64.length())).append('\n');
        }
        sb.append("-----END PUBLIC KEY-----");
        return sb.toString();
    }

    private void invokeJsCallback(final String callbackName, final JSONObject payload) {
        if (callbackName == null || !callbackName.matches("[A-Za-z0-9_$.]+")) {
            return;
        }
        final String js = "try{if(typeof " + callbackName + "==='function'){"
                + callbackName + "(" + payload.toString() + ");}}catch(e){}";
        runOnUiThread(() -> {
            if (webView != null) {
                webView.evaluateJavascript(js, null);
            }
        });
    }

    private void sendBiometricError(String callbackName, String message) {
        try {
            JSONObject obj = new JSONObject();
            obj.put("ok", false);
            obj.put("error", message == null ? "Biometric authentication failed" : message);
            invokeJsCallback(callbackName, obj);
        } catch (Exception ignored) {
        }
    }

    private void startBiometricSign(final String challenge, final String callbackName) {
        if (Build.VERSION.SDK_INT < Build.VERSION_CODES.P) {
            sendBiometricError(callbackName, "BiometricPrompt requer Android 9 (API 28) ou superior.");
            return;
        }
        if (challenge == null || challenge.isEmpty()) {
            sendBiometricError(callbackName, "Desafio biométrico vazio.");
            return;
        }
        try {
            KeyPair kp = ensureBiometricKeyPair();
            PrivateKey priv = kp.getPrivate();
            final Signature sig = Signature.getInstance("SHA256withECDSA");
            sig.initSign(priv);

            CancellationSignal cancel = new CancellationSignal();
            BiometricPrompt prompt = new BiometricPrompt.Builder(this)
                    .setTitle("Verificação Biométrica — Jarvis")
                    .setSubtitle("Fallback de autenticação por impressão digital")
                    .setDescription("Confirme sua identidade para liberar seu nível de acesso.")
                    .setNegativeButton("Cancelar", getMainExecutor(),
                            (DialogInterface dialog, int which) ->
                                    sendBiometricError(callbackName, "Cancelado pelo usuário."))
                    .build();

            prompt.authenticate(
                    new BiometricPrompt.CryptoObject(sig),
                    cancel,
                    getMainExecutor(),
                    new BiometricPrompt.AuthenticationCallback() {
                        @Override
                        public void onAuthenticationSucceeded(BiometricPrompt.AuthenticationResult result) {
                            try {
                                Signature authSig = result.getCryptoObject() != null
                                        ? result.getCryptoObject().getSignature()
                                        : sig;
                                authSig.update(challenge.getBytes(StandardCharsets.UTF_8));
                                byte[] signed = authSig.sign();
                                JSONObject obj = new JSONObject();
                                obj.put("ok", true);
                                obj.put("signature_b64", Base64.encodeToString(signed, Base64.NO_WRAP));
                                obj.put("public_key_pem", toPemPublicKey(kp.getPublic()));
                                invokeJsCallback(callbackName, obj);
                            } catch (Exception e) {
                                sendBiometricError(callbackName, "Falha ao assinar desafio: " + e.getMessage());
                            }
                        }

                        @Override
                        public void onAuthenticationError(int errorCode, CharSequence errString) {
                            sendBiometricError(callbackName,
                                    errString != null ? errString.toString() : "Erro biométrico (" + errorCode + ")");
                        }

                        @Override
                        public void onAuthenticationFailed() {
                            // BiometricPrompt lets the user retry on transient mismatch.
                        }
                    });
        } catch (Exception e) {
            sendBiometricError(callbackName, "Erro no Android Keystore: " + e.getMessage());
        }
    }

    private volatile boolean gemmaDownloading = false;
    private volatile int gemmaProgress = 0;

    private File gemmaDir() {
        File dir = new File(getFilesDir(), "models/gemma");
        if (!dir.exists()) dir.mkdirs();
        return dir;
    }

    private File findInstalledGemmaModel() {
        File[] files = gemmaDir().listFiles();
        if (files == null) return null;
        for (File f : files) {
            if (f.isFile() && f.length() > 1024 && !f.getName().endsWith(".part")) {
                return f;
            }
        }
        return null;
    }

    private void emitGemmaEvent(JSONObject payload) {
        final String js = "try{if(typeof window.__jarvisGemmaProgress==='function'){window.__jarvisGemmaProgress("
                + payload.toString() + ");}}catch(e){}";
        runOnUiThread(() -> {
            if (webView != null) webView.evaluateJavascript(js, null);
        });
    }

    private class NativeBridge {
        @JavascriptInterface
        public void connect(String url, String pairingKey) {
            final String target = normalizeTarget(url, pairingKey);
            if (target.isEmpty()) return;
            runOnUiThread(() -> {
                String baseToSave = target.contains("#")
                        ? target.substring(0, target.indexOf('#'))
                        : target;
                prefs.edit().putString(KEY_SERVER_URL, baseToSave).apply();
                webView.loadUrl(target);
            });
        }

        @JavascriptInterface
        public String getEdition() { return "creator"; }
        @JavascriptInterface
        public boolean isCreator() { return true; }
        @JavascriptInterface
        public String getSavedUrl() {
            return prefs.getString(KEY_SERVER_URL, "");
        }

        @JavascriptInterface
        public boolean isBiometricSupported() {
            return Build.VERSION.SDK_INT >= Build.VERSION_CODES.P;
        }

        @JavascriptInterface
        public String getBiometricPublicKey() {
            try {
                KeyPair kp = ensureBiometricKeyPair();
                return toPemPublicKey(kp.getPublic());
            } catch (Exception e) {
                return "";
            }
        }

        @JavascriptInterface
        public void signBiometricChallenge(final String challenge, final String callbackName) {
            runOnUiThread(() -> startBiometricSign(challenge, callbackName));
        }

        // ── Native Android Device Controls ────────────────────────────────────

        @JavascriptInterface
        public String launchApp(String query) {
            String q = query == null ? "" : query.trim().toLowerCase();
            if (q.isEmpty()) return "Nome do app vazio.";
            try {
                PackageManager pm = getPackageManager();
                Intent main = new Intent(Intent.ACTION_MAIN, null);
                main.addCategory(Intent.CATEGORY_LAUNCHER);
                List<ResolveInfo> apps = pm.queryIntentActivities(main, 0);
                for (ResolveInfo ri : apps) {
                    String label = String.valueOf(ri.loadLabel(pm)).toLowerCase();
                    String pkg = ri.activityInfo.packageName.toLowerCase();
                    if (label.contains(q) || pkg.contains(q)) {
                        Intent launch = pm.getLaunchIntentForPackage(ri.activityInfo.packageName);
                        if (launch != null) {
                            launch.addFlags(Intent.FLAG_ACTIVITY_NEW_TASK);
                            startActivity(launch);
                            return "Abrindo " + ri.loadLabel(pm) + ".";
                        }
                    }
                }
                return "App não encontrado: " + query;
            } catch (Exception e) {
                return "Erro ao abrir app: " + e.getMessage();
            }
        }

        @JavascriptInterface
        public int getVolume() {
            try {
                AudioManager am = (AudioManager) getSystemService(Context.AUDIO_SERVICE);
                int cur = am.getStreamVolume(AudioManager.STREAM_MUSIC);
                int max = Math.max(1, am.getStreamMaxVolume(AudioManager.STREAM_MUSIC));
                return Math.round((cur * 100f) / max);
            } catch (Exception e) {
                return -1;
            }
        }

        @JavascriptInterface
        public String setVolume(int percent) {
            try {
                int p = Math.max(0, Math.min(100, percent));
                AudioManager am = (AudioManager) getSystemService(Context.AUDIO_SERVICE);
                int max = am.getStreamMaxVolume(AudioManager.STREAM_MUSIC);
                int target = Math.round((p / 100f) * max);
                am.setStreamVolume(AudioManager.STREAM_MUSIC, target, 0);
                return "Volume de mídia ajustado para " + p + "%.";
            } catch (Exception e) {
                return "Erro ao ajustar volume: " + e.getMessage();
            }
        }

        @JavascriptInterface
        public String setFlashlight(boolean on) {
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
                return "Lanterna não disponível neste aparelho.";
            } catch (Exception e) {
                return "Erro ao controlar lanterna: " + e.getMessage();
            }
        }

        @JavascriptInterface
        public String getBatteryInfo() {
            try {
                Intent bi = registerReceiver(null, new IntentFilter(Intent.ACTION_BATTERY_CHANGED));
                int level = bi != null ? bi.getIntExtra(BatteryManager.EXTRA_LEVEL, -1) : -1;
                int scale = bi != null ? bi.getIntExtra(BatteryManager.EXTRA_SCALE, 100) : 100;
                int status = bi != null ? bi.getIntExtra(BatteryManager.EXTRA_STATUS, -1) : -1;
                boolean charging = status == BatteryManager.BATTERY_STATUS_CHARGING
                        || status == BatteryManager.BATTERY_STATUS_FULL;
                int pct = (level >= 0 && scale > 0) ? Math.round((level * 100f) / scale) : -1;
                JSONObject obj = new JSONObject();
                obj.put("percent", pct);
                obj.put("charging", charging);
                return obj.toString();
            } catch (Exception e) {
                return "{\"percent\":-1,\"charging\":false}";
            }
        }

        @JavascriptInterface
        public void vibrate(long ms) {
            try {
                long dur = Math.max(20, Math.min(2000, ms));
                Vibrator v = (Vibrator) getSystemService(Context.VIBRATOR_SERVICE);
                if (v != null && v.hasVibrator()) {
                    if (Build.VERSION.SDK_INT >= Build.VERSION_CODES.O) {
                        v.vibrate(VibrationEffect.createOneShot(dur, VibrationEffect.DEFAULT_AMPLITUDE));
                    } else {
                        v.vibrate(dur);
                    }
                }
            } catch (Exception ignored) {
            }
        }

        @JavascriptInterface
        public String setAlarm(int hour, int minute, String label) {
            try {
                Intent i = new Intent(AlarmClock.ACTION_SET_ALARM)
                        .putExtra(AlarmClock.EXTRA_HOUR, Math.max(0, Math.min(23, hour)))
                        .putExtra(AlarmClock.EXTRA_MINUTES, Math.max(0, Math.min(59, minute)))
                        .putExtra(AlarmClock.EXTRA_MESSAGE, label == null ? "Alarme Jarvis" : label)
                        .putExtra(AlarmClock.EXTRA_SKIP_UI, true)
                        .addFlags(Intent.FLAG_ACTIVITY_NEW_TASK);
                startActivity(i);
                return String.format("Alarme definido para %02d:%02d.", hour, minute);
            } catch (Exception e) {
                return "Erro ao criar alarme: " + e.getMessage();
            }
        }

        @JavascriptInterface
        public String dialPhone(String number) {
            try {
                String clean = number == null ? "" : number.replaceAll("[^0-9+*#]", "");
                if (clean.isEmpty()) return "Número inválido.";
                Intent i = new Intent(Intent.ACTION_DIAL, Uri.parse("tel:" + clean));
                i.addFlags(Intent.FLAG_ACTIVITY_NEW_TASK);
                startActivity(i);
                return "Abrindo discador para " + clean + ".";
            } catch (Exception e) {
                return "Erro ao abrir discador: " + e.getMessage();
            }
        }

        @JavascriptInterface
        public String openUrl(String url) {
            try {
                if (url == null || (!url.startsWith("http://") && !url.startsWith("https://") && !url.startsWith("geo:"))) {
                    return "URL inválida.";
                }
                Intent i = new Intent(Intent.ACTION_VIEW, Uri.parse(url));
                i.addFlags(Intent.FLAG_ACTIVITY_NEW_TASK);
                startActivity(i);
                return "Abrindo link.";
            } catch (Exception e) {
                return "Erro ao abrir link: " + e.getMessage();
            }
        }

        @JavascriptInterface
        public String setClipboard(String text) {
            try {
                ClipboardManager cm = (ClipboardManager) getSystemService(Context.CLIPBOARD_SERVICE);
                cm.setPrimaryClip(ClipData.newPlainText("Jarvis", text == null ? "" : text));
                return "Texto copiado.";
            } catch (Exception e) {
                return "Erro ao copiar: " + e.getMessage();
            }
        }

        @JavascriptInterface
        public String shareText(String text) {
            try {
                Intent i = new Intent(Intent.ACTION_SEND);
                i.setType("text/plain");
                i.putExtra(Intent.EXTRA_TEXT, text == null ? "" : text);
                Intent chooser = Intent.createChooser(i, "Compartilhar via Jarvis");
                chooser.addFlags(Intent.FLAG_ACTIVITY_NEW_TASK);
                startActivity(chooser);
                return "Abrindo compartilhamento.";
            } catch (Exception e) {
                return "Erro ao compartilhar: " + e.getMessage();
            }
        }

        // ── On-device Gemma Model Manager ─────────────────────────────────────

        @JavascriptInterface
        public String getGemmaModelStatus() {
            try {
                File f = findInstalledGemmaModel();
                JSONObject obj = new JSONObject();
                obj.put("installed", f != null);
                obj.put("filename", f != null ? f.getName() : "");
                obj.put("size_bytes", f != null ? f.length() : 0L);
                obj.put("path", f != null ? f.getAbsolutePath() : "");
                obj.put("downloading", gemmaDownloading);
                obj.put("progress", gemmaProgress);
                return obj.toString();
            } catch (Exception e) {
                return "{\"installed\":false,\"downloading\":false,\"progress\":0}";
            }
        }

        @JavascriptInterface
        public String deleteGemmaModel() {
            File[] files = gemmaDir().listFiles();
            if (files != null) {
                for (File f : files) {
                    if (f.isFile()) f.delete();
                }
            }
            gemmaProgress = 0;
            try {
                if (NativeLlama.isAvailable()) NativeLlama.nativeUnload();
            } catch (Throwable ignored) {}
            return "Modelo Gemma local removido.";
        }

        @JavascriptInterface
        public boolean isNativeGemmaAvailable() {
            return NativeLlama.isAvailable();
        }

        @JavascriptInterface
        public String getNativeGemmaStatus() {
            try {
                File f = findInstalledGemmaModel();
                JSONObject obj = new JSONObject();
                obj.put("available", NativeLlama.isAvailable());
                obj.put("loaded", NativeLlama.isAvailable() && NativeLlama.nativeIsLoaded());
                obj.put("loaded_path", NativeLlama.isAvailable() ? NativeLlama.nativeGetModelPath() : "");
                obj.put("installed", f != null);
                obj.put("path", f != null ? f.getAbsolutePath() : "");
                return obj.toString();
            } catch (Throwable e) {
                return "{\"available\":false,\"loaded\":false,\"installed\":false}";
            }
        }

        @JavascriptInterface
        public void loadNativeGemma(final String modelPath, final String callbackName) {
            new Thread(() -> {
                boolean ok = false;
                String err = "";
                try {
                    if (!NativeLlama.isAvailable()) {
                        err = "Motor nativo llama.cpp não disponível nesta arquitetura.";
                    } else {
                        String path = (modelPath != null && !modelPath.trim().isEmpty())
                                ? modelPath.trim()
                                : (findInstalledGemmaModel() != null ? findInstalledGemmaModel().getAbsolutePath() : "");
                        if (path.isEmpty()) {
                            err = "Nenhum arquivo .gguf do Gemma instalado ainda.";
                        } else {
                            int threads = Math.max(2, Math.min(6, Runtime.getRuntime().availableProcessors() - 1));
                            ok = NativeLlama.nativeLoadModel(path, 2048, threads);
                            if (!ok) err = "Falha ao carregar o modelo GGUF na memória.";
                        }
                    }
                } catch (Throwable t) {
                    err = t.getMessage() == null ? "native_load_error" : t.getMessage();
                }
                emitVoiceResult(callbackName, ok, ok ? "loaded" : "", err);
            }, "jarvis-llama-load").start();
        }

        @JavascriptInterface
        public void askNativeGemma(final String systemPrompt, final String userPrompt, final String callbackName) {
            new Thread(() -> {
                boolean ok = false;
                String reply = "";
                String err = "";
                try {
                    if (!NativeLlama.isAvailable()) {
                        err = "Motor nativo llama.cpp indisponível.";
                    } else {
                        if (!NativeLlama.nativeIsLoaded()) {
                            File f = findInstalledGemmaModel();
                            if (f == null) {
                                err = "Arquivo .gguf do Gemma ainda não foi baixado.";
                            } else {
                                int threads = Math.max(2, Math.min(6, Runtime.getRuntime().availableProcessors() - 1));
                                NativeLlama.nativeLoadModel(f.getAbsolutePath(), 2048, threads);
                            }
                        }
                        if (NativeLlama.nativeIsLoaded()) {
                            reply = NativeLlama.nativeGenerate(
                                    systemPrompt == null ? "" : systemPrompt,
                                    userPrompt == null ? "" : userPrompt,
                                    220,
                                    0.4f
                            );
                            ok = reply != null && !reply.trim().isEmpty();
                            if (!ok) err = "Resposta vazia do Gemma local.";
                        }
                    }
                } catch (Throwable t) {
                    err = t.getMessage() == null ? "native_infer_error" : t.getMessage();
                }
                emitVoiceResult(callbackName, ok, reply, err);
            }, "jarvis-llama-infer").start();
        }

        @JavascriptInterface
        public void downloadGemmaModel(final String rawUrl, final String rawName) {
            if (gemmaDownloading) return;
            if (rawUrl == null || !rawUrl.startsWith("https://")) {
                try {
                    JSONObject err = new JSONObject();
                    err.put("done", false);
                    err.put("error", "Informe uma URL HTTPS válida para o modelo Gemma.");
                    emitGemmaEvent(err);
                } catch (Exception ignored) {}
                return;
            }
            final String safeName = (rawName == null || rawName.trim().isEmpty())
                    ? "gemma-local.gguf"
                    : rawName.replaceAll("[^A-Za-z0-9._-]", "_");
            gemmaDownloading = true;
            gemmaProgress = 0;
            new Thread(() -> {
                File dest = new File(gemmaDir(), safeName);
                File part = new File(gemmaDir(), safeName + ".part");
                HttpURLConnection conn = null;
                try {
                    String nextUrl = rawUrl;
                    for (int hop = 0; hop < 8; hop++) {
                        conn = SslHelper.openConnection(new URL(nextUrl));
                        conn.setConnectTimeout(15000);
                        conn.setReadTimeout(30000);
                        conn.setInstanceFollowRedirects(false);
                        conn.setRequestProperty("User-Agent", "JarvisCompanion/1.0");
                        int code = conn.getResponseCode();
                        if (code == 301 || code == 302 || code == 303 || code == 307 || code == 308) {
                            String loc = conn.getHeaderField("Location");
                            conn.disconnect();
                            conn = null;
                            if (loc == null || loc.isEmpty()) throw new Exception("Redirect sem Location");
                            nextUrl = new URL(new URL(nextUrl), loc).toString();
                            continue;
                        }
                        if (code < 200 || code >= 300) {
                            throw new Exception("HTTP " + code);
                        }
                        break;
                    }
                    if (conn == null) throw new Exception("Muitos redirecionamentos no download");
                    long total = conn.getContentLengthLong();
                    long done = 0;
                    int lastPct = -1;
                    try (InputStream in = conn.getInputStream();
                         FileOutputStream out = new FileOutputStream(part)) {
                        byte[] buf = new byte[65536];
                        int n;
                        while ((n = in.read(buf)) != -1) {
                            out.write(buf, 0, n);
                            done += n;
                            int pct = total > 0 ? (int) Math.min(99, (done * 100L) / total) : 0;
                            if (pct != lastPct) {
                                lastPct = pct;
                                gemmaProgress = pct;
                                JSONObject ev = new JSONObject();
                                ev.put("downloading", true);
                                ev.put("progress", pct);
                                ev.put("bytes", done);
                                ev.put("total", total);
                                emitGemmaEvent(ev);
                            }
                        }
                    }
                    if (!part.renameTo(dest)) {
                        throw new Exception("Falha ao finalizar arquivo do modelo.");
                    }
                    gemmaProgress = 100;
                    gemmaDownloading = false;
                    prefs.edit()
                            .putBoolean("gemma_installed", true)
                            .putString("gemma_model_name", dest.getName())
                            .putString("gemma_model_path", dest.getAbsolutePath())
                            .apply();
                    JSONObject ok = new JSONObject();
                    ok.put("done", true);
                    ok.put("installed", true);
                    ok.put("auto_configured", true);
                    ok.put("filename", dest.getName());
                    ok.put("path", dest.getAbsolutePath());
                    ok.put("size_bytes", dest.length());
                    ok.put("progress", 100);
                    emitGemmaEvent(ok);
                } catch (Exception e) {
                    gemmaDownloading = false;
                    if (part.exists()) part.delete();
                    try {
                        JSONObject err = new JSONObject();
                        err.put("done", false);
                        err.put("error", e.getMessage() == null ? "Falha no download" : e.getMessage());
                        emitGemmaEvent(err);
                    } catch (Exception ignored) {}
                } finally {
                    if (conn != null) conn.disconnect();
                }
            }, "jarvis-gemma-dl").start();
        }

        // ── Device Context, Other Apps (Notifications) & Calendar ─────────────

        @JavascriptInterface
        public String getDeviceInfo() {
            try {
                JSONObject obj = new JSONObject();
                obj.put("manufacturer", Build.MANUFACTURER);
                obj.put("model", Build.MODEL);
                obj.put("android_version", Build.VERSION.RELEASE);
                obj.put("sdk", Build.VERSION.SDK_INT);
                obj.put("language", java.util.Locale.getDefault().toLanguageTag());
                obj.put("timezone", java.util.TimeZone.getDefault().getID());
                obj.put("uptime_minutes", Math.round(android.os.SystemClock.elapsedRealtime() / 60000f));

                ActivityManager am = (ActivityManager) getSystemService(Context.ACTIVITY_SERVICE);
                ActivityManager.MemoryInfo mi = new ActivityManager.MemoryInfo();
                if (am != null) {
                    am.getMemoryInfo(mi);
                    obj.put("ram_total_mb", Math.round(mi.totalMem / (1024f * 1024f)));
                    obj.put("ram_free_mb", Math.round(mi.availMem / (1024f * 1024f)));
                }

                StatFs stat = new StatFs(Environment.getDataDirectory().getPath());
                long totalGb = (stat.getBlockCountLong() * stat.getBlockSizeLong()) / (1024L * 1024L * 1024L);
                long freeGb = (stat.getAvailableBlocksLong() * stat.getBlockSizeLong()) / (1024L * 1024L * 1024L);
                obj.put("storage_total_gb", totalGb);
                obj.put("storage_free_gb", freeGb);

                JSONObject bat = new JSONObject(getBatteryInfo());
                obj.put("battery_percent", bat.optInt("percent", -1));
                obj.put("battery_charging", bat.optBoolean("charging", false));
                obj.put("volume_percent", getVolume());
                return obj.toString();
            } catch (Exception e) {
                return "{\"error\":\"" + e.getMessage() + "\"}";
            }
        }

        @JavascriptInterface
        public String getNetworkInfo() {
            try {
                JSONObject obj = new JSONObject();
                ConnectivityManager cm = (ConnectivityManager) getSystemService(Context.CONNECTIVITY_SERVICE);
                if (cm == null) {
                    obj.put("connected", false);
                    obj.put("type", "unknown");
                    return obj.toString();
                }
                Network nw = cm.getActiveNetwork();
                NetworkCapabilities caps = nw != null ? cm.getNetworkCapabilities(nw) : null;
                if (caps == null) {
                    obj.put("connected", false);
                    obj.put("type", "offline");
                } else if (caps.hasTransport(NetworkCapabilities.TRANSPORT_WIFI)) {
                    obj.put("connected", true);
                    obj.put("type", "wifi");
                } else if (caps.hasTransport(NetworkCapabilities.TRANSPORT_CELLULAR)) {
                    obj.put("connected", true);
                    obj.put("type", "cellular");
                } else if (caps.hasTransport(NetworkCapabilities.TRANSPORT_ETHERNET)) {
                    obj.put("connected", true);
                    obj.put("type", "ethernet");
                } else {
                    obj.put("connected", true);
                    obj.put("type", "other");
                }
                return obj.toString();
            } catch (Exception e) {
                return "{\"connected\":false,\"type\":\"unknown\"}";
            }
        }

        @JavascriptInterface
        public String getInstalledApps() {
            try {
                PackageManager pm = getPackageManager();
                Intent main = new Intent(Intent.ACTION_MAIN, null);
                main.addCategory(Intent.CATEGORY_LAUNCHER);
                List<ResolveInfo> apps = pm.queryIntentActivities(main, 0);
                JSONArray arr = new JSONArray();
                for (ResolveInfo ri : apps) {
                    JSONObject item = new JSONObject();
                    String pkg = ri.activityInfo.packageName;
                    item.put("name", String.valueOf(ri.loadLabel(pm)));
                    item.put("package", pkg);
                    try {
                        PackageInfo pi = pm.getPackageInfo(pkg, 0);
                        item.put("version", pi.versionName == null ? "" : pi.versionName);
                    } catch (Exception ignored) {
                    }
                    arr.put(item);
                }
                return arr.toString();
            } catch (Exception e) {
                return "[]";
            }
        }

        @JavascriptInterface
        public boolean isNotificationAccessEnabled() {
            try {
                String flat = Settings.Secure.getString(getContentResolver(), "enabled_notification_listeners");
                return flat != null && flat.contains(getPackageName());
            } catch (Exception e) {
                return false;
            }
        }

        @JavascriptInterface
        public void openNotificationAccessSettings() {
            runOnUiThread(() -> {
                try {
                    Intent i = new Intent(Settings.ACTION_NOTIFICATION_LISTENER_SETTINGS);
                    i.addFlags(Intent.FLAG_ACTIVITY_NEW_TASK);
                    startActivity(i);
                } catch (Exception ignored) {
                }
            });
        }

        @JavascriptInterface
        public String getNotifications(int limit) {
            try {
                int cap = Math.max(1, Math.min(80, limit <= 0 ? 30 : limit));
                SharedPreferences sp = getSharedPreferences(JarvisNotificationListener.PREFS, MODE_PRIVATE);
                JSONArray all = new JSONArray(sp.getString(JarvisNotificationListener.KEY_LIST, "[]"));
                JSONArray out = new JSONArray();
                for (int i = 0; i < all.length() && i < cap; i++) {
                    out.put(all.get(i));
                }
                return out.toString();
            } catch (Exception e) {
                return "[]";
            }
        }

        @JavascriptInterface
        public void clearNotifications() {
            SharedPreferences sp = getSharedPreferences(JarvisNotificationListener.PREFS, MODE_PRIVATE);
            sp.edit().putString(JarvisNotificationListener.KEY_LIST, "[]").apply();
        }

        @JavascriptInterface
        public String getUpcomingCalendarEvents(int days) {
            if (checkSelfPermission(Manifest.permission.READ_CALENDAR) != PackageManager.PERMISSION_GRANTED) {
                return "[]";
            }
            JSONArray out = new JSONArray();
            Cursor cursor = null;
            try {
                long now = System.currentTimeMillis();
                long end = now + (long) Math.max(1, Math.min(30, days <= 0 ? 7 : days)) * 86400000L;
                String[] proj = new String[]{
                        CalendarContract.Events.TITLE,
                        CalendarContract.Events.DTSTART,
                        CalendarContract.Events.EVENT_LOCATION
                };
                String sel = CalendarContract.Events.DTSTART + " >= ? AND " + CalendarContract.Events.DTSTART + " <= ?";
                String[] args = new String[]{String.valueOf(now), String.valueOf(end)};
                cursor = getContentResolver().query(
                        CalendarContract.Events.CONTENT_URI,
                        proj, sel, args,
                        CalendarContract.Events.DTSTART + " ASC"
                );
                if (cursor != null) {
                    java.text.SimpleDateFormat fmt = new java.text.SimpleDateFormat(
                            "yyyy-MM-dd'T'HH:mm", java.util.Locale.US);
                    int count = 0;
                    while (cursor.moveToNext() && count < 25) {
                        String title = cursor.getString(0);
                        long dtStart = cursor.getLong(1);
                        String loc = cursor.getString(2);
                        if (title == null || title.trim().isEmpty()) continue;
                        JSONObject item = new JSONObject();
                        item.put("title", title.trim());
                        item.put("start", fmt.format(new java.util.Date(dtStart)));
                        item.put("location", loc == null ? "" : loc.trim());
                        out.put(item);
                        count++;
                    }
                }
            } catch (Exception ignored) {
            } finally {
                if (cursor != null) cursor.close();
            }
            return out.toString();
        }

        // ── Native Offline Voice (Android SpeechRecognizer + TextToSpeech) ───

        @JavascriptInterface
        public void speakOffline(final String text, final String langTag) {
            if (text == null || text.trim().isEmpty()) return;
            runOnUiThread(() -> {
                ensureOfflineTts(() -> {
                    try {
                        if (offlineTts == null || !offlineTtsReady) return;
                        Locale loc = (langTag != null && !langTag.trim().isEmpty())
                                ? Locale.forLanguageTag(langTag.replace('_', '-'))
                                : new Locale("pt", "BR");
                        offlineTts.setLanguage(loc);
                        selectJarvisVoice(offlineTts, loc);
                        offlineTts.setPitch(0.80f);
                        offlineTts.setSpeechRate(0.93f);
                        duckAudio();
                        offlineTts.speak(text.trim(), TextToSpeech.QUEUE_FLUSH, null, "jarvis_offline_utt");
                    } catch (Exception ignored) {
                        restoreAudio();
                    }
                });
            });
        }

        @JavascriptInterface
        public void stopSpeakOffline() {
            runOnUiThread(() -> {
                try {
                    if (offlineTts != null) offlineTts.stop();
                } catch (Exception ignored) {
                } finally {
                    restoreAudio();
                }
            });
        }

        @JavascriptInterface
        public void startOfflineVoice(final String langTag, final String callbackName) {
            runOnUiThread(() -> {
                if (!SpeechRecognizer.isRecognitionAvailable(MainActivity.this)) {
                    emitVoiceResult(callbackName, false, "", "Reconhecimento de voz offline não disponível neste aparelho.");
                    return;
                }
                if (offlineStt != null) {
                    try { offlineStt.destroy(); } catch (Exception ignored) {}
                    offlineStt = null;
                }
                offlineStt = SpeechRecognizer.createSpeechRecognizer(MainActivity.this);
                offlineStt.setRecognitionListener(new RecognitionListener() {
                    @Override public void onReadyForSpeech(Bundle params) {}
                    @Override public void onBeginningOfSpeech() {}
                    @Override public void onRmsChanged(float rmsdB) {}
                    @Override public void onBufferReceived(byte[] buffer) {}
                    @Override public void onEndOfSpeech() {}
                    @Override public void onPartialResults(Bundle partialResults) {}
                    @Override public void onEvent(int eventType, Bundle params) {}

                    @Override
                    public void onError(int error) {
                        emitVoiceResult(callbackName, false, "", "Erro STT offline (" + error + ")");
                    }

                    @Override
                    public void onResults(Bundle results) {
                        ArrayList<String> matches = results != null
                                ? results.getStringArrayList(SpeechRecognizer.RESULTS_RECOGNITION)
                                : null;
                        String transcript = (matches != null && !matches.isEmpty()) ? matches.get(0) : "";
                        emitVoiceResult(callbackName, !transcript.isEmpty(), transcript, "");
                    }
                });
                Intent intent = new Intent(RecognizerIntent.ACTION_RECOGNIZE_SPEECH);
                intent.putExtra(RecognizerIntent.EXTRA_LANGUAGE_MODEL, RecognizerIntent.LANGUAGE_MODEL_FREE_FORM);
                String lang = (langTag != null && !langTag.trim().isEmpty()) ? langTag : "pt-BR";
                intent.putExtra(RecognizerIntent.EXTRA_LANGUAGE, lang);
                intent.putExtra(RecognizerIntent.EXTRA_PREFER_OFFLINE, true);
                intent.putExtra(RecognizerIntent.EXTRA_MAX_RESULTS, 1);
                try {
                    offlineStt.startListening(intent);
                } catch (Exception e) {
                    emitVoiceResult(callbackName, false, "", e.getMessage());
                }
            });
        }

        @JavascriptInterface
        public void stopOfflineVoice() {
            runOnUiThread(() -> {
                try {
                    if (offlineStt != null) offlineStt.stopListening();
                } catch (Exception ignored) {
                }
            });
        }

        // ── Background Wake-Word Listening ("Jarvis" on any screen / locked) ──

        @JavascriptInterface
        public boolean isBackgroundListening() {
            return JarvisBackgroundService.isRunning();
        }

        @JavascriptInterface
        public String setBackgroundListening(boolean enabled) {
            try {
                Intent svc = new Intent(MainActivity.this, JarvisBackgroundService.class);
                if (enabled) {
                    if (checkSelfPermission(Manifest.permission.RECORD_AUDIO) != PackageManager.PERMISSION_GRANTED) {
                        return "Conceda a permissão de microfone primeiro.";
                    }
                    if (Build.VERSION.SDK_INT >= Build.VERSION_CODES.O) {
                        startForegroundService(svc);
                    } else {
                        startService(svc);
                    }
                    prefs.edit().putBoolean("bg_listen_enabled", true).apply();
                    return "Escuta em segundo plano ativada. Diga \"Jarvis\" a qualquer momento.";
                } else {
                    stopService(svc);
                    prefs.edit().putBoolean("bg_listen_enabled", false).apply();
                    return "Escuta em segundo plano desativada.";
                }
            } catch (Exception e) {
                return "Erro ao configurar segundo plano: " + e.getMessage();
            }
        }

        @JavascriptInterface
        public void requestBatteryOptimizationExemption() {
            runOnUiThread(() -> {
                try {
                    if (Build.VERSION.SDK_INT >= Build.VERSION_CODES.M) {
                        Intent i = new Intent(Settings.ACTION_REQUEST_IGNORE_BATTERY_OPTIMIZATIONS);
                        i.setData(Uri.parse("package:" + getPackageName()));
                        i.addFlags(Intent.FLAG_ACTIVITY_NEW_TASK);
                        startActivity(i);
                    }
                } catch (Exception ignored) {
                }
            });
        }

        @JavascriptInterface
        public String getCreatorBindingInfo() {
            try {
                JSONObject o = new JSONObject();
                o.put("setup_done", prefs.getBoolean(CreatorSetupActivity.KEY_SETUP_DONE, false));
                o.put("bound_to_pc", prefs.getBoolean(CreatorSetupActivity.KEY_BOUND_PC, false));
                o.put("name", prefs.getString(CreatorSetupActivity.KEY_CREATOR_NAME, "Criador"));
                o.put("email", prefs.getString(CreatorSetupActivity.KEY_CREATOR_EMAIL, CreatorSetupActivity.DEFAULT_EMAIL));
                o.put("has_biometric_key", !prefs.getString(CreatorSetupActivity.KEY_BIO_PUB_PEM, "").isEmpty());
                o.put("has_api_key", !prefs.getString(CreatorSetupActivity.KEY_API_KEY, "").isEmpty());
                o.put("server_base_url", prefs.getString(CreatorSetupActivity.KEY_SERVER_BASE, ""));
                return o.toString();
            } catch (Exception e) {
                return "{}";
            }
        }

        @JavascriptInterface
        public void reopenCreatorSetup() {
            runOnUiThread(() -> {
                try {
                    startActivity(new Intent(MainActivity.this, CreatorSetupActivity.class));
                } catch (Exception ignored) {
                }
            });
        }

        // ── Full Device Control (Calls, SMS, Default AI Assistant, Screen AI) ──

        @JavascriptInterface
        public String makeCall(final String rawNumber) {
            String num = rawNumber == null ? "" : rawNumber.replaceAll("[^0-9+*#]", "");
            if (num.isEmpty()) return "Número inválido.";
            try {
                boolean hasPerm = checkSelfPermission(Manifest.permission.CALL_PHONE) == PackageManager.PERMISSION_GRANTED;
                Intent i = new Intent(hasPerm ? Intent.ACTION_CALL : Intent.ACTION_DIAL, Uri.parse("tel:" + num));
                i.addFlags(Intent.FLAG_ACTIVITY_NEW_TASK);
                startActivity(i);
                return hasPerm ? "Ligando para " + num : "Abrindo discador para " + num;
            } catch (Exception e) {
                return "Erro ao iniciar ligação: " + e.getMessage();
            }
        }

        @JavascriptInterface
        public String sendSms(final String rawNumber, final String message) {
            String num = rawNumber == null ? "" : rawNumber.replaceAll("[^0-9+*#]", "");
            try {
                Intent i = new Intent(Intent.ACTION_SENDTO, Uri.parse("smsto:" + num));
                i.putExtra("sms_body", message == null ? "" : message);
                i.addFlags(Intent.FLAG_ACTIVITY_NEW_TASK);
                startActivity(i);
                return "Abrindo mensagem para " + (num.isEmpty() ? "contato" : num);
            } catch (Exception e) {
                return "Erro ao abrir mensagem: " + e.getMessage();
            }
        }

        @JavascriptInterface
        public void openAssistantSettings() {
            runOnUiThread(() -> {
                try {
                    Intent i = new Intent(Settings.ACTION_VOICE_INPUT_SETTINGS);
                    i.addFlags(Intent.FLAG_ACTIVITY_NEW_TASK);
                    startActivity(i);
                } catch (Exception e) {
                    try {
                        Intent i2 = new Intent(Settings.ACTION_MANAGE_DEFAULT_APPS_SETTINGS);
                        i2.addFlags(Intent.FLAG_ACTIVITY_NEW_TASK);
                        startActivity(i2);
                    } catch (Exception ignored) {
                    }
                }
            });
        }

        @JavascriptInterface
        public boolean isAccessibilityEnabled() {
            return JarvisAccessibilityService.isConnected();
        }

        @JavascriptInterface
        public void openAccessibilitySettings() {
            runOnUiThread(() -> {
                try {
                    Intent i = new Intent(Settings.ACTION_ACCESSIBILITY_SETTINGS);
                    i.addFlags(Intent.FLAG_ACTIVITY_NEW_TASK);
                    startActivity(i);
                } catch (Exception ignored) {
                }
            });
        }

        @JavascriptInterface
        public String readScreenNow() {
            JarvisAccessibilityService svc = JarvisAccessibilityService.getInstance();
            if (svc != null) return svc.readScreenJson();
            android.content.SharedPreferences sp = getSharedPreferences(JarvisAccessibilityService.PREFS_PATHS, MODE_PRIVATE);
            return sp.getString(JarvisAccessibilityService.KEY_LAST_SCREEN, "{\"ok\":false,\"texts\":[]}");
        }

        @JavascriptInterface
        public String getLearnedPaths() {
            android.content.SharedPreferences sp = getSharedPreferences(JarvisAccessibilityService.PREFS_PATHS, MODE_PRIVATE);
            return sp.getString(JarvisAccessibilityService.KEY_PATHS, "[]");
        }

        @JavascriptInterface
        public void clearLearnedPaths() {
            getSharedPreferences(JarvisAccessibilityService.PREFS_PATHS, MODE_PRIVATE)
                    .edit().putString(JarvisAccessibilityService.KEY_PATHS, "[]").apply();
        }

        @JavascriptInterface
        public boolean clickScreenText(String text) {
            JarvisAccessibilityService svc = JarvisAccessibilityService.getInstance();
            return svc != null && svc.clickByText(text);
        }

        @JavascriptInterface
        public boolean typeOnScreen(String text) {
            JarvisAccessibilityService svc = JarvisAccessibilityService.getInstance();
            return svc != null && svc.typeText(text);
        }

        @JavascriptInterface
        public boolean scrollScreen(String direction) {
            JarvisAccessibilityService svc = JarvisAccessibilityService.getInstance();
            return svc != null && svc.scroll(direction);
        }

        @JavascriptInterface
        public boolean pressBackNav() {
            JarvisAccessibilityService svc = JarvisAccessibilityService.getInstance();
            return svc != null && svc.performGlobalAction(android.accessibilityservice.AccessibilityService.GLOBAL_ACTION_BACK);
        }

        @JavascriptInterface
        public boolean pressHomeNav() {
            JarvisAccessibilityService svc = JarvisAccessibilityService.getInstance();
            return svc != null && svc.performGlobalAction(android.accessibilityservice.AccessibilityService.GLOBAL_ACTION_HOME);
        }

        @JavascriptInterface
        public String getGpsLocation() {
            try {
                boolean fine = checkSelfPermission(Manifest.permission.ACCESS_FINE_LOCATION) == PackageManager.PERMISSION_GRANTED;
                boolean coarse = checkSelfPermission(Manifest.permission.ACCESS_COARSE_LOCATION) == PackageManager.PERMISSION_GRANTED;
                if (!fine && !coarse) return "{\"ok\":false,\"error\":\"permission_denied\"}";
                android.location.LocationManager lm = (android.location.LocationManager) getSystemService(Context.LOCATION_SERVICE);
                if (lm == null) return "{\"ok\":false,\"error\":\"no_location_manager\"}";
                android.location.Location best = null;
                for (String prov : new String[]{
                        android.location.LocationManager.GPS_PROVIDER,
                        android.location.LocationManager.NETWORK_PROVIDER,
                        android.location.LocationManager.PASSIVE_PROVIDER}) {
                    try {
                        android.location.Location l = lm.getLastKnownLocation(prov);
                        if (l != null && (best == null || l.getTime() > best.getTime())) best = l;
                    } catch (Exception ignored) {}
                }
                if (best == null) return "{\"ok\":false,\"error\":\"no_fix\"}";
                JSONObject o = new JSONObject();
                o.put("ok", true);
                o.put("lat", best.getLatitude());
                o.put("lon", best.getLongitude());
                o.put("accuracy", best.getAccuracy());
                String city = "";
                String state = "";
                String country = "";
                try {
                    android.location.Geocoder geo = new android.location.Geocoder(MainActivity.this, new Locale("pt", "BR"));
                    List<android.location.Address> list = geo.getFromLocation(best.getLatitude(), best.getLongitude(), 1);
                    if (list != null && !list.isEmpty()) {
                        android.location.Address a = list.get(0);
                        city = a.getLocality() != null ? a.getLocality() : (a.getSubAdminArea() != null ? a.getSubAdminArea() : "");
                        state = a.getAdminArea() != null ? a.getAdminArea() : "";
                        country = a.getCountryName() != null ? a.getCountryName() : "";
                    }
                } catch (Exception ignored) {}
                o.put("city", city);
                o.put("state", state);
                o.put("country", country);
                return o.toString();
            } catch (Exception e) {
                return "{\"ok\":false,\"error\":\"gps_error\"}";
            }
        }

        @JavascriptInterface
        public String getServerBaseUrl() {
            String base = prefs.getString(CreatorSetupActivity.KEY_SERVER_BASE, "").trim();
            if (!base.isEmpty()) return SslHelper.normalizeServerBase(base);
            return SslHelper.normalizeServerBase(prefs.getString(KEY_SERVER_URL, ""));
        }

        @JavascriptInterface
        public String getPairingKey() {
            return prefs.getString(CreatorSetupActivity.KEY_PAIRING_KEY, "").trim();
        }
    }

    private synchronized void duckAudio() {
        if (audioManager == null) return;
        audioHandler.removeCallbacks(duckSafetyRunnable);
        audioHandler.postDelayed(duckSafetyRunnable, 22000L);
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
        audioHandler.removeCallbacks(duckSafetyRunnable);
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

    private void ensureOfflineTts(final Runnable afterReady) {
        if (offlineTts != null && offlineTtsReady) {
            afterReady.run();
            return;
        }
        offlineTts = new TextToSpeech(this, status -> {
            offlineTtsReady = (status == TextToSpeech.SUCCESS);
            if (offlineTtsReady && offlineTts != null) {
                try {
                    if (Build.VERSION.SDK_INT >= Build.VERSION_CODES.LOLLIPOP && assistantAudioAttrs != null) {
                        offlineTts.setAudioAttributes(assistantAudioAttrs);
                    }
                    offlineTts.setOnUtteranceProgressListener(new UtteranceProgressListener() {
                        @Override
                        public void onStart(String utteranceId) {
                            duckAudio();
                        }

                        @Override
                        public void onDone(String utteranceId) {
                            restoreAudio();
                        }

                        @Override
                        @Deprecated
                        public void onError(String utteranceId) {
                            restoreAudio();
                        }

                        @Override
                        public void onError(String utteranceId, int errorCode) {
                            restoreAudio();
                        }
                    });
                } catch (Exception ignored) {
                }
                if (afterReady != null) {
                    runOnUiThread(afterReady);
                }
            }
        });
    }

    private void selectJarvisVoice(TextToSpeech engine, Locale loc) {
        if (engine == null || Build.VERSION.SDK_INT < Build.VERSION_CODES.LOLLIPOP) return;
        try {
            if (engine.getVoices() == null) return;
            String wantLang = loc != null ? loc.getLanguage() : "pt";
            for (android.speech.tts.Voice v : engine.getVoices()) {
                if (v.getLocale() != null && wantLang.equalsIgnoreCase(v.getLocale().getLanguage())) {
                    String n = v.getName().toLowerCase(Locale.ROOT);
                    if (n.contains("male") || n.contains("ptd") || n.contains("pte") || n.contains("ricardo") || n.contains("felipe")) {
                        engine.setVoice(v);
                        return;
                    }
                }
            }
        } catch (Exception ignored) {
        }
    }

    private void emitVoiceResult(String callbackName, boolean ok, String text, String error) {
        if (callbackName == null || !callbackName.matches("[A-Za-z0-9_$.]+")) return;
        try {
            JSONObject obj = new JSONObject();
            obj.put("ok", ok);
            obj.put("text", text == null ? "" : text);
            obj.put("error", error == null ? "" : error);
            invokeJsCallback(callbackName, obj);
        } catch (Exception ignored) {
        }
    }

    @Override
    protected void onDestroy() {
        restoreAudio();
        if (bgCommandReceiver != null) {
            try { unregisterReceiver(bgCommandReceiver); } catch (Exception ignored) {}
            bgCommandReceiver = null;
        }
        if (offlineStt != null) {
            try { offlineStt.destroy(); } catch (Exception ignored) {}
            offlineStt = null;
        }
        if (offlineTts != null) {
            try { offlineTts.stop(); offlineTts.shutdown(); } catch (Exception ignored) {}
            offlineTts = null;
            offlineTtsReady = false;
        }
        super.onDestroy();
    }
}
