package org.pulsecrm.mobile;

import org.junit.Test;

import static org.junit.Assert.*;

public class PushRouteTest {
    @Test public void acceptsOnlyTheMatchingInternalRoute() {
        String id = java.util.UUID.randomUUID().toString();
        assertTrue(PushRoute.valid("mail", "/mail"));
        assertTrue(PushRoute.valid("deal", "/deals?deal=" + id));
        assertTrue(PushRoute.valid("task", "/tasks?task=" + id));
        assertTrue(PushRoute.valid("test", "/"));
        assertTrue(PushRoute.valid("general", "/"));
        assertFalse(PushRoute.valid("mail", "/"));
        assertFalse(PushRoute.valid("mail", "/mail?external"));
        assertFalse(PushRoute.valid("mail", "https://crm.example.com/mail"));
        assertFalse(PushRoute.valid("deal", "/deals?deal=" + id + "#fragment"));
        assertFalse(PushRoute.valid("task", "/deals?deal=" + id));
        assertFalse(PushRoute.valid("test", "//example.com"));
        assertFalse(PushRoute.valid("other", "/"));
        assertFalse(PushRoute.valid(null, null));
    }

    @Test public void rejectsMissingOrStaleBindings() {
        String first = java.util.UUID.randomUUID().toString().replace("-", "");
        String next = java.util.UUID.randomUUID().toString().replace("-", "");
        assertTrue(PushRoute.bound(first, first));
        assertFalse(PushRoute.bound(first, next));
        assertFalse(PushRoute.bound(null, null));
        assertFalse(PushRoute.bound("", ""));
    }

    @Test public void ignoresRetriesAndKeepsBoundedHistory() {
        String recent = "";
        for (int i = 0; i < 130; i++) {
            recent = PushRoute.remember(recent, "notification:" + i);
        }
        assertEquals(128, recent.split(",").length);
        assertNull(PushRoute.remember(recent, "notification:129"));
        assertNull(PushRoute.remember(recent, "notification:2"));
        assertNotNull(PushRoute.remember(recent, "notification:1"));
        assertNull(PushRoute.remember(recent, null));
        assertNull(PushRoute.remember(recent, "injected,tag"));
    }
}
