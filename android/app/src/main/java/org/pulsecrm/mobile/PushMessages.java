package org.pulsecrm.mobile;

import android.annotation.SuppressLint;
import android.app.NotificationManager;
import android.app.PendingIntent;
import android.content.Context;
import android.content.Intent;
import android.content.SharedPreferences;
import android.graphics.Color;

import androidx.core.app.NotificationCompat;

import com.google.firebase.messaging.FirebaseMessagingService;
import com.google.firebase.messaging.RemoteMessage;

import java.util.Map;

public final class PushMessages extends FirebaseMessagingService {
    static final String OPEN = "org.pulsecrm.mobile.OPEN_PUSH";
    static final String TOKEN = "org.pulsecrm.mobile.NEW_TOKEN";

    @Override public void onNewToken(String token) {
        // The authenticated web client re-reads the token on this signal or next launch.
        sendBroadcast(new Intent(TOKEN).setPackage(getPackageName()));
    }

    @Override public void onMessageReceived(RemoteMessage message) {
        show(this, message.getFrom(), message.getData());
    }

    private static int text(String kind) {
        switch (kind) {
            case "mail": return R.string.push_mail;
            case "task": return R.string.push_task;
            case "deal": return R.string.push_deal;
            case "ticket": return R.string.push_ticket;
            case "topic": return R.string.push_topic;
            case "test": return R.string.push_test;
            default: return R.string.push_general;
        }
    }

    private static NotificationCompat.Builder generic(Context context, String kind) {
        return new NotificationCompat.Builder(context, PushStore.CHANNEL)
                .setSmallIcon(R.drawable.ic_notification)
                .setColor(Color.rgb(79, 70, 245))
                .setContentTitle(context.getString(R.string.app_name))
                .setContentText(context.getString(text(kind)));
    }

    @SuppressLint("MissingPermission") // areNotificationsEnabled plus a permission-race guard below.
    static void show(Context context, String sender, Map<String,String> data) {
        String kind = data.get("kind"), url = data.get("url"), tag = data.get("tag");
        if (sender == null || !PushRoute.valid(kind, url)) return;
        synchronized (PushStore.class) {
            SharedPreferences prefs = PushStore.prefs(context);
            String binding = prefs.getString("binding", null);
            if (!PushRoute.bound(binding, data.get("binding"))
                    || !sender.equals(prefs.getString("sender_id", null))
                    || !PushStore.allowed(context)) return;
            String recent = PushRoute.remember(prefs.getString("recent", ""), tag);
            if (recent == null) return;
            PushStore.channel(context);
            Intent open = new Intent(context, MainActivity.class).setAction(OPEN)
                    .setFlags(Intent.FLAG_ACTIVITY_CLEAR_TOP | Intent.FLAG_ACTIVITY_SINGLE_TOP)
                    .putExtra("kind", kind).putExtra("url", url)
                    .putExtra("binding", binding).putExtra("tag", tag);
            PendingIntent tap = PendingIntent.getActivity(context, tag.hashCode(), open,
                    PendingIntent.FLAG_IMMUTABLE | PendingIntent.FLAG_UPDATE_CURRENT);
            NotificationCompat.Builder notification = generic(context, kind)
                    .setVisibility(NotificationCompat.VISIBILITY_PRIVATE)
                    .setOnlyAlertOnce(true)
                    .setContentIntent(tap);
            String subject = PushRoute.mailSubject(kind, data.get("mail_subject"));
            if (subject != null) {
                // The lock-screen fallback is independent of the private text and style.
                notification.setPublicVersion(generic(context, kind).build())
                        .setContentTitle(context.getString(R.string.push_mail_title))
                        .setContentText(subject)
                        .setStyle(new NotificationCompat.BigTextStyle().bigText(subject));
            }
            try {
                context.getSystemService(NotificationManager.class).notify(tag, 1, notification.build());
                prefs.edit().putString("recent", recent).apply();
            } catch (SecurityException ignored) {
                // Notification permission can be revoked between check and post.
            }
        }
    }
}
