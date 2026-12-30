package org.pulsecrm.mobile;

import android.app.Application;
import android.content.SharedPreferences;

import org.json.JSONException;
import org.json.JSONObject;

public final class PulseApplication extends Application {
    @Override public void onCreate() {
        super.onCreate();
        SharedPreferences state = PushStore.prefs(this);
        if (!state.contains("binding")) return;
        try {
            JSONObject client = new JSONObject(state.getString("firebase", ""));
            if (!PushStore.initialize(this, PushStore.options(client))) PushStore.disable(this);
        } catch (JSONException | RuntimeException invalid) {
            PushStore.disable(this);
        }
    }
}
