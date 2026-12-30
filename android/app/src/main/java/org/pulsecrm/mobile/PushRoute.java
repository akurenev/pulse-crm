package org.pulsecrm.mobile;

import java.util.Arrays;
import java.util.List;
import java.util.regex.Pattern;

final class PushRoute {
    private static final Pattern ID = Pattern.compile(
            "[0-9a-f]{8}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{12}");
    private static final Pattern SEPARATORS = Pattern.compile("[\\p{Z}\\p{C}]+");
    private static final int SUBJECT_LIMIT = 140;

    private PushRoute() {}

    static boolean valid(String kind, String url) {
        if (kind == null || url == null) return false;
        switch (kind) {
            case "mail": return url.equals("/mail");
            case "test":
            case "general": return url.equals("/");
            case "ticket": return matches(url, "/support?ticket=");
            case "topic": return matches(url, "/dialogs?topic=");
            case "deal": return matches(url, "/deals?deal=");
            case "task": return matches(url, "/tasks?task=");
            default: return false;
        }
    }

    private static boolean matches(String url, String prefix) {
        return url.startsWith(prefix) && ID.matcher(url.substring(prefix.length())).matches();
    }

    static boolean bound(String current, String supplied) {
        return current != null && current.matches("[a-f0-9]{32}") && current.equals(supplied);
    }

    // Keep untrusted mail text single-line and free of bidi overrides. Count Unicode
    // code points so a supplementary character at the boundary is never split.
    static String mailSubject(String kind, String value) {
        if (!"mail".equals(kind) || value == null
                || value.codePoints().anyMatch(c -> Character.getType(c) == Character.SURROGATE)) return null;
        String subject = SEPARATORS.matcher(value).replaceAll(" ").trim();
        if (subject.isEmpty()) return null;
        if (subject.codePointCount(0, subject.length()) <= SUBJECT_LIMIT) return subject;
        return subject.substring(0, subject.offsetByCodePoints(0, SUBJECT_LIMIT - 1)).trim() + "…";
    }

    // One delivery may be retried when another phone is offline. Keep only
    // the last 128 opaque tags so even a dismissed alert is not shown twice.
    static String remember(String recent, String tag) {
        if (tag == null || !tag.matches("[a-zA-Z0-9_:.-]{1,96}")) return null;
        if (recent.isEmpty()) return tag;
        List<String> tags = Arrays.asList(recent.split(","));
        if (tags.contains(tag)) return null;
        return tag + "," + String.join(",", tags.subList(0, Math.min(tags.size(), 127)));
    }
}
