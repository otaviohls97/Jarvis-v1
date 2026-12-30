package com.jarvis.creator;

import android.Manifest;
import android.app.Activity;
import android.content.Intent;
import android.content.SharedPreferences;
import android.content.pm.PackageManager;
import android.graphics.Typeface;
import android.graphics.drawable.GradientDrawable;
import android.hardware.biometrics.BiometricPrompt;
import android.media.AudioFormat;
import android.media.AudioRecord;
import android.media.MediaRecorder;
import android.net.Uri;
import android.os.Build;
import android.os.Bundle;
import android.os.CancellationSignal;
import android.security.keystore.KeyGenParameterSpec;
import android.security.keystore.KeyProperties;
import android.text.InputType;
import android.util.Base64;
import android.view.Gravity;
import android.view.ViewGroup;
import android.widget.Button;
import android.widget.EditText;
import android.widget.LinearLayout;
import android.widget.ScrollView;
import android.widget.TextView;
import android.widget.Toast;

import org.json.JSONObject;

import java.io.ByteArrayOutputStream;
import java.io.OutputStream;
import java.net.HttpURLConnection;
import java.net.URL;
import java.nio.ByteBuffer;
import java.nio.ByteOrder;
import java.nio.charset.StandardCharsets;
import java.security.KeyPair;
import java.security.KeyPairGenerator;
import java.security.KeyStore;
import java.security.PublicKey;
import java.security.Signature;
import java.security.spec.ECGenParameterSpec;
import java.util.ArrayList;
import java.util.List;
import java.util.UUID;

/**
 * First-launch onboarding wizard for Jarvis Creator APK.
 *
 * Collects the Creator's:
 * 1. Gemini Live API key + creator email (default otaviolocatelli@gmail.com)
 * 2. Hardware-backed fingerprint public key (BiometricPrompt + Android Keystore)
 * 3. Voice ID enrollment audio sample (16 kHz mono WAV PCM16)
 * 4. Optional Jarvis PC URL + pairing key
 *
 * Immediately sends the binding payload to POST /api/creator/bind on the PC
 * (or persists it locally to auto-retry in JarvisBackgroundService when online).
 */
public class CreatorSetupActivity extends Activity {
    public static final String PREFS = "jarvis_creator";
    public static final String KEY_SETUP_DONE = "creator_setup_done";
    public static final String KEY_API_KEY = "gemini_api_key";
    public static final String KEY_CREATOR_NAME = "creator_name";
    public static final String KEY_CREATOR_EMAIL = "creator_email";
    public static final String KEY_SERVER_BASE = "server_base_url";
    public static final String KEY_SERVER_URL = "server_url";
    public static final String KEY_PAIRING_KEY = "pairing_key";
    public static final String KEY_DEVICE_ID = "device_id";
    public static final String KEY_BIO_PUB_PEM = "creator_bio_pub_pem";
    public static final String KEY_PENDING_BIND = "pending_creator_bind_json";
    public static final String KEY_BOUND_PC = "creator_bound_to_pc";
    public static final String DEFAULT_EMAIL = "otaviolocatelli@gmail.com";
    public static final String BIOMETRIC_KEY_ALIAS = "jarvis_biometric_key";
    private static final String KEYSTORE_PROVIDER = "AndroidKeyStore";
    private static final int REQ_PERMS = 2001;

    private SharedPreferences prefs;
    private EditText nameInput;
    private EditText emailInput;
    private EditText apiKeyInput;
    private EditText serverInput;
    private EditText pairingInput;
    private TextView bioStatus;
    private TextView voiceStatus;
    private TextView finalStatus;
    private Button finishBtn;

    private String bioPublicKeyPem = "";
    private String voiceWavB64 = "";
    private volatile boolean recording = false;

