package org.webviewbench.casmoke;

import android.app.Activity;
import android.os.Bundle;
import android.net.http.SslError;
import android.util.Log;
import android.webkit.*;

/** Uses Android's default system trust. No bundled CA or SSL-error bypass. */
public final class MainActivity extends Activity {
    private static final String TAG = "WVBCASmoke";
    @Override public void onCreate(Bundle state) {
        super.onCreate(state);
        String url = getIntent().getStringExtra("url");
        if (url == null || !url.startsWith("https://")) { finish(); return; }
        android.net.ConnectivityManager cm = (android.net.ConnectivityManager) getSystemService(CONNECTIVITY_SERVICE);
        Log.i(TAG, "PROXY " + url + " " + cm.getDefaultProxy());
        WebView view = new WebView(this);
        view.getSettings().setJavaScriptEnabled(true);
        view.getSettings().setCacheMode(WebSettings.LOAD_NO_CACHE);
        view.setWebViewClient(new WebViewClient() {
            @Override public void onReceivedSslError(WebView v, SslErrorHandler handler, SslError error) {
                Log.e(TAG, "SSL_ERROR " + error.toString());
                handler.cancel();
            }
            @Override public void onReceivedError(WebView v, WebResourceRequest request, WebResourceError error) {
                if (request.isForMainFrame()) Log.e(TAG, "LOAD_ERROR " + error.getDescription());
            }
            @Override public void onPageFinished(WebView v, String loaded) {
                v.evaluateJavascript("document.body ? document.body.innerText : ''", value ->
                    Log.i(TAG, "PAGE " + loaded + " BODY " + value));
            }
        });
        setContentView(view);
// Allow the WebView network service to initialize its system proxy settings.
        view.postDelayed(() -> view.loadUrl(url), 1500);
    }
}
