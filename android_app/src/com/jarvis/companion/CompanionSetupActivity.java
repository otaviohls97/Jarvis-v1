package com.jarvis.companion;

import android.Manifest;
import android.accounts.AccountManager;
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

import java.io.BufferedReader;
import java.io.ByteArrayOutputStream;
import java.io.InputStreamReader;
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
 * First-launch onboarding for Jarvis Companion (strictly Levels 1 to 4).
 *
 * Requires:
 * 1. Google account login (email)
 * 2. Gemini Live API key (BYOK)
 * 3. Fingerprint (BiometricPrompt + Android Keystore EC P-256)
 * 4. Voice ID audio sample (3.5s WAV 16 kHz mono)
 * 5. Requested security level (1–4 only), sent to Jarvis PC to notify
 *    Jarvis Creator for approval or level adjustment.
 */
public class CompanionSetupActivity extends Activity {
    public static final String PREFS = "jarvis_companion";
    public static final String KEY_SETUP_DONE = "companion_setup_done";
    public static final String KEY_API_KEY = "gemini_api_key";
    public static final String KEY_USER_NAME = "companion_user_name";
    public static final String KEY_USER_EMAIL = "companion_user_email";
    public static final String KEY_REQ_LEVEL = "companion_requested_level";
    public static final String KEY_ACCESS_REQ_ID = "companion_access_request_id";
    public static final String KEY_SERVER_BASE = "server_base_url";
    public static final String KEY_PAIRING_KEY = "pairing_key";
    public static final String KEY_DEVICE_ID = "device_id";
    public static final String KEY_BIO_PUB_PEM = "companion_bio_pub_pem";
    public static final String BIOMETRIC_KEY_ALIAS = "jarvis_biometric_key";
    private static final String KEYSTORE_PROVIDER = "AndroidKeyStore";
    private static final int REQ_PERMS = 3001;
    private static final int REQ_GOOGLE_ACCOUNT = 3002;

    private SharedPreferences prefs;
    private EditText nameInput;
    private EditText emailInput;
    private EditText phoneInput;
    private EditText otpCodeInput;
    private TextView smsStatus;
    private EditText apiKeyInput;
    private EditText serverInput;
    private EditText pairingInput;
    private TextView bioStatus;
    private TextView voiceStatus;
    private TextView finalStatus;
    private Button finishBtn;
    private final Button[] levelBtns = new Button[4];

    private int requestedLevel = 1;
    private String verifiedPhone = "";
    private String phoneVerifyToken = "";
    private String bioPublicKeyPem = "";
    private String voiceWavB64 = "";
    private volatile boolean recording = false;

