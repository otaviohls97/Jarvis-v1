package com.jarvis.companion;

import android.Manifest;
import android.annotation.SuppressLint;
import android.app.Activity;
import android.app.AlertDialog;
import android.content.DialogInterface;
import android.content.Intent;
import android.content.SharedPreferences;
import android.content.pm.PackageManager;
import android.hardware.biometrics.BiometricPrompt;
import android.net.Uri;
import android.os.Build;
import android.os.Bundle;
import android.os.CancellationSignal;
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

import org.json.JSONObject;

import java.nio.charset.StandardCharsets;
import java.security.KeyPair;
import java.security.KeyPairGenerator;
import java.security.KeyStore;
import java.security.PrivateKey;
import java.security.PublicKey;
import java.security.Signature;
import java.security.spec.ECGenParameterSpec;
import java.util.ArrayList;
import java.util.List;

public class MainActivity extends Activity {
    private static final String PREFS = "jarvis_companion";
    private static final String KEY_SERVER_URL = "server_url";
    private static final String BIOMETRIC_KEY_ALIAS = "jarvis_biometric_key";
    private static final String KEYSTORE_PROVIDER = "AndroidKeyStore";
    private static final int REQ_PERMS = 1001;
    private static final int REQ_FILE_CHOOSER = 1002;
    private static final String LAUNCHER_URL = "file:///android_asset/launcher.html";

    private WebView webView;
    private ValueCallback<Uri[]> fileCallback;
    private SharedPreferences prefs;

    @SuppressLint({"SetJavaScriptEnabled", "AddJavascriptInterface"})
    @Override
    protected void onCreate(Bundle savedInstanceState) {
        super.onCreate(savedInstanceState);
        prefs = getSharedPreferences(PREFS, MODE_PRIVATE);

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

        String saved = prefs.getString(KEY_SERVER_URL, "").trim();
        if (saved.isEmpty()) {
            webView.loadUrl(LAUNCHER_URL);
        } else {
            webView.loadUrl(saved);
        }
    }

    private void requestRuntimePermissions() {
        String[] wanted = {
                Manifest.permission.CAMERA,
                Manifest.permission.RECORD_AUDIO
        };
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
    }
}
