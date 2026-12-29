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

    @Test public void opensOnlyMatchingTicketAndTopicLinks() {
        String id = java.util.UUID.randomUUID().toString();
        String ticket = "/support?ticket=" + id;
        String topic = "/dialogs?topic=" + id;
        assertTrue(PushRoute.valid("ticket", ticket));
        assertTrue(PushRoute.valid("topic", topic));
        assertFalse(PushRoute.valid("ticket", topic));
        assertFalse(PushRoute.valid("topic", ticket));
        assertFalse(PushRoute.valid("ticket", "https://crm.example.com" + ticket));
        assertFalse(PushRoute.valid("topic", topic + "&topic=" + id));
        assertFalse(PushRoute.valid("ticket", ticket + "#fragment"));
        assertFalse(PushRoute.valid("topic", "/dialogs?topic=demo"));
        assertFalse(PushRoute.valid("ticket", "/support?ticket="));
    }

    @Test public void rejectsMissingOrStaleBindings() {
        String first = java.util.UUID.randomUUID().toString().replace("-", "");
        String next = java.util.UUID.randomUUID().toString().replace("-", "");
        assertTrue(PushRoute.bound(first, first));
        assertFalse(PushRoute.bound(first, next));
        assertFalse(PushRoute.bound(null, null));
        assertFalse(PushRoute.bound("", ""));
    }

    @Test public void subjectIsOptionalAndOnlyForIncomingMail() {
        assertNull(PushRoute.mailSubject("mail", null));
        assertNull(PushRoute.mailSubject("mail", ""));
        assertNull(PushRoute.mailSubject("mail", " \r\n\t\u00a0\u200b\u202e\u2066"));
        assertNull(PushRoute.mailSubject("mail", "Повреждено\ud800"));
        for (String kind : new String[]{"general", "task", "deal", "ticket", "topic", "test", "other", null}) {
            assertNull(PushRoute.mailSubject(kind, "Тема"));
        }
    }

    @Test public void subjectIsOnePlainLineWithoutHiddenControls() {
        assertEquals("Re: План встречи на март", PushRoute.mailSubject("mail",
                " \u202eRe:\tПлан\r\nвстречи\u2028на\u0000\u2066март\u2069 "));
        assertEquals("Цена < 10", PushRoute.mailSubject("mail", "Цена < 10"));
    }

    @Test public void truncatesAfterNormalizationWithoutSplittingASurrogatePair() {
        String prefix = "я".repeat(139);
        assertEquals(prefix + "📨", PushRoute.mailSubject("mail", "  " + prefix + "📨"));
        assertEquals(prefix + "…", PushRoute.mailSubject("mail", prefix + "📨 ещё"));
        String symbols = "📨".repeat(139);
        assertEquals(symbols + "…", PushRoute.mailSubject("mail", symbols + "ещё"));
        assertEquals("a".repeat(138) + "…", PushRoute.mailSubject("mail", "a".repeat(138) + "\r\n хвост"));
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
