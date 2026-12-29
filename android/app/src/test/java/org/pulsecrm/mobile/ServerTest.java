package org.pulsecrm.mobile;

import static org.junit.Assert.*;

import org.junit.Test;

public class ServerTest {
    @Test public void normalizesOnlyHttpsAndMailRoute() {
        assertEquals("https://crm.example.com", Server.parse(" crm.EXAMPLE.com ").origin);
        assertEquals("https://crm.example.com", Server.parse("https://crm.example.com:443/mail").origin);
        assertEquals("https://crm.example.com:8443", Server.parse("crm.example.com:8443/").origin);
    }

    @Test public void rejectsAmbiguousAddressesAndSecrets() {
        for (String address : new String[]{
                "", "//example.com", "http://example.com", "file:///example", "about:blank",
                "https://name@example.com", "https://crm.example.com:65536", "crm.example.com:",
                "crm.example.com:0", "crm.example.com:port", "https://crm.example.com.",
                "https://crm.example.com\\@example.net", "https://crm.example.com/path",
                "https://crm.example.com?key=value", "crm.example.com/#section"
        }) assertNull(address, Server.parse(address));
    }

    @Test public void requiresExactOriginForNavigation() {
        Server crm = Server.parse("https://crm.example.com");
        assertTrue(crm.accepts("https://crm.example.com:443/mail?view=list"));
        assertTrue(crm.accepts("https://crm.example.com/api/v1/auth/me"));
        assertFalse(crm.accepts(null));
        assertFalse(crm.accepts("http://crm.example.com"));
        assertFalse(crm.accepts("https://crm.example.com:8443/mail"));
        assertFalse(crm.accepts("https://crm.example.com.example.org/"));
        assertFalse(crm.accepts("https://crm.example.com@example.org/"));
        assertFalse(crm.accepts("content://crm.example.com/"));
        assertFalse(crm.accepts("javascript:void(0)"));
    }

    @Test public void keepsDownloadNamesLocal() {
        assertEquals("Отчёт за июль.pdf", Server.filename("Отчёт за июль.pdf"));
        assertEquals("_archive_document.txt", Server.filename("../archive\\document.txt"));
        assertEquals("attachment", Server.filename("..."));
    }

    @Test public void onlyWorkspacePagesCanReplaceNativeAddressBar() {
        Server crm = Server.parse("https://crm.example.com");
        for (String path : new String[]{"", "/", "/mail", "/deals?deal=demo", "/tasks?task=demo",
                "/contacts/", "/settings", "/activity", "/more", "/dialogs?topic=demo", "/support?ticket=demo"}) {
            assertTrue(path, crm.isWorkspacePage(crm.origin + path));
        }
        for (String path : new String[]{"/login", "/login?from=/mail", "/mcp/consent",
                "/accept-invitation", "/api/v1/auth/me", "/mail/../login", "/mail%2Flogin"}) {
            assertFalse(path, crm.isWorkspacePage(crm.origin + path));
        }
        assertFalse(crm.isWorkspacePage(null));
        assertFalse(crm.isWorkspacePage("https://crm.example.org/mail"));
        assertFalse(crm.isWorkspacePage("https://crm.example.org/support?ticket=demo"));
        assertFalse(crm.isWorkspacePage("https://crm.example.com:8443/mail"));
        assertFalse(crm.isWorkspacePage("http://crm.example.com/mail"));
    }
}
