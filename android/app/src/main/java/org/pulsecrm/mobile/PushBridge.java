package org.pulsecrm.mobile;

import android.Manifest;
import android.app.NotificationManager;
import android.content.Intent;
import android.content.SharedPreferences;
import android.os.Build;
import android.provider.Settings;
import android.webkit.WebView;

import androidx.activity.ComponentActivity;
import androidx.activity.result.ActivityResultLauncher;
import androidx.activity.result.contract.ActivityResultContracts;
import androidx.webkit.JavaScriptReplyProxy;
import androidx.webkit.WebMessageCompat;
import androidx.webkit.WebViewCompat;
import androidx.webkit.WebViewFeature;

import com.google.android.gms.common.ConnectionResult;
import com.google.android.gms.common.GoogleApiAvailabilityLight;
import com.google.firebase.FirebaseOptions;
import com.google.firebase.messaging.FirebaseMessaging;

import org.json.JSONException;
import org.json.JSONObject;

import java.util.Collections;
import java.util.UUID;

/** WebView receives only its own installation's token, after explicit consent. */
final class PushBridge {
    private final ComponentActivity activity;
    private final SharedPreferences prefs;
    private final ActivityResultLauncher<String> permission;
    private WebView web;
    private Server server;
    private Request pending;
    private int generation;

    PushBridge(ComponentActivity activity) {
        this.activity = activity;
        prefs = PushStore.prefs(activity);
        permission = activity.registerForActivityResult(new ActivityResultContracts.RequestPermission(),
                granted -> {
                    Request request = pending;
                    pending = null;
                    if (request == null || !request.active()) return;
                    prefs.edit().putBoolean("denied", !granted).apply();
                    if (granted) registerDevice(request);
                    else request.send("blocked", null, null, null);
                });
    }

    void detach() {
        web = null;
        pending = null;
        generation++;
    }

    void register(WebView view, Server current) {
        web = view;
        server = current;
        if (!WebViewFeature.isFeatureSupported(WebViewFeature.WEB_MESSAGE_LISTENER)) return;
        WebViewCompat.addWebMessageListener(view, "PulsePush", Collections.singleton(current.origin),
                (source, message, origin, mainFrame, reply) -> {
                    if (source != web || !mainFrame || !current.accepts(origin.toString())
                            || !current.accepts(source.getUrl())
                            || message.getType() != WebMessageCompat.TYPE_STRING) return;
                    try {
                        String text = message.getData();
                        if (text == null || text.length() > 4096) return;
                        handle(new JSONObject(text), reply);
                    } catch (JSONException ignored) {
                        // Reject malformed messages without logging any values.
                    }
                });
    }

    private final class Request {
        final int revision = generation;
        final String id, owner;
        final JSONObject config;
        final JavaScriptReplyProxy reply;

        Request(JSONObject input, JavaScriptReplyProxy reply) throws JSONException {
            id = input.getString("id");
            owner = input.getString("owner");
            config = input.optJSONObject("firebase");
            this.reply = reply;
        }

        boolean active() {
            return revision == generation && web != null && !activity.isDestroyed()
                    && server.accepts(web.getUrl());
        }

        void send(String state, String error, String binding, String token) {
            if (!active() || !WebViewFeature.isFeatureSupported(WebViewFeature.WEB_MESSAGE_LISTENER)) return;
            try {
                JSONObject response = new JSONObject().put("id", id).put("state", state)
                        .put("binding", binding).put("token", token).put("error", error);
                if ("on".equals(state)) response.put("mailSubjectSupported", true);
                reply.postMessage(response.toString());
            } catch (JSONException | RuntimeException ignored) {
                // React may have navigated away while the permission sheet was open.
            }
        }
    }

