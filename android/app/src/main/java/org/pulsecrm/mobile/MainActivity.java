package org.pulsecrm.mobile;

import android.annotation.SuppressLint;
import android.app.AlertDialog;
import android.app.NotificationManager;
import android.content.BroadcastReceiver;
import android.content.Context;
import android.content.Intent;
import android.content.IntentFilter;
import android.content.SharedPreferences;
import android.graphics.Bitmap;
import android.net.Uri;
import android.os.Bundle;
import android.view.KeyEvent;
import android.view.View;
import android.view.ViewGroup;
import android.view.inputmethod.EditorInfo;
import android.view.inputmethod.InputMethodManager;
import android.webkit.CookieManager;
import android.webkit.RenderProcessGoneDetail;
import android.webkit.WebChromeClient;
import android.webkit.WebResourceError;
import android.webkit.WebResourceRequest;
import android.webkit.WebResourceResponse;
import android.webkit.WebSettings;
import android.webkit.WebStorage;
import android.webkit.WebView;
import android.webkit.WebViewClient;
import android.widget.Button;
import android.widget.EditText;
import android.widget.FrameLayout;
import android.widget.ProgressBar;
import android.widget.TextView;
import android.widget.Toast;

import androidx.activity.ComponentActivity;
import androidx.activity.OnBackPressedCallback;
import androidx.core.content.ContextCompat;
import androidx.core.graphics.Insets;
import androidx.core.view.ViewCompat;
import androidx.core.view.WindowCompat;
import androidx.core.view.WindowInsetsCompat;
import androidx.webkit.WebMessageCompat;
import androidx.webkit.WebViewCompat;
import androidx.webkit.WebViewFeature;

import java.io.ByteArrayInputStream;
import java.util.Collections;

public final class MainActivity extends ComponentActivity {
    private static final String SERVER = "server";
    private enum Screen { SETUP, ERROR, CRM }

    private Server server;
    private WebView web;
    private Attachments attachments;
    private PushBridge push;
    private final BroadcastReceiver refreshToken = new BroadcastReceiver() {
        @Override public void onReceive(Context context, Intent intent) {
            if (web != null && server != null && server.accepts(web.getUrl())) {
                web.evaluateJavascript("window.dispatchEvent(new Event('pulse:android-token'))", null);
            }
        }
    };
    private Screen screen;
    private EditText address;
    private Button domain, submit, secondary;
    private AlertDialog serverMenu;
    private ProgressBar progress;
    private FrameLayout page;

    @Override
    protected void onCreate(Bundle state) {
        super.onCreate(state);
        WindowCompat.setDecorFitsSystemWindows(getWindow(), false);
        setContentView(R.layout.main);
        View root = findViewById(R.id.root);
        View form = findViewById(R.id.form);
        ViewCompat.setOnApplyWindowInsetsListener(root, (view, insets) -> {
            Insets safe = insets.getInsets(WindowInsetsCompat.Type.systemBars()
                    | WindowInsetsCompat.Type.ime() | WindowInsetsCompat.Type.displayCutout());
            view.setPadding(safe.left, safe.top, safe.right, safe.bottom);
            return WindowInsetsCompat.CONSUMED;
        });
        root.addOnLayoutChangeListener((view, left, top, right, bottom, l, t, r, b) -> {
            int available = right - left - view.getPaddingLeft() - view.getPaddingRight() - dp(56);
            int width = Math.min(dp(420), available);
            ViewGroup.LayoutParams params = form.getLayoutParams();
            if (width > 0 && params.width != width) {
                params.width = width;
                form.setLayoutParams(params);
            }
        });
        page = findViewById(R.id.page);
        address = findViewById(R.id.server);
        domain = findViewById(R.id.domain);
        progress = findViewById(R.id.progress);
        submit = findViewById(R.id.submit);
        secondary = findViewById(R.id.secondary);
        attachments = new Attachments(this);
        push = new PushBridge(this);
        ContextCompat.registerReceiver(this, refreshToken, new IntentFilter(PushMessages.TOKEN),
                ContextCompat.RECEIVER_NOT_EXPORTED);

        address.setOnEditorActionListener((field, action, event) -> {
            if (action != EditorInfo.IME_ACTION_GO) return false;
            if (event == null || event.getAction() == KeyEvent.ACTION_DOWN) submit.performClick();
            return true;
        });
        domain.setOnClickListener(v -> showServerMenu());
        getOnBackPressedDispatcher().addCallback(this, new OnBackPressedCallback(true) {
            @Override public void handleOnBackPressed() {
                if (screen == Screen.SETUP && server != null) {
                    if (web == null) showSetup(true);
                    else showBrowser();
                } else if (screen == Screen.CRM) {
                    navigate(false);
                } else {
                    moveTaskToBack(true);
                }
            }
        });
        server = Server.parse(getPreferences(MODE_PRIVATE).getString(SERVER, ""));
        if (server == null) showSetup(false);
        else {
            String target = pushTarget(getIntent());
            loadPage(target == null ? "/mail" : target);
            if (target != null) dismissPush(getIntent());
        }
    }

