package com.jarvis.companion;

import android.accessibilityservice.AccessibilityService;
import android.content.Context;
import android.content.SharedPreferences;
import android.os.Bundle;
import android.view.accessibility.AccessibilityEvent;
import android.view.accessibility.AccessibilityNodeInfo;

import org.json.JSONArray;
import org.json.JSONObject;

import java.text.SimpleDateFormat;
import java.util.Date;
import java.util.List;
import java.util.Locale;
import java.util.regex.Pattern;

/**
 * Real-time screen reader, navigation path learner, and UI automation service
 * for Jarvis Creator.
 *
 * - Reads current window text safely (filters passwords, cards, and OTP codes).
 * - Learns user navigation paths across apps (click/window transitions) and
 *   persists them to SharedPreferences("jarvis_paths") for PC memory sync.
 * - Executes navigation commands (clickByText, typeText, scroll, back, home).
 */
public class JarvisAccessibilityService extends AccessibilityService {
    public static final String PREFS_PATHS = "jarvis_paths";
    public static final String KEY_PATHS = "learned_paths";
    public static final String KEY_LAST_SCREEN = "last_screen_json";
    private static final int MAX_PATHS = 200;

    private static volatile JarvisAccessibilityService instance;
    private static final Pattern SECRET_PATTERN = Pattern.compile(
            "(?i)(senha|password|pin\\b|cvv|otp|código de verificação|\\b\\d{4}[ -]?\\d{4}[ -]?\\d{4}[ -]?\\d{4}\\b)"
    );

    public static JarvisAccessibilityService getInstance() {
        return instance;
    }

    public static boolean isConnected() {
        return instance != null;
    }

    @Override
    protected void onServiceConnected() {
        super.onServiceConnected();
        instance = this;
    }

    @Override
    public void onAccessibilityEvent(AccessibilityEvent event) {
        if (event == null) return;
        int type = event.getEventType();
        String pkg = event.getPackageName() == null ? "" : event.getPackageName().toString();
        if (pkg.isEmpty() || pkg.equals(getPackageName())) return;

        try {
            if (type == AccessibilityEvent.TYPE_VIEW_CLICKED) {
                CharSequence txt = event.getText() != null && !event.getText().isEmpty()
                        ? event.getText().get(0) : event.getContentDescription();
                String label = txt == null ? "" : txt.toString().trim();
                if (!label.isEmpty() && !isSensitive(label)) {
                    recordPath(pkg, "click", label, event.getClassName() == null ? "" : event.getClassName().toString());
                }
            } else if (type == AccessibilityEvent.TYPE_WINDOW_STATE_CHANGED) {
                String cls = event.getClassName() == null ? "" : event.getClassName().toString();
                recordPath(pkg, "open_screen", cls, cls);
            }
            if (type == AccessibilityEvent.TYPE_WINDOW_STATE_CHANGED
                    || type == AccessibilityEvent.TYPE_VIEW_CLICKED) {
                String snapshot = readScreenJson();
                getSharedPreferences(PREFS_PATHS, Context.MODE_PRIVATE)
                        .edit()
                        .putString(KEY_LAST_SCREEN, snapshot)
                        .apply();
            }
        } catch (Exception ignored) {
        }
    }

    @Override
    public void onInterrupt() {}

    @Override
    public void onDestroy() {
        if (instance == this) instance = null;
        super.onDestroy();
    }

    private static boolean isSensitive(String text) {
        return text != null && SECRET_PATTERN.matcher(text).find();
    }

    private void recordPath(String appPkg, String action, String target, String screen) {
        try {
            SharedPreferences sp = getSharedPreferences(PREFS_PATHS, Context.MODE_PRIVATE);
            JSONArray arr = new JSONArray(sp.getString(KEY_PATHS, "[]"));
            JSONObject item = new JSONObject();
            String ts = new SimpleDateFormat("yyyy-MM-dd'T'HH:mm:ss", Locale.US).format(new Date());
            item.put("id", "pth_" + System.currentTimeMillis());
            item.put("app", appPkg);
            item.put("action", action);
            item.put("target", target.length() > 140 ? target.substring(0, 140) : target);
            item.put("screen", screen.length() > 120 ? screen.substring(0, 120) : screen);
            item.put("timestamp", ts);

            JSONArray out = new JSONArray();
            out.put(item);
            for (int i = 0; i < arr.length() && out.length() < MAX_PATHS; i++) {
                out.put(arr.get(i));
            }
            sp.edit().putString(KEY_PATHS, out.toString()).apply();
        } catch (Exception ignored) {
        }
    }