    @Override
    protected void onCreate(Bundle savedInstanceState) {
        super.onCreate(savedInstanceState);
        prefs = getSharedPreferences(PREFS, MODE_PRIVATE);
        ensureDeviceId();
        requestNeededPermissions();

        bioPublicKeyPem = prefs.getString(KEY_BIO_PUB_PEM, "");

        ScrollView scroll = new ScrollView(this);
        scroll.setBackgroundColor(0xFF07090F);

        LinearLayout root = new LinearLayout(this);
        root.setOrientation(LinearLayout.VERTICAL);
        root.setPadding(44, 56, 44, 60);
        scroll.addView(root, new ScrollView.LayoutParams(
                ViewGroup.LayoutParams.MATCH_PARENT, ViewGroup.LayoutParams.WRAP_CONTENT));

        TextView badge = new TextView(this);
        badge.setText("JARVIS CREATOR · NÍVEL 5");
        badge.setTextColor(0xFF38BDF8);
        badge.setTextSize(12f);
        badge.setTypeface(Typeface.DEFAULT_BOLD);
        root.addView(badge);

        TextView title = new TextView(this);
        title.setText("Configuração Inicial do Criador");
        title.setTextColor(0xFFF1F5F9);
        title.setTextSize(22f);
        title.setTypeface(Typeface.DEFAULT_BOLD);
        title.setPadding(0, 10, 0, 8);
        root.addView(title);

        TextView sub = new TextView(this);
        sub.setText("Cadastre sua API do Gemini Live, impressão digital e voz. "
                + "Esses dados serão enviados e vinculados diretamente ao Jarvis no PC.");
        sub.setTextColor(0xFF94A3B8);
        sub.setTextSize(13f);
        sub.setPadding(0, 0, 0, 28);
        root.addView(sub);

        // Step 1: Identity & API Key
        LinearLayout card1 = makeCard();
        card1.addView(makeSectionTitle("1. Identidade & API do Gemini Live"));

        nameInput = makeInput("Seu nome (Criador)", prefs.getString(KEY_CREATOR_NAME, "Criador"), false);
        card1.addView(nameInput);

        emailInput = makeInput("Conta Google (e-mail para notificações)", prefs.getString(KEY_CREATOR_EMAIL, DEFAULT_EMAIL), false);
        emailInput.setInputType(InputType.TYPE_TEXT_VARIATION_EMAIL_ADDRESS);
        card1.addView(emailInput);

        Button googleBtn = makeSecondaryButton("Selecionar Conta Google do Celular");
        googleBtn.setOnClickListener(v -> pickGoogleAccount());
        card1.addView(googleBtn);

        apiKeyInput = makeInput("Chave da API do Gemini Live (AIza...)", prefs.getString(KEY_API_KEY, ""), true);
        card1.addView(apiKeyInput);

        Button aiStudioBtn = makeSecondaryButton("Abrir Google AI Studio (gerar chave)");
        aiStudioBtn.setOnClickListener(v -> {
            try {
                startActivity(new Intent(Intent.ACTION_VIEW, Uri.parse("https://aistudio.google.com/apikey")));
            } catch (Exception ignored) {
                Toast.makeText(this, "Acesse https://aistudio.google.com/apikey", Toast.LENGTH_LONG).show();
            }
        });
        card1.addView(aiStudioBtn);

        serverInput = makeInput("Endereço do Jarvis PC (opcional agora)", prefs.getString(KEY_SERVER_BASE, ""), false);
        card1.addView(serverInput);

        pairingInput = makeInput("Chave de pareamento do PC (opcional agora)", prefs.getString(KEY_PAIRING_KEY, ""), true);
        card1.addView(pairingInput);
        root.addView(card1, cardParams());

        // Step 2: Fingerprint (BiometricPrompt + Android Keystore)
        LinearLayout card2 = makeCard();
        card2.addView(makeSectionTitle("2. Impressão Digital (Decisiva)"));
        TextView bioDesc = makeHint("A digital será exigida como confirmação decisiva sempre que o PC solicitar.");
        card2.addView(bioDesc);

        bioStatus = makeStatus(bioPublicKeyPem.isEmpty()
                ? "Status: ainda não registrada"
                : "Status: impressão digital vinculada");
        card2.addView(bioStatus);

        Button bioBtn = makePrimaryButton("Cadastrar Impressão Digital");
        bioBtn.setOnClickListener(v -> enrollFingerprint());
        card2.addView(bioBtn);
        root.addView(card2, cardParams());

        // Step 3: Voice ID
        LinearLayout card3 = makeCard();
        card3.addView(makeSectionTitle("3. Voice ID (Biometria Vocal)"));
        TextView voiceDesc = makeHint("Ao tocar no botão, fale por 3,5 segundos:\n"
                + "\"Jarvis, eu sou o criador e autorizo este dispositivo.\"");
        card3.addView(voiceDesc);

        voiceStatus = makeStatus("Status: aguardando gravação de voz");
        card3.addView(voiceStatus);

        Button voiceBtn = makePrimaryButton("Gravar Amostra de Voz (3,5s)");
        voiceBtn.setOnClickListener(v -> recordVoiceSample(voiceBtn));
        card3.addView(voiceBtn);
        root.addView(card3, cardParams());

        // Step 4: Finish & bind to PC
        finalStatus = makeStatus("");
        finalStatus.setGravity(Gravity.CENTER);
        root.addView(finalStatus);

        finishBtn = makeAccentButton("Concluir e Vincular ao Jarvis PC");
        finishBtn.setOnClickListener(v -> completeOnboarding());
        LinearLayout.LayoutParams fp = new LinearLayout.LayoutParams(
                ViewGroup.LayoutParams.MATCH_PARENT, ViewGroup.LayoutParams.WRAP_CONTENT);
        fp.setMargins(0, 16, 0, 20);
        root.addView(finishBtn, fp);

        setContentView(scroll);
    }

