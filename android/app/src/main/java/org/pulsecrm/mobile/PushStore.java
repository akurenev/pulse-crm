package org.pulsecrm.mobile;

import android.app.NotificationChannel;
import android.app.NotificationManager;
import android.content.Context;
import android.content.SharedPreferences;

import com.google.firebase.FirebaseApp;
import com.google.firebase.FirebaseOptions;
import com.google.firebase.messaging.FirebaseMessaging;

import org.json.JSONException;
import org.json.JSONObject;

/** Only public Firebase client options and an opt-in binding survive process death. */
final class PushStore {
    static final String CHANNEL = "pulse_events";
    private PushStore() {}

    static SharedPreferences prefs(Context context) {
        return context.getSharedPreferences("pulse_notifications", Context.MODE_PRIVATE);
    }

    static void channel(Context context) {
        context.getSystemService(NotificationManager.class).createNotificationChannel(
                new NotificationChannel(CHANNEL, context.getString(R.string.push_channel),
                        NotificationManager.IMPORTANCE_DEFAULT));
    }

    static boolean allowed(Context context) {
        NotificationManager manager = context.getSystemService(NotificationManager.class);
        NotificationChannel channel = manager.getNotificationChannel(CHANNEL);
        return manager.areNotificationsEnabled()
                && (channel == null || channel.getImportance() != NotificationManager.IMPORTANCE_NONE);
    }

    static FirebaseOptions options(JSONObject client) throws JSONException {
        return new FirebaseOptions.Builder()
                .setApplicationId(client.getString("app_id"))
                .setProjectId(client.getString("project_id"))
                .setGcmSenderId(client.getString("sender_id"))
                .setApiKey(client.getString("api_key"))
                .build();
    }

    static boolean initialize(Context context, FirebaseOptions options) {
        FirebaseApp app;
        try {
            app = FirebaseApp.getInstance();
        } catch (IllegalStateException absent) {
            app = FirebaseApp.initializeApp(context.getApplicationContext(), options);
        }
        // Never give a newly selected CRM the token from another Firebase app.
        return app.getOptions().equals(options);
    }

    static void disable(Context context) {
        disable(context, null);
    }

    static synchronized void disable(Context context, String removal) {
        SharedPreferences state = prefs(context);
        SharedPreferences.Editor edit = state.edit().clear();
        if (removal != null) {
            // Keep only the scoped identifier for retrying DELETE after a network failure.
            edit.putString("removal", removal).putString("owner", state.getString("owner", null))
                    .putString("origin", state.getString("origin", null));
        }
        edit.apply();
        context.getSystemService(NotificationManager.class).cancelAll();
        try {
            FirebaseMessaging.getInstance().setAutoInitEnabled(false);
        } catch (IllegalStateException ignored) {
            // The user may never have opted in.
        }
    }
}
