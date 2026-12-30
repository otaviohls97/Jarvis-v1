package com.jarvis.creator;

import android.app.Activity;
import android.content.SharedPreferences;
import android.graphics.Typeface;
import android.graphics.drawable.GradientDrawable;
import android.hardware.biometrics.BiometricPrompt;
import android.os.Build;
import android.os.Bundle;
import android.os.CancellationSignal;
import android.util.Base64;
import android.view.Gravity;
import android.view.ViewGroup;
import android.widget.Button;
import android.widget.LinearLayout;
import android.widget.TextView;
import android.widget.Toast;

import org.json.JSONObject;

import java.io.OutputStream;
import java.net.HttpURLConnection;
import java.net.URL;
import java.nio.charset.StandardCharsets;
import java.security.KeyStore;
import java.security.PrivateKey;
import java.security.Signature;

/**
 * Opened when the user taps a decisive fingerprint verification notification
 * requested by Jarvis PC. Signs the PC challenge with the bound Android Keystore
 * EC P-256 private key and posts the result back to the server.
 */
public class FingerprintConfirmActivity extends Activity {
    public static final String EXTRA_REQUEST_ID = "request_id";
    public static final String EXTRA_CHALLENGE = "challenge";
    public static final String EXTRA_REASON = "reason";
    public static final String EXTRA_ACTION_NAME = "action_name";

    private String requestId = "";
    private String challenge = "";
    private TextView statusTv;

    @Override
    protected void onCreate(Bundle savedInstanceState) {
        super.onCreate(savedInstanceState);
        requestId = getIntent().getStringExtra(EXTRA_REQUEST_ID);
        challenge = getIntent().getStringExtra(EXTRA_CHALLENGE);
        String reason = getIntent().getStringExtra(EXTRA_REASON);
        String actionName = getIntent().getStringExtra(EXTRA_ACTION_NAME);
        if (requestId == null) requestId = "";
        if (challenge == null) challenge = "";
        if (reason == null || reason.isEmpty()) reason = "Confirmação biométrica solicitada pelo Jarvis PC.";

        LinearLayout root = new LinearLayout(this);
        root.setOrientation(LinearLayout.VERTICAL);
        root.setGravity(Gravity.CENTER);
        root.setBackgroundColor(0xFF07090F);
        root.setPadding(52, 60, 52, 60);

        TextView badge = new TextView(this);
        badge.setText("CONFIRMAÇÃO DECISIVA · JARVIS PC");
        badge.setTextColor(0xFF38BDF8);
        badge.setTextSize(12f);
        badge.setTypeface(Typeface.DEFAULT_BOLD);
        badge.setGravity(Gravity.CENTER);
        root.addView(badge);

        TextView title = new TextView(this);
        title.setText("Impressão Digital Necessária");
        title.setTextColor(0xFFF1F5F9);
        title.setTextSize(22f);
        title.setTypeface(Typeface.DEFAULT_BOLD);
        title.setGravity(Gravity.CENTER);
        title.setPadding(0, 14, 0, 12);
        root.addView(title);

        if (actionName != null && !actionName.isEmpty()) {
            TextView act = new TextView(this);
            act.setText("Ação: " + actionName);
            act.setTextColor(0xFFE2E8F0);
            act.setTextSize(14f);
            act.setGravity(Gravity.CENTER);
            act.setPadding(0, 0, 0, 8);
            root.addView(act);
        }

        TextView desc = new TextView(this);
        desc.setText(reason);
        desc.setTextColor(0xFF94A3B8);
        desc.setTextSize(14f);
        desc.setGravity(Gravity.CENTER);
        desc.setPadding(0, 0, 0, 26);
        root.addView(desc);

        statusTv = new TextView(this);
        statusTv.setText("");
        statusTv.setTextColor(0xFFCBD5E1);
        statusTv.setGravity(Gravity.CENTER);
        statusTv.setPadding(0, 0, 0, 18);
        root.addView(statusTv);

        Button approveBtn = makeBtn("Confirmar com Impressão Digital", 0xFF0284C7, 0xFFFFFFFF);
        approveBtn.setOnClickListener(v -> startBiometricSign());
        root.addView(approveBtn);

        Button denyBtn = makeBtn("Recusar", 0xFF1E293B, 0xFFF87171);
        denyBtn.setOnClickListener(v -> sendDecision(false, ""));
        root.addView(denyBtn);

        setContentView(root);
        startBiometricSign();
    }