    @Override
    protected void onCreate(Bundle savedInstanceState) {
        super.onCreate(savedInstanceState);
        prefs = getSharedPreferences(PREFS, MODE_PRIVATE);
        if (prefs.getString(KEY_DEVICE_ID, "").isEmpty()) {
            prefs.edit().putString(KEY_DEVICE_ID, "companion-" + UUID.randomUUID().toString().substring(0, 8)).apply();
        }
        bioPublicKeyPem = prefs.getString(KEY_BIO_PUB_PEM, "");
        requestedLevel = Math.max(1, Math.min(4, prefs.getInt(KEY_REQ_LEVEL, 1)));
        requestNeededPermissions();

        ScrollView scroll = new ScrollView(this);
        scroll.setBackgroundColor(0xFF07090F);
        LinearLayout root = new LinearLayout(this);
        root.setOrientation(LinearLayout.VERTICAL);
        root.setPadding(44, 56, 44, 60);
        scroll.addView(root, new ScrollView.LayoutParams(
                ViewGroup.LayoutParams.MATCH_PARENT, ViewGroup.LayoutParams.WRAP_CONTENT));

        TextView badge = new TextView(this);
        badge.setText("JARVIS COMPANION · NÍVEIS 1 A 4");
        badge.setTextColor(0xFF38BDF8);
        badge.setTextSize(12f);
        badge.setTypeface(Typeface.DEFAULT_BOLD);
        root.addView(badge);

        TextView title = new TextView(this);
        title.setText("Primeiro Login");
        title.setTextColor(0xFFF1F5F9);
        title.setTextSize(22f);
        title.setTypeface(Typeface.DEFAULT_BOLD);
        title.setPadding(0, 10, 0, 8);
        root.addView(title);

        TextView sub = new TextView(this);
        sub.setText("Cadastre sua conta Google, API do Gemini Live, impressão digital e voz. "
                + "O nível de acesso (1–4) será enviado ao Jarvis Creator para autorização.");
        sub.setTextColor(0xFF94A3B8);
        sub.setTextSize(13f);
        sub.setPadding(0, 0, 0, 26);
        root.addView(sub);

        LinearLayout c1 = makeCard();
        c1.addView(makeSectionTitle("1. Conta Google & API do Gemini Live"));
        nameInput = makeInput("Seu nome", prefs.getString(KEY_USER_NAME, ""), false);
        c1.addView(nameInput);

        emailInput = makeInput("E-mail da conta Google", prefs.getString(KEY_USER_EMAIL, ""), false);
        emailInput.setInputType(InputType.TYPE_TEXT_VARIATION_EMAIL_ADDRESS);
        c1.addView(emailInput);

        Button googleBtn = makeStyledButton("Selecionar Conta Google do Celular", 0xFF0B1220, 0xFF94A3B8);
        googleBtn.setOnClickListener(v -> {
            try {
                Intent i = AccountManager.newChooseAccountIntent(
                        null, null, new String[]{"com.google"}, null, null, null, null);
                startActivityForResult(i, REQ_GOOGLE_ACCOUNT);
            } catch (Exception ignored) {
                Toast.makeText(this, "Informe seu e-mail Google manualmente.", Toast.LENGTH_SHORT).show();
            }
        });
        c1.addView(googleBtn);

        apiKeyInput = makeInput("Chave da API do Gemini Live (AIza...)", prefs.getString(KEY_API_KEY, ""), true);
        c1.addView(apiKeyInput);

        Button aiBtn = makeStyledButton("Abrir Google AI Studio (gerar chave)", 0xFF0B1220, 0xFF94A3B8);
        aiBtn.setOnClickListener(v -> {
            try {
                startActivity(new Intent(Intent.ACTION_VIEW, Uri.parse("https://aistudio.google.com/apikey")));
            } catch (Exception ignored) {}
        });
        c1.addView(aiBtn);

        serverInput = makeInput("Endereço do Jarvis PC", prefs.getString(KEY_SERVER_BASE, ""), false);
        c1.addView(serverInput);
        pairingInput = makeInput("Chave de pareamento do PC", prefs.getString(KEY_PAIRING_KEY, ""), true);
        c1.addView(pairingInput);
        root.addView(c1, cardParams());

        LinearLayout cSms = makeCard();
        cSms.addView(makeSectionTitle("1b. Telefone (Verificação por SMS)"));
        phoneInput = makeInput("Telefone com DDD (ex.: +5511999998888)", prefs.getString("companion_phone", ""), false);
        phoneInput.setInputType(InputType.TYPE_CLASS_PHONE);
        cSms.addView(phoneInput);
        Button sendOtpBtn = makeStyledButton("Enviar código SMS", 0xFF1E293B, 0xFF38BDF8);
        sendOtpBtn.setOnClickListener(v -> sendSmsOtp());
        cSms.addView(sendOtpBtn);
        otpCodeInput = makeInput("Código SMS de 6 dígitos", "", false);
        otpCodeInput.setInputType(InputType.TYPE_CLASS_NUMBER);
        cSms.addView(otpCodeInput);
        Button verifyOtpBtn = makeStyledButton("Verificar código SMS", 0xFF1E293B, 0xFF34D399);
        verifyOtpBtn.setOnClickListener(v -> verifySmsOtp());
        cSms.addView(verifyOtpBtn);
        smsStatus = makeStatus("Status: aguardando verificação via SMS");
        cSms.addView(smsStatus);
        root.addView(cSms, cardParams());

        LinearLayout c2 = makeCard();
        c2.addView(makeSectionTitle("2. Impressão Digital"));
        bioStatus = makeStatus(bioPublicKeyPem.isEmpty() ? "Status: não cadastrada" : "Status: cadastrada ✓");
        c2.addView(bioStatus);
        Button bioBtn = makeStyledButton("Cadastrar Impressão Digital", 0xFF1E293B, 0xFF38BDF8);
        bioBtn.setOnClickListener(v -> enrollFingerprint());
        c2.addView(bioBtn);
        root.addView(c2, cardParams());

        LinearLayout c3 = makeCard();
        c3.addView(makeSectionTitle("3. Voice ID (3,5s)"));
        voiceStatus = makeStatus("Status: aguardando gravação");
        c3.addView(voiceStatus);
        Button voiceBtn = makeStyledButton("Gravar Amostra de Voz", 0xFF1E293B, 0xFF38BDF8);
        voiceBtn.setOnClickListener(v -> recordVoiceSample(voiceBtn));
        c3.addView(voiceBtn);
        root.addView(c3, cardParams());

        LinearLayout c4 = makeCard();
        c4.addView(makeSectionTitle("4. Nível Solicitado (1 a 4 — aprovado pelo Criador)"));
        LinearLayout row = new LinearLayout(this);
        row.setOrientation(LinearLayout.HORIZONTAL);
        for (int i = 0; i < 4; i++) {
            final int lv = i + 1;
            Button b = new Button(this);
            b.setText("N" + lv);
            b.setAllCaps(false);
            b.setOnClickListener(v -> {
                requestedLevel = lv;
                refreshLevelButtons();
            });
            LinearLayout.LayoutParams lp = new LinearLayout.LayoutParams(
                    0, ViewGroup.LayoutParams.WRAP_CONTENT, 1f);
            lp.setMargins(6, 6, 6, 6);
            row.addView(b, lp);
            levelBtns[i] = b;
        }
        c4.addView(row);
        refreshLevelButtons();
        root.addView(c4, cardParams());

        finalStatus = makeStatus("");
        finalStatus.setGravity(Gravity.CENTER);
        root.addView(finalStatus);

        finishBtn = makeStyledButton("Solicitar Autorização ao Jarvis Creator", 0xFF0284C7, 0xFFFFFFFF);
        finishBtn.setOnClickListener(v -> submitAccessRequest());
        root.addView(finishBtn);

        setContentView(scroll);
    }

