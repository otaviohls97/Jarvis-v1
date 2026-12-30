package com.jarvis.companion;

import android.app.Notification;
import android.content.SharedPreferences;
import android.content.pm.ApplicationInfo;
import android.content.pm.PackageManager;
import android.os.Bundle;
import android.service.notification.NotificationListenerService;
import android.service.notification.StatusBarNotification;

import org.json.JSONArray;
import org.json.JSONObject;

import java.text.SimpleDateFormat;
import java.util.Date;
import java.util.Locale;
import java.util.regex.Pattern;

/**
 * Official Android NotificationListenerService allowing Jarvis (with explicit
 * user permission in system Settings) to read notifications from other apps and
 * integrate non-sensitive context into its local and PC-synced memory.
 */
public class JarvisNotificationListener extends NotificationListenerService {
    public static final String PREFS = "jarvis_notifications";
    public static final String KEY_LIST = "recent_json";
    private static final int MAX_ITEMS = 80;

    private static final Pattern[] SECRET_PATTERNS = new Pattern[]{
            Pattern.compile("\\b(?:sk|pk|AIza|ghp|gho|xoxb|xoxp)[-_A-Za-z0-9]{12,}\\b"),
            Pattern.compile("\\b(?:\\d[ -]*?){13,19}\\b"),
            Pattern.compile("\\b(?:senha|password|pin|cvv|otp|c[oó]digo\\s+(?:de\\s+)?(?:verifica[cç][aã]o|seguran[cç]a|acesso))\\s*[:=]?\\s*\\S{3,}", Pattern.CASE_INSENSITIVE),
            Pattern.compile("\\b\\d{6}\\b")
    };

    private static boolean containsSecret(String text) {
        if (text == null || text.isEmpty()) return false;
        for (Pattern p : SECRET_PATTERNS) {
            if (p.matcher(text).find()) return true;
        }
        return false;
    }

    private String resolveAppName(String pkg) {
        try {
            PackageManager pm = getPackageManager();
            ApplicationInfo ai = pm.getApplicationInfo(pkg, 0);
            return String.valueOf(pm.getApplicationLabel(ai));
        } catch (Exception e) {
            return pkg;
        }
    }

    @Override
    public void onNotificationPosted(StatusBarNotification sbn) {
        if (sbn == null) return;
        String pkg = sbn.getPackageName();
        if (pkg == null || pkg.equals(getPackageName())) return;
        Notification n = sbn.getNotification();
        if (n == null || n.extras == null) return;
        // Skip ongoing silent system bars (media progress, VPN icons, etc.)
        if ((n.flags & Notification.FLAG_ONGOING_EVENT) != 0) return;

        Bundle extras = n.extras;
        String title = String.valueOf(extras.getCharSequence(Notification.EXTRA_TITLE, "")).trim();
        String text = String.valueOf(extras.getCharSequence(Notification.EXTRA_TEXT, "")).trim();
        if (title.isEmpty() && text.isEmpty()) return;

        String combined = (title + " " + text).trim();
        if (containsSecret(combined)) return;

        try {
            SharedPreferences sp = getSharedPreferences(PREFS, MODE_PRIVATE);
            JSONArray arr;
            try {
                arr = new JSONArray(sp.getString(KEY_LIST, "[]"));
            } catch (Exception e) {
                arr = new JSONArray();
            }

            String id = pkg + ":" + sbn.getPostTime();
            if (arr.length() > 0) {
                JSONObject first = arr.optJSONObject(0);
                if (first != null && title.equals(first.optString("title"))
                        && text.equals(first.optString("text"))
                        && pkg.equals(first.optString("package"))) {
                    return;
                }
            }

            SimpleDateFormat fmt = new SimpleDateFormat("yyyy-MM-dd'T'HH:mm:ss", Locale.US);
            JSONObject item = new JSONObject();
            item.put("id", id);
            item.put("package", pkg);
            item.put("app", resolveAppName(pkg));
            item.put("title", title.length() > 100 ? title.substring(0, 100) : title);
            item.put("text", text.length() > 240 ? text.substring(0, 240) : text);
            item.put("timestamp", fmt.format(new Date(sbn.getPostTime())));

            JSONArray next = new JSONArray();
            next.put(item);
            for (int i = 0; i < arr.length() && next.length() < MAX_ITEMS; i++) {
                next.put(arr.get(i));
            }
            sp.edit().putString(KEY_LIST, next.toString()).apply();
        } catch (Exception ignored) {
        }
    }
}
