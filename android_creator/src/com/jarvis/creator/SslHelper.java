package com.jarvis.creator;

import android.annotation.SuppressLint;

import java.net.HttpURLConnection;
import java.net.URL;
import java.security.SecureRandom;
import java.security.cert.X509Certificate;
import java.util.Locale;

import javax.net.ssl.HttpsURLConnection;
import javax.net.ssl.SSLContext;
import javax.net.ssl.SSLSocketFactory;
import javax.net.ssl.TrustManager;
import javax.net.ssl.X509TrustManager;

/**
 * Allows connecting to the Jarvis PC server's self-signed HTTPS certificate
 * ONLY for private LAN / loopback hosts (192.168.*, 10.*, 172.16-31.*,
 * 127.0.0.1, localhost, *.local), while preserving strict system TLS
 * verification for all public domains (Tailscale, Cloudflare, Google, etc.).
 */
public final class SslHelper {
    private static volatile SSLSocketFactory lanFactory;

    private SslHelper() {}

    public static boolean isPrivateLanHost(String rawHost) {
        if (rawHost == null) return false;
        String h = rawHost.trim().toLowerCase(Locale.ROOT);
        if (h.startsWith("[") && h.endsWith("]")) {
            h = h.substring(1, h.length() - 1);
        }
        if (h.equals("localhost") || h.equals("127.0.0.1") || h.equals("::1") || h.endsWith(".local")) {
            return true;
        }
        if (h.startsWith("192.168.") || h.startsWith("10.")) {
            return true;
        }
        if (h.startsWith("172.")) {
            String[] parts = h.split("\\.");
            if (parts.length == 4) {
                try {
                    int second = Integer.parseInt(parts[1]);
                    return second >= 16 && second <= 31;
                } catch (NumberFormatException ignored) {
                }
            }
        }
        return false;
    }

    @SuppressLint({"CustomX509TrustManager", "TrustAllX509TrustManager"})
    private static synchronized SSLSocketFactory getLanSocketFactory() throws Exception {
        if (lanFactory != null) return lanFactory;
        TrustManager[] tm = new TrustManager[]{
            new X509TrustManager() {
                @Override public void checkClientTrusted(X509Certificate[] chain, String authType) {}
                @Override public void checkServerTrusted(X509Certificate[] chain, String authType) {}
                @Override public X509Certificate[] getAcceptedIssuers() { return new X509Certificate[0]; }
            }
        };
        SSLContext sc = SSLContext.getInstance("TLS");
        sc.init(null, tm, new SecureRandom());
        lanFactory = sc.getSocketFactory();
        return lanFactory;
    }

    public static HttpURLConnection openConnection(URL url) throws Exception {
        HttpURLConnection conn = (HttpURLConnection) url.openConnection();
        if (conn instanceof HttpsURLConnection && isPrivateLanHost(url.getHost())) {
            HttpsURLConnection hconn = (HttpsURLConnection) conn;
            hconn.setSSLSocketFactory(getLanSocketFactory());
            hconn.setHostnameVerifier((hostname, session) -> isPrivateLanHost(hostname));
        }
        return conn;
    }

    public static String normalizeServerBase(String raw) {
        String u = raw == null ? "" : raw.trim();
        if (u.isEmpty()) return "";
        if (!u.startsWith("http://") && !u.startsWith("https://")) {
            // Bare host/IP: use https for :8001 or public domains, http for :8000
            if (u.contains(":8000")) {
                u = "http://" + u;
            } else {
                u = "https://" + u;
            }
        }
        int phoneIdx = u.indexOf("/phone");
        if (phoneIdx > 0) u = u.substring(0, phoneIdx);
        while (u.endsWith("/")) u = u.substring(0, u.length() - 1);
        return u;
    }
}
