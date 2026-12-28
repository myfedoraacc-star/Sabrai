package io.github.myfedoraaccstar.sabr;

import android.Manifest;
import android.app.Activity;
import android.content.Intent;
import android.content.pm.PackageManager;
import android.os.Bundle;
import android.util.Base64;
import android.view.WindowManager;
import android.webkit.*;
import java.io.IOException;
import java.nio.*;
import java.util.*;
import java.util.concurrent.*;
import org.json.*;

/** A WebView showing the web app, whose files are packed inside the APK. */
public class MainActivity extends Activity {
    // A domain Google reserves for serving an app's own files; https so the microphone and storage work.
    private static final String HOST = "appassets.androidplatform.net";
    private WebView web;
    private PermissionRequest waiting;
    private Engine engine;
    // one queue per model, so a slow harakat check never holds up the live words
    private final Map<String, ExecutorService> queues = new HashMap<>();

    @Override protected void onCreate(Bundle state) {
        super.onCreate(state);
        getWindow().addFlags(WindowManager.LayoutParams.FLAG_KEEP_SCREEN_ON);
        web = new WebView(this);
        web.getSettings().setJavaScriptEnabled(true);
        web.getSettings().setDomStorageEnabled(true);
        web.getSettings().setMediaPlaybackRequiresUserGesture(false);
        engine = new Engine(getFilesDir());
        queues.put("live", Executors.newSingleThreadExecutor());
        queues.put("harakat", Executors.newSingleThreadExecutor());
        web.addJavascriptInterface(new Speech(), "SabrNative");
        web.setWebViewClient(new WebViewClient() {
            @Override public WebResourceResponse shouldInterceptRequest(WebView v, WebResourceRequest r) {
                if (!HOST.equals(r.getUrl().getHost())) return null;        // the model download goes to the network
                String path = r.getUrl().getPath().substring(1);
                if (path.isEmpty()) path = "index.html";
                try {
                    return new WebResourceResponse(type(path), "utf-8", getAssets().open(path));
                } catch (IOException e) {
                    return new WebResourceResponse("text/plain", "utf-8", 404, "Not Found", null, null);
                }
            }
            @Override public boolean shouldOverrideUrlLoading(WebView v, WebResourceRequest r) {
                if (HOST.equals(r.getUrl().getHost())) return false;
                try { startActivity(new Intent(Intent.ACTION_VIEW, r.getUrl())); } catch (Exception ignored) { }
                return true;
            }
        });
        web.setWebChromeClient(new WebChromeClient() {
            @Override public void onPermissionRequest(PermissionRequest request) {
                boolean ours = HOST.equals(request.getOrigin().getHost())
                        && Arrays.equals(request.getResources(), new String[]{PermissionRequest.RESOURCE_AUDIO_CAPTURE});
                if (!ours) request.deny();
                else if (checkSelfPermission(Manifest.permission.RECORD_AUDIO) == PackageManager.PERMISSION_GRANTED)
                    request.grant(request.getResources());
                else {
                    waiting = request;
                    requestPermissions(new String[]{Manifest.permission.RECORD_AUDIO}, 1);
                }
            }
        });
        setContentView(web);
        web.loadUrl("https://" + HOST + "/index.html");
    }

    /** What the page can ask for. Only the app's own pages are ever loaded in this WebView. */
    private class Speech {
        @JavascriptInterface public boolean has(String name) { return engine.has(name); }

        @JavascriptInterface public void load(String name) {
            queue(name, null, reply -> {
                engine.load(name, done -> send(name, "loaded", done));
                reply.put("ready", true);
            });
        }

        @JavascriptInterface public void run(String name, int id, String features, int frames) {
            queue(name, id, reply -> {
                Engine.Output out = engine.run(name, Base64.decode(features, Base64.DEFAULT), frames);
                ByteBuffer bytes = ByteBuffer.allocate(out.data.length * 4).order(ByteOrder.LITTLE_ENDIAN);
                bytes.asFloatBuffer().put(out.data);
                reply.put("data", Base64.encodeToString(bytes.array(), Base64.NO_WRAP));
                reply.put("dims", new JSONArray(out.dims));
                reply.put("len", out.length);
            });
        }
    }

    private interface Job { void run(JSONObject reply) throws Exception; }

    private void queue(String name, Integer id, Job job) {
        ExecutorService queue = queues.get(name);
        if (queue == null) return;
        queue.execute(() -> {
            JSONObject reply = new JSONObject();
            try {
                reply.put("m", name);
                if (id != null) reply.put("rid", (int) id);
                job.run(reply);
            } catch (Throwable e) {                    // includes running out of memory: tell the page
                try { reply.put("error", String.valueOf(e.getMessage() != null ? e.getMessage() : e)); } catch (JSONException ignored) { }
            }
            deliver(reply);
        });
    }

    private void send(String name, String key, double value) {
        try { deliver(new JSONObject().put("m", name).put(key, value)); } catch (JSONException ignored) { }
    }

    private void deliver(JSONObject reply) {
        runOnUiThread(() -> web.evaluateJavascript("window.sabrNative && sabrNative(" + reply + ")", null));
    }

    private static String type(String path) {
        String ext = path.substring(path.lastIndexOf('.') + 1);
        switch (ext) {
            case "html": return "text/html";
            case "js": case "mjs": return "text/javascript";
            case "css": return "text/css";
            case "json": case "webmanifest": return "application/json";
            case "wasm": return "application/wasm";
            case "png": return "image/png";
            case "ttf": return "font/ttf";
            default: return "application/octet-stream";
        }
    }

    @Override public void onRequestPermissionsResult(int code, String[] names, int[] results) {
        if (waiting == null) return;
        if (results.length > 0 && results[0] == PackageManager.PERMISSION_GRANTED) waiting.grant(waiting.getResources());
        else waiting.deny();
        waiting = null;
    }

    @Override public void onBackPressed() {
        if (web.canGoBack()) web.goBack(); else super.onBackPressed();
    }
}
