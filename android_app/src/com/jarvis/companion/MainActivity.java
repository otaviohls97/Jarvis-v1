package com.jarvis.companion;

import android.Manifest;
import android.annotation.SuppressLint;
import android.app.Activity;
import android.app.AlertDialog;
import android.content.Intent;
import android.content.SharedPreferences;
import android.content.pm.PackageManager;
import android.net.Uri;
import android.os.Bundle;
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

import java.util.ArrayList;
import java.util.List;

public class MainActivity extends Activity {
    private static final String PREFS = "jarvis_companion";
    private static final String KEY_SERVER_URL = "server_url";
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
    }
}