    private String pushTarget(Intent intent) {
        if (intent == null || !PushMessages.OPEN.equals(intent.getAction()) || server == null) return null;
        SharedPreferences prefs = PushStore.prefs(this);
        String url = intent.getStringExtra("url");
        if (!PushRoute.bound(prefs.getString("binding", null), intent.getStringExtra("binding"))
                || !server.origin.equals(prefs.getString("origin", null))
                || !PushRoute.valid(intent.getStringExtra("kind"), url)) return null;
        return url;
    }

    private void dismissPush(Intent intent) {
        getSystemService(NotificationManager.class).cancel(intent.getStringExtra("tag"), 1);
        setIntent(new Intent(this, MainActivity.class));
    }

    @Override protected void onNewIntent(Intent intent) {
        super.onNewIntent(intent);
        String target = pushTarget(intent);
        if (target == null) return;
        WebView view = web;
        if (view == null) {
            loadPage(target);
            dismissPush(intent);
            return;
        }
        view.evaluateJavascript("!!document.querySelector('[role=dialog], [role=alertdialog], dialog[open]')", open -> {
            if (view != web || pushTarget(intent) == null) return;
            if (screen != Screen.CRM || !"false".equals(open)) {
                Toast.makeText(this, R.string.push_pending, Toast.LENGTH_LONG).show();
                return;
            }
            dismissPush(intent);
            view.loadUrl(server.origin + target);
        });
    }

    private int dp(int units) {
        return Math.round(units * getResources().getDisplayMetrics().density);
    }

    /** A React dialog does not have a history entry. Going back would discard its draft. */
    private void navigate(boolean reload) {
        WebView view = web;
        if (view == null) return;
        WindowInsetsCompat insets = ViewCompat.getRootWindowInsets(view);
        if (!reload && insets != null && insets.isVisible(WindowInsetsCompat.Type.ime())) {
            getSystemService(InputMethodManager.class).hideSoftInputFromWindow(view.getWindowToken(), 0);
            return;
        }
        view.evaluateJavascript("!!document.querySelector('[role=dialog], [role=alertdialog], dialog[open]')", open -> {
            if (view != web || screen != Screen.CRM) return;
            if ("true".equals(open)) {
                Toast.makeText(this, R.string.close_form, Toast.LENGTH_LONG).show();
            } else if (reload) {
                view.reload();
            } else if (view.canGoBack()) {
                view.goBack();
            } else {
                moveTaskToBack(true);
            }
        });
    }

    private void registerServerMenu(WebView view, Server current) {
        if (!WebViewFeature.isFeatureSupported(WebViewFeature.WEB_MESSAGE_LISTENER)) return;
        WebViewCompat.addWebMessageListener(view, "PulseServerMenu", Collections.singleton(current.origin),
                (source, message, origin, mainFrame, reply) -> {
                    if (source != web || server != current || !mainFrame || !current.accepts(origin.toString())
                            || !current.accepts(source.getUrl())
                            || message.getType() != WebMessageCompat.TYPE_STRING) return;
                    String command = message.getData();
                    if ("signed-out".equals(command)) {
                        restoreServerBar();
                    } else if (current.isWorkspacePage(source.getUrl())) {
                        if ("ready".equals(command)) domain.setVisibility(View.GONE);
                        else if ("open".equals(command)) showServerMenu();
                    }
                });
    }