    private void ensureDeviceId() {
        if (prefs.getString(KEY_DEVICE_ID, "").isEmpty()) {
            prefs.edit().putString(KEY_DEVICE_ID, "creator-" + UUID.randomUUID().toString().substring(0, 8)).apply();
        }
    }

    private static final int REQ_GOOGLE_ACCOUNT = 2002;

    private void pickGoogleAccount() {
        try {
            Intent intent = android.accounts.AccountManager.newChooseAccountIntent(
                    null, null, new String[]{"com.google"}, null, null, null, null);
            startActivityForResult(intent, REQ_GOOGLE_ACCOUNT);
        } catch (Exception e) {
            Toast.makeText(this, "Informe seu e-mail Google manualmente.", Toast.LENGTH_SHORT).show();
        }
    }

    @Override
    protected void onActivityResult(int requestCode, int resultCode, Intent data) {
        if (requestCode == REQ_GOOGLE_ACCOUNT && resultCode == RESULT_OK && data != null) {
            String acct = data.getStringExtra(android.accounts.AccountManager.KEY_ACCOUNT_NAME);
            if (acct != null && !acct.trim().isEmpty()) {
                emailInput.setText(acct.trim());
                Toast.makeText(this, "Conta Google selecionada: " + acct.trim(), Toast.LENGTH_SHORT).show();
            }
        }
        super.onActivityResult(requestCode, resultCode, data);
    }

