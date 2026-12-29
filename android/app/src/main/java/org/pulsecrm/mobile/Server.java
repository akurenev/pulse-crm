package org.pulsecrm.mobile;

import java.net.URI;
import java.util.Locale;

/** Use one canonical HTTPS origin, including the effective port, throughout the app. */
final class Server {
    final String origin;

    private Server(String origin) {
        this.origin = origin;
    }

    static Server parse(String input) {
        String value = input.trim();
        URI uri = httpsUri(value.contains("://") ? value : "https://" + value);
        if (uri == null || uri.getRawQuery() != null || uri.getRawFragment() != null) return null;
        String path = uri.getRawPath();
        if (!path.isEmpty() && !"/".equals(path) && !"/mail".equals(path)) return null;
        return new Server(origin(uri));
    }

    boolean accepts(String url) {
        URI uri = httpsUri(url);
        return uri != null && origin.equals(origin(uri));
    }

    /** Only the authenticated AppShell provides another way to reach connection settings. */
    boolean isWorkspacePage(String url) {
        URI uri = httpsUri(url);
        if (uri == null || !origin.equals(origin(uri))) return false;
        String path = uri.getRawPath();
        if (path.length() > 1 && path.endsWith("/")) path = path.substring(0, path.length() - 1);
        return switch (path) {
            case "", "/", "/deals", "/contacts", "/tasks", "/mail", "/activity", "/settings",
                    "/more", "/dialogs", "/support" -> true;
            default -> false;
        };
    }

    private static String origin(URI uri) {
        int port = uri.getPort();
        return "https://" + uri.getHost().toLowerCase(Locale.ROOT)
                + (port == -1 || port == 443 ? "" : ":" + port);
    }

    static URI httpsUri(String value) {
        if (value == null) return null;
        try {
            URI uri = URI.create(value);
            if (!"https".equalsIgnoreCase(uri.getScheme()) || uri.getRawUserInfo() != null
                    || uri.getPort() == 0 || uri.getPort() > 65535 || uri.getHost() == null
                    || uri.getRawAuthority().endsWith(":") || uri.getHost().endsWith(".")) return null;
            return uri;
        } catch (IllegalArgumentException e) {
            return null;
        }
    }

    static String filename(String name) {
        String cleaned = name.replaceAll("[/\\\\:\\p{Cc}\\p{Cf}]", "_").replaceFirst("^[. ]+", "").trim();
        return cleaned.isEmpty() ? "attachment" : cleaned;
    }
}