    private void restoreServerBar() {
        if (serverMenu != null) serverMenu.dismiss();
        domain.setVisibility(View.VISIBLE);
    }

    private void showServerMenu() {
        if (screen != Screen.CRM || web == null || serverMenu != null || isFinishing() || isDestroyed()) return;
        // Display the configured HTTPS origin, never a string supplied by the page.
        TextView origin = new TextView(this);
        origin.setText(server.origin);
        origin.setPadding(dp(24), dp(22), dp(24), dp(12));
        origin.setTextSize(17);
        origin.setTextColor(getColor(R.color.ink));
        origin.setTextIsSelectable(true);
        serverMenu = new AlertDialog.Builder(this)
                .setCustomTitle(origin)
                .setItems(new CharSequence[]{getString(R.string.reload), getString(R.string.change)},
                        (dialog, which) -> {
                            if (which == 0) navigate(true);
                            else showSetup(false);
                        })
                .setNegativeButton(R.string.cancel, null)
                .setOnDismissListener(dialog -> serverMenu = null)
                .show();
    }

    private void showSetup(boolean failed) {
        screen = failed ? Screen.ERROR : Screen.SETUP;
        findViewById(R.id.browser).setVisibility(View.GONE);
        findViewById(R.id.setup).setVisibility(View.VISIBLE);
        ((TextView) findViewById(R.id.title)).setText(failed ? R.string.connection_error : R.string.setup_title);
        TextView help = findViewById(R.id.help);
        if (failed && server != null) help.setText(getString(R.string.connection_help, server.origin));
        else help.setText(R.string.setup_help);
        findViewById(R.id.label).setVisibility(failed ? View.GONE : View.VISIBLE);
        address.setError(null);
        address.setText(server == null ? "" : server.origin);
        address.setVisibility(failed ? View.GONE : View.VISIBLE);
        submit.setText(failed ? R.string.retry : R.string.connect);
        submit.setOnClickListener(v -> {
            if (failed) loadMailbox();
            else submitAddress();
        });
        secondary.setVisibility(server == null ? View.GONE : View.VISIBLE);
        secondary.setText(failed ? R.string.change : R.string.cancel);
        secondary.setOnClickListener(v -> {
            if (failed) showSetup(false);
            else getOnBackPressedDispatcher().onBackPressed();
        });
    }

    private void submitAddress() {
        if (!submit.isEnabled() || screen != Screen.SETUP) return;
        Server next = Server.parse(address.getText().toString());
        if (next == null) {
            address.setError(getString(R.string.invalid_address));
            return;
        }
        getSystemService(InputMethodManager.class).hideSoftInputFromWindow(address.getWindowToken(), 0);
        if (server == null) {
            connect(next);
        } else if (server.origin.equals(next.origin)) {
            if (web == null) loadMailbox();
            else showBrowser();
        } else {
            submit.setEnabled(false);
            new AlertDialog.Builder(this).setTitle(R.string.change)
                    .setMessage(R.string.change_help)
                    .setOnCancelListener(dialog -> submit.setEnabled(true))
                    .setNegativeButton(R.string.cancel, (dialog, which) -> submit.setEnabled(true))
                    .setPositiveButton(R.string.change, (dialog, which) -> {
                        PushStore.disable(this);
                        if (web != null) web.clearCache(true);
                        destroyBrowser();
                        WebStorage.getInstance().deleteAllData();
                        CookieManager.getInstance().removeAllCookies(removed -> {
                            CookieManager.getInstance().flush();
                            if (isDestroyed()) return;
                            submit.setEnabled(true);
                            connect(next);
                        });
                    }).show();
        }
    }

    private void connect(Server next) {
        server = next;
        getPreferences(MODE_PRIVATE).edit().putString(SERVER, server.origin).apply();
        loadMailbox();
    }

    private void showBrowser() {
        screen = Screen.CRM;
        findViewById(R.id.setup).setVisibility(View.GONE);
        findViewById(R.id.browser).setVisibility(View.VISIBLE);
        domain.setText(server.origin.substring("https://".length()));
        domain.setContentDescription(getString(R.string.server_menu) + ", " + domain.getText());
    }