    private void requestNeededPermissions() {
        List<String> want = new ArrayList<>();
        want.add(Manifest.permission.RECORD_AUDIO);
        want.add(Manifest.permission.CAMERA);
        want.add(Manifest.permission.READ_CALENDAR);
        if (Build.VERSION.SDK_INT >= 33) {
            want.add("android.permission.POST_NOTIFICATIONS");
        }
        List<String> miss = new ArrayList<>();
        for (String p : want) {
            if (checkSelfPermission(p) != PackageManager.PERMISSION_GRANTED) {
                miss.add(p);
            }
        }
        if (!miss.isEmpty()) {
            requestPermissions(miss.toArray(new String[0]), REQ_PERMS);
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

    private static String toPem(PublicKey pk) {
        String b64 = Base64.encodeToString(pk.getEncoded(), Base64.NO_WRAP);
        StringBuilder sb = new StringBuilder();
        sb.append("-----BEGIN PUBLIC KEY-----\n");
        for (int i = 0; i < b64.length(); i += 64) {
            sb.append(b64, i, Math.min(i + 64, b64.length())).append('\n');
        }
        sb.append("-----END PUBLIC KEY-----");
        return sb.toString();
    }

    private void enrollFingerprint() {
        if (Build.VERSION.SDK_INT < Build.VERSION_CODES.P) {
            bioStatus.setText("Status: biometria nativa requer Android 9+.");
            return;
        }
        try {
            final KeyPair kp = ensureBiometricKeyPair();
            Signature sig = Signature.getInstance("SHA256withECDSA");
            sig.initSign(kp.getPrivate());
            BiometricPrompt prompt = new BiometricPrompt.Builder(this)
                    .setTitle("Cadastrar Digital do Criador")
                    .setSubtitle("Jarvis Creator · Nível 5")
                    .setDescription("Confirme sua impressão digital para vincular ao Jarvis PC.")
                    .setNegativeButton("Cancelar", getMainExecutor(),
                            (d, w) -> bioStatus.setText("Status: cadastro de digital cancelado."))
                    .build();
            prompt.authenticate(new BiometricPrompt.CryptoObject(sig), new CancellationSignal(),
                    getMainExecutor(), new BiometricPrompt.AuthenticationCallback() {
                        @Override
                        public void onAuthenticationSucceeded(BiometricPrompt.AuthenticationResult result) {
                            bioPublicKeyPem = toPem(kp.getPublic());
                            prefs.edit().putString(KEY_BIO_PUB_PEM, bioPublicKeyPem).apply();
                            bioStatus.setTextColor(0xFF34D399);
                            bioStatus.setText("Status: impressão digital cadastrada ✓");
                        }

                        @Override
                        public void onAuthenticationError(int errorCode, CharSequence errString) {
                            bioStatus.setTextColor(0xFFF87171);
                            bioStatus.setText("Erro: " + errString);
                        }
                    });
        } catch (Exception e) {
            bioStatus.setTextColor(0xFFF87171);
            bioStatus.setText("Erro na biometria: " + e.getMessage());
        }
    }

    private void recordVoiceSample(final Button btn) {
        if (recording) return;
        if (checkSelfPermission(Manifest.permission.RECORD_AUDIO) != PackageManager.PERMISSION_GRANTED) {
            requestNeededPermissions();
            voiceStatus.setText("Conceda a permissão de microfone e tente novamente.");
            return;
        }
        recording = true;
        btn.setEnabled(false);
        voiceStatus.setTextColor(0xFF38BDF8);
        voiceStatus.setText("Gravando... fale agora!");

        new Thread(() -> {
            final int sr = 16000;
            final int targetBytes = sr * 2 * 35 / 10; // 3.5 seconds PCM16 mono
            AudioRecord rec = null;
            ByteArrayOutputStream pcm = new ByteArrayOutputStream();
            try {
                int minBuf = AudioRecord.getMinBufferSize(
                        sr, AudioFormat.CHANNEL_IN_MONO, AudioFormat.ENCODING_PCM_16BIT);
                rec = new AudioRecord(
                        MediaRecorder.AudioSource.MIC, sr,
                        AudioFormat.CHANNEL_IN_MONO, AudioFormat.ENCODING_PCM_16BIT,
                        Math.max(minBuf, 4096));
                rec.startRecording();
                byte[] buf = new byte[1024];
                while (pcm.size() < targetBytes) {
                    int n = rec.read(buf, 0, Math.min(buf.length, targetBytes - pcm.size()));
                    if (n > 0) pcm.write(buf, 0, n);
                }
                byte[] wav = wrapWav(pcm.toByteArray(), sr);
                voiceWavB64 = Base64.encodeToString(wav, Base64.NO_WRAP);
                runOnUiThread(() -> {
                    voiceStatus.setTextColor(0xFF34D399);
                    voiceStatus.setText("Status: amostra de voz gravada ✓");
                    btn.setEnabled(true);
                });
            } catch (Exception e) {
                runOnUiThread(() -> {
                    voiceStatus.setTextColor(0xFFF87171);
                    voiceStatus.setText("Erro ao gravar voz: " + e.getMessage());
                    btn.setEnabled(true);
                });
            } finally {
                recording = false;
                if (rec != null) {
                    try { rec.stop(); } catch (Exception ignored) {}
                    try { rec.release(); } catch (Exception ignored) {}
                }
            }
        }).start();
    }

    private static byte[] wrapWav(byte[] pcm, int sampleRate) {
        ByteBuffer hdr = ByteBuffer.allocate(44).order(ByteOrder.LITTLE_ENDIAN);
        int dataLen = pcm.length;
        hdr.put("RIFF".getBytes(StandardCharsets.US_ASCII));
        hdr.putInt(36 + dataLen);
        hdr.put("WAVE".getBytes(StandardCharsets.US_ASCII));
        hdr.put("fmt ".getBytes(StandardCharsets.US_ASCII));
        hdr.putInt(16);
        hdr.putShort((short) 1); // PCM
        hdr.putShort((short) 1); // mono
        hdr.putInt(sampleRate);
        hdr.putInt(sampleRate * 2);
        hdr.putShort((short) 2);
        hdr.putShort((short) 16);
        hdr.put("data".getBytes(StandardCharsets.US_ASCII));
        hdr.putInt(dataLen);
        byte[] out = new byte[44 + dataLen];
        System.arraycopy(hdr.array(), 0, out, 0, 44);
        System.arraycopy(pcm, 0, out, 44, dataLen);
        return out;
    }

    private static String normalizeBaseUrl(String raw) {
        String u = raw == null ? "" : raw.trim();
        if (u.isEmpty()) return "";
        if (!u.startsWith("http://") && !u.startsWith("https://")) {
            u = "https://" + u;
        }
        int phoneIdx = u.indexOf("/phone");
        if (phoneIdx > 0) u = u.substring(0, phoneIdx);
        while (u.endsWith("/")) u = u.substring(0, u.length() - 1);
        return u;
    }

    private void completeOnboarding() {
        String name = nameInput.getText().toString().trim();
        if (name.isEmpty()) name = "Criador";
        String email = emailInput.getText().toString().trim();
        if (email.isEmpty()) email = DEFAULT_EMAIL;
        String apiKey = apiKeyInput.getText().toString().trim();
        String baseUrl = normalizeBaseUrl(serverInput.getText().toString());
        String pairingKey = pairingInput.getText().toString().trim();
        String deviceId = prefs.getString(KEY_DEVICE_ID, "creator-android");

        if (email.isEmpty() || !email.contains("@")) {
            finalStatus.setTextColor(0xFFF87171);
            finalStatus.setText("Faça login ou selecione uma conta Google válida.");
            return;
        }
        if (apiKey.isEmpty()) {
            finalStatus.setTextColor(0xFFF87171);
            finalStatus.setText("Informe sua chave da API do Gemini Live.");
            return;
        }
        if (bioPublicKeyPem.isEmpty()) {
            finalStatus.setTextColor(0xFFF87171);
            finalStatus.setText("O cadastro da impressão digital é obrigatório no Jarvis Creator.");
            return;
        }
        if (voiceWavB64.isEmpty()) {
            finalStatus.setTextColor(0xFFF87171);
            finalStatus.setText("A gravação do Voice ID é obrigatória no Jarvis Creator.");
            return;
        }

        prefs.edit()
                .putString(KEY_CREATOR_NAME, name)
                .putString(KEY_CREATOR_EMAIL, email)
                .putString(KEY_API_KEY, apiKey)
                .putString(KEY_SERVER_BASE, baseUrl)
                .putString(KEY_PAIRING_KEY, pairingKey)
                .putString(KEY_BIO_PUB_PEM, bioPublicKeyPem)
                .apply();

        final JSONObject payload = new JSONObject();
        try {
            payload.put("user_id", "creator");
            payload.put("name", name);
            payload.put("email", email);
            payload.put("device_id", deviceId);
            payload.put("gemini_api_key", apiKey);
            if (!bioPublicKeyPem.isEmpty()) payload.put("biometric_public_key_pem", bioPublicKeyPem);
            if (!voiceWavB64.isEmpty()) payload.put("audio_b64", voiceWavB64);
        } catch (Exception ignored) {
        }

        finishBtn.setEnabled(false);
        finalStatus.setTextColor(0xFF38BDF8);
        finalStatus.setText("Vinculando identidade ao Jarvis PC...");

        if (baseUrl.isEmpty()) {
            prefs.edit()
                    .putString(KEY_PENDING_BIND, payload.toString())
                    .putBoolean(KEY_BOUND_PC, false)
                    .putBoolean(KEY_SETUP_DONE, true)
                    .apply();
            launchMainAndService();
            return;
        }

        new Thread(() -> {
            boolean ok = postBind(baseUrl, pairingKey, payload.toString());
            runOnUiThread(() -> {
                SharedPreferences.Editor ed = prefs.edit().putBoolean(KEY_SETUP_DONE, true);
                if (ok) {
                    ed.remove(KEY_PENDING_BIND).putBoolean(KEY_BOUND_PC, true);
                    Toast.makeText(this, "Criador vinculado ao Jarvis PC com sucesso!", Toast.LENGTH_LONG).show();
                } else {
                    ed.putString(KEY_PENDING_BIND, payload.toString()).putBoolean(KEY_BOUND_PC, false);
                    Toast.makeText(this, "Salvo! Será vinculado ao PC automaticamente quando conectar.", Toast.LENGTH_LONG).show();
                }
                ed.apply();
                launchMainAndService();
            });
        }).start();
    }

    public static boolean postBind(String baseUrl, String pairingKey, String jsonBody) {
        HttpURLConnection conn = null;
        try {
            URL url = new URL(baseUrl + "/api/creator/bind");
            conn = (HttpURLConnection) url.openConnection();
            conn.setRequestMethod("POST");
            conn.setConnectTimeout(10000);
            conn.setReadTimeout(15000);
            conn.setDoOutput(true);
            conn.setRequestProperty("Content-Type", "application/json; charset=UTF-8");
            if (pairingKey != null && !pairingKey.isEmpty()) {
                conn.setRequestProperty("X-Jarvis-Phone", pairingKey);
            }
            byte[] data = jsonBody.getBytes(StandardCharsets.UTF_8);
            try (OutputStream os = conn.getOutputStream()) {
                os.write(data);
            }
            int code = conn.getResponseCode();
            return code >= 200 && code < 300;
        } catch (Exception ignored) {
            return false;
        } finally {
            if (conn != null) conn.disconnect();
        }
    }

    private void launchMainAndService() {
        if (checkSelfPermission(Manifest.permission.RECORD_AUDIO) == PackageManager.PERMISSION_GRANTED) {
            try {
                Intent svc = new Intent(this, JarvisBackgroundService.class);
                if (Build.VERSION.SDK_INT >= Build.VERSION_CODES.O) {
                    startForegroundService(svc);
                } else {
                    startService(svc);
                }
            } catch (Exception ignored) {
            }
        }
        startActivity(new Intent(this, MainActivity.class));
        finish();
    }

    // ── Minimal dark UI helpers ──────────────────────────────────────────────

    private LinearLayout makeCard() {
        LinearLayout ll = new LinearLayout(this);
        ll.setOrientation(LinearLayout.VERTICAL);
        ll.setPadding(30, 26, 30, 26);
        GradientDrawable bg = new GradientDrawable();
        bg.setColor(0xFF0F172A);
        bg.setCornerRadius(24f);
        bg.setStroke(2, 0xFF1E293B);
        ll.setBackground(bg);
        return ll;
    }

    private LinearLayout.LayoutParams cardParams() {
        LinearLayout.LayoutParams lp = new LinearLayout.LayoutParams(
                ViewGroup.LayoutParams.MATCH_PARENT, ViewGroup.LayoutParams.WRAP_CONTENT);
        lp.setMargins(0, 0, 0, 22);
        return lp;
    }

    private TextView makeSectionTitle(String t) {
        TextView tv = new TextView(this);
        tv.setText(t);
        tv.setTextColor(0xFFE2E8F0);
        tv.setTextSize(15f);
        tv.setTypeface(Typeface.DEFAULT_BOLD);
        tv.setPadding(0, 0, 0, 12);
        return tv;
    }

    private TextView makeHint(String t) {
        TextView tv = new TextView(this);
        tv.setText(t);
        tv.setTextColor(0xFF94A3B8);
        tv.setTextSize(12.5f);
        tv.setPadding(0, 0, 0, 10);
        return tv;
    }

    private TextView makeStatus(String t) {
        TextView tv = new TextView(this);
        tv.setText(t);
        tv.setTextColor(0xFFCBD5E1);
        tv.setTextSize(12.5f);
        tv.setPadding(0, 6, 0, 10);
        return tv;
    }

    private EditText makeInput(String hint, String value, boolean secret) {
        EditText et = new EditText(this);
        et.setHint(hint);
        et.setHintTextColor(0xFF64748B);
        et.setText(value == null ? "" : value);
        et.setTextColor(0xFFF8FAFC);
        et.setTextSize(13.5f);
        et.setPadding(24, 20, 24, 20);
        if (secret) {
            et.setInputType(InputType.TYPE_CLASS_TEXT | InputType.TYPE_TEXT_VARIATION_PASSWORD);
        }
        GradientDrawable bg = new GradientDrawable();
        bg.setColor(0xFF020617);
        bg.setCornerRadius(14f);
        bg.setStroke(1, 0xFF334155);
        et.setBackground(bg);
        LinearLayout.LayoutParams lp = new LinearLayout.LayoutParams(
                ViewGroup.LayoutParams.MATCH_PARENT, ViewGroup.LayoutParams.WRAP_CONTENT);
        lp.setMargins(0, 0, 0, 14);
        et.setLayoutParams(lp);
        return et;
    }

    private Button makePrimaryButton(String text) {
        return makeStyledButton(text, 0xFF1E293B, 0xFF38BDF8);
    }

    private Button makeSecondaryButton(String text) {
        return makeStyledButton(text, 0xFF0B1220, 0xFF94A3B8);
    }

    private Button makeAccentButton(String text) {
        return makeStyledButton(text, 0xFF0284C7, 0xFFFFFFFF);
    }

    private Button makeStyledButton(String text, int bgColor, int fgColor) {
        Button b = new Button(this);
        b.setText(text);
        b.setAllCaps(false);
        b.setTextColor(fgColor);
        b.setTextSize(13.5f);
        GradientDrawable bg = new GradientDrawable();
        bg.setColor(bgColor);
        bg.setCornerRadius(16f);
        b.setBackground(bg);
        LinearLayout.LayoutParams lp = new LinearLayout.LayoutParams(
                ViewGroup.LayoutParams.MATCH_PARENT, ViewGroup.LayoutParams.WRAP_CONTENT);
        lp.setMargins(0, 6, 0, 8);
        b.setLayoutParams(lp);
        return b;
    }
}