    private void startBiometricSign() {
        if (Build.VERSION.SDK_INT < Build.VERSION_CODES.P) {
            statusTv.setText("Biometria nativa requer Android 9+.");
            return;
        }
        try {
            KeyStore ks = KeyStore.getInstance("AndroidKeyStore");
            ks.load(null);
            PrivateKey priv = (PrivateKey) ks.getKey(CreatorSetupActivity.BIOMETRIC_KEY_ALIAS, null);
            if (priv == null) {
                statusTv.setText("Chave biométrica não cadastrada. Refaça o cadastro inicial.");
                return;
            }
            final Signature sig = Signature.getInstance("SHA256withECDSA");
            sig.initSign(priv);

            BiometricPrompt prompt = new BiometricPrompt.Builder(this)
                    .setTitle("Aprovar Ação no Jarvis PC")
                    .setSubtitle("Verificação de Criador")
                    .setNegativeButton("Cancelar", getMainExecutor(),
                            (d, w) -> statusTv.setText("Aguardando confirmação."))
                    .build();

            prompt.authenticate(new BiometricPrompt.CryptoObject(sig), new CancellationSignal(),
                    getMainExecutor(), new BiometricPrompt.AuthenticationCallback() {
                        @Override
                        public void onAuthenticationSucceeded(BiometricPrompt.AuthenticationResult result) {
                            try {
                                Signature s = result.getCryptoObject().getSignature();
                                s.update(challenge.getBytes(StandardCharsets.UTF_8));
                                String b64 = Base64.encodeToString(s.sign(), Base64.NO_WRAP);
                                sendDecision(true, b64);
                            } catch (Exception e) {
                                statusTv.setText("Falha ao assinar desafio: " + e.getMessage());
                            }
                        }

                        @Override
                        public void onAuthenticationError(int errorCode, CharSequence errString) {
                            statusTv.setText("Erro: " + errString);
                        }
                    });
        } catch (Exception e) {
            statusTv.setText("Erro biométrico: " + e.getMessage());
        }
    }

    private void sendDecision(final boolean approved, final String signatureB64) {
        statusTv.setText(approved ? "Enviando aprovação ao PC..." : "Enviando recusa ao PC...");
        final SharedPreferences prefs = getSharedPreferences(CreatorSetupActivity.PREFS, MODE_PRIVATE);
        final String baseUrl = prefs.getString(CreatorSetupActivity.KEY_SERVER_BASE, "").trim();
        final String pairingKey = prefs.getString(CreatorSetupActivity.KEY_PAIRING_KEY, "").trim();

        if (baseUrl.isEmpty()) {
            statusTv.setText("Endereço do Jarvis PC não configurado.");
            return;
        }
        new Thread(() -> {
            boolean ok = false;
            HttpURLConnection conn = null;
            try {
                JSONObject body = new JSONObject();
                body.put("request_id", requestId);
                body.put("approved", approved);
                body.put("signature_b64", signatureB64);

                URL url = new URL(baseUrl + "/api/creator/verify-fingerprint/respond");
                conn = (HttpURLConnection) url.openConnection();
                conn.setRequestMethod("POST");
                conn.setConnectTimeout(10000);
                conn.setReadTimeout(12000);
                conn.setDoOutput(true);
                conn.setRequestProperty("Content-Type", "application/json; charset=UTF-8");
                if (!pairingKey.isEmpty()) conn.setRequestProperty("X-Jarvis-Phone", pairingKey);
                byte[] bytes = body.toString().getBytes(StandardCharsets.UTF_8);
                try (OutputStream os = conn.getOutputStream()) {
                    os.write(bytes);
                }
                int code = conn.getResponseCode();
                ok = code >= 200 && code < 300;
            } catch (Exception ignored) {
            } finally {
                if (conn != null) conn.disconnect();
            }
            final boolean sentOk = ok;
            runOnUiThread(() -> {
                if (sentOk) {
                    Toast.makeText(this, approved ? "Ação aprovada!" : "Ação recusada.", Toast.LENGTH_SHORT).show();
                    finish();
                } else {
                    statusTv.setText("Falha ao enviar resposta ao Jarvis PC.");
                }
            });
        }).start();
    }

    private Button makeBtn(String label, int bgColor, int fgColor) {
        Button b = new Button(this);
        b.setText(label);
        b.setAllCaps(false);
        b.setTextColor(fgColor);
        GradientDrawable bg = new GradientDrawable();
        bg.setColor(bgColor);
        bg.setCornerRadius(16f);
        b.setBackground(bg);
        LinearLayout.LayoutParams lp = new LinearLayout.LayoutParams(
                ViewGroup.LayoutParams.MATCH_PARENT, ViewGroup.LayoutParams.WRAP_CONTENT);
        lp.setMargins(0, 10, 0, 10);
        b.setLayoutParams(lp);
        return b;
    }
}