    private void handle(JSONObject input, JavaScriptReplyProxy reply) throws JSONException {
        String action = input.getString("action");
        String owner = input.getString("owner");
        if (owner.length() > 256 || (owner.isEmpty() && !action.equals("disable"))) return;
        String oldBinding = prefs.getString("binding", prefs.getString("removal", null));
        boolean different = prefs.contains("owner") && (!owner.equals(prefs.getString("owner", ""))
                || !server.origin.equals(prefs.getString("origin", "")));
        if (action.equals("removed")) {
            // A late acknowledgement must never erase a newer registration.
            if (!different && PushRoute.bound(prefs.getString("removal", null), input.optString("binding"))) {
                prefs.edit().remove("removal").remove("owner").remove("origin").apply();
            }
            new Request(input, reply).send("off", null, null, null);
            return;
        }
        if (action.equals("disable") || different) {
            generation++;
            pending = null;
            if (different && !owner.isEmpty()) oldBinding = null;
            if (oldBinding != null && !owner.isEmpty()) {
                PushStore.disable(activity, oldBinding);
            } else PushStore.disable(activity);
        }
        Request request = new Request(input, reply);
        String currentBinding = prefs.getString("binding", null);
        boolean enabled = currentBinding != null;
        boolean allowed = PushStore.allowed(activity);
        switch (action) {
            case "disable":
                request.send("off", null, oldBinding, null);
                break;
            case "settings":
                try {
                    Intent intent = new Intent(Settings.ACTION_APP_NOTIFICATION_SETTINGS)
                            .putExtra(Settings.EXTRA_APP_PACKAGE, activity.getPackageName());
                    NotificationManager manager = activity.getSystemService(NotificationManager.class);
                    if (manager.areNotificationsEnabled() && manager.getNotificationChannel(PushStore.CHANNEL) != null) {
                        intent.setAction(Settings.ACTION_CHANNEL_NOTIFICATION_SETTINGS)
                                .putExtra(Settings.EXTRA_CHANNEL_ID, PushStore.CHANNEL);
                    }
                    activity.startActivity(intent);
                    request.send("off", null, null, null);
                } catch (RuntimeException error) {
                    request.send("error", "unavailable", null, null);
                }
                break;
            case "status":
            case "sync":
                if (prefs.contains("removal")) request.send("off", null, oldBinding, null);
                else if (enabled && allowed && action.equals("sync")) registerDevice(request);
                else if (!allowed && (enabled || prefs.getBoolean("denied", false)
                        || Build.VERSION.SDK_INT < 33)) request.send("blocked", null, null, null);
                else request.send(enabled ? "on" : "off", null, currentBinding, null);
                break;
            case "enable":
                if (pending != null) {
                    request.send("error", "unavailable", null, null);
                } else if (!allowed && Build.VERSION.SDK_INT >= 33) {
                    pending = request;
                    permission.launch(Manifest.permission.POST_NOTIFICATIONS);
                } else registerDevice(request);
                break;
            default:
                request.send("error", "unavailable", null, null);
        }
    }

    private void registerDevice(Request request) {
        if (!PushStore.allowed(activity)) {
            request.send("blocked", null, null, null);
            return;
        }
        if (GoogleApiAvailabilityLight.getInstance().isGooglePlayServicesAvailable(activity)
                != ConnectionResult.SUCCESS) {
            request.send("error", "play_services", null, null);
            return;
        }
        try {
            if (request.config == null) throw new JSONException("missing configuration");
            FirebaseOptions options = PushStore.options(request.config);
            if (!PushStore.initialize(activity, options)) {
                PushStore.disable(activity);
                request.send("error", "restart", null, null);
                return;
            }
            PushStore.channel(activity);
            FirebaseMessaging.getInstance().getToken().addOnCompleteListener(task -> {
                if (!request.active()) return;
                if (!task.isSuccessful() || task.getResult() == null || task.getResult().isEmpty()) {
                    request.send("error", "firebase", null, null);
                    return;
                }
                String binding = prefs.getString("binding", null);
                if (binding == null) binding = UUID.randomUUID().toString().replace("-", "");
                prefs.edit().putString("binding", binding).putString("owner", request.owner)
                        .putString("sender_id", options.getGcmSenderId())
                        .putString("origin", server.origin).putString("firebase", request.config.toString())
                        .remove("denied").remove("removal").apply();
                FirebaseMessaging.getInstance().setAutoInitEnabled(true);
                request.send("on", null, binding, task.getResult());
            });
        } catch (JSONException | RuntimeException error) {
            request.send("error", "firebase", null, null);
        }
    }
}