    private void refreshLevelButtons() {
        for (int i = 0; i < 4; i++) {
            boolean active = (i + 1 == requestedLevel);
            GradientDrawable bg = new GradientDrawable();
            bg.setColor(active ? 0xFF0284C7 : 0xFF1E293B);
            bg.setCornerRadius(14f);
            levelBtns[i].setBackground(bg);
            levelBtns[i].setTextColor(active ? 0xFFFFFFFF : 0xFFCBD5E1);
        }
    }

    @Override
    protected void onActivityResult(int requestCode, int resultCode, Intent data) {
        if (requestCode == REQ_GOOGLE_ACCOUNT && resultCode == RESULT_OK && data != null) {
            String acct = data.getStringExtra(AccountManager.KEY_ACCOUNT_NAME);
            if (acct != null && !acct.trim().isEmpty()) {
                emailInput.setText(acct.trim());
            }
        }
        super.onActivityResult(requestCode, resultCode, data);
    }

    private void requestNeededPermissions() {
        List<String> want = new ArrayList<>();
        want.add(Manifest.permission.RECORD_AUDIO);
        want.add(Manifest.permission.CAMERA);
        want.add(Manifest.permission.READ_CALENDAR);
        if (Build.VERSION.SDK_INT >= 33) want.add("android.permission.POST_NOTIFICATIONS");
        List<String> miss = new ArrayList<>();
        for (String p : want) {
            if (checkSelfPermission(p) != PackageManager.PERMISSION_GRANTED) miss.add(p);
        }
        if (!miss.isEmpty()) requestPermissions(miss.toArray(new String[0]), REQ_PERMS);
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
        KeyPairGenerator kpg = KeyPairGenerator.getInstance(KeyProperties.KEY_ALGORITHM_EC, KEYSTORE_PROVIDER);
        KeyGenParameterSpec.Builder builder = new KeyGenParameterSpec.Builder(
                BIOMETRIC_KEY_ALIAS,
                KeyProperties.PURPOSE_SIGN | KeyProperties.PURPOSE_VERIFY)
                .setAlgorithmParameterSpec(new ECGenParameterSpec("secp256r1"))
                .setDigests(KeyProperties.DIGEST_SHA256)
                .setUserAuthenticationRequired(true);
        if (Build.VERSION.SDK_INT >= Build.VERSION_CODES.N) builder.setInvalidatedByBiometricEnrollment(true);
        kpg.initialize(builder.build());
        return kpg.generateKeyPair();
    }

