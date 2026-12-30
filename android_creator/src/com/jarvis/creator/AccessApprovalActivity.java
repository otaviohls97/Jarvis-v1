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
 * Opened when the Creator taps a notification for a pending Jarvis Companion
 * login request. Allows the Creator to authorize or change the granted level
 * (strictly 1 to 4) or reject, signed with the Creator's fingerprint.
 */
public class AccessApprovalActivity extends Activity {
    public static final String EXTRA_REQUEST_ID = "request_id";
    public static final String EXTRA_CHALLENGE = "challenge";
    public static final String EXTRA_USER_NAME = "user_name";
    public static final String EXTRA_USER_EMAIL = "user_email";
    public static final String EXTRA_REQ_LEVEL = "requested_level";

    private String requestId = "";
    private String challenge = "";
    private int selectedLevel = 1;
    private TextView statusTv;
    private final Button[] levelBtns = new Button[4];

    @Override
    protected void onCreate(Bundle savedInstanceState) {
        super.onCreate(savedInstanceState);
        requestId = getIntent().getStringExtra(EXTRA_REQUEST_ID);
        challenge = getIntent().getStringExtra(EXTRA_CHALLENGE);
        String userName = getIntent().getStringExtra(EXTRA_USER_NAME);
        String userEmail = getIntent().getStringExtra(EXTRA_USER_EMAIL);
        selectedLevel = Math.max(1, Math.min(4, getIntent().getIntExtra(EXTRA_REQ_LEVEL, 1)));
        if (requestId == null) requestId = "";
        if (challenge == null) challenge = "";
        if (userName == null) userName = "Usuário";
        if (userEmail == null) userEmail = "";

        LinearLayout root = new LinearLayout(this);
        root.setOrientation(LinearLayout.VERTICAL);
        root.setGravity(Gravity.CENTER);
        root.setBackgroundColor(0xFF07090F);
        root.setPadding(48, 56, 48, 56);

        TextView badge = new TextView(this);
        badge.setText("SOLICITAÇÃO · JARVIS COMPANION");
        badge.setTextColor(0xFF38BDF8);
        badge.setTextSize(12f);
        badge.setTypeface(Typeface.DEFAULT_BOLD);
        badge.setGravity(Gravity.CENTER);
        root.addView(badge);

        TextView title = new TextView(this);
        title.setText("Autorizar Acesso (Nível 1 a 4)");
        title.setTextColor(0xFFF1F5F9);
        title.setTextSize(21f);
        title.setTypeface(Typeface.DEFAULT_BOLD);
        title.setGravity(Gravity.CENTER);
        title.setPadding(0, 12, 0, 10);
        root.addView(title);

        TextView info = new TextView(this);
        info.setText(userName + (userEmail.isEmpty() ? "" : "\n" + userEmail)
                + "\nSolicitou: Nível " + selectedLevel + "\n(Nível 5 é exclusivo do Jarvis Creator)");
        info.setTextColor(0xFFCBD5E1);
        info.setTextSize(14f);
        info.setGravity(Gravity.CENTER);
        info.setPadding(0, 0, 0, 20);
        root.addView(info);

        LinearLayout row = new LinearLayout(this);
        row.setOrientation(LinearLayout.HORIZONTAL);
        row.setGravity(Gravity.CENTER);
        for (int i = 0; i < 4; i++) {
            final int lv = i + 1;
            Button b = new Button(this);
            b.setText("N" + lv);
            b.setAllCaps(false);
            b.setOnClickListener(v -> {
                selectedLevel = lv;
                refreshLevelButtons();
            });
            LinearLayout.LayoutParams lp = new LinearLayout.LayoutParams(
                    0, ViewGroup.LayoutParams.WRAP_CONTENT, 1f);
            lp.setMargins(6, 0, 6, 16);
            row.addView(b, lp);
            levelBtns[i] = b;
        }
        root.addView(row, new LinearLayout.LayoutParams(
                ViewGroup.LayoutParams.MATCH_PARENT, ViewGroup.LayoutParams.WRAP_CONTENT));
        refreshLevelButtons();

        statusTv = new TextView(this);
        statusTv.setText("Selecione o nível e confirme com sua digital.");
        statusTv.setTextColor(0xFF94A3B8);
        statusTv.setGravity(Gravity.CENTER);
        statusTv.setPadding(0, 6, 0, 18);
        root.addView(statusTv);

        Button approveBtn = makeBtn("Autorizar com Digital", 0xFF0284C7, 0xFFFFFFFF);
        approveBtn.setOnClickListener(v -> signAndSend(true));
        root.addView(approveBtn);

        Button denyBtn = makeBtn("Recusar com Digital", 0xFF1E293B, 0xFFF87171);
        denyBtn.setOnClickListener(v -> signAndSend(false));
        root.addView(denyBtn);

        setContentView(root);
    }

