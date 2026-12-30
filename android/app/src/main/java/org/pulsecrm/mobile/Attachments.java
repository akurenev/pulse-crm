package org.pulsecrm.mobile;

import android.content.ContentResolver;
import android.net.Uri;
import android.provider.DocumentsContract;
import android.webkit.ValueCallback;
import android.webkit.WebChromeClient;
import android.webkit.WebView;
import android.widget.Toast;

import androidx.activity.ComponentActivity;
import androidx.activity.result.ActivityResultLauncher;
import androidx.activity.result.contract.ActivityResultContracts;
import androidx.webkit.WebMessageCompat;
import androidx.webkit.WebViewCompat;
import androidx.webkit.WebViewFeature;

import org.json.JSONException;
import org.json.JSONObject;

import java.io.FileNotFoundException;
import java.io.IOException;
import java.io.InputStream;
import java.io.OutputStream;
import java.net.URI;
import java.util.Collections;
import java.util.concurrent.ExecutorService;
import java.util.concurrent.Executors;
import javax.net.ssl.HttpsURLConnection;

/** User-selected documents only. Never expose filesystem access to JavaScript. */
final class Attachments {
    private static final int MAX_FILE = 20 * 1024 * 1024;
    private final ComponentActivity owner;
    private final ActivityResultLauncher<String[]> openOne;
    private final ActivityResultLauncher<String[]> openMany;
    private final ActivityResultLauncher<String> save;
    private final ExecutorService worker = Executors.newSingleThreadExecutor();
    private ValueCallback<Uri[]> fileCallback;
    private URI pendingDownload;
    private boolean saving;

    Attachments(ComponentActivity activity) {
        owner = activity;
        openOne = owner.registerForActivityResult(new ActivityResultContracts.OpenDocument(),
                uri -> completePicker(uri == null ? null : new Uri[]{uri}));
        openMany = owner.registerForActivityResult(new ActivityResultContracts.OpenMultipleDocuments(),
                files -> completePicker(files.isEmpty() ? null : files.toArray(new Uri[0])));
        save = owner.registerForActivityResult(
                new ActivityResultContracts.CreateDocument("application/octet-stream"), this::saveTo);
    }

    void register(WebView view, Server server) {
        if (WebViewFeature.isFeatureSupported(WebViewFeature.WEB_MESSAGE_LISTENER)) {
            WebViewCompat.addWebMessageListener(view, "PulseDownload", Collections.singleton(server.origin),
                    (source, message, origin, mainFrame, reply) -> {
                        if (!mainFrame || !server.accepts(origin.toString()) || !server.accepts(source.getUrl())
                                || message.getType() != WebMessageCompat.TYPE_STRING) return;
                        try {
                            JSONObject payload = new JSONObject(message.getData());
                            requestSave(payload.getString("url"), payload.getString("name"));
                        } catch (JSONException e) {
                            notifyUser(R.string.save_error);
                        }
                    });
        }
    }

    boolean chooseFiles(ValueCallback<Uri[]> callback, WebChromeClient.FileChooserParams params) {
        if (fileCallback != null) return false;
        fileCallback = callback;
        try {
            if (params.getMode() == WebChromeClient.FileChooserParams.MODE_OPEN_MULTIPLE) {
                openMany.launch(new String[]{"*/*"});
            } else {
                openOne.launch(new String[]{"*/*"});
            }
        } catch (RuntimeException error) {
            completePicker(null);
            notifyUser(R.string.file_error);
        }
        return true;
    }

    private static boolean isDocument(Uri uri) {
        return uri != null && ContentResolver.SCHEME_CONTENT.equals(uri.getScheme());
    }

    private void completePicker(Uri[] uris) {
        ValueCallback<Uri[]> callback = fileCallback;
        fileCallback = null;
        if (callback == null) return;
        if (uris != null) {
            for (Uri file : uris) {
                if (!isDocument(file)) {
                    callback.onReceiveValue(null);
                    return;
                }
            }
        }
        callback.onReceiveValue(uris);
    }

    private void requestSave(String url, String filename) {
        if (pendingDownload != null || saving) {
            notifyUser(R.string.saving);
            return;
        }
        pendingDownload = Server.httpsUri(url);
        if (pendingDownload == null) {
            notifyUser(R.string.save_error);
            return;
        }
        try {
            save.launch(Server.filename(filename));
        } catch (RuntimeException error) {
            pendingDownload = null;
            notifyUser(R.string.file_error);
        }
    }

    private void saveTo(Uri destination) {
        URI url = pendingDownload;
        pendingDownload = null;
        if (destination == null) return;
        if (!isDocument(destination) || url == null) {
            notifyUser(R.string.partial_file);
            return;
        }
        saving = true;
        notifyUser(R.string.saving);
        worker.execute(() -> {
            try {
                download(url, destination);
                owner.runOnUiThread(() -> finished(R.string.saved));
            } catch (IOException | RuntimeException error) {
                int notice = discardPartialFile(destination) ? R.string.save_error : R.string.partial_file;
                owner.runOnUiThread(() -> finished(notice));
            }
        });
    }

    // ACTION_CREATE_DOCUMENT creates a new document and cannot overwrite an existing file.
    private boolean discardPartialFile(Uri destination) {
        try {
            return DocumentsContract.isDocumentUri(owner, destination)
                    && DocumentsContract.deleteDocument(owner.getContentResolver(), destination);
        } catch (FileNotFoundException | RuntimeException error) {
            return false;
        }
    }

    private void download(URI source, Uri destination) throws IOException {
        // The CRM issues short-lived storage URLs. Do not forward WebView cookies,
        // persist the URL in DownloadManager or automatically follow a redirect.
        HttpsURLConnection connection = (HttpsURLConnection) source.toURL().openConnection();
        connection.setUseCaches(false);
        connection.setInstanceFollowRedirects(false);
        connection.setConnectTimeout(15_000);
        connection.setReadTimeout(30_000);
        try {
            if (connection.getResponseCode() != 200 || connection.getContentLengthLong() > MAX_FILE) {
                throw new IOException();
            }
            try (InputStream input = connection.getInputStream();
                 OutputStream output = owner.getContentResolver().openOutputStream(destination, "wt")) {
                if (output == null) throw new IOException();
                byte[] buffer = new byte[32 * 1024];
                int size = 0;
                int count;
                while ((count = input.read(buffer)) != -1) {
                    size += count;
                    if (size > MAX_FILE || Thread.currentThread().isInterrupted()) throw new IOException();
                    output.write(buffer, 0, count);
                }
                if (connection.getContentLengthLong() >= 0 && connection.getContentLengthLong() != size) {
                    throw new IOException();
                }
            }
        } finally {
            connection.disconnect();
        }
    }

    private void notifyUser(int text) {
        Toast.makeText(owner, text, text == R.string.partial_file ? Toast.LENGTH_LONG : Toast.LENGTH_SHORT).show();
    }

    private void finished(int text) {
        saving = false;
        if (!owner.isDestroyed()) notifyUser(text);
    }

    void release() {
        completePicker(null);
        pendingDownload = null;
        worker.shutdown();
    }
}