    private static String toPem(PublicKey pk) {
        String b64 = Base64.encodeToString(pk.getEncoded(), Base64.NO_WRAP);
        StringBuilder sb = new StringBuilder("-----BEGIN PUBLIC KEY-----\n");
        for (int i = 0; i < b64.length(); i += 64) {
            sb.append(b64, i, Math.min(i + 64, b64.length())).append('\n');
        }
        sb.append("-----END PUBLIC KEY-----");
        return sb.toString();
    }

    private void enrollFingerprint() {
        if (Build.VERSION.SDK_INT < Build.VERSION_CODES.P) {
            bioStatus.setText("Biometria nativa requer Android 9+.");
            return;
        }
        try {
            final KeyPair kp = ensureBiometricKeyPair();
            Signature sig = Signature.getInstance("SHA256withECDSA");
            sig.initSign(kp.getPrivate());
            BiometricPrompt prompt = new BiometricPrompt.Builder(this)
                    .setTitle("Cadastrar Impressão Digital")
                    .setSubtitle("Jarvis Companion")
                    .setNegativeButton("Cancelar", getMainExecutor(), (d, w) -> {})
                    .build();
            prompt.authenticate(new BiometricPrompt.CryptoObject(sig), new CancellationSignal(),
                    getMainExecutor(), new BiometricPrompt.AuthenticationCallback() {
                        @Override
                        public void onAuthenticationSucceeded(BiometricPrompt.AuthenticationResult result) {
                            bioPublicKeyPem = toPem(kp.getPublic());
                            prefs.edit().putString(KEY_BIO_PUB_PEM, bioPublicKeyPem).apply();
                            bioStatus.setTextColor(0xFF34D399);
                            bioStatus.setText("Status: cadastrada ✓");
                        }

                        @Override
                        public void onAuthenticationError(int errorCode, CharSequence errString) {
                            bioStatus.setTextColor(0xFFF87171);
                            bioStatus.setText("Erro: " + errString);
                        }
                    });
        } catch (Exception e) {
            bioStatus.setText("Erro: " + e.getMessage());
        }
    }