    private void refreshLevelButtons() {
        for (int i = 0; i < 4; i++) {
            boolean active = (i + 1 == selectedLevel);
            GradientDrawable bg = new GradientDrawable();
            bg.setColor(active ? 0xFF0284C7 : 0xFF1E293B);
            bg.setCornerRadius(14f);
            levelBtns[i].setBackground(bg);
            levelBtns[i].setTextColor(active ? 0xFFFFFFFF : 0xFFCBD5E1);
        }
    }

    private void signAndSend(final boolean approved) {
        if (Build.VERSION.SDK_INT < Build.VERSION_CODES.P) {
            statusTv.setText("Biometria nativa requer Android 9+.");
            return;
        }
        try {
            KeyStore ks = KeyStore.getInstance("AndroidKeyStore");
            ks.load(null);
            PrivateKey priv = (PrivateKey) ks.getKey(CreatorSetupActivity.BIOMETRIC_KEY_ALIAS, null);
            if (priv == null) {
                statusTv.setText("Chave biométrica do criador não encontrada.");
                return;
            }
            final Signature sig = Signature.getInstance("SHA256withECDSA");
            sig.initSign(priv);

            BiometricPrompt prompt = new BiometricPrompt.Builder(this)
                    .setTitle(approved ? "Autorizar Nível " + selectedLevel : "Recusar Acesso")
                    .setSubtitle("Jarvis Creator · Decisão Biométrica")
                    .setNegativeButton("Cancelar", getMainExecutor(),
                            (d, w) -> statusTv.setText("Cancelado."))
                    .build();

            prompt.authenticate(new BiometricPrompt.CryptoObject(sig), new CancellationSignal(),
                    getMainExecutor(), new BiometricPrompt.AuthenticationCallback() {
                        @Override
                        public void onAuthenticationSucceeded(BiometricPrompt.AuthenticationResult result) {
                            try {
                                Signature s = result.getCryptoObject().getSignature();
                                s.update(challenge.getBytes(StandardCharsets.UTF_8));
                                String b64 = Base64.encodeToString(s.sign(), Base64.NO_WRAP);
                                postDecision(approved, selectedLevel, b64);
                            } catch (Exception e) {
                                statusTv.setText("Erro ao assinar: " + e.getMessage());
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

    private void postDecision(final boolean approved, final int grantedLevel, final String sigB64) {
        final SharedPreferences prefs = getSharedPreferences(CreatorSetupActivity.PREFS, MODE_PRIVATE);
        final String baseUrl = prefs.getString(CreatorSetupActivity.KEY_SERVER_BASE, "").trim();
        final String pairingKey = prefs.getString(CreatorSetupActivity.KEY_PAIRING_KEY, "").trim();
        if (baseUrl.isEmpty()) {
            statusTv.setText("Endereço do Jarvis PC não configurado.");
            return;
        }
        statusTv.setText("Enviando decisão ao Jarvis PC...");
        new Thread(() -> {
            boolean ok = false;
            HttpURLConnection conn = null;
            try {
                JSONObject body = new JSONObject();
                body.put("request_id", requestId);
                body.put("approved", approved);
                body.put("granted_level", grantedLevel);
                body.put("signature_b64", sigB64);

                URL url = new URL(baseUrl + "/api/creator/access-requests/respond");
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
                    Toast.makeText(this,
                            approved ? "Companion autorizado no Nível " + grantedLevel + "!" : "Acesso recusado.",
                            Toast.LENGTH_LONG).show();
                    finish();
                } else {
                    statusTv.setText("Falha ao enviar decisão ao Jarvis PC.");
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
        lp.setMargins(0, 8, 0, 8);
        b.setLayoutParams(lp);
        return b;
    }
}