    public String readScreenJson() {
        JSONObject out = new JSONObject();
        JSONArray texts = new JSONArray();
        try {
            AccessibilityNodeInfo root = getRootInActiveWindow();
            if (root == null) {
                out.put("ok", false);
                out.put("texts", texts);
                return out.toString();
            }
            out.put("ok", true);
            out.put("app", root.getPackageName() == null ? "" : root.getPackageName().toString());
            collectTexts(root, texts, 0);
            out.put("texts", texts);
        } catch (Exception e) {
            try {
                out.put("ok", false);
                out.put("error", e.getMessage());
            } catch (Exception ignored) {}
        }
        return out.toString();
    }

    private void collectTexts(AccessibilityNodeInfo node, JSONArray out, int depth) {
        if (node == null || depth > 14 || out.length() >= 80) return;
        if (node.isPassword()) return; // never leak password fields
        CharSequence t = node.getText();
        CharSequence d = node.getContentDescription();
        String val = (t != null && t.length() > 0) ? t.toString().trim()
                : (d != null ? d.toString().trim() : "");
        if (!val.isEmpty() && !isSensitive(val)) {
            out.put(val.length() > 140 ? val.substring(0, 140) : val);
        }
        int count = node.getChildCount();
        for (int i = 0; i < count; i++) {
            collectTexts(node.getChild(i), out, depth + 1);
        }
    }

    public boolean clickByText(String query) {
        if (query == null || query.trim().isEmpty()) return false;
        AccessibilityNodeInfo root = getRootInActiveWindow();
        if (root == null) return false;
        String lower = query.trim().toLowerCase(Locale.ROOT);
        List<AccessibilityNodeInfo> found = root.findAccessibilityNodeInfosByText(query.trim());
        if (found != null) {
            for (AccessibilityNodeInfo n : found) {
                AccessibilityNodeInfo target = findClickableParent(n);
                if (target != null && target.performAction(AccessibilityNodeInfo.ACTION_CLICK)) {
                    return true;
                }
            }
        }
        return clickByDescRecursive(root, lower, 0);
    }

    private boolean clickByDescRecursive(AccessibilityNodeInfo node, String lower, int depth) {
        if (node == null || depth > 14) return false;
        CharSequence d = node.getContentDescription();
        if (d != null && d.toString().toLowerCase(Locale.ROOT).contains(lower)) {
            AccessibilityNodeInfo target = findClickableParent(node);
            if (target != null && target.performAction(AccessibilityNodeInfo.ACTION_CLICK)) {
                return true;
            }
        }
        for (int i = 0; i < node.getChildCount(); i++) {
            if (clickByDescRecursive(node.getChild(i), lower, depth + 1)) return true;
        }
        return false;
    }

    private AccessibilityNodeInfo findClickableParent(AccessibilityNodeInfo node) {
        AccessibilityNodeInfo cur = node;
        int guard = 0;
        while (cur != null && guard < 6) {
            if (cur.isClickable()) return cur;
            cur = cur.getParent();
            guard++;
        }
        return node;
    }

    public boolean typeText(String text) {
        if (text == null) return false;
        AccessibilityNodeInfo root = getRootInActiveWindow();
        if (root == null) return false;
        AccessibilityNodeInfo focused = root.findFocus(AccessibilityNodeInfo.FOCUS_INPUT);
        if (focused == null) return false;
        Bundle args = new Bundle();
        args.putCharSequence(AccessibilityNodeInfo.ACTION_ARGUMENT_SET_TEXT_CHARSEQUENCE, text);
        return focused.performAction(AccessibilityNodeInfo.ACTION_SET_TEXT, args);
    }

    public boolean scroll(String direction) {
        AccessibilityNodeInfo root = getRootInActiveWindow();
        if (root == null) return false;
        int action = ("up".equalsIgnoreCase(direction) || "cima".equalsIgnoreCase(direction))
                ? AccessibilityNodeInfo.ACTION_SCROLL_BACKWARD
                : AccessibilityNodeInfo.ACTION_SCROLL_FORWARD;
        return scrollRecursive(root, action, 0);
    }

    private boolean scrollRecursive(AccessibilityNodeInfo node, int action, int depth) {
        if (node == null || depth > 12) return false;
        if (node.isScrollable() && node.performAction(action)) return true;
        for (int i = 0; i < node.getChildCount(); i++) {
            if (scrollRecursive(node.getChild(i), action, depth + 1)) return true;
        }
        return false;
    }
}