    private void recordVoiceSample(final Button btn) {
        if (recording) return;
        if (checkSelfPermission(Manifest.permission.RECORD_AUDIO) != PackageManager.PERMISSION_GRANTED) {
            requestNeededPermissions();
            voiceStatus.setText("Conceda permissão de microfone.");
            return;
        }
        recording = true;
        btn.setEnabled(false);
        voiceStatus.setText("Gravando... fale por 3,5 segundos.");
        new Thread(() -> {
            final int sr = 16000;
            final int target = sr * 2 * 35 / 10;
            AudioRecord rec = null;
            ByteArrayOutputStream pcm = new ByteArrayOutputStream();
            try {
                int minBuf = AudioRecord.getMinBufferSize(sr, AudioFormat.CHANNEL_IN_MONO, AudioFormat.ENCODING_PCM_16BIT);
                rec = new AudioRecord(MediaRecorder.AudioSource.MIC, sr, AudioFormat.CHANNEL_IN_MONO,
                        AudioFormat.ENCODING_PCM_16BIT, Math.max(minBuf, 4096));
                rec.startRecording();
                byte[] buf = new byte[1024];
                while (pcm.size() < target) {
                    int n = rec.read(buf, 0, Math.min(buf.length, target - pcm.size()));
                    if (n > 0) pcm.write(buf, 0, n);
                }
                voiceWavB64 = Base64.encodeToString(wrapWav(pcm.toByteArray(), sr), Base64.NO_WRAP);
                runOnUiThread(() -> {
                    voiceStatus.setTextColor(0xFF34D399);
                    voiceStatus.setText("Status: voz gravada ✓");
                    btn.setEnabled(true);
                });
            } catch (Exception e) {
                runOnUiThread(() -> {
                    voiceStatus.setText("Erro: " + e.getMessage());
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

    private static byte[] wrapWav(byte[] pcm, int sr) {
        ByteBuffer hdr = ByteBuffer.allocate(44).order(ByteOrder.LITTLE_ENDIAN);
        hdr.put("RIFF".getBytes(StandardCharsets.US_ASCII)).putInt(36 + pcm.length)
                .put("WAVEfmt ".getBytes(StandardCharsets.US_ASCII)).putInt(16)
                .putShort((short) 1).putShort((short) 1).putInt(sr).putInt(sr * 2)
                .putShort((short) 2).putShort((short) 16)
                .put("data".getBytes(StandardCharsets.US_ASCII)).putInt(pcm.length);
        byte[] out = new byte[44 + pcm.length];
        System.arraycopy(hdr.array(), 0, out, 0, 44);
        System.arraycopy(pcm, 0, out, 44, pcm.length);
        return out;
    }

    private static String normalizeBase(String raw) {
        String u = raw == null ? "" : raw.trim();
        if (u.isEmpty()) return "";
        if (!u.startsWith("http://") && !u.startsWith("https://")) u = "https://" + u;
        int idx = u.indexOf("/phone");
        if (idx > 0) u = u.substring(0, idx);
        while (u.endsWith("/")) u = u.substring(0, u.length() - 1);
        return u;
    }

    private void sendSmsOtp() {
        String baseUrl = normalizeBase(serverInput.getText().toString());
        String pairingKey = pairingInput.getText().toString().trim();
        String phone = phoneInput.getText().toString().trim();
        if (baseUrl.isEmpty()) {
            smsStatus.setTextColor(0xFFF87171);
            smsStatus.setText("Informe o endereço do Jarvis PC primeiro.");
            return;
        }
        if (phone.isEmpty()) {
            smsStatus.setTextColor(0xFFF87171);
            smsStatus.setText("Informe seu número de telefone com DDD.");
            return;
        }
        smsStatus.setTextColor(0xFF38BDF8);
        smsStatus.setText("Enviando código SMS...");
        new Thread(() -> {
            String msg = "Falha ao enviar SMS.";
            boolean ok = false;
            HttpURLConnection conn = null;
            try {
                JSONObject reqBody = new JSONObject();
                reqBody.put("phone", phone);
                conn = (HttpURLConnection) new URL(baseUrl + "/api/companion/otp/send").openConnection();
                conn.setRequestMethod("POST");
                conn.setConnectTimeout(10000);
                conn.setReadTimeout(15000);
                conn.setDoOutput(true);
                conn.setRequestProperty("Content-Type", "application/json; charset=UTF-8");
                if (!pairingKey.isEmpty()) conn.setRequestProperty("X-Jarvis-Phone", pairingKey);
                try (OutputStream os = conn.getOutputStream()) {
                    os.write(reqBody.toString().getBytes(StandardCharsets.UTF_8));
                }
                int code = conn.getResponseCode();
                java.io.InputStream is = (code >= 200 && code < 300) ? conn.getInputStream() : conn.getErrorStream();
                BufferedReader br = new BufferedReader(new InputStreamReader(is, StandardCharsets.UTF_8));
                StringBuilder sb = new StringBuilder();
                String line;
                while ((line = br.readLine()) != null) sb.append(line);
                br.close();
                JSONObject resp = new JSONObject(sb.toString());
                if (code >= 200 && code < 300 && resp.optBoolean("ok")) {
                    ok = true;
                    msg = "Código SMS enviado para " + resp.optString("phone", phone) + "!";
                } else {
                    msg = resp.optString("error", msg);
                }
            } catch (Exception e) {
                msg = "Erro de conexão ao enviar SMS.";
            } finally {
                if (conn != null) conn.disconnect();
            }
            final boolean sentOk = ok;
            final String finalMsg = msg;
            runOnUiThread(() -> {
                smsStatus.setTextColor(sentOk ? 0xFF34D399 : 0xFFF87171);
                smsStatus.setText(finalMsg);
            });
        }).start();
    }

    private void verifySmsOtp() {
        String baseUrl = normalizeBase(serverInput.getText().toString());
        String pairingKey = pairingInput.getText().toString().trim();
        String phone = phoneInput.getText().toString().trim();
        String codeStr = otpCodeInput.getText().toString().trim();
        if (baseUrl.isEmpty() || phone.isEmpty() || codeStr.length() != 6) {
            smsStatus.setTextColor(0xFFF87171);
            smsStatus.setText("Informe o endereço do PC, telefone e código de 6 dígitos.");
            return;
        }
        smsStatus.setTextColor(0xFF38BDF8);
        smsStatus.setText("Verificando código SMS...");
        new Thread(() -> {
            String msg = "Código inválido.";
            boolean ok = false;
            String vPhone = "";
            String vToken = "";
            HttpURLConnection conn = null;
            try {
                JSONObject reqBody = new JSONObject();
                reqBody.put("phone", phone);
                reqBody.put("code", codeStr);
                conn = (HttpURLConnection) new URL(baseUrl + "/api/companion/otp/verify").openConnection();
                conn.setRequestMethod("POST");
                conn.setConnectTimeout(10000);
                conn.setReadTimeout(12000);
                conn.setDoOutput(true);
                conn.setRequestProperty("Content-Type", "application/json; charset=UTF-8");
                if (!pairingKey.isEmpty()) conn.setRequestProperty("X-Jarvis-Phone", pairingKey);
                try (OutputStream os = conn.getOutputStream()) {
                    os.write(reqBody.toString().getBytes(StandardCharsets.UTF_8));
                }
                int code = conn.getResponseCode();
                java.io.InputStream is = (code >= 200 && code < 300) ? conn.getInputStream() : conn.getErrorStream();
                BufferedReader br = new BufferedReader(new InputStreamReader(is, StandardCharsets.UTF_8));
                StringBuilder sb = new StringBuilder();
                String line;
                while ((line = br.readLine()) != null) sb.append(line);
                br.close();
                JSONObject resp = new JSONObject(sb.toString());
                if (code >= 200 && code < 300 && resp.optBoolean("verified")) {
                    ok = true;
                    vPhone = resp.optString("phone", phone);
                    vToken = resp.optString("verification_token", "");
                    msg = "Telefone verificado ✓ (" + vPhone + ")";
                } else {
                    msg = resp.optString("error", msg);
                }
            } catch (Exception e) {
                msg = "Erro de conexão ao verificar SMS.";
            } finally {
                if (conn != null) conn.disconnect();
            }
            final boolean vOk = ok;
            final String fp = vPhone;
            final String ft = vToken;
            final String finalMsg = msg;
            runOnUiThread(() -> {
                if (vOk) {
                    verifiedPhone = fp;
                    phoneVerifyToken = ft;
                    prefs.edit().putString("companion_phone", fp).apply();
                }
                smsStatus.setTextColor(vOk ? 0xFF34D399 : 0xFFF87171);
                smsStatus.setText(finalMsg);
            });
        }).start();
    }

    private void submitAccessRequest() {
        String name = nameInput.getText().toString().trim();
        String email = emailInput.getText().toString().trim();
        String apiKey = apiKeyInput.getText().toString().trim();
        String baseUrl = normalizeBase(serverInput.getText().toString());
        String pairingKey = pairingInput.getText().toString().trim();

        if (name.isEmpty()) name = "Usuário";
        if (email.isEmpty() || !email.contains("@")) {
            finalStatus.setText("Informe/selecione uma conta Google válida.");
            return;
        }
        if (apiKey.isEmpty()) {
            finalStatus.setText("Informe sua chave da API do Gemini Live.");
            return;
        }
        if (bioPublicKeyPem.isEmpty()) {
            finalStatus.setText("Cadastre sua impressão digital primeiro.");
            return;
        }
        if (voiceWavB64.isEmpty()) {
            finalStatus.setText("Grave sua amostra de Voice ID primeiro.");
            return;
        }

        final int safeLevel = Math.max(1, Math.min(4, requestedLevel));
        prefs.edit()
                .putString(KEY_USER_NAME, name)
                .putString(KEY_USER_EMAIL, email)
                .putString("companion_phone", verifiedPhone.isEmpty() ? phoneInput.getText().toString().trim() : verifiedPhone)
                .putString(KEY_API_KEY, apiKey)
                .putString(KEY_SERVER_BASE, baseUrl)
                .putString(KEY_PAIRING_KEY, pairingKey)
                .putInt(KEY_REQ_LEVEL, safeLevel)
                .apply();

        if (baseUrl.isEmpty()) {
            prefs.edit().putBoolean(KEY_SETUP_DONE, true).apply();
            Toast.makeText(this, "Dados salvos! Configure o PC para solicitar aprovação do Creator.", Toast.LENGTH_LONG).show();
            startActivity(new Intent(this, MainActivity.class));
            finish();
            return;
        }

        final JSONObject body = new JSONObject();
        try {
            body.put("user_id", name.toLowerCase().replaceAll("[^a-z0-9]+", "_"));
            body.put("name", name);
            body.put("email", email);
            body.put("phone", verifiedPhone.isEmpty() ? phoneInput.getText().toString().trim() : verifiedPhone);
            if (!phoneVerifyToken.isEmpty()) body.put("phone_verification_token", phoneVerifyToken);
            body.put("requested_level", safeLevel);
            body.put("device_id", prefs.getString(KEY_DEVICE_ID, "companion-android"));
            body.put("gemini_api_key", apiKey);
            body.put("biometric_public_key_pem", bioPublicKeyPem);
            body.put("audio_b64", voiceWavB64);
        } catch (Exception ignored) {}

        finishBtn.setEnabled(false);
        finalStatus.setText("Enviando solicitação ao Jarvis Creator...");
        new Thread(() -> {
            String reqId = "";
            boolean ok = false;
            HttpURLConnection conn = null;
            try {
                conn = (HttpURLConnection) new URL(baseUrl + "/api/companion/access-request").openConnection();
                conn.setRequestMethod("POST");
                conn.setConnectTimeout(10000);
                conn.setReadTimeout(15000);
                conn.setDoOutput(true);
                conn.setRequestProperty("Content-Type", "application/json; charset=UTF-8");
                if (!pairingKey.isEmpty()) conn.setRequestProperty("X-Jarvis-Phone", pairingKey);
                try (OutputStream os = conn.getOutputStream()) {
                    os.write(body.toString().getBytes(StandardCharsets.UTF_8));
                }
                if (conn.getResponseCode() >= 200 && conn.getResponseCode() < 300) {
                    BufferedReader br = new BufferedReader(new InputStreamReader(conn.getInputStream(), StandardCharsets.UTF_8));
                    StringBuilder sb = new StringBuilder();
                    String line;
                    while ((line = br.readLine()) != null) sb.append(line);
                    br.close();
                    JSONObject resp = new JSONObject(sb.toString());
                    JSONObject req = resp.optJSONObject("request");
                    if (req != null) reqId = req.optString("request_id", "");
                    ok = true;
                }
            } catch (Exception ignored) {
            } finally {
                if (conn != null) conn.disconnect();
            }
            final boolean sentOk = ok;
            final String finalReqId = reqId;
            runOnUiThread(() -> {
                prefs.edit()
                        .putBoolean(KEY_SETUP_DONE, true)
                        .putString(KEY_ACCESS_REQ_ID, finalReqId)
                        .apply();
                Toast.makeText(this,
                        sentOk
                                ? "Solicitação enviada! Aguardando autorização do Jarvis Creator."
                                : "Salvo localmente. Conecte ao PC para enviar ao Jarvis Creator.",
                        Toast.LENGTH_LONG).show();
                startActivity(new Intent(this, MainActivity.class));
                finish();
            });
        }).start();
    }

    private LinearLayout makeCard() {
        LinearLayout ll = new LinearLayout(this);
        ll.setOrientation(LinearLayout.VERTICAL);
        ll.setPadding(28, 24, 28, 24);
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
        lp.setMargins(0, 0, 0, 20);
        return lp;
    }

    private TextView makeSectionTitle(String t) {
        TextView tv = new TextView(this);
        tv.setText(t);
        tv.setTextColor(0xFFE2E8F0);
        tv.setTextSize(15f);
        tv.setTypeface(Typeface.DEFAULT_BOLD);
        tv.setPadding(0, 0, 0, 10);
        return tv;
    }

    private TextView makeStatus(String t) {
        TextView tv = new TextView(this);
        tv.setText(t);
        tv.setTextColor(0xFFCBD5E1);
        tv.setTextSize(12.5f);
        tv.setPadding(0, 4, 0, 8);
        return tv;
    }

    private EditText makeInput(String hint, String value, boolean secret) {
        EditText et = new EditText(this);
        et.setHint(hint);
        et.setHintTextColor(0xFF64748B);
        et.setText(value == null ? "" : value);
        et.setTextColor(0xFFF8FAFC);
        et.setTextSize(13.5f);
        et.setPadding(22, 18, 22, 18);
        if (secret) et.setInputType(InputType.TYPE_CLASS_TEXT | InputType.TYPE_TEXT_VARIATION_PASSWORD);
        GradientDrawable bg = new GradientDrawable();
        bg.setColor(0xFF020617);
        bg.setCornerRadius(14f);
        bg.setStroke(1, 0xFF334155);
        et.setBackground(bg);
        LinearLayout.LayoutParams lp = new LinearLayout.LayoutParams(
                ViewGroup.LayoutParams.MATCH_PARENT, ViewGroup.LayoutParams.WRAP_CONTENT);
        lp.setMargins(0, 0, 0, 12);
        et.setLayoutParams(lp);
        return et;
    }

    private Button makeStyledButton(String text, int bgColor, int fgColor) {
        Button b = new Button(this);
        b.setText(text);
        b.setAllCaps(false);
        b.setTextColor(fgColor);
        GradientDrawable bg = new GradientDrawable();
        bg.setColor(bgColor);
        bg.setCornerRadius(16f);
        b.setBackground(bg);
        LinearLayout.LayoutParams lp = new LinearLayout.LayoutParams(
                ViewGroup.LayoutParams.MATCH_PARENT, ViewGroup.LayoutParams.WRAP_CONTENT);
        lp.setMargins(0, 6, 0, 6);
        b.setLayoutParams(lp);
        return b;
    }
}