    private void loadMailbox() {
        loadPage("/mail");
    }

    @SuppressLint("SetJavaScriptEnabled") // Required for Pulse's React application.
    private void loadPage(String path) {
        destroyBrowser();
        Server current = server;
        WebView view = new WebView(this);
        web = view;
        page.addView(view, 0);
        WebSettings settings = view.getSettings();
        settings.setJavaScriptEnabled(true);
        settings.setDomStorageEnabled(true);
        settings.setAllowFileAccess(false);
        settings.setAllowContentAccess(false);
        settings.setMixedContentMode(WebSettings.MIXED_CONTENT_NEVER_ALLOW);
        settings.setUserAgentString(settings.getUserAgentString() + " PulseAndroid/" + BuildConfig.VERSION_NAME
                + " PulseBuild/" + BuildConfig.VERSION_CODE);
        CookieManager.getInstance().setAcceptThirdPartyCookies(view, false);
        attachments.register(view, current);
        push.register(view, current);
        registerServerMenu(view, current);
        view.setWebViewClient(new Client(current));
        view.setWebChromeClient(new WebChromeClient() {
            @Override public void onProgressChanged(WebView source, int value) {
                if (source != web) return;
                progress.setProgress(value);
                progress.setVisibility(value < 100 ? View.VISIBLE : View.GONE);
            }

            @Override public boolean onShowFileChooser(WebView source,
                    android.webkit.ValueCallback<Uri[]> callback, FileChooserParams params) {
                return source == web && current.accepts(source.getUrl())
                        && attachments.chooseFiles(callback, params);
            }
        });
        view.setDownloadListener((url, agent, content, type, length) ->
                Toast.makeText(this, R.string.update_webview, Toast.LENGTH_LONG).show());
        showBrowser();
        view.loadUrl(current.origin + path);
    }

    private void destroyBrowser() {
        restoreServerBar();
        push.detach();
        if (web == null) return;
        WebView previous = web;
        web = null;
        previous.stopLoading();
        page.removeView(previous);
        previous.destroy();
    }

    private final class Client extends WebViewClient {
        private final Server allowed;
        Client(Server allowed) { this.allowed = allowed; }

        @Override public boolean shouldOverrideUrlLoading(WebView view, WebResourceRequest request) {
            if (allowed.accepts(request.getUrl().toString())) return false;
            if (request.isForMainFrame()) {
                Toast.makeText(MainActivity.this, R.string.external, Toast.LENGTH_SHORT).show();
            }
            return true;
        }

        @Override public WebResourceResponse shouldInterceptRequest(WebView view, WebResourceRequest request) {
            if (allowed.accepts(request.getUrl().toString())) return null;
            return new WebResourceResponse("text/plain", "utf-8", 403, "Forbidden", null,
                    new ByteArrayInputStream(new byte[0]));
        }

        @Override public void onPageStarted(WebView view, String url, Bitmap icon) {
            // Every new document must explicitly offer its own connection menu first.
            if (view == web) restoreServerBar();
            if (!allowed.accepts(url)) fail(view);
        }

        @Override public void doUpdateVisitedHistory(WebView view, String url, boolean reload) {
            // SPA sign-out, invitation and consent pages need a visible, native origin.
            if (view == web && !allowed.isWorkspacePage(url)) restoreServerBar();
        }

        @Override public void onReceivedError(WebView view, WebResourceRequest request, WebResourceError error) {
            if (request.isForMainFrame()) fail(view);
        }

        @Override public void onReceivedHttpError(WebView view, WebResourceRequest request, WebResourceResponse error) {
            if (request.isForMainFrame()) fail(view);
        }

        @Override public boolean onRenderProcessGone(WebView view, RenderProcessGoneDetail detail) {
            if (view == web) {
                restoreServerBar();
                push.detach();
                page.removeView(view);
                web = null;
                view.destroy();
                showSetup(true);
            }
            return true;
        }

        private void fail(WebView view) {
            view.post(() -> {
                if (view != web || isDestroyed()) return;
                destroyBrowser();
                showSetup(true);
            });
        }
    }

    @Override protected void onDestroy() {
        unregisterReceiver(refreshToken);
        attachments.release();
        destroyBrowser();
        super.onDestroy();
    }
}
